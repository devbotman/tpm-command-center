"""Describe case DS-01 from qa/test_cases.md."""
from conftest import create_jobs_db, fetch_job


def test_DS_01_fetch_by_ids_only_touches_given_jobs(tmp_path, monkeypatch):
    import describe
    db = tmp_path / "jobs.db"
    create_jobs_db(db, [
        {"id": 1, "found_date": "2026-11-20", "description": None, "url": "https://example.invalid/a"},
        {"id": 2, "found_date": "2026-11-27", "description": None, "url": "https://example.invalid/b"},
    ])
    monkeypatch.setattr(describe, "DB_PATH", db)
    monkeypatch.setattr(describe.time, "sleep", lambda s: None)
    fetched_urls = []

    def fake_fetch(url, source=""):
        fetched_urls.append(url)
        return "A long description of the role. " * 10

    monkeypatch.setattr(describe, "fetch_description", fake_fetch)
    n = describe.fetch_descriptions_for_jobs(ids=[1], verbose=False)
    assert n == 1
    assert fetched_urls == ["https://example.invalid/a"]
    assert fetch_job(db, 1)["description"].startswith("A long description")
    b = fetch_job(db, 2)
    assert b["description"] is None
