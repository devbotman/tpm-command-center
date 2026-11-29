"""BuiltIn company check (qa/test_cases.md BC-01 .. BC-10).

BuiltIn's search cards sometimes show the wrong company (a CyrusOne job listed
under Docker) or glue the web address onto the name ("Clutch Withclutchcom").
The job page's JSON-LD hiringOrganization names the real employer.
"""
import json
import sqlite3

import pytest

from test_posted_dates import TODAY, ago, make_db  # noqa: F401  (default_thresholds is autouse there only)


@pytest.fixture(autouse=True)
def thresholds(monkeypatch):
    import lifecycle
    monkeypatch.setattr(lifecycle, "ACTIVE_DAYS", 30)
    monkeypatch.setattr(lifecycle, "ARCHIVE_DAYS", 360)
    monkeypatch.setattr(lifecycle, "FRESH_HOURS", 48)


def page(company):
    org = {"@type": "Organization", "name": company} if company else None
    data = {"@type": "JobPosting", "title": "Senior TPM", "datePosted": ago(2)}
    if org:
        data["hiringOrganization"] = org
    return (f'<html><head><script type="application/ld+json">{json.dumps(data)}</script></head>'
            f'<body><h1>Senior TPM</h1><p>{"Lead programs. " * 20}</p></body></html>')


def B(i):
    return f"https://www.builtinboston.com/job/senior-tpm/{i}"


def rows(db):
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    out = {r["id"]: dict(r) for r in con.execute("SELECT * FROM jobs")}
    con.close()
    return out


@pytest.fixture
def env(tmp_path, monkeypatch):
    import describe
    db = tmp_path / "jobs.db"
    monkeypatch.setattr(describe, "DB_PATH", db)
    pages, fetched = {}, []

    def fake(url):
        fetched.append(url)
        return pages.get(url)
    monkeypatch.setattr(describe, "_fetch_html_requests", fake)
    return describe, db, pages, fetched


# ── BC-01: squashed web addresses ────────────────────────────────────────────

@pytest.mark.parametrize("name,want", [
    ("Clutch Withclutchcom", True), ("Summit Summithqcom", True), ("Box Boxcom", True),
    ("Docker, Inc", False), ("Bain Capital", False), ("Acme Corp", False), ("Clutch", False),
    ("Nova Comcom", False), ("", False), (None, False),
])
def test_BC_01_is_squashed(name, want):
    import describe
    assert describe._is_squashed(name) is want


# ── BC-02: fix_company_from_page ─────────────────────────────────────────────

def test_BC_02_fix_company_from_page(env):
    describe, db, pages, _ = env
    make_db(db, [
        {"id": 1, "company": "Docker", "url": B(1), "source": "builtin"},
        {"id": 2, "company": "Docker", "url": B(2), "source": "builtin", "status": "applied"},
        {"id": 3, "company": "Docker", "url": B(3), "source": "builtin"},
        {"id": 4, "company": "Docker", "url": B(4), "source": "builtin"},
        {"id": 5, "company": "Clutch Withclutchcom", "url": B(5), "source": "builtin"},
    ])
    con = describe.get_db()
    import lifecycle
    lifecycle.ensure_columns(con)
    r = rows(db)
    assert describe.fix_company_from_page(con, r[1], page("CyrusOne"), TODAY, False) == "CyrusOne"
    assert describe.fix_company_from_page(con, r[2], page("CyrusOne"), TODAY, True) is None
    assert describe.fix_company_from_page(con, r[3], page("Docker, Inc."), TODAY, False) is None
    assert describe.fix_company_from_page(con, r[4], page(None), TODAY, False) is None
    assert describe._norm_company("Kensho Technologies") == describe._norm_company("Kensho")
    assert describe._norm_company("Meta Materials") != describe._norm_company("Meta")
    assert describe.fix_company_from_page(con, r[5], page("Clutch"), TODAY, False) == "Clutch"
    con.commit(); con.close()
    r = rows(db)
    assert (r[1]["company"], r[1]["board_company"]) == ("CyrusOne", "Docker")
    assert (r[2]["company"], r[2]["board_company"]) == ("Docker", None)       # Kept: never changed
    assert (r[3]["company"], r[3]["board_company"]) == ("Docker", None)       # same company
    assert (r[4]["company"], r[4]["board_company"]) == ("Docker", None)       # page names nobody
    assert (r[5]["company"], r[5]["board_company"]) == ("Clutch", "Clutch Withclutchcom")
    assert all(r[i]["company_checked"] == TODAY for i in range(1, 6))


# ── BC-03: verify_board_companies ────────────────────────────────────────────

def test_BC_03_verify_dry_run_then_apply(env):
    describe, db, pages, fetched = env
    make_db(db, [
        {"id": 1, "company": "Docker", "url": B(1), "source": "builtin"},
        {"id": 2, "company": "Acme", "url": B(2), "source": "builtin", "status": "applied"},
        {"id": 3, "company": "Docker", "url": B(3), "source": "builtin", "age": 100},   # Archive
        {"id": 4, "company": "Docker", "url": "https://www.linkedin.com/jobs/view/4", "source": "linkedin"},
        {"id": 5, "company": "Kensho", "url": B(5), "source": "builtin"},
    ])
    for i in (1, 2, 3, 5):
        pages[B(i)] = page("CyrusOne")
    pages[B(5)] = page("Kensho Technologies")
    import lifecycle
    con = sqlite3.connect(str(db)); lifecycle.ensure_columns(con); con.commit(); con.close()
    before = db.read_bytes()
    s = describe.verify_board_companies(apply=False, verbose=False, today=TODAY)
    assert db.read_bytes() == before                                   # dry run writes nothing
    assert sorted(fetched) == sorted([B(1), B(5)])                     # Active BuiltIn rows only
    assert s["changed"] == [(1, "Docker", "CyrusOne")]                  # same company is not a change

    fetched.clear()
    s = describe.verify_board_companies(apply=True, verbose=False, today=TODAY)
    assert sorted(fetched) == sorted([B(1), B(5)])                     # Kept, Archive, LinkedIn not read
    assert s["changed"] == [(1, "Docker", "CyrusOne")]
    r = rows(db)
    assert r[1]["company"] == "CyrusOne" and r[1]["board_company"] == "Docker"
    assert r[2]["company"] == "Acme" and r[2]["company_checked"] is None   # Kept: never read
    assert r[5]["company"] == "Kensho" and r[5]["company_checked"] == TODAY
    assert r[3]["company_checked"] is None and r[4]["company_checked"] is None
    fetched.clear()
    describe.verify_board_companies(apply=True, verbose=False, today=TODAY)
    assert fetched == []                                                # each job checked once


def test_BC_04_verify_blocked_board_left_for_next_run(env):
    describe, db, pages, fetched = env
    make_db(db, [{"id": i, "company": "Docker", "url": B(i), "source": "builtin"} for i in range(1, 7)])
    for i in range(1, 7):
        pages[B(i)] = "<html><title>Just a moment...</title><body>Checking your browser</body></html>"
    s = describe.verify_board_companies(apply=True, verbose=False, today=TODAY)
    assert len(fetched) == 3 and s["blocked"] == 3 and s["skipped"] == 3
    assert all(r["company_checked"] is None for r in rows(db).values())   # all retried next run


# ── BC-05: clean_squashed_company_names (no network) ─────────────────────────

def test_BC_05_clean_squashed_names(env):
    describe, db, _, fetched = env
    make_db(db, [
        {"id": 1, "company": "Clutch Withclutchcom"},
        {"id": 2, "company": "Summit Summithqcom", "notes": "talked to recruiter"},
        {"id": 3, "company": "Bain Capital"},
        {"id": 4, "company": "Summit Summithqcom", "age": 100},
    ])
    import lifecycle
    con = sqlite3.connect(str(db)); lifecycle.ensure_columns(con); con.commit(); con.close()
    before = db.read_bytes()
    assert [x[0] for x in describe.clean_squashed_company_names(apply=False, verbose=False)] == [1, 4]
    assert db.read_bytes() == before
    describe.clean_squashed_company_names(apply=True, verbose=False)
    r = rows(db)
    assert (r[1]["company"], r[1]["board_company"]) == ("Clutch", "Clutch Withclutchcom")
    assert r[4]["company"] == "Summit"
    assert r[2]["company"] == "Summit Summithqcom" and r[2]["board_company"] is None   # Kept
    assert r[3]["company"] == "Bain Capital"
    assert fetched == []


# ── BC-06: pacing ────────────────────────────────────────────────────────────

def test_BC_06_host_pace(monkeypatch):
    import describe
    monkeypatch.setattr(describe, "PACE_SECONDS", {"builtin": 5.0, "linkedin.com": 3.0})
    monkeypatch.setattr(describe, "DEFAULT_PACE", 0.3)
    clock = [100.0]
    slept = []
    monkeypatch.setattr(describe.time, "monotonic", lambda: clock[0])

    def sleep(s):
        slept.append(round(s, 2)); clock[0] += s
    monkeypatch.setattr(describe.time, "sleep", sleep)
    describe.host_pace(B(1))                      # first read: no wait
    clock[0] += 1
    describe.host_pace(B(2))                      # 1s later: waits 4s
    describe.host_pace("https://www.linkedin.com/jobs/view/1")
    clock[0] += 0.5
    describe.host_pace("https://www.linkedin.com/jobs/view/2")
    describe.host_pace("https://boards.greenhouse.io/x/jobs/1")
    describe.host_pace("https://boards.greenhouse.io/x/jobs/2")
    assert slept == [4.0, 2.5, 0.3]


def test_BC_07_resolver_paces_boards_not_ats(monkeypatch):
    import describe
    import resolve_direct as rd
    paced = []
    monkeypatch.setattr(describe, "host_pace", lambda url: paced.append(url))
    monkeypatch.setattr(rd, "_fetch", lambda url, **kw: (200, "{}", url))
    rd._get(B(1))
    rd._get("https://boards-api.greenhouse.io/v1/boards/acme/jobs")
    rd._get("https://www.linkedin.com/jobs/view/1")
    assert paced == [B(1), "https://www.linkedin.com/jobs/view/1"]


# ── BC-08: posting-date pass fixes the company on pages it already reads ─────

def test_BC_08_fetch_posted_dates_checks_builtin_company(env, monkeypatch):
    describe, db, _, _ = env
    make_db(db, [
        {"id": 1, "company": "Docker", "url": B(1), "source": "builtin", "description": None},
        {"id": 2, "company": "Docker", "url": "https://example.invalid/job/2", "description": None},
        {"id": 3, "company": "Docker", "url": B(3), "source": "builtin", "description": None,
         "notes": "applied via referral"},
    ], extra=[(n, d) for n, d in __import__("test_posted_dates").EXTRA_COLUMNS
              if n not in ("company_checked", "board_company")])
    monkeypatch.setattr(describe, "fetch_page", lambda url, source="", browser=None: page("CyrusOne"))
    describe.fetch_posted_dates(verbose=False, today=TODAY)
    r = rows(db)
    assert r[1]["company"] == "CyrusOne" and r[1]["board_company"] == "Docker"
    assert r[2]["company"] == "Docker" and r[2]["company_checked"] is None   # not a BuiltIn job
    assert r[3]["company"] == "Docker" and r[3]["company_checked"] is None   # Kept: not read, unchanged


def test_BC_03_dry_run_on_db_without_new_columns_writes_nothing(env):
    """A dry run never writes, not even the new columns (no ALTER TABLE)."""
    describe, db, pages, fetched = env
    make_db(db, [{"id": 1, "company": "Docker", "url": B(1), "source": "builtin"},
                 {"id": 2, "company": "Clutch Withclutchcom", "url": B(2), "source": "builtin"}],
            extra=[(n, d) for n, d in __import__("test_posted_dates").EXTRA_COLUMNS
                   if n not in ("company_checked", "board_company")])
    pages[B(1)] = page("CyrusOne")
    pages[B(2)] = page("Clutch")
    before = db.read_bytes()
    s = describe.verify_board_companies(apply=False, verbose=False, today=TODAY)
    assert db.read_bytes() == before
    # The dry run reports what the real run would change, the squashed name too.
    assert sorted(s["changed"]) == [(1, "Docker", "CyrusOne"), (2, "Clutch Withclutchcom", "Clutch")]
    assert [x[0] for x in describe.clean_squashed_company_names(apply=False, verbose=False)] == [2]
    assert db.read_bytes() == before
    s = describe.verify_board_companies(apply=True, verbose=False, today=TODAY)
    assert sorted(s["changed"]) == [(1, "Docker", "CyrusOne"), (2, "Clutch Withclutchcom", "Clutch")]


# ── BC-09: live audit D-05 (squashed company names in To review) ─────────────

def test_BC_09_audit_D05_squashed_company(tmp_path):
    from test_posted_dates import _audit, _good_rows, dump
    audit = _audit()
    db = make_db(tmp_path / "jobs.db", _good_rows() + [
        {"id": 60, "age": 0, "source": "builtinboston.com", "company": "Clutch Withclutchcom",
         "posted_date": ago(3)},
        {"id": 61, "age": 0, "source": "builtinboston.com", "company": "Summit Summithqcom",
         "posted_date": ago(3), "status": "applied"},                     # Kept: not To review
        {"id": 62, "age": 200, "source": "builtinboston.com", "company": "Box Boxcom",
         "posted_date": ago(200)},                                        # not Active
    ])
    before = dump(db)
    fails = audit(str(db), verbose=False)
    assert [f for f in fails if f.startswith("D-05")] == [
        "D-05 1 To review jobs have a web address squashed onto the company name"], fails
    assert not [f for f in fails if f.startswith(("D-01", "D-02", "D-03", "D-04"))], fails
    assert dump(db) == before                                             # read-only
    good = make_db(tmp_path / "good.db", _good_rows() + [
        {"id": 63, "age": 0, "source": "builtinboston.com", "company": "Bain Capital",
         "posted_date": ago(3)}])
    assert audit(str(good), verbose=False) == []


# ── BC-10: the board's own name and the apply-direct retry ───────────────────

def test_BC_10_builtin_as_hiring_org_and_direct_retry(env):
    describe, db, pages, _ = env
    make_db(db, [
        {"id": 1, "company": "Docker", "url": B(1), "source": "builtin", "direct_checked": ago(1)},
        {"id": 2, "company": "Docker", "url": B(2), "source": "builtin"},
        {"id": 3, "company": "Docker", "url": B(3), "source": "builtin", "direct_checked": ago(1),
         "direct_url": "https://boards.greenhouse.io/cyrusone/jobs/1"},
        {"id": 4, "company": "Clutch Withclutchcom", "url": B(4), "source": "builtin",
         "direct_checked": ago(1)},
    ])
    pages[B(1)] = page("CyrusOne")
    pages[B(2)] = page("Built In")
    pages[B(3)] = page("CyrusOne")
    pages[B(4)] = page("Clutch")
    describe.verify_board_companies(apply=True, verbose=False, today=TODAY)
    r = rows(db)
    assert r[2]["company"] == "Docker" and r[2]["board_company"] is None   # "Built In" is the board
    assert r[2]["company_checked"] == TODAY
    assert r[1]["company"] == "CyrusOne" and r[1]["direct_checked"] is None  # looked up again
    assert r[3]["company"] == "CyrusOne" and r[3]["direct_checked"] == ago(1)  # has a link: kept
    assert r[3]["direct_url"] == "https://boards.greenhouse.io/cyrusone/jobs/1"
    assert r[4]["company"] == "Clutch" and r[4]["direct_checked"] == ago(1)  # same company, cleaner name


def test_BC_02_job_kept_after_selection_is_never_changed(env):
    """With pacing a run takes minutes; a job the user keeps meanwhile (the row
    passed in still says untouched) must not get a new company."""
    describe, db, _, _ = env
    make_db(db, [{"id": 1, "company": "Docker", "url": B(1), "source": "builtin"}])
    import lifecycle
    con = describe.get_db()
    lifecycle.ensure_columns(con)
    job = rows(db)[1]
    con.execute("UPDATE jobs SET status='applied' WHERE id=1")       # user acts mid-run
    assert describe.fix_company_from_page(con, job, page("CyrusOne"), TODAY, False) is None
    con.commit(); con.close()
    r = rows(db)[1]
    assert (r["company"], r["board_company"]) == ("Docker", None)
