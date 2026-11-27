"""Shared fixtures for the QA suite. See qa/test_cases.md and .claude/agents/qa-agent.md."""
import re
import sqlite3
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

JOB_COLUMNS = """id INTEGER PRIMARY KEY, company TEXT, title TEXT, location TEXT, url TEXT,
    source TEXT, found_date TEXT, status TEXT, score INTEGER, fit_score INTEGER,
    want_score INTEGER, salary_min INTEGER, salary_max INTEGER, salary_raw TEXT,
    salary_estimated INTEGER, description TEXT, role_type TEXT"""


def create_jobs_db(path, rows=()):
    """Create a temp jobs DB. rows: iterable of dicts with any subset of columns."""
    con = sqlite3.connect(str(path))
    con.execute(f"CREATE TABLE jobs ({JOB_COLUMNS})")
    for r in rows:
        r = {"company": "Acme", "title": "Senior TPM", "location": "Boston, MA",
             "url": "https://example.invalid/job", "source": "test",
             "found_date": "2026-11-27", "status": "new", **r}
        cols = ",".join(r)
        con.execute(f"INSERT INTO jobs ({cols}) VALUES ({','.join('?' * len(r))})",
                    tuple(r.values()))
    con.commit()
    con.close()
    return path


def fetch_job(path, job_id):
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    row = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    con.close()
    return dict(row) if row else None


_ID_RE = re.compile(r"^\[(\d+)\]", re.MULTILINE)


def prompt_ids(kwargs):
    """Job ids listed in the prompt of one ollama.chat call."""
    content = kwargs["messages"][0]["content"]
    return [int(x) for x in _ID_RE.findall(content)]


class FakeOllama(types.ModuleType):
    """Stand-in for the ollama module. `handler(call_kwargs, ids)` returns the
    raw content string or raises."""

    def __init__(self, handler):
        super().__init__("ollama")
        self.handler = handler
        self.calls = []

    def chat(self, **kwargs):
        ids = prompt_ids(kwargs)
        self.calls.append({"kwargs": kwargs, "ids": ids})
        return {"message": {"content": self.handler(kwargs, ids)}}


@pytest.fixture
def fake_ollama(monkeypatch):
    def install(handler):
        mod = FakeOllama(handler)
        monkeypatch.setitem(sys.modules, "ollama", mod)
        return mod
    return install


@pytest.fixture
def scorer_env(tmp_path, monkeypatch):
    """Point scorer at a temp DB and digest dir. Returns (scorer, db_path, digest_dir)."""
    import scorer
    db = tmp_path / "jobs.db"
    digest_dir = tmp_path / "digests"
    monkeypatch.setattr(scorer, "DB_PATH", db)
    monkeypatch.setattr(scorer, "DIGEST_DIR", digest_dir)
    return scorer, db, digest_dir
