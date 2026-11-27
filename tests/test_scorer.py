"""Scorer cases SC-01..SC-10 from qa/test_cases.md."""
import json
import sys

import pytest

from conftest import create_jobs_db, fetch_job


def _entry(jid, fit=8, want=8, **extra):
    return {"id": jid, "fit_score": fit, "fit_reason": "Good role match.",
            "want_score": want, "want_reason": "Nice location.", "flag": "",
            "est_salary_min": None, "est_salary_max": None, **extra}


def _respond(entries_for):
    """Handler that answers with entries_for(ids) as JSON."""
    def handler(kwargs, ids):
        return json.dumps(entries_for(ids))
    return handler


def test_SC_01_failed_ollama_call_leaves_job_unscored(scorer_env, fake_ollama):
    scorer, db, digest_dir = scorer_env
    create_jobs_db(db, [{"id": 1, "description": "d" * 200}, {"id": 2, "description": "d" * 200}])

    def boom(kwargs, ids):
        raise ConnectionError("ollama down")
    fake = fake_ollama(boom)

    assert scorer.score_new_jobs(fetch_descriptions=False, verbose=False) == []
    assert len(fake.calls) >= 1
    assert fetch_job(db, 1)["score"] is None
    assert fetch_job(db, 2)["score"] is None
    assert not digest_dir.exists() or not list(digest_dir.glob("*"))


def test_SC_02_job_missing_even_on_retry_stays_unscored(scorer_env, fake_ollama):
    scorer, db, _ = scorer_env
    create_jobs_db(db, [{"id": 1, "description": "x" * 200}, {"id": 2, "description": "x" * 200}])
    fake_ollama(_respond(lambda ids: [_entry(1, fit=9, want=7)] if 1 in ids else []))

    digest = scorer.score_new_jobs(fetch_descriptions=False, verbose=False)
    a, b = fetch_job(db, 1), fetch_job(db, 2)
    assert (a["fit_score"], a["want_score"], a["score"]) == (9, 7, 7)
    assert b["score"] is None and b["fit_score"] is None and b["want_score"] is None
    assert [d["id"] for d in digest] == [1]


def test_SC_03_job_missing_on_batch_returned_on_retry(scorer_env, fake_ollama):
    scorer, db, _ = scorer_env
    create_jobs_db(db, [{"id": 1, "description": "x" * 200}, {"id": 2, "description": "x" * 200}])

    def entries(ids):
        if len(ids) > 1:  # batch call: drop job 2
            return [_entry(i, fit=8, want=8) for i in ids if i != 2]
        return [_entry(i, fit=7, want=9) for i in ids]  # one-job retry
    fake = fake_ollama(_respond(entries))

    scorer.score_new_jobs(fetch_descriptions=False, verbose=False)
    a, b = fetch_job(db, 1), fetch_job(db, 2)
    assert (a["fit_score"], a["want_score"], a["score"]) == (8, 8, 8)
    assert (b["fit_score"], b["want_score"], b["score"]) == (7, 9, 7)
    assert len(fake.calls) > 1


def test_SC_04_parse_scores_coerces_ids_and_clamps_scores(scorer_env):
    scorer, _, _ = scorer_env
    raw = json.dumps([
        {"id": "12", "fit_score": "8", "want_score": 7.6},
        {"id": 13, "fit_score": 15, "want_score": 0},
        {"id": "14", "fit_score": 7.4, "want_score": "10"},
    ])
    out = scorer.parse_scores(raw)
    assert set(out) == {12, 13, 14}
    assert all(isinstance(k, int) for k in out)
    assert (out[12]["fit_score"], out[12]["want_score"]) == (8, 8)
    assert (out[13]["fit_score"], out[13]["want_score"]) == (10, 1)
    assert (out[14]["fit_score"], out[14]["want_score"]) == (7, 10)
    for v in out.values():
        assert isinstance(v["fit_score"], int) and isinstance(v["want_score"], int)
    assert scorer._clamp_score("abc") is None
    assert scorer._clamp_score(None) is None


def test_SC_05_parse_scores_drops_bad_entries_without_raising(scorer_env):
    scorer, _, _ = scorer_env
    raw = ("Sure! Here are the scores:\n" + json.dumps([
        {"id": 1, "fit_score": 8},                       # missing want_score
        {"id": "abc", "fit_score": 8, "want_score": 8},  # non-numeric id
        {"id": 2, "fit_score": 6, "want_score": 5},      # valid
        "not a dict",
    ]) + "\nHope that helps.")
    out = scorer.parse_scores(raw)
    assert list(out) == [2]
    assert (out[2]["fit_score"], out[2]["want_score"]) == (6, 5)
    assert scorer.parse_scores("I cannot score these jobs.") == {}
    assert scorer.parse_scores("") == {}
    assert scorer.parse_scores("[not valid json]") == {}


def test_SC_06_parse_scores_drops_ids_not_in_batch(scorer_env):
    scorer, _, _ = scorer_env
    raw = json.dumps([{"id": 1, "fit_score": 8, "want_score": 8},
                      {"id": 999, "fit_score": 9, "want_score": 9}])
    out = scorer.parse_scores(raw, valid_ids={1, 2})
    assert list(out) == [1]


def test_SC_07_calls_respect_batch_size_and_num_ctx(scorer_env, fake_ollama):
    scorer, db, _ = scorer_env
    n = scorer.BATCH_SIZE * 2 + 3
    rows = [{"id": i, "description": "x" * 200, "role_type": "TPM" if i % 2 else "PM"}
            for i in range(1, n + 1)]
    create_jobs_db(db, rows)
    fake = fake_ollama(_respond(lambda ids: [_entry(i) for i in ids]))

    scorer.score_new_jobs(limit=100, fetch_descriptions=False, verbose=False)
    assert fake.calls
    for c in fake.calls:
        assert 1 <= len(c["ids"]) <= scorer.BATCH_SIZE
        assert "num_ctx" in c["kwargs"]["options"]
        assert c["kwargs"]["options"]["num_ctx"] == scorer.NUM_CTX
    assert sorted(i for c in fake.calls for i in c["ids"]) == list(range(1, n + 1))


def test_SC_08_job_without_description_marked_title_only(scorer_env, fake_ollama):
    scorer, db, digest_dir = scorer_env
    create_jobs_db(db, [{"id": 1, "description": None}])
    fake_ollama(_respond(lambda ids: [_entry(i) for i in ids]))

    digest = scorer.score_new_jobs(fetch_descriptions=False, verbose=False)
    assert len(digest) == 1
    assert digest[0]["title_only"] is True
    assert "title only" in digest[0]["fit_reason"]
    saved = json.loads(next(digest_dir.glob("digest_*.json")).read_text())
    assert saved[0]["title_only"] is True
    assert "title only" in saved[0]["fit_reason"]


def test_SC_09_seattle_want_score_capped_at_6(scorer_env, fake_ollama):
    scorer, db, _ = scorer_env
    create_jobs_db(db, [{"id": 1, "location": "Seattle, WA", "description": "x" * 200}])
    fake_ollama(_respond(lambda ids: [_entry(i, fit=8, want=9) for i in ids]))

    scorer.score_new_jobs(fetch_descriptions=False, verbose=False)
    j = fetch_job(db, 1)
    assert j["want_score"] == 6
    assert j["fit_score"] == 8
    assert j["score"] == min(j["fit_score"], j["want_score"]) == 6


def test_SC_10_prefetch_passes_exact_batch_ids(scorer_env, fake_ollama, monkeypatch):
    scorer, db, _ = scorer_env
    create_jobs_db(db, [
        {"id": 1, "description": None, "found_date": "2026-11-27"},
        {"id": 2, "description": "", "found_date": "2026-11-26"},
        {"id": 3, "description": "has text " * 30, "salary_raw": "$150k", "found_date": "2026-11-25"},
        # Not part of the batch: already scored / not new, though missing descriptions.
        {"id": 4, "description": None, "score": 7, "found_date": "2026-11-28"},
        {"id": 5, "description": None, "status": "applied", "found_date": "2026-11-28"},
    ])
    import describe
    monkeypatch.setattr(describe, "DB_PATH", db)  # belt and braces: never the real DB
    calls = []

    def fake_fetch(limit=30, scored_only=False, verbose=True, ids=None):
        calls.append({"limit": limit, "ids": ids})
        return 0

    heal_calls = []
    monkeypatch.setattr(describe, "fetch_descriptions_for_jobs", fake_fetch)
    monkeypatch.setattr(describe, "heal_salary_from_descriptions",
                        lambda limit=100, verbose=True: heal_calls.append(limit) or 0)
    fake_ollama(_respond(lambda ids: [_entry(i) for i in ids]))

    scorer.score_new_jobs(fetch_descriptions=True, verbose=False)
    assert len(calls) == 1
    assert calls[0]["ids"] is not None
    assert sorted(calls[0]["ids"]) == [1, 2]
