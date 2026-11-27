"""Placeholder reset cases RS-01..RS-02 from qa/test_cases.md."""
import importlib.util
import json

import pytest

from conftest import ROOT, create_jobs_db, fetch_job


@pytest.fixture
def rfs(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("reset_fake_scores",
                                                  ROOT / "scripts" / "reset_fake_scores.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    digest_dir = tmp_path / "digests"
    digest_dir.mkdir()
    db = tmp_path / "jobs.db"
    monkeypatch.setattr(mod, "DB_PATH", db)
    monkeypatch.setattr(mod, "DIGEST_DIR", digest_dir)
    # main() calls unavailable_ids_from_digests() with no argument, and the
    # function's default was bound to the real digests/ at import time, so
    # patching DIGEST_DIR alone does not redirect it. Patch the default too so
    # the test never reads the real digests/ folder.
    monkeypatch.setattr(mod.unavailable_ids_from_digests, "__defaults__", (digest_dir,))
    return mod, db, digest_dir


def _scores(db, jid):
    j = fetch_job(db, jid)
    return (j["score"], j["fit_score"], j["want_score"])


def test_RS_01_dry_run_then_apply_resets_only_placeholder(rfs, tmp_path):
    mod, db, _ = rfs
    create_jobs_db(db, [
        {"id": 1, "status": "new", "score": 5, "fit_score": None},
        {"id": 2, "status": "new", "score": 5, "fit_score": 5, "want_score": 5},
        {"id": 3, "status": "applied", "score": 5, "fit_score": None},
        {"id": 4, "status": "new", "score": 8, "fit_score": None},
    ])
    before = {i: _scores(db, i) for i in (1, 2, 3, 4)}

    assert mod.main(db_path=db, apply=False) == 1
    assert {i: _scores(db, i) for i in (1, 2, 3, 4)} == before
    assert not list(tmp_path.glob("jobs.backup_*.db"))

    assert mod.main(db_path=db, apply=True) == 1
    assert _scores(db, 1) == (None, None, None)
    for i in (2, 3, 4):
        assert _scores(db, i) == before[i]
    assert len(list(tmp_path.glob("jobs.backup_*.db"))) == 1


def test_RS_02_digest_score_unavailable_job_is_reset(rfs):
    mod, db, digest_dir = rfs
    create_jobs_db(db, [{"id": 42, "status": "new", "score": 5, "fit_score": 5, "want_score": 5}])
    (digest_dir / "digest_2026-11-20.json").write_text(json.dumps([
        {"id": 42, "score": 5, "reason": "Score unavailable", "fit_reason": ""}]))

    assert mod.main(db_path=db, apply=True) == 1
    assert _scores(db, 42) == (None, None, None)
