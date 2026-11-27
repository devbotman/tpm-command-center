"""LLM provider cases LP-01..LP-12 from qa/test_cases.md."""
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

from conftest import create_jobs_db, fetch_job

ROOT = Path(__file__).resolve().parents[1]


def _entries(ids, fit=8, want=8):
    return json.dumps([{"id": i, "fit_score": fit, "fit_reason": "Good match.",
                        "want_score": want, "want_reason": "Boston.", "flag": "",
                        "est_salary_min": None, "est_salary_max": None} for i in ids])


def test_LP_01_provider_setting_resolution(scorer_env, monkeypatch, tmp_path):
    import llm
    assert llm.get_provider() == "ollama"               # nothing set
    env = tmp_path / "test.env"
    env.write_text("# comment\nTPM_LLM_PROVIDER=claude\nANTHROPIC_API_KEY=\"sk-test\"\n")
    monkeypatch.setattr(llm, "_ENV_FILE", env)
    assert llm.get_provider() == "claude"               # from .env
    assert llm.load_api_key() == "sk-test"              # quotes stripped
    assert llm.default_model("claude") == "claude-haiku-5-5"
    monkeypatch.setenv("TPM_LLM_PROVIDER", "ollama")
    assert llm.get_provider() == "ollama"               # env var beats .env
    monkeypatch.setenv("TPM_LLM_PROVIDER", "gpt")
    assert llm.get_provider() == "ollama"               # unknown value -> default


def test_LP_02_claude_provider_scores_and_saves(scorer_env, fake_claude, fake_ollama, monkeypatch):
    scorer, db, _ = scorer_env
    monkeypatch.setenv("TPM_LLM_PROVIDER", "claude")
    create_jobs_db(db, [{"id": 1, "description": "x" * 200}, {"id": 2, "description": "x" * 200}])
    client = fake_claude(lambda kw, ids: _entries(ids, fit=9, want=8))
    oll = fake_ollama(lambda kw, ids: pytest.fail("Ollama must not be called"))

    digest = scorer.score_new_jobs(fetch_descriptions=False, verbose=False)
    assert sorted(d["id"] for d in digest) == [1, 2]
    assert (fetch_job(db, 1)["fit_score"], fetch_job(db, 1)["score"]) == (9, 8)
    assert oll.calls == []
    kw = client.calls[0]["kwargs"]
    assert kw["model"] == "claude-haiku-5-5"
    assert kw["output_config"]["effort"] == "low"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert "temperature" not in kw                       # rejected by current Claude models
    for c in client.calls:
        assert 1 <= len(c["ids"]) <= scorer.BATCH_SIZE


def test_LP_03_claude_failure_falls_back_to_ollama(scorer_env, fake_claude, fake_ollama, monkeypatch):
    scorer, db, _ = scorer_env
    monkeypatch.setenv("TPM_LLM_PROVIDER", "claude")
    create_jobs_db(db, [{"id": 1, "description": "x" * 200}])

    def boom(kw, ids):
        raise ConnectionError("api down")
    fake_claude(boom)
    oll = fake_ollama(lambda kw, ids: _entries(ids, fit=7, want=7))

    scorer.score_new_jobs(fetch_descriptions=False, verbose=False)
    assert fetch_job(db, 1)["score"] == 7
    assert len(oll.calls) == 1


def test_LP_04_fallback_off_leaves_job_unscored(scorer_env, fake_claude, fake_ollama, monkeypatch):
    scorer, db, digest_dir = scorer_env
    monkeypatch.setenv("TPM_LLM_PROVIDER", "claude")
    monkeypatch.setenv("TPM_LLM_FALLBACK", "0")
    create_jobs_db(db, [{"id": 1, "description": "x" * 200}])

    def boom(kw, ids):
        raise ConnectionError("api down")
    fake_claude(boom)
    oll = fake_ollama(lambda kw, ids: _entries(ids))

    assert scorer.score_new_jobs(fetch_descriptions=False, verbose=False) == []
    assert fetch_job(db, 1)["score"] is None
    assert oll.calls == []
    assert not digest_dir.exists() or not list(digest_dir.glob("*"))


def test_LP_05_missing_api_key_reported_not_raised(scorer_env):
    import llm
    res = llm.complete("hi", "claude", allow_fallback=False)
    assert res.ok is False
    assert "ANTHROPIC_API_KEY" in res.error


def test_LP_06_refusal_counts_as_failed_call(scorer_env, fake_claude):
    import llm
    fake_claude(lambda kw, ids: "", stop_reason="refusal")
    res = llm.complete("hi", "claude", allow_fallback=False)
    assert res.ok is False and res.error == "refusal"


def test_LP_07_cost_math(scorer_env):
    import llm
    assert llm.cost_usd("claude-haiku-5-5", 3000, 600) == pytest.approx(0.0006)
    assert llm.cost_usd("claude-sonnet-5-5", 1_000_000, 0) == pytest.approx(2.0)
    assert llm.cost_usd("llama3.1:8b", 5000, 500) == 0.0


def test_LP_08_comparison_is_read_only_and_writes_report(scorer_env, fake_claude, fake_ollama, tmp_path):
    scorer, db, _ = scorer_env
    rows = [{"id": i, "description": "x" * 300, "score": 6, "fit_score": 6, "want_score": 7,
             "title": "Principal Technical Program Manager" if i == 1 else "Senior TPM"}
            for i in range(1, 6)]
    create_jobs_db(db, rows)
    before = Path(db).read_bytes()
    fake_ollama(lambda kw, ids: _entries(ids, fit=6, want=7))
    fake_claude(lambda kw, ids: _entries(ids, fit=9, want=9))

    sys.path.insert(0, str(ROOT / "scripts"))
    import compare_llm_providers as cmp
    out = tmp_path / "cmp"
    try:
        rep, jp, mp = cmp.main(["--n", "3", "--db", str(db), "--out", str(out), "--quiet"])
    finally:
        os.environ.pop("TPM_LLM_FALLBACK", None)
    assert Path(db).read_bytes() == before                # jobs.db untouched
    assert jp.exists() and mp.exists()
    assert rep["n_jobs"] == 3
    labels = [p["label"] for p in rep["providers"]]
    assert labels == ["ollama:llama3.1:8b", "claude:claude-haiku-5-5"]
    claude = rep["providers"][1]
    assert claude["scored"] == 3 and claude["failed_calls"] == 0
    assert claude["cost_usd"] > 0
    assert rep["vs_baseline"][0]["fit"]["exact_pct"] == 0.0
    assert "| ollama:llama3.1:8b |" in mp.read_text(encoding="utf-8")


def test_LP_09_dashboard_settings_saved_and_validated(scorer_env, monkeypatch):
    import llm
    s = llm.get_settings()
    assert s["provider"] == "ollama" and s["api_key_set"] is False
    s = llm.save_settings({"provider": "claude", "claude_model": "claude-sonnet-5-5", "fallback": False})
    assert (s["provider"], s["claude_model"], s["fallback"]) == ("claude", "claude-sonnet-5-5", False)
    assert llm.get_provider() == "claude"                      # read back from llm_settings.json
    for bad in ({"provider": "gpt"}, {"claude_model": "claude-made-up"}, {"ollama_model": "a b; rm"}):
        with pytest.raises(ValueError):
            llm.save_settings(bad)
    monkeypatch.setenv("TPM_LLM_PROVIDER", "ollama")
    s = llm.get_settings()
    assert s["provider"] == "ollama" and "provider" in s["locked_by_env"]   # env var still wins


def test_LP_10_save_api_key_replaces_only_that_line(scorer_env, tmp_path, monkeypatch):
    import llm
    env = tmp_path / "keys.env"
    env.write_text("HUNTER_API_KEY=abc\nANTHROPIC_API_KEY=sk-ant-old\nTPM_PORT=5050\n")
    monkeypatch.setattr(llm, "_ENV_FILE", env)
    new = "sk-ant-api03-" + "x" * 40 + "WXYZ"
    llm.save_api_key(new)
    assert env.read_text().splitlines() == ["HUNTER_API_KEY=abc", f"ANTHROPIC_API_KEY={new}", "TPM_PORT=5050"]
    s = llm.get_settings()
    assert s["api_key_set"] is True and s["api_key_hint"] == "…WXYZ"
    assert new not in json.dumps(s)                              # key never sent back
    with pytest.raises(ValueError):
        llm.save_api_key("not-a-key")
    assert new in env.read_text()                                # bad input leaves .env alone


def test_LP_11_settings_api_key_only_from_this_computer(scorer_env, tmp_path, monkeypatch):
    import llm
    flask = pytest.importorskip("flask")
    import llm_settings_api
    monkeypatch.setattr(llm, "_ENV_FILE", tmp_path / "api.env")
    app = flask.Flask(__name__)
    app.register_blueprint(llm_settings_api.bp)
    c = app.test_client()
    key = "sk-ant-api03-" + "k" * 40
    phone = {"REMOTE_ADDR": "192.168.50.20"}
    r = c.post("/api/llm/key", json={"api_key": key}, environ_base=phone)
    assert r.status_code == 403 and not (tmp_path / "api.env").exists()
    r = c.post("/api/llm/key", json={"api_key": key}, environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert r.status_code == 200 and r.get_json()["api_key_set"] is True
    r = c.get("/api/llm/settings", environ_base=phone)
    assert key not in r.get_data(as_text=True) and r.get_json()["can_set_key"] is False
    r = c.post("/api/llm/settings", json={"provider": "claude"}, environ_base=phone)
    assert r.status_code == 200 and r.get_json()["provider"] == "claude"
    assert c.post("/api/llm/settings", json={"provider": "x"}).status_code == 400


def test_LP_12_claude_structured_output_keeps_both_reasons(scorer_env, fake_claude, monkeypatch):
    scorer, db, _ = scorer_env
    monkeypatch.setenv("TPM_LLM_PROVIDER", "claude")
    create_jobs_db(db, [{"id": 1, "description": "x" * 200}])

    def answer(kw, ids):
        schema = kw["output_config"]["format"]["schema"]
        item = schema["properties"]["scores"]["items"]
        assert {"fit_reason", "want_reason"} <= set(item["required"])
        return json.dumps({"scores": [{"id": i, "fit_score": 8, "fit_reason": "Fit.",
                                       "want_score": 7, "want_reason": "Boston, good pay.", "flag": "",
                                       "est_salary_min": 170000, "est_salary_max": 210000} for i in ids]})
    fake_claude(answer)
    digest = scorer.score_new_jobs(fetch_descriptions=False, verbose=False)
    assert digest[0]["want_reason"] == "Boston, good pay."
    assert fetch_job(db, 1)["salary_min"] == 170000
