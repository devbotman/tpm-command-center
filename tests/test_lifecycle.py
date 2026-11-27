"""Job lifecycle cases LC-01..LC-31 from qa/test_cases.md.

Age is the posting date (posted_date when it is a valid YYYY-MM-DD earlier
than found_date, otherwise found_date). last_seen never changes age or tier.

Spec: docs/specs/job_lifecycle.md. Every DB is a temp file; nothing here
touches jobs.db, the network, or a real LLM.
"""
import importlib
import json
import re
import shutil
import sqlite3
import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest

from conftest import create_jobs_db, fetch_job

ROOT = Path(__file__).resolve().parents[1]

# Columns create_jobs_db does not create but the lifecycle code (and the
# scraper insert paths) read or write.
EXTRA_COLUMNS = [
    ("notes", "TEXT"), ("status_changed_date", "TEXT"), ("rejected_stage", "TEXT"),
    ("last_seen", "TEXT"), ("reposted_from", "INTEGER"), ("repost_count", "INTEGER DEFAULT 0"),
    ("work_type", "TEXT"), ("level", "TEXT"), ("team", "TEXT"), ("posted_date", "TEXT"),
    ("job_id", "TEXT"), ("direct_url", "TEXT"),
]


def ago(days):
    return (date.today() - timedelta(days=days)).isoformat()


TODAY = ago(0)


@pytest.fixture(autouse=True)
def default_thresholds(monkeypatch):
    """The cases assume ACTIVE_DAYS=30, ARCHIVE_DAYS=360, whatever profile.yml says."""
    import lifecycle
    monkeypatch.setattr(lifecycle, "ACTIVE_DAYS", 30)
    monkeypatch.setattr(lifecycle, "ARCHIVE_DAYS", 360)


def make_lc_db(path, rows=(), resumes=(), unique_url=False):
    """jobs table from create_jobs_db plus the lifecycle columns, optional
    resumes(job_id) links and a UNIQUE url index (like the real schema).
    Each row's `age` (days) sets found_date and last_seen; posted_date is
    left NULL unless given, so age comes from found_date."""
    create_jobs_db(path)
    con = sqlite3.connect(str(path))
    for name, decl in EXTRA_COLUMNS:
        con.execute(f"ALTER TABLE jobs ADD COLUMN {name} {decl}")
    if unique_url:
        con.execute("CREATE UNIQUE INDEX idx_jobs_url ON jobs(url)")
    if resumes is not None:
        con.execute("CREATE TABLE resumes (id INTEGER PRIMARY KEY, name TEXT, filename TEXT, job_id INTEGER)")
        for jid in resumes:
            con.execute("INSERT INTO resumes (name, filename, job_id) VALUES ('r', 'r.docx', ?)", (jid,))
    for r in rows:
        r = dict(r)
        age = r.pop("age", 0)
        r = {"company": "Acme", "title": "Senior TPM", "location": "Boston, MA",
             "url": f"https://example.invalid/job/{r.get('id', 'x')}", "source": "test",
             "found_date": ago(age), "last_seen": ago(age), "status": "new", **r}
        con.execute(f"INSERT INTO jobs ({','.join(r)}) VALUES ({','.join('?' * len(r))})",
                    tuple(r.values()))
    con.commit()
    con.close()
    return path


def sql_tiers(con, today=None):
    """{job_id: [tiers whose SQL selects it]}"""
    import lifecycle
    out = {}
    for t in lifecycle.TIERS:
        frag, params = lifecycle.tier_where(con, t, today)
        for (jid,) in con.execute(f"SELECT id FROM jobs WHERE {frag}", params):
            out.setdefault(jid, []).append(t)
    return out


def py_tier(con, path, jid):
    import lifecycle
    return lifecycle.tier_of(fetch_job(path, jid), lifecycle.linked_job_ids(con))


def dump(path):
    con = sqlite3.connect(str(path))
    rows = con.execute("SELECT * FROM jobs ORDER BY id").fetchall()
    schema = con.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall()
    con.close()
    return rows, schema


def ids(path):
    con = sqlite3.connect(str(path))
    out = {r[0] for r in con.execute("SELECT id FROM jobs")}
    con.close()
    return out


# ── lifecycle.py ──────────────────────────────────────────────────────────────

def test_LC_01_tiers_by_age_for_untouched_new_jobs(tmp_path):
    db = make_lc_db(tmp_path / "jobs.db", [
        {"id": 1, "age": 0}, {"id": 2, "age": 30}, {"id": 3, "age": 31},
        {"id": 4, "age": 360}, {"id": 5, "age": 361},
    ])
    expected = {1: "active", 2: "active", 3: "archive", 4: "archive", 5: "cold"}
    con = sqlite3.connect(str(db))
    got_sql = sql_tiers(con)
    for jid, tier in expected.items():
        assert py_tier(con, db, jid) == tier, f"tier_of job {jid}"
        assert got_sql.get(jid) == [tier], f"tier_where job {jid}: {got_sql.get(jid)}"
    con.close()


def test_LC_02_touched_old_jobs_are_kept_and_never_purged(tmp_path):
    import lifecycle
    db = make_lc_db(tmp_path / "jobs.db", [
        {"id": 1, "age": 400, "status": "applied"},
        {"id": 2, "age": 400, "notes": "talked to recruiter"},
        {"id": 3, "age": 400, "status": "new", "status_changed_date": ago(390)},
        {"id": 4, "age": 400},
    ], resumes=[4])
    con = sqlite3.connect(str(db))
    got_sql = sql_tiers(con)
    for jid in (1, 2, 3, 4):
        assert py_tier(con, db, jid) == "kept", f"tier_of job {jid}"
        assert got_sql.get(jid) == ["kept"], f"tier_where job {jid}: {got_sql.get(jid)}"
    con.close()
    assert lifecycle.purge_cold_jobs(db, apply=True, verbose=False) == 0
    assert ids(db) == {1, 2, 3, 4}


def test_LC_03_untouched_expired_jobs_archive_then_cold(tmp_path):
    db = make_lc_db(tmp_path / "jobs.db", [
        {"id": 1, "age": 5, "status": "expired"},
        {"id": 2, "age": 400, "status": "expired"},
    ])
    con = sqlite3.connect(str(db))
    got_sql = sql_tiers(con)
    assert py_tier(con, db, 1) == "archive" and got_sql.get(1) == ["archive"]
    assert py_tier(con, db, 2) == "cold" and got_sql.get(2) == ["cold"]
    con.close()


def test_LC_04_touch_seen_updates_last_seen_without_reviving(tmp_path):
    import lifecycle
    db = make_lc_db(tmp_path / "jobs.db", [
        {"id": 1, "age": 60, "url": "https://example.invalid/archived"},
        {"id": 2, "age": 5, "status": "expired"},
    ])
    con = sqlite3.connect(str(db))
    for jid in (1, 2):
        assert py_tier(con, db, jid) == "archive"
        assert sql_tiers(con).get(jid) == ["archive"]
    before = {jid: fetch_job(db, jid) for jid in (1, 2)}
    lifecycle.touch_seen(con, "https://example.invalid/archived")
    lifecycle.touch_seen(con, job_pk=2)
    con.commit()
    got_sql = sql_tiers(con)
    for jid in (1, 2):
        after = fetch_job(db, jid)
        assert after["last_seen"] == TODAY
        assert after["status"] == before[jid]["status"]
        assert after["found_date"] == before[jid]["found_date"]
        assert py_tier(con, db, jid) == "archive", f"tier_of job {jid}"
        assert got_sql.get(jid) == ["archive"], f"tier_where job {jid}: {got_sql.get(jid)}"
    assert fetch_job(db, 2)["status"] == "expired"
    con.close()


def test_LC_05_ensure_columns_adds_and_backfills_idempotently(tmp_path):
    import lifecycle
    db = create_jobs_db(tmp_path / "jobs.db", [
        {"id": 1, "found_date": "2026-10-01"}, {"id": 2, "found_date": "2026-11-20"},
    ])
    con = sqlite3.connect(str(db))
    lifecycle.ensure_columns(con)
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    assert {"last_seen", "reposted_from", "repost_count"} <= cols
    assert fetch_job(db, 1)["last_seen"] == "2026-10-01"
    assert fetch_job(db, 2)["last_seen"] == "2026-11-20"
    con.close()

    before = dump(db)
    con = sqlite3.connect(str(db))
    n0 = con.total_changes
    lifecycle.ensure_columns(con)
    assert con.total_changes == n0
    con.close()
    assert dump(db) == before


def test_LC_06_purge_cold_jobs_dry_run_apply_and_nothing_cold(tmp_path):
    import lifecycle
    d1 = tmp_path / "a"; d1.mkdir()
    db = make_lc_db(d1 / "jobs.db", [
        {"id": 1, "age": 400}, {"id": 2, "age": 500},
        {"id": 3, "age": 400, "status": "applied"}, {"id": 4, "age": 0},
    ])
    assert lifecycle.purge_cold_jobs(db, apply=False, verbose=False) == 2
    assert ids(db) == {1, 2, 3, 4}
    assert not list(d1.glob("jobs.backup_purge_*.db"))

    assert lifecycle.purge_cold_jobs(db, apply=True, verbose=False) == 2
    assert ids(db) == {3, 4}
    backups = list(d1.glob("jobs.backup_purge_*.db"))
    assert len(backups) == 1
    assert ids(backups[0]) == {1, 2, 3, 4}

    d2 = tmp_path / "b"; d2.mkdir()
    db2 = make_lc_db(d2 / "jobs.db", [{"id": 1, "age": 0}, {"id": 2, "age": 100}])
    assert lifecycle.purge_cold_jobs(db2, apply=True, verbose=False) == 0
    assert ids(db2) == {1, 2}
    assert not list(d2.glob("jobs.backup_purge_*.db"))


# ── dedup.py ──────────────────────────────────────────────────────────────────

@pytest.fixture
def dedup_db(tmp_path, monkeypatch):
    import dedup
    db = tmp_path / "jobs.db"
    monkeypatch.setattr(dedup, "DB_PATH", db)
    return dedup, db


def test_LC_07_dedup_links_active_repost_to_archived_job(dedup_db):
    dedup, db = dedup_db
    make_lc_db(db, [
        {"id": 1, "age": 60, "url": "https://example.invalid/old"},
        {"id": 2, "age": 0, "url": "https://example.invalid/new"},
    ])
    dedup.run_dedup(apply=True, verbose=False)
    assert ids(db) == {1, 2}
    j2 = fetch_job(db, 2)
    assert j2["reposted_from"] == 1
    assert j2["repost_count"] == 1
    before = dump(db)
    res = dedup.run_dedup(apply=True, verbose=False)
    assert res["removed"] == 0
    assert dump(db) == before


def test_LC_08_dedup_keeps_applied_job_and_links_repost(dedup_db):
    dedup, db = dedup_db
    make_lc_db(db, [
        {"id": 1, "age": 200, "status": "applied"},
        {"id": 2, "age": 0},
    ])
    dedup.run_dedup(apply=True, verbose=False)
    assert ids(db) == {1, 2}
    assert fetch_job(db, 2)["reposted_from"] == 1


def test_LC_09_dedup_deletes_only_lower_ranked_active_duplicate(dedup_db):
    dedup, db = dedup_db
    make_lc_db(db, [
        {"id": 1, "age": 90},
        {"id": 2, "age": 0, "score": 8},
        {"id": 3, "age": 1, "score": None},
    ])
    res = dedup.run_dedup(apply=True, verbose=False)
    assert res["removed"] == 1
    assert ids(db) == {1, 2}
    assert fetch_job(db, 2)["reposted_from"] == 1


# ── scorer.py / describe.py ───────────────────────────────────────────────────

def test_LC_10_scorer_never_scores_archived_jobs(scorer_env, fake_ollama):
    scorer, db, _ = scorer_env
    make_lc_db(db, [
        {"id": 1, "age": 0, "description": "d" * 200},
        {"id": 2, "age": 60, "description": "d" * 200},
    ])

    def handler(kwargs, call_ids):
        return json.dumps([{"id": i, "fit_score": 8, "fit_reason": "ok", "want_score": 8,
                            "want_reason": "ok", "flag": "", "est_salary_min": None,
                            "est_salary_max": None} for i in call_ids])
    fake = fake_ollama(handler)
    scorer.score_new_jobs(fetch_descriptions=False, verbose=False)
    seen = {i for c in fake.calls for i in c["ids"]}
    assert seen == {1}
    assert fetch_job(db, 1)["score"] is not None
    assert fetch_job(db, 2)["score"] is None


def test_LC_11_describe_skips_archived_jobs(tmp_path, monkeypatch):
    import describe
    db = make_lc_db(tmp_path / "jobs.db", [
        {"id": 1, "age": 0, "description": None},                       # active, unscored
        {"id": 2, "age": 60, "description": None, "score": 9},           # archived, scored
        {"id": 3, "age": 200, "description": None, "score": 7, "status": "applied"},  # kept
    ])
    monkeypatch.setattr(describe, "DB_PATH", db)
    monkeypatch.setattr(describe.time, "sleep", lambda s: None)
    fetched = []

    def fake_fetch(url, source=""):
        fetched.append(url)
        return "A long description of the role. " * 10
    monkeypatch.setattr(describe, "fetch_description", fake_fetch)

    describe.fetch_descriptions_for_jobs(verbose=False)
    assert fetched == ["https://example.invalid/job/1"]
    fetched.clear()
    describe.fetch_descriptions_for_jobs(scored_only=True, verbose=False)
    assert fetched == ["https://example.invalid/job/3"]
    assert not fetch_job(db, 2)["description"]


# ── server.py ─────────────────────────────────────────────────────────────────

@pytest.fixture
def client(tmp_path, monkeypatch):
    import server
    db = tmp_path / "jobs.db"
    monkeypatch.setattr(server, "DB_PATH", db)
    return server.app.test_client(), db


TIER_ROWS = [
    {"id": 1, "age": 0},                          # active
    {"id": 2, "age": 60},                         # archive
    {"id": 3, "age": 200, "status": "applied"},   # kept, old
    {"id": 4, "age": 400},                        # cold
]


def test_LC_12_api_jobs_tier_filter(client):
    c, db = client
    make_lc_db(db, TIER_ROWS)
    get = lambda q: {r["id"] for r in c.get(f"/api/jobs{q}").get_json()}
    assert get("") == {1, 3}
    assert get("?tier=archive") == {2}
    assert get("?tier=all") == {1, 2, 3, 4}


def test_LC_13_api_stats_tier_counts(client):
    c, db = client
    make_lc_db(db, TIER_ROWS)
    s = c.get("/api/stats").get_json()
    assert s["archived"] == 1
    assert s["cold"] == 1
    by_status = {r["status"]: r["count"] for r in s["by_status"]}
    assert by_status == {"new": 1, "applied": 1}
    default_list = c.get("/api/jobs").get_json()
    assert sum(by_status.values()) == len(default_list)


def test_LC_14_api_inbox_needs_review_is_active_only(client):
    c, db = client
    make_lc_db(db, [{"id": 1, "age": 60, "score": 9}, {"id": 2, "age": 0, "score": 8}])
    inbox = c.get("/api/inbox").get_json()
    assert [r["id"] for r in inbox["needs_review"]] == [2]


def test_LC_15_api_jobs_repost_of_rejected_job(client):
    c, db = client
    make_lc_db(db, [
        {"id": 1, "age": 200, "status": "rejected", "status_changed_date": ago(150)},
        {"id": 2, "age": 0, "reposted_from": 1, "repost_count": 1},
    ])
    rows = {r["id"]: r for r in c.get("/api/jobs").get_json()}
    assert rows[2]["repost_prev_found"] == ago(200)
    assert rows[2]["repost_prev_status"] == "rejected"


# ── Insert paths ──────────────────────────────────────────────────────────────

SEEN_URL = "https://example.invalid/jobs/123"


def _import(name):
    try:
        return importlib.import_module(name)
    except BaseException as e:  # custom_targets / linkedin_scraper call sys.exit on ImportError
        pytest.skip(f"{name} can't be imported here (needs Playwright/other deps): "
                    f"{type(e).__name__}: {e}")


def _call_custom_targets(mod, db):
    mod.save_jobs([{"title": "Senior TPM", "company": "Acme", "location": "Boston, MA",
                    "url": SEEN_URL, "source": "custom:greenhouse", "found_date": TODAY}])


def _call_job_boards(mod, db):
    con = sqlite3.connect(str(db))
    mod.upsert_job(con, "Senior TPM", "Acme", "Boston, MA", SEEN_URL, "", None, None, "dice.com")
    con.close()


def _call_dork(mod, db):
    con = sqlite3.connect(str(db))
    mod.upsert(con, "Senior TPM", "Acme", "Boston, MA", SEEN_URL, "", "dork:lever")
    con.close()


def _call_scraper(mod, db):
    mod.save_jobs([{"title": "Senior TPM", "company": "Acme", "location": "Boston, MA",
                    "url": SEEN_URL, "source": "careers.google.com"}])


def _call_ma(mod, db):
    mod.save_job({"title": "Senior TPM", "company": "Acme", "location": "Boston, MA",
                  "url": SEEN_URL, "source": "indeed.com"})


def _call_linkedin(mod, db):
    mod.save_jobs([{"title": "Senior TPM", "company": "Acme", "location": "Boston, MA",
                    "work_type": "", "level": "", "salary_min": None, "salary_max": None,
                    "salary_raw": "", "url": SEEN_URL, "source": "linkedin.com",
                    "job_id": "123", "found_date": TODAY}])


@pytest.mark.parametrize("module,call", [
    ("custom_targets", _call_custom_targets),
    ("job_boards", _call_job_boards),
    ("dork_scraper", _call_dork),
    ("scraper", _call_scraper),
    ("ma_scraper", _call_ma),
    ("linkedin_scraper", _call_linkedin),
])
def test_LC_16_insert_paths_touch_last_seen_without_duplicating(module, call, tmp_path, monkeypatch):
    mod = _import(module)
    db = make_lc_db(tmp_path / "jobs.db", [{"id": 1, "age": 60, "url": SEEN_URL, "job_id": "123"}],
                    unique_url=True)
    monkeypatch.setattr(mod, "DB_PATH", str(db) if isinstance(mod.DB_PATH, str) else db)
    call(mod, db)
    con = sqlite3.connect(str(db))
    assert con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    con.close()
    assert fetch_job(db, 1)["last_seen"] == TODAY


# ── dashboard.html ────────────────────────────────────────────────────────────

HTML = (ROOT / "dashboard.html").read_text(encoding="utf-8")
JS = "\n".join(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", HTML, re.S))


def test_LC_17_dashboard_archive_tab_and_no_prune(tmp_path):
    assert "bulkDeleteOld" not in HTML
    assert not re.search(r"<button[^>]*>[^<]*prune", HTML, re.I), "Prune button still present"
    tab = re.search(r'<button[^>]*data-f="archive"[^>]*>.*?</button>', HTML, re.S)
    assert tab, "no archive stage tab"
    assert 'class="stage"' in tab.group(0) and 'id="cnt-archive"' in tab.group(0)
    body = re.search(r"async function loadApps\(.*?\n\}", JS, re.S)
    assert body, "loadApps not found"
    assert re.search(r"appFilter\s*===\s*'archive'\s*\)\s*params\.set\(\s*'tier'\s*,\s*'archive'\s*\)",
                     body.group(0)), "loadApps must send tier=archive for the archive tab"
    assert "Reposted, first seen" in HTML
    if shutil.which("node"):
        f = tmp_path / "dash.js"
        f.write_text(JS, encoding="utf-8")
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


# ── LC-18..LC-22 ──────────────────────────────────────────────────────────────

def test_LC_18_salary_floor_never_hides_touched_jobs(client, monkeypatch):
    import profile
    c, db = client
    monkeypatch.setattr(profile, "SALARY_FLOOR", 130000)
    make_lc_db(db, [
        {"id": 1, "age": 0, "status": "applied", "salary_min": 60000, "salary_max": 90000},
        {"id": 2, "age": 0, "salary_min": 60000, "salary_max": 90000},   # untouched, under floor
    ])
    assert {r["id"] for r in c.get("/api/jobs?status=applied").get_json()} == {1}
    assert {r["id"] for r in c.get("/api/jobs").get_json()} == {1}
    s = c.get("/api/stats").get_json()
    by_status = {r["status"]: r["count"] for r in s["by_status"]}
    assert by_status == {"applied": 1}


def test_LC_19_dedup_drops_active_copy_of_recent_applied_job(dedup_db):
    dedup, db = dedup_db
    make_lc_db(db, [
        {"id": 1, "age": 3, "status": "applied", "url": "https://example.invalid/applied"},
        {"id": 2, "age": 0, "url": "https://example.invalid/copy"},
    ])
    before = fetch_job(db, 1)
    dedup.run_dedup(apply=True, verbose=False)
    assert ids(db) == {1}
    # ensure_columns may add new columns (date_checked) during dedup; every
    # field the applied job had before must be unchanged, and any added
    # column must still be empty.
    after = fetch_job(db, 1)
    assert {k: after[k] for k in before} == before
    assert all(after[k] is None for k in set(after) - set(before)), after
    con = sqlite3.connect(str(db))
    assert con.execute("SELECT COUNT(*) FROM jobs WHERE reposted_from IS NOT NULL").fetchone()[0] == 0
    con.close()


def test_LC_20_dedup_repost_gap_days(dedup_db):
    dedup, db = dedup_db
    make_lc_db(db, [
        # Alpha: untouched expired (archived) row last seen 5 days before the
        # active posting was found today.
        {"id": 1, "company": "Alpha", "status": "expired", "found_date": ago(60),
         "last_seen": ago(5), "url": "https://example.invalid/a-old"},
        {"id": 2, "company": "Alpha", "age": 0, "url": "https://example.invalid/a-new"},
        # Beta: archived 'new' row last seen 40 days before the active posting was found today.
        {"id": 3, "company": "Beta", "age": 40, "url": "https://example.invalid/b-old"},
        {"id": 4, "company": "Beta", "age": 0, "url": "https://example.invalid/b-new"},
    ])
    con = sqlite3.connect(str(db))
    assert py_tier(con, db, 1) == "archive" and py_tier(con, db, 2) == "active"
    assert py_tier(con, db, 3) == "archive" and py_tier(con, db, 4) == "active"
    con.close()
    dedup.run_dedup(apply=True, verbose=False)
    assert ids(db) == {1, 2, 3, 4}
    j2, j4 = fetch_job(db, 2), fetch_job(db, 4)
    assert j2["reposted_from"] is None and not j2["repost_count"]
    assert j4["reposted_from"] == 3 and j4["repost_count"] == 1


def test_LC_21_post_existing_archived_url_returns_409_and_stays_archived(client):
    c, db = client
    url = "https://example.invalid/archived-post"
    make_lc_db(db, [{"id": 1, "age": 60, "url": url}], unique_url=True)
    r = c.post("/api/jobs", json={"company": "Acme", "title": "Senior TPM", "url": url})
    assert r.status_code == 409
    assert r.get_json() == {"error": "Already saved."}
    assert ids(db) == {1}
    job = fetch_job(db, 1)
    assert job["last_seen"] == TODAY
    assert job["found_date"] == ago(60) and job["status"] == "new"
    con = sqlite3.connect(str(db))
    assert py_tier(con, db, 1) == "archive"
    assert sql_tiers(con).get(1) == ["archive"]
    con.close()
    assert {r["id"] for r in c.get("/api/jobs").get_json()} == set()
    assert {r["id"] for r in c.get("/api/jobs?tier=archive").get_json()} == {1}


LC22_ROWS = [
    {"id": 1, "age": 0, "title": "Active TPM", "source": "linkedin.com"},
    {"id": 2, "age": 60, "title": "Archived TPM", "source": "linkedin.com"},
    {"id": 3, "age": 400, "title": "Cold TPM", "source": "linkedin.com"},
]


def test_LC_22_scout_agent_get_new_jobs_skips_archived(tmp_path, monkeypatch):
    import sys, types
    # scout_agent sys.exit()s without crewai/ollama; stub both so the pure DB
    # query can be tested. Nothing from the stubs is called by get_new_jobs.
    crewai = types.ModuleType("crewai")
    for n in ("Agent", "Crew", "Process", "Task"):
        setattr(crewai, n, type(n, (), {}))
    monkeypatch.setitem(sys.modules, "crewai", crewai)
    monkeypatch.setitem(sys.modules, "ollama", types.ModuleType("ollama"))
    monkeypatch.delitem(sys.modules, "scout_agent", raising=False)
    mod = _import("scout_agent")
    monkeypatch.delitem(sys.modules, "scout_agent", raising=False)
    db = make_lc_db(tmp_path / "jobs.db", LC22_ROWS)
    monkeypatch.setattr(mod, "DB_PATH", str(db))
    assert {j["id"] for j in mod.get_new_jobs()} == {1}


def test_LC_22_resolve_direct_selects_only_active_linkedin_rows(tmp_path, monkeypatch):
    mod = _import("resolve_direct")
    db = make_lc_db(tmp_path / "jobs.db", LC22_ROWS)
    monkeypatch.setattr(mod, "DB_PATH", db)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    asked = []
    monkeypatch.setattr(mod, "resolve_company_ats", lambda co, t: asked.append(t) or None)
    mod.verify_linkedin_jobs(verbose=False)
    assert asked == ["Active TPM"]


# ── LC-23..LC-26: age from the posting date, fresh signal ─────────────────────

def test_LC_23_posting_date_and_age_date_sql(tmp_path):
    import lifecycle
    # The literal case from qa/test_cases.md (pure function, no "today").
    assert lifecycle.posting_date({"posted_date": "2026-11-01", "found_date": "2026-11-10"}) == "2026-11-01"
    assert lifecycle.posting_date({"posted_date": "2026-11-15", "found_date": "2026-11-10"}) == "2026-11-10"
    assert lifecycle.posting_date({"posted_date": "3 days ago", "found_date": "2026-11-10"}) == "2026-11-10"
    assert lifecycle.posting_date({"posted_date": "", "found_date": "2026-11-10"}) == "2026-11-10"

    # Same four shapes relative to today, chosen so using the wrong date flips
    # the tier across ACTIVE_DAYS. Expected: (posting date, tier).
    rows = [
        ({"id": 1, "posted_date": ago(40), "found_date": ago(10)}, ago(40), "archive"),  # earlier ISO: used
        ({"id": 2, "posted_date": ago(5), "found_date": ago(40)}, ago(40), "archive"),   # later: ignored
        ({"id": 3, "posted_date": "3 days ago", "found_date": ago(40)}, ago(40), "archive"),
        ({"id": 4, "posted_date": "", "found_date": ago(40)}, ago(40), "archive"),
        ({"id": 5, "posted_date": "3 days ago", "found_date": ago(10)}, ago(10), "active"),
        ({"id": 6, "posted_date": "", "found_date": ago(10)}, ago(10), "active"),
    ]
    db = make_lc_db(tmp_path / "jobs.db", [dict(r, last_seen=TODAY) for r, _, _ in rows])
    con = sqlite3.connect(str(db))
    sql_age = dict(con.execute(f"SELECT id, {lifecycle.age_date_sql(con)} FROM jobs"))
    got_sql = sql_tiers(con)
    for r, want_date, want_tier in rows:
        jid = r["id"]
        job = fetch_job(db, jid)
        assert lifecycle.posting_date(job) == want_date, f"posting_date job {jid}"
        assert sql_age[jid] == want_date, f"age_date_sql job {jid}: {sql_age[jid]}"
        assert py_tier(con, db, jid) == want_tier, f"tier_of job {jid}"
        assert got_sql.get(jid) == [want_tier], f"tier_where job {jid}: {got_sql.get(jid)}"
    con.close()


def test_LC_24_last_seen_today_does_not_make_old_job_young(client):
    import lifecycle
    c, db = client
    make_lc_db(db, [{"id": 1, "found_date": ago(21), "last_seen": TODAY}])
    con = sqlite3.connect(str(db))
    assert py_tier(con, db, 1) == "active"
    assert sql_tiers(con).get(1) == ["active"]
    con.close()
    assert lifecycle.age_days(fetch_job(db, 1)) == 21
    rows = {r["id"]: r for r in c.get("/api/jobs").get_json()}
    assert rows[1]["age_days"] == 21
    assert rows[1]["fresh"] is False
    assert rows[1]["posted_on"] == ago(21)


def test_LC_25_fresh_flag_and_stats_count(client, monkeypatch):
    import lifecycle
    monkeypatch.setattr(lifecycle, "FRESH_HOURS", 48)
    c, db = client
    make_lc_db(db, [{"id": 1, "age": 0}, {"id": 2, "age": 1}, {"id": 3, "age": 2}])
    rows = {r["id"]: r for r in c.get("/api/jobs").get_json()}
    assert {i: rows[i]["fresh"] for i in (1, 2, 3)} == {1: True, 2: True, 3: False}
    assert {i: rows[i]["age_days"] for i in (1, 2, 3)} == {1: 0, 2: 1, 3: 2}
    s = c.get("/api/stats").get_json()
    assert s["fresh"] == 2
    assert s["fresh_hours"] == 48


def test_LC_26_dashboard_fresh_toggle_sort_and_badges(tmp_path):
    btn = re.search(r'<button[^>]*id="fresh-btn"[^>]*>', HTML)
    assert btn, "no fresh-btn toggle"
    assert re.search(r'onclick="toggleFresh\(\)"', btn.group(0)), "fresh-btn must call toggleFresh()"
    assert re.search(r"function\s+toggleFresh\s*\(", JS), "toggleFresh is not defined"
    m = re.search(r"let\s+sortStack\s*=\s*\[\s*\{\s*col\s*:\s*'(\w+)'", JS)
    assert m, "default sortStack not found"
    assert m.group(1) == "fresh", f"default sortStack starts with {m.group(1)!r}"
    # Badge text (spec R12): "● Fresh, posted|first seen today/yesterday/N days ago",
    # "No posting date on the listing, first seen ..." / "Posting date not checked yet,
    # first seen ...", "Posted|First seen N days ago, likely late".
    assert re.search(r"●\s*Fresh,\s*\$\{verb\}\s*\$\{ago\}", HTML), "fresh badge text changed"
    assert re.search(r"verb\s*=\s*j\.date_basis\s*===\s*'posted'\s*\?\s*'posted'\s*:\s*'first seen'", JS)
    assert re.search(r"j\.age_days\s*===\s*0\s*\?\s*'today'\s*:\s*j\.age_days\s*===\s*1\s*\?\s*'yesterday'"
                     r"\s*:\s*j\.age_days\s*\+\s*' days ago'", JS), "today/yesterday/N days ago wording"
    # Unknown basis: the wording depends on whether the job page was checked.
    assert "No posting date on the listing, first seen ${ago}" in HTML
    assert "Posting date not checked yet, first seen ${ago}" in HTML
    assert re.search(r"j\.date_checked\s*\?\s*`[^`]*No posting date on the listing", JS), \
        "the 'No posting date' text must be the date_checked branch"
    assert re.search(r"j\.date_basis\s*===\s*'unknown'", JS), "unknown badge must key off date_basis"
    assert re.search(r"'Posted'\s*:\s*'First seen'\s*\}\s*\$\{j\.age_days===1\?'1 day':j\.age_days\+' days'\}\s*ago, likely late", HTML), "late badge (singular for 1 day)"
    # Hours come from /api/stats fresh_hours, not a hard-coded 48.
    assert re.search(r"freshHours\s*=\s*d\.fresh_hours", JS), "freshHours must come from stats"
    assert "${freshHours}" in HTML
    # The Fresh filter keeps only status new; table age uses age_days.
    assert re.search(r"freshFilter\)\s*jobs\s*=\s*jobs\.filter\(\s*j\s*=>\s*j\.fresh\s*&&\s*j\.status\s*===\s*'new'\s*\)", JS)
    assert re.search(r"daysOld\s*=\s*j\.age_days", JS), "table age must use age_days"
    if shutil.which("node"):
        f = tmp_path / "dash.js"
        f.write_text(JS, encoding="utf-8")
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


# ── Freshness: posted vs first seen vs unknown (LC-27..LC-31) ─────────────────

@pytest.fixture
def fresh48(monkeypatch):
    import lifecycle
    monkeypatch.setattr(lifecycle, "FRESH_HOURS", 48)
    return lifecycle


def _scrapes(db):
    import lifecycle
    con = sqlite3.connect(str(db))
    lifecycle.ensure_columns(con)
    s = lifecycle.recent_scrapes(con)
    con.close()
    return s


def test_LC_27_catch_up_run_jobs_are_unknown_not_fresh(client, fresh48):
    lifecycle = fresh48
    c, db = client
    make_lc_db(db, [
        # The catch-up source: last scraped 20 days ago, scraped again today.
        {"id": 1, "age": 20, "source": "catchup"},
        {"id": 2, "age": 0, "source": "catchup"},
        {"id": 3, "age": 0, "source": "catchup"},
        {"id": 4, "age": 0, "source": "catchup"},
        # A different source scraped yesterday must not vouch for "catchup".
        {"id": 5, "age": 1, "source": "other"},
    ])
    con = sqlite3.connect(str(db))
    lifecycle.ensure_columns(con)
    lifecycle.touch_seen(con, job_pk=1)          # the catch-up run re-saw the old job
    con.commit()
    con.close()
    scrapes = _scrapes(db)
    assert ("catchup", TODAY) in scrapes
    for jid in (2, 3, 4):
        f = lifecycle.freshness(fetch_job(db, jid), scrapes)
        assert f == {"age_days": 0, "fresh": False, "date_basis": "unknown"}, (jid, f)
    rows = {r["id"]: r for r in c.get("/api/jobs").get_json()}
    for jid in (2, 3, 4):
        assert rows[jid]["date_basis"] == "unknown" and rows[jid]["fresh"] is False, rows[jid]
    s = c.get("/api/stats").get_json()
    assert s["fresh"] == 0, s["fresh"]


def test_LC_28_daily_scraped_source_is_first_seen_and_fresh(client, fresh48):
    lifecycle = fresh48
    c, db = client
    make_lc_db(db, [
        # Source A: the only evidence of yesterday's scrape is scrape_log
        # (job 1's last_seen is overwritten to today below).
        {"id": 1, "age": 20, "source": "A"},
        {"id": 2, "age": 0, "source": "A"},
        # Source B: yesterday's scrape is visible through found_date.
        {"id": 3, "age": 1, "source": "B"},
        {"id": 4, "age": 0, "source": "B"},
    ])
    con = sqlite3.connect(str(db))
    lifecycle.ensure_columns(con)
    lifecycle.touch_seen(con, job_pk=1, today=ago(1))   # yesterday's run
    lifecycle.touch_seen(con, job_pk=1)                 # today's run overwrites last_seen
    con.commit()
    log = set(con.execute("SELECT source, day FROM scrape_log"))
    con.close()
    assert {("A", ago(1)), ("A", TODAY)} <= log
    assert fetch_job(db, 1)["last_seen"] == TODAY
    scrapes = _scrapes(db)
    for jid in (2, 4):
        f = lifecycle.freshness(fetch_job(db, jid), scrapes)
        assert f == {"age_days": 0, "fresh": True, "date_basis": "first_seen"}, (jid, f)
    rows = {r["id"]: r for r in c.get("/api/jobs").get_json()}
    for jid in (2, 4):
        assert rows[jid]["date_basis"] == "first_seen" and rows[jid]["fresh"] is True, rows[jid]
    # Job 3 (B, found yesterday, no B scrape the 2 days before) is unknown.
    assert rows[3]["date_basis"] == "unknown" and rows[3]["fresh"] is False
    assert c.get("/api/stats").get_json()["fresh"] == 2


REF = "2026-11-27"


def _epoch(y, m, d):
    from datetime import datetime, timezone
    return int(datetime(y, m, d, 12, tzinfo=timezone.utc).timestamp())


NORMALIZE_CASES = [
    ("2026-11-25", "2026-11-25"),
    ("2026-11-25T14:03:00Z", "2026-11-25"),
    ("2026-11-25T14:03:00.000-05:00", "2026-11-25"),
    (_epoch(2026, 11, 25) * 1000, "2026-11-25"),          # Lever createdAt (int ms)
    (str(_epoch(2026, 11, 25) * 1000), "2026-11-25"),     # ms as a string
    (str(_epoch(2026, 11, 25)), "2026-11-25"),            # epoch seconds
    (_epoch(2026, 11, 25), "2026-11-25"),
    ("November 25, 2026", "2026-11-25"),                  # Amazon
    ("Nov 25, 2026", "2026-11-25"),
    ("11/25/2026", "2026-11-25"),
    ("today", REF), ("Today", REF), ("Posted Today", REF), ("Just now", REF),
    ("yesterday", "2026-11-26"), ("Posted Yesterday", "2026-11-26"),
    ("3d", "2026-11-24"), ("5h", REF), ("5 hours ago", REF), ("30m", REF),
    ("2w", "2026-11-13"), ("1mo", "2026-10-28"),
    ("3 days ago", "2026-11-24"), ("Posted 3 Days Ago", "2026-11-24"), ("1 day ago", "2026-11-26"),
    ("2 weeks ago", "2026-11-13"), ("2 months ago", "2026-09-28"),
    ("30+ days ago", "2026-10-28"), ("Posted 30+ Days Ago", "2026-10-28"),
    # junk
    ("", ""), (None, ""), ("N/A", ""), ("Recently", ""), ("Not specified", ""),
    ("2026-13-45", ""), ("soon", ""), ("TBD", ""),
]


@pytest.mark.parametrize("raw,want", NORMALIZE_CASES, ids=[repr(r) for r, _ in NORMALIZE_CASES])
def test_LC_29_normalize_date(raw, want):
    import lifecycle
    assert lifecycle.normalize_date(raw, REF) == want


def test_LC_29_normalize_date_default_ref_and_migration(tmp_path):
    import lifecycle
    assert lifecycle.normalize_date("today") == TODAY
    assert lifecycle.normalize_date("3d") == ago(3)
    # ensure_columns on a DB that predates the lifecycle columns normalizes
    # non-ISO posted_date once, relative to found_date.
    db = tmp_path / "old.db"
    create_jobs_db(db)
    con = sqlite3.connect(str(db))
    con.execute("ALTER TABLE jobs ADD COLUMN posted_date TEXT")
    for jid, raw in ((1, "November 25, 2026"), (2, "3d"), (3, "2026-11-20"), (4, "junk")):
        con.execute("INSERT INTO jobs (id, company, title, url, source, found_date, status, posted_date) "
                    "VALUES (?, 'Acme', 'TPM', ?, 'test', '2026-11-27', 'new', ?)",
                    (jid, f"https://example.invalid/{jid}", raw))
    con.commit()
    lifecycle.ensure_columns(con)
    got = dict(con.execute("SELECT id, posted_date FROM jobs"))
    # Lossless: an unreadable value ("junk") is left as it was, never blanked.
    assert got == {1: "2026-11-25", 2: "2026-11-24", 3: "2026-11-20", 4: "junk"}, got
    con.close()


def test_LC_30_posted_date_drives_age_only_when_earlier(client, fresh48):
    lifecycle = fresh48
    c, db = client
    make_lc_db(db, [
        # Source "daily" is scraped every day (found_date evidence for each day).
        {"id": 10, "age": 1, "source": "daily"}, {"id": 11, "age": 2, "source": "daily"},
        {"id": 12, "age": 4, "source": "daily"}, {"id": 13, "age": 5, "source": "daily"},
        # ATS date older than found_date: drives age, basis posted.
        {"id": 1, "age": 0, "source": "daily", "posted_date": ago(10)},
        # ATS date 1 day old on a never-before-scraped board: posted, so still fresh.
        {"id": 2, "age": 0, "source": "newboard", "posted_date": ago(1)},
        # posted_date later than found_date: ignored, age from found_date.
        {"id": 3, "age": 3, "source": "daily", "posted_date": TODAY},
        {"id": 4, "age": 0, "source": "newboard2", "posted_date": ago(-2)},
    ])
    scrapes = _scrapes(db)
    exp = {
        1: {"age_days": 10, "fresh": False, "date_basis": "posted"},
        2: {"age_days": 1, "fresh": True, "date_basis": "posted"},
        3: {"age_days": 3, "fresh": False, "date_basis": "first_seen"},
        4: {"age_days": 0, "fresh": False, "date_basis": "unknown"},
    }
    for jid, want in exp.items():
        assert lifecycle.freshness(fetch_job(db, jid), scrapes) == want, jid
    assert lifecycle.posted_known(fetch_job(db, 1)) is True
    assert lifecycle.posted_known(fetch_job(db, 3)) is False
    rows = {r["id"]: r for r in c.get("/api/jobs").get_json()}
    for jid, want in exp.items():
        assert {k: rows[jid][k] for k in want} == want, (jid, rows[jid])
    assert rows[1]["posted_on"] == ago(10)
    assert rows[3]["posted_on"] == ago(3)


def test_LC_31_stats_fresh_matches_fresh_filter(client, fresh48, monkeypatch):
    import profile
    monkeypatch.setattr(profile, "SALARY_FLOOR", 130000)
    c, db = client
    make_lc_db(db, [
        # Scrape history for "daily" (expired, so archived and out of both counts).
        {"id": 10, "age": 1, "source": "daily", "status": "expired"},
        {"id": 11, "age": 2, "source": "daily", "status": "expired"},
        {"id": 1, "age": 0, "source": "daily"},                                 # fresh, first seen
        {"id": 2, "age": 0, "source": "ats", "posted_date": ago(1)},            # fresh, posted
        {"id": 3, "age": 0, "source": "catchup"},                               # unknown
        {"id": 4, "age": 0, "source": "ats", "posted_date": ago(5)},            # posted, late
        {"id": 5, "age": 0, "source": "daily", "status": "applied"},            # not status new
        {"id": 6, "age": 0, "source": "daily", "salary_min": 60000, "salary_max": 90000},  # under floor
        # Kept by a note but still status new: in the default list and the
        # Fresh filter (j.fresh && status==='new'), so it must be counted.
        {"id": 7, "age": 0, "source": "daily", "notes": "ask Sam about this"},
    ])
    jobs = c.get("/api/jobs").get_json()
    shown = sorted(r["id"] for r in jobs if r["fresh"] and r["status"] == "new")
    assert 6 not in {r["id"] for r in jobs}
    assert shown == [1, 2, 7], shown
    s = c.get("/api/stats").get_json()
    assert s["fresh"] == len(shown), f"stats fresh {s['fresh']} != filter {len(shown)} ({shown})"
