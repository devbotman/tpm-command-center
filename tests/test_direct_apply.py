"""Apply direct cases DA-01..DA-15 from qa/test_cases.md (spec docs/specs/direct_apply.md v3).

All network access goes through resolve_direct._fetch, which every test replaces
with a router (unknown URLs answer 404). resolve_direct.time.sleep is a no-op.
DB_PATH / TARGETS_FILE point at tmp_path; custom_targets.json starts missing.
The real board fixture HTML (qa/fixtures/direct_apply/*.html) is not always
present: the synthetic pages below are modeled on what those pages contain.
"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from conftest import ROOT

TODAY = date.today()
T = TODAY.isoformat()


def ago(n):
    return (TODAY - timedelta(days=n)).isoformat()


# ── DB helpers ────────────────────────────────────────────────────────────────

COLUMNS = """id INTEGER PRIMARY KEY, company TEXT, title TEXT, location TEXT, url TEXT,
    source TEXT, found_date TEXT, status TEXT, score INTEGER, fit_score INTEGER,
    want_score INTEGER, salary_min INTEGER, salary_max INTEGER, salary_raw TEXT,
    salary_estimated INTEGER, description TEXT, role_type TEXT, notes TEXT,
    status_changed_date TEXT, work_type TEXT, jd_summary TEXT"""


def make_db(path, rows=()):
    import lifecycle
    con = sqlite3.connect(str(path))
    con.execute(f"CREATE TABLE jobs ({COLUMNS})")
    lifecycle.ensure_columns(con)
    for r in rows:
        r = {"company": "Acme", "title": "Senior Technical Program Manager", "location": "Boston, MA",
             "source": "linkedin", "found_date": T, "status": "new", **r}
        r.setdefault("url", f"https://www.linkedin.com/jobs/view/{r.get('id', 0)}")
        con.execute(f"INSERT INTO jobs ({','.join(r)}) VALUES ({','.join('?' * len(r))})",
                    tuple(r.values()))
    con.commit()
    con.close()
    return path


def rows_of(path):
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    out = {r["id"]: dict(r) for r in con.execute("SELECT * FROM jobs")}
    con.close()
    return out


def row(path, jid):
    return rows_of(path).get(jid)


def diff(before, after):
    return {k for k in set(before) | set(after) if before.get(k) != after.get(k)}


# ── Network fake ──────────────────────────────────────────────────────────────

class Router:
    """Stand-in for resolve_direct._fetch. routes: {url: (status, body) | callable}.
    by_host: {host: status} answers every URL on that host with that status."""

    def __init__(self, routes=None, by_host=None):
        self.routes = dict(routes or {})
        self.by_host = dict(by_host or {})
        self.calls = []

    def __call__(self, url, method="GET", params=None, json_body=None, headers=None,
                 session=None, timeout=10):
        self.calls.append(url)
        from urllib.parse import urlparse
        host = urlparse(url).netloc.lower()
        if host in self.by_host:
            return self.by_host[host], "", url
        r = self.routes.get(url)
        if r is None:
            return 404, "", url
        if callable(r):
            r = r(url)
        status, body = r[0], r[1]
        if not isinstance(body, str):
            body = json.dumps(body)
        return status, body, url

    def hits(self, needle):
        return [u for u in self.calls if needle in u]


def gh_api(slug):
    return f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"


def lever_api(slug):
    return f"https://api.lever.co/v0/postings/{slug}?mode=json"


def ashby_api(slug):
    return f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"


LONG = ("You will drive cross-functional programs across engineering, product and operations. "
        "You own planning, risk management and execution for large launches. ") * 3


def gh_job(jid, title, slug="acme", company="Acme", content=None, published=None, url=None):
    return {"id": jid, "title": title,
            "absolute_url": url or f"https://job-boards.greenhouse.io/{slug}/jobs/{jid}",
            "content": content if content is not None else f"&lt;p&gt;{LONG}&lt;/p&gt;",
            "location": {"name": "Boston, MA"}, "company_name": company,
            "first_published": published or f"{T}T10:00:00-05:00"}


@pytest.fixture
def rd(tmp_path, monkeypatch):
    """resolve_direct pointed at tmp files, with a fake network. Returns (module, db, set_routes)."""
    import resolve_direct as m
    db = tmp_path / "jobs.db"
    monkeypatch.setattr(m, "DB_PATH", db)
    monkeypatch.setattr(m, "TARGETS_FILE", tmp_path / "custom_targets.json")
    monkeypatch.setattr(m.time, "sleep", lambda *_: None)
    monkeypatch.setattr(m, "_RUN", m._RunState())
    state = {}

    def install(routes=None, by_host=None):
        r = Router(routes, by_host)
        monkeypatch.setattr(m, "_fetch", r)
        state["r"] = r
        return r
    install()
    return m, db, install


# ── Synthetic board pages (modeled on qa/fixtures/direct_apply/_meta.json pages) ──

BUILTIN_URL = "https://www.builtinboston.com/job/senior-technical-program-manager/12330763"

BUILTIN_OUTBOUND = """<html><body><h1>Senior Technical Program Manager</h1>
<a class="apply" href="https://acme.com/careers/123">Apply</a></body></html>"""

BUILTIN_GATED = """<html><head><title>Senior Technical Program Manager - Acme | Built In Boston</title>
<script type="application/json" id="job-data">{"job":{"id":12330763,
"applyUrl":"https://www.builtinboston.com/job/senior-technical-program-manager/12330763?handler=ApplyRedirect",
"title":"Senior Technical Program Manager"}}</script></head><body>
<h1>Senior Technical Program Manager</h1>
<a class="btn btn-primary job-post-sticky-bar-btn" aria-label="Apply to job"
   href="/job/senior-technical-program-manager/12330763?handler=ApplyRedirect">Apply</a>
<a href="/auth/login?returnUrl=%2Fjob%2Fsenior-technical-program-manager%2F12330763">Login to easy apply</a>
<a href="https://www.linkedin.com/company/acme">LinkedIn</a>
</body></html>"""

LINKEDIN_URL = "https://www.linkedin.com/jobs/view/technical-program-manager-at-acme-4486432455"

LINKEDIN_GUEST = """<html><head><title>Acme hiring Technical Program Manager | LinkedIn</title></head><body>
<h1 class="top-card-layout__title">Technical Program Manager</h1>
<button class="sign-up-modal__outlet top-card-layout__cta" data-tracking-control-name="public_jobs_apply-link-offsite_sign-up-modal">Apply</button>
<a class="sign-up-modal__direct-apply-on-company-site" href="https://www.linkedin.com/signup/cold-join?session_redirect=x">Apply on company website</a>
<a href="https://www.linkedin.com/login?fromSignIn=true&amp;trk=public_jobs_apply">Sign in to apply</a>
</body></html>"""


def test_DA_01_board_apply_link_and_company_site_on_board_pages(rd):
    m, db, routes = rd
    assert m.board_apply_link(BUILTIN_OUTBOUND, BUILTIN_URL) == "https://acme.com/careers/123"
    # Gated BuiltIn: sticky-bar Apply goes to ?handler=ApplyRedirect (login), JSON applyUrl is BuiltIn too.
    assert m.board_apply_link(BUILTIN_GATED, BUILTIN_URL) == ""
    assert m.board_apply_link(BUILTIN_GATED, "") == ""
    assert m.company_site_from_board(BUILTIN_GATED, BUILTIN_URL) == ""
    # LinkedIn guest: button.sign-up-modal__outlet, no applyUrl.
    assert m.board_apply_link(LINKEDIN_GUEST, LINKEDIN_URL) == ""
    assert m.company_site_from_board(LINKEDIN_GUEST, LINKEDIN_URL) == ""

    make_db(db, [
        {"id": 1, "source": "builtin", "url": BUILTIN_URL, "title": "Senior Technical Program Manager"},
        {"id": 2, "source": "linkedin", "url": LINKEDIN_URL, "title": "Program Manager, Hardware Systems"},
    ])
    routes({BUILTIN_URL: (200, BUILTIN_GATED), LINKEDIN_URL: (200, LINKEDIN_GUEST),
            gh_api("acme"): (200, {"jobs": [gh_job(11, "Senior Technical Program Manager"),
                                            gh_job(22, "Program Manager, Hardware Systems")]})})
    m.resolve_board_jobs(apply=True, verbose=False, today=T)
    r1, r2 = row(db, 1), row(db, 2)
    assert r1["direct_url"] == "https://job-boards.greenhouse.io/acme/jobs/11"
    assert r2["direct_url"] == "https://job-boards.greenhouse.io/acme/jobs/22"
    assert r1["direct_source"] == r2["direct_source"] == "greenhouse"


BUILTIN_HOSTS = ["www.builtinnyc.com", "www.builtinsf.com", "www.builtinchicago.org", "www.builtinla.com",
                 "www.builtinseattle.com", "www.builtinaustin.com", "www.builtincolorado.com"]


def test_DA_01_gated_page_on_other_builtin_domains_gives_empty(rd):
    """DA-01: "never a login, sign-up or board URL" -- also on BuiltIn's other city sites."""
    m, _, _ = rd
    bad = {}
    for host in BUILTIN_HOSTS:
        page = BUILTIN_GATED.replace("www.builtinboston.com", host)
        link = m.board_apply_link(page, f"https://{host}/job/senior-technical-program-manager/12330763")
        if link:
            bad[host] = link
    assert not bad, f"board URL returned as the company link: {bad}"


FIXTURE_DIR = ROOT / "qa" / "fixtures" / "direct_apply"
REAL_FIXTURES = sorted(FIXTURE_DIR.glob("*.html"))


@pytest.mark.skipif(not REAL_FIXTURES, reason="real board fixtures qa/fixtures/direct_apply/*.html are not in this copy")
def test_DA_01_real_board_fixtures_give_no_apply_link(rd):
    m, _, _ = rd
    meta = {}
    try:
        meta = {f"{e['board']}_{e['n']}": e for e in json.loads((FIXTURE_DIR / "_meta.json").read_text())}
    except Exception:
        pass
    for f in REAL_FIXTURES:
        url = (meta.get(f.stem) or {}).get("url", "")
        link = m.board_apply_link(f.read_text(encoding="utf-8", errors="replace"), url)
        assert link == "", f"{f.name}: {link}"


def test_DA_02_false_match_on_other_team_or_other_company_rejected(rd):
    m, db, routes = rd
    routes({gh_api("acme"): (200, {"jobs": [gh_job(1, "Technical Program Manager, Search"),
                                            gh_job(2, "Partner Program Manager")]})})
    assert m.resolve_company_ats("Acme", "Technical Program Manager, Payments") is None
    # Same title, but Greenhouse says the posting belongs to another company.
    m._RUN = m._RunState()
    routes({gh_api("acme"): (200, {"jobs": [gh_job(3, "Technical Program Manager, Payments",
                                                   company="Apex Robotics")]})})
    assert m.resolve_company_ats("Acme", "Technical Program Manager, Payments") is None

    make_db(db, [{"id": 1, "title": "Technical Program Manager, Payments"}])
    routes({gh_api("acme"): (200, {"jobs": [gh_job(1, "Technical Program Manager, Search"),
                                            gh_job(2, "Partner Program Manager"),
                                            gh_job(3, "Technical Program Manager, Payments",
                                                   company="Apex Robotics")]})})
    m.resolve_board_jobs(apply=True, verbose=False, today=T)
    r = row(db, 1)
    assert not r["direct_url"] and not r["direct_source"]
    assert r["direct_checked"] == T


def test_DA_02_exact_title_preferred_over_looser_match(rd):
    """DA-02 (precision): when the company lists both "Senior Technical Program Manager"
    and "Technical Program Manager", a board "Technical Program Manager" must link to
    the exact one, not whichever comes first."""
    m, _, routes = rd
    routes({gh_api("acme"): (200, {"jobs": [gh_job(11, "Senior Technical Program Manager"),
                                            gh_job(22, "Technical Program Manager")]})})
    res = m.resolve_company_ats("Acme", "Technical Program Manager")
    assert res and res["url"].endswith("/jobs/22"), res and res["url"]


ASHBY_UUID = "5f0e6a52-1c0d-4d2b-9a2f-0b7e7a1c2d3e"


def ashby_board(title="Senior Technical Program Manager", published=None, uuid=ASHBY_UUID):
    return {"jobs": [{"id": uuid, "title": title, "jobUrl": f"https://jobs.ashbyhq.com/acme/{uuid}",
                      "descriptionPlain": "COMPANY TEXT. " + LONG, "location": "Remote (US)",
                      "workplaceType": "Remote", "isListed": True,
                      "compensation": {"scrapeableCompensationSalarySummary": "$190K - $230K"},
                      "publishedAt": published or f"{ago(10)}T12:00:00.000+00:00"}]}


def test_DA_03_touched_row_gets_only_direct_url_and_source(rd):
    m, db, routes = rd
    base = {"description": "Board text " * 20, "salary_raw": "$150k", "salary_min": 150000,
            "salary_max": 150000, "posted_date": ago(3), "score": 8, "fit_score": 8, "want_score": 8,
            "work_type": "On-site", "jd_summary": "brief", "board_description": None}
    make_db(db, [
        {"id": 1, "status": "applied", "status_changed_date": ago(1), **base},
        {"id": 2, "status": "new", "notes": "Call the recruiter", **base},
    ])
    routes({ashby_api("acme"): (200, ashby_board(published=f"{ago(20)}T12:00:00.000+00:00"))})
    before = rows_of(db)
    m.resolve_board_jobs(apply=True, verbose=False, today=T)
    after = rows_of(db)
    for jid in (1, 2):
        assert diff(before[jid], after[jid]) == {"direct_url", "direct_source"}, jid
        assert after[jid]["direct_url"] == f"https://jobs.ashbyhq.com/acme/{ASHBY_UUID}"
        assert after[jid]["direct_source"] == "ashby"


LEVER_UUID = "0b8c2f9e-4d4a-4c55-8d1e-3f1f2a6b7c8d"


def lever_board(title="Senior Technical Program Manager"):
    return [{"id": LEVER_UUID, "text": title, "hostedUrl": f"https://jobs.lever.co/acme/{LEVER_UUID}",
             "descriptionPlain": "COMPANY TEXT. " + LONG, "lists": [], "additionalPlain": "",
             "salaryDescriptionPlain": "$200,000 - $250,000", "workplaceType": "remote",
             "categories": {"location": "Remote - US"}}]


def test_DA_04_untouched_row_takes_company_details_and_is_rescored(rd, scorer_env, fake_ollama):
    m, db, routes = rd
    scorer, sdb, _ = scorer_env
    assert sdb == db
    make_db(db, [
        {"id": 1, "description": "Board text " * 20, "salary_raw": "$150,000", "salary_min": 150000,
         "salary_max": 150000, "location": "Boston, MA", "work_type": "On-site", "score": 6,
         "fit_score": 6, "want_score": 6, "jd_summary": "old brief"},
        {"id": 2, "company": "Zeta", "title": "Program Manager", "description": "x" * 200,
         "score": 5, "fit_score": 5, "want_score": 5, "score_stale": 0},
    ])
    routes({lever_api("acme"): (200, lever_board())})
    m.resolve_board_jobs(apply=True, verbose=False, today=T)
    r = row(db, 1)
    assert r["direct_url"] == f"https://jobs.lever.co/acme/{LEVER_UUID}" and r["direct_source"] == "lever"
    assert r["description"].startswith("COMPANY TEXT.")
    assert r["salary_raw"] and "200" in r["salary_raw"] and r["salary_min"] == 200000
    assert r["location"] == "Remote - US" and r["work_type"] == "Remote"
    assert r["board_description"] == "Board text " * 20
    assert r["board_salary_raw"] == "$150,000"
    assert r["score_stale"] == 1 and r["jd_summary"] is None and r["score"] == 6

    # The LLM is down: the old score stays, still stale.
    def boom(kwargs, ids):
        raise ConnectionError("down")
    fake_ollama(boom)
    scorer.score_new_jobs(fetch_descriptions=False, verbose=False)
    r = row(db, 1)
    assert r["score"] == 6 and r["score_stale"] == 1

    def ok(kwargs, ids):
        return json.dumps([{"id": i, "fit_score": 9, "fit_reason": "Good.", "want_score": 9,
                            "want_reason": "Remote.", "flag": "", "est_salary_min": None,
                            "est_salary_max": None} for i in ids])
    fake = fake_ollama(ok)
    scorer.score_new_jobs(fetch_descriptions=False, verbose=False)
    seen = {i for c in fake.calls for i in c["ids"]}
    assert 1 in seen and 2 not in seen
    r = row(db, 1)
    assert r["fit_score"] == 9 and r["score_stale"] == 0 and r["score"] is not None
    assert row(db, 2)["score"] == 5


LEVER_URL = f"https://jobs.lever.co/acme/{LEVER_UUID}"
BOARD_URL = "https://www.linkedin.com/jobs/view/4486432455"


def r4_rows(board=None, company=None):
    b = {"id": 1, "source": "linkedin", "url": BOARD_URL, "description": "Board text " * 20,
         "salary_raw": "$150k", "posted_date": ago(2), "direct_url": LEVER_URL, "direct_source": "lever",
         "direct_checked": T, **(board or {})}
    c = {"id": 2, "source": "custom:lever", "url": LEVER_URL, "description": "Company text " * 20,
         "posted_date": ago(2), **(company or {})}
    return [b, c]


TOUCH = {"status": "applied", "status_changed_date": ago(1)}
NOTE = {"notes": "liked it"}


def alts(r):
    return [a["url"] for a in json.loads(r["alt_urls"] or "[]")]


@pytest.mark.parametrize("case", ["a", "b", "c", "d", "e"])
def test_DA_05_r4_merge_company_row(rd, case):
    m, db, _ = rd
    board, company = {
        "a": (TOUCH, NOTE),
        "b": (TOUCH, {}),
        "c": ({}, NOTE),
        "d": ({}, {}),
        "e": ({}, {"found_date": ago(60), "posted_date": ago(60)}),
    }[case]
    make_db(db, r4_rows(board, company))
    before = rows_of(db)
    m.merge_company_rows(db, apply=True, verbose=False)
    after = rows_of(db)
    if case in ("a", "e"):
        assert set(after) == {1, 2}
        assert alts(after[1]) == [LEVER_URL] and alts(after[2]) == [BOARD_URL]
        assert diff(before[1], after[1]) == {"alt_urls"}
        assert diff(before[2], after[2]) == {"alt_urls"}
        sources = {a["source"] for a in json.loads(after[1]["alt_urls"])}
        assert sources == {"custom:lever"}
    elif case == "b":
        assert set(after) == {1}
        assert diff(before[1], after[1]) == {"alt_urls"}
        assert alts(after[1]) == [LEVER_URL]
    elif case == "c":
        assert set(after) == {2}
        assert diff(before[2], after[2]) == {"alt_urls", "direct_url", "direct_source"}
        assert alts(after[2]) == [BOARD_URL]
        assert after[2]["direct_url"] == LEVER_URL and after[2]["direct_source"] == "lever"
    elif case == "d":
        assert set(after) == {2}
        assert alts(after[2]) == [BOARD_URL]
        assert after[2]["direct_url"] == LEVER_URL
        assert after[2]["board_description"] == "Board text " * 20
        assert after[2]["description"] == "Company text " * 20
    # A second run changes nothing and writes no second backup.
    backups = sorted(db.parent.glob("jobs.backup_direct_*.db"))
    out = m.merge_company_rows(db, apply=True, verbose=False)
    assert rows_of(db) == after
    assert out["merged"] == out["linked"] == out["deleted"] == out["updated"] == 0
    assert sorted(db.parent.glob("jobs.backup_direct_*.db")) == backups


def test_DA_05_r4_never_merges_a_different_posting(rd):
    """DA-05: R4 merges only the same posting. Careers pages that carry the job id
    in the query string (?id=1 vs ?id=2) are different jobs."""
    m, db, _ = rd
    make_db(db, [
        {"id": 1, **TOUCH, "direct_url": "https://careers.acme.com/job?id=1", "direct_source": "careers"},
        {"id": 2, "source": "custom:generic", "url": "https://careers.acme.com/job?id=2",
         "title": "Director of Finance"},
    ])
    before = rows_of(db)
    m.merge_company_rows(db, apply=True, verbose=False)
    assert rows_of(db) == before


def test_DA_05_r4_two_board_rows_keep_every_url(rd):
    """DA-05 (b)+(d) together: an untouched LinkedIn copy and a touched BuiltIn copy of
    one company posting. Whatever is merged away, its URL must end up in alt_urls."""
    m, db, _ = rd
    rows = r4_rows()
    b2 = {**rows[0], "id": 3, "url": "https://www.builtinboston.com/job/x/3", "source": "builtin", **TOUCH}
    make_db(db, rows + [b2])
    m.merge_company_rows(db, apply=True, verbose=False)
    after = rows_of(db)
    assert 3 in after
    kept_urls = {u for r in after.values() for u in [r["url"]] + alts(r)}
    assert {BOARD_URL, LEVER_URL} <= kept_urls, kept_urls


def test_DA_06_tier_shift_guard_on_posting_date(rd):
    m, db, routes = rd
    make_db(db, [
        {"id": 1, "company": "Acme", "title": "Senior Technical Program Manager", "posted_date": T},
        {"id": 2, "company": "Beta", "title": "Senior Technical Program Manager", "posted_date": ago(1)},
    ])
    routes({
        gh_api("acme"): (200, {"jobs": [gh_job(1, "Senior Technical Program Manager",
                                                published=f"{ago(40)}T10:00:00-05:00")]}),
        gh_api("beta"): (200, {"jobs": [gh_job(2, "Senior Technical Program Manager", slug="beta",
                                                company="Beta", published=f"{ago(2)}T10:00:00-05:00")]}),
    })
    stats = m.resolve_board_jobs(apply=True, verbose=False, today=T)
    import lifecycle
    r1, r2 = row(db, 1), row(db, 2)
    assert stats["date_kept"] == 1
    assert r1["direct_url"] and r1["posted_date"] == T and not r1["board_posted_date"]
    assert lifecycle.tier_of(r1, set(), TODAY) == "active"
    assert r2["posted_date"] == ago(2) and r2["board_posted_date"] == ago(1)
    # Cold as well as Archive: a company date past ARCHIVE_DAYS keeps the board date.
    res = {"url": "https://x.greenhouse.io/x/jobs/1", "source": "greenhouse", "description": "",
           "posted_date": ago(lifecycle.ARCHIVE_DAYS + 5)}
    upd, notes = m.plan_link({"id": 9, "status": "new", "found_date": T, "posted_date": T}, res,
                             {"posted_date"}, set(), T)
    assert "posted_date" not in upd and len(notes) == 1


def da07_db(db):
    make_db(db, [
        {"id": 1, "company": "Acme", "title": "Senior Technical Program Manager"},   # to link
        *[{**r, "id": r["id"] + 10, "company": "Lev"} for r in r4_rows()],          # R4 pair
    ])


def da07_routes():
    return {gh_api("acme"): (200, {"jobs": [gh_job(5, "Senior Technical Program Manager")]})}


def test_DA_07_dry_run_changes_nothing_apply_backs_up_first(rd, capsys):
    m, db, routes = rd
    da07_db(db)
    routes(da07_routes())
    before = rows_of(db)
    s = m.resolve_board_jobs(today=T)
    out = capsys.readouterr().out
    assert rows_of(db) == before
    assert not list(db.parent.glob("jobs.backup_direct_*.db"))
    assert not m.TARGETS_FILE.exists()
    assert s["dry_run"] and s["linked"] == 1 and s["merge"]["merged"] == 1
    assert "would link" in out and "1 would be linked" in out and "would be removed" in out
    s2 = m.merge_company_rows()
    out = capsys.readouterr().out
    assert rows_of(db) == before and s2["merged"] == 1 and s2["dry_run"]
    assert "dry run" in out and not list(db.parent.glob("jobs.backup_direct_*.db"))

    s = m.resolve_board_jobs(apply=True, today=T)
    backups = list(db.parent.glob("jobs.backup_direct_*.db"))
    assert len(backups) == 1 and s["merge"]["backup"] == backups[0].name
    pre = rows_of(backups[0])
    assert {11, 12} <= set(pre)              # pre-merge rows are in the backup
    assert set(rows_of(db)) == {1, 12}
    assert "backup" in capsys.readouterr().out

    # Apply again with nothing to merge: no new backup.
    for f in backups:
        f.unlink()
    s = m.resolve_board_jobs(apply=True, verbose=False, today=T)
    assert s["merge"]["merged"] == 0 and not list(db.parent.glob("jobs.backup_direct_*.db"))


CLI_RUNNER = r"""
import json, runpy, sys
sys.path.insert(0, sys.argv[1])
import requests, time
time.sleep = lambda *a: None
routes = json.loads(sys.argv[2])
class R:
    def __init__(s, url, st, body): s.status_code, s.text, s.url = st, body, url
def fake(method, url, **kw):
    if url in routes: return R(url, 200, json.dumps(routes[url]))
    return R(url, 404, "")
requests.request = fake
class S:
    def request(self, method, url, **kw): return fake(method, url, **kw)
    cookies = {}
requests.Session = S
script = sys.argv[3]
sys.argv = [script] + sys.argv[4:]
runpy.run_path(script, run_name="__main__")
"""


def test_DA_07_cli_dry_run_default_then_apply(tmp_path):
    """`python resolve_direct.py` (no flags) is a dry run; --apply backs up first."""
    work = tmp_path / "cli"
    work.mkdir()
    shutil.copy(ROOT / "resolve_direct.py", work / "resolve_direct.py")   # DB_PATH/TARGETS_FILE -> work/
    db = work / "jobs.db"
    da07_db(db)
    routes = json.dumps({u: b for u, (_, b) in da07_routes().items()})

    def run(*flags):
        return subprocess.run([sys.executable, "-c", CLI_RUNNER, str(ROOT), routes,
                               str(work / "resolve_direct.py"), *flags],
                              capture_output=True, text=True, timeout=60, cwd=str(tmp_path))
    before = rows_of(db)
    p = run()
    assert p.returncode == 0, p.stderr
    assert rows_of(db) == before
    assert not list(work.glob("jobs.backup_direct_*.db")) and not (work / "custom_targets.json").exists()
    assert "dry run" in p.stdout and "would link" in p.stdout
    p = run("--apply")
    assert p.returncode == 0, p.stderr
    assert len(list(work.glob("jobs.backup_direct_*.db"))) == 1
    assert row(db, 1)["direct_source"] == "greenhouse" and set(rows_of(db)) == {1, 12}


def test_DA_08_dashboard_direct_apply_markup():
    html = (ROOT / "dashboard.html").read_text(encoding="utf-8")
    js = "\n".join(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S))
    for fn in ("directInfo", "directNote", "boardName"):
        assert re.search(rf"function {fn}\(", js), fn
    card = re.search(r"function jobCardHTML\(j\)\{(.*?)\n\}", js, re.S).group(1)
    assert 'class="lnk apply-direct"' in card
    assert re.search(r"Apply on \$\{[^}]+\} careers", card)
    assert re.search(r"View on \$\{[^}]+\}", card)
    assert "directNote(di)" in card
    note = re.search(r"function directNote\(di\)\{(.*?)\n\}", js, re.S).group(1)
    assert "Company posting ✓" in note and "' · also on '" in note
    # Details panel
    assert re.search(r"pvUrl\.href\s*=\s*open", js) and "const open = job.direct_url || job.url" in js
    assert re.search(r"Apply on \$\{coName\(job\.company\)\} careers", js)
    for i in ("pv-url", "pv-direct-note", "pv-url-board", "pv-board-wrap", "pv-board-desc", "pv-board-sum"):
        assert f'id="{i}"' in html, i
    wrap = re.search(r'<details[^>]*id="pv-board-wrap"[^>]*>.*?</details>', html, re.S)
    assert wrap and 'id="pv-board-desc"' in wrap.group(0)
    assert re.search(r"boardWrap\.open\s*=\s*false", js)
    # Table view and inbox: direct_url first; the table has a secondary board button.
    assert "const openUrl = j.direct_url || j.url;" in js
    assert re.search(r"tdi && tdi\.boards\.length", js)
    inbox = re.search(r"needs_review\.map\(j => `(.*?)`\)", js, re.S).group(1)
    assert "j.direct_url||j.url" in inbox
    # Phone rule for the main button
    phone = [b for b in re.findall(r"@media \(max-width:820px\)\{(.*?)\n\}", html, re.S)]
    assert any(".apply-direct" in b for b in phone)
    # Every id the page looks up exists (UI-01).
    wanted = set(re.findall(r"getElementById\(\s*['\"]([A-Za-z0-9_-]+)['\"]\s*\)", js))
    assert not sorted(wanted - set(re.findall(r'\bid="([A-Za-z0-9_-]+)"', html)))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_DA_08_dashboard_script_parses(tmp_path):
    html = (ROOT / "dashboard.html").read_text(encoding="utf-8")
    f = tmp_path / "d.js"
    f.write_text("\n".join(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)),
                 encoding="utf-8")
    p = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr


def test_DA_09_retry_after_direct_retry_days(rd):
    m, db, routes = rd
    assert m.DIRECT_RETRY_DAYS == 7
    make_db(db, [{"id": 1, "company": "Acme", "found_date": T}])
    r = routes()
    m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False)
    assert row(db, 1)["direct_checked"] == T and r.hits(gh_api("acme"))
    for d in (1, 6):
        r = routes()
        later = (TODAY + timedelta(days=d)).isoformat()
        s = m.resolve_board_jobs(apply=True, verbose=False, today=later, merge=False)
        assert s["checked"] == 0 and not r.calls, d
    r = routes()
    later = (TODAY + timedelta(days=7)).isoformat()
    s = m.resolve_board_jobs(apply=True, verbose=False, today=later, merge=False)
    assert s["checked"] == 1 and r.hits(gh_api("acme"))
    assert row(db, 1)["direct_checked"] == later


NAMES = ["Alpha", "Bravo", "Charlie", "Delta", "Echo"]


def test_DA_09_per_site_fail_cap(rd):
    m, db, routes = rd
    assert m.DIRECT_FAIL_CAP == 3
    make_db(db, [{"id": i + 1, "company": n} for i, n in enumerate(NAMES)])
    r = routes(by_host={"boards-api.greenhouse.io": 429})
    s = m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False)
    assert len(r.hits("boards-api.greenhouse.io")) == 3          # paused after 3 in a row
    assert all(not x["direct_checked"] for x in rows_of(db).values())
    assert s["retry"] == 5
    # A 404 is an answer, not a failure: no pause, every row checked.
    make_db(db.with_name("b.db"), [{"id": i + 1, "company": n} for i, n in enumerate(NAMES)])
    r = routes()
    m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False, db_path=db.with_name("b.db"))
    assert len(r.hits("boards-api.greenhouse.io")) == 5
    assert all(x["direct_checked"] == T for x in rows_of(db.with_name("b.db")).values())
    # A failing board page (LinkedIn) doesn't stop a row from being marked checked.
    make_db(db.with_name("c.db"), [{"id": 1, "company": "Foxtrot"}])
    r = routes(by_host={"www.linkedin.com": 429})
    m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False, db_path=db.with_name("c.db"))
    assert r.hits("www.linkedin.com")
    assert row(db.with_name("c.db"), 1)["direct_checked"] == T


def test_DA_09_failed_careers_lookup_not_reused_as_checked(rd):
    """DA-09: a row whose lookup depended on a failed site keeps direct_checked empty.
    Two jobs from one company; the company's careers site rate-limits."""
    m, db, routes = rd
    make_db(db, [{"id": 1, "company": "Acme", "title": "Senior Technical Program Manager"},
                 {"id": 2, "company": "Acme", "title": "Technical Program Manager, Payments"}])
    routes(by_host={"www.acme.com": 429, "acme.com": 429})
    m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False)
    checked = {jid: r["direct_checked"] for jid, r in rows_of(db).items()}
    assert checked == {1: None, 2: None}, f"marked checked although acme.com never answered: {checked}"


def test_DA_10_ship_day_reverify_old_links(rd):
    m, db, routes = rd
    make_db(db, [
        {"id": 1, "company": "Acme", "direct_url": "https://boards.greenhouse.io/acme/jobs/111"},
        {"id": 2, "company": "Beta", "direct_url": "https://boards.greenhouse.io/beta/jobs/999"},
        {"id": 3, "company": "Gamma", "direct_url": "https://gamma.example/jobs/1"},
    ])
    routes({gh_api("acme"): (200, {"jobs": [gh_job(111, "Senior Technical Program Manager")]}),
            gh_api("beta"): (200, {"jobs": [gh_job(222, "Senior Technical Program Manager",
                                                   slug="beta", company="Beta")]})})
    s = m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False)
    r = rows_of(db)
    assert r[1]["direct_source"] == "greenhouse" and "/acme/jobs/111" in r[1]["direct_url"]
    assert r[2]["direct_url"] == "https://job-boards.greenhouse.io/beta/jobs/222"
    assert r[2]["direct_source"] == "greenhouse"
    assert r[3]["direct_url"] is None and r[3]["direct_checked"] == T
    assert s["reverified"] == 1 and s["linked"] == 1 and s["discarded"] == 1


def test_DA_11_dedup_carries_direct_link(tmp_path, monkeypatch):
    import dedup
    db = tmp_path / "jobs.db"
    monkeypatch.setattr(dedup, "DB_PATH", db)
    make_db(db, [
        {"id": 1, "company": "Acme", "title": "Senior Technical Program Manager", "score": 9,
         "alt_urls": json.dumps([{"url": "https://y.example/1", "source": "builtin"}])},
        {"id": 2, "company": "Acme", "title": "Senior Technical Program Manager", "score": 3,
         "direct_url": LEVER_URL, "direct_source": "lever",
         "alt_urls": json.dumps([{"url": "https://x.example/1", "source": "indeed"}])},
        {"id": 3, "company": "Beta", "title": "Program Manager", "status": "applied",
         "status_changed_date": ago(2), "found_date": ago(3), "description": "mine", "score": 7},
        {"id": 4, "company": "Beta", "title": "Program Manager", "found_date": T,
         "direct_url": "https://jobs.ashbyhq.com/beta/1", "direct_source": "ashby", "description": "copy",
         "alt_urls": json.dumps([{"url": "https://z.example/1", "source": "dice"}])},
    ])
    before = rows_of(db)
    dedup.run_dedup(apply=True, verbose=False)
    after = rows_of(db)
    assert set(after) == {1, 3}
    assert after[1]["direct_url"] == LEVER_URL and after[1]["direct_source"] == "lever"
    assert set(alts(after[1])) == {"https://y.example/1", "https://x.example/1"}
    assert diff(before[3], after[3]) == {"direct_url", "direct_source", "alt_urls"}
    assert after[3]["direct_url"] == "https://jobs.ashbyhq.com/beta/1"
    assert alts(after[3]) == ["https://z.example/1"]


def test_DA_12_market_sources_count_alt_urls_once(monkeypatch):
    import market_agent
    jobs = [
        {"id": 1, "source": "custom:greenhouse", "url": "https://g.example/1",
         "alt_urls": json.dumps([{"url": "https://www.linkedin.com/jobs/view/1", "source": "linkedin.com"},
                                 {"url": "https://builtin.com/job/1", "source": "builtin"}])},
        {"id": 2, "source": "linkedin.com", "url": "https://www.linkedin.com/jobs/view/2",
         "status": "applied", "alt_urls": json.dumps([{"url": "https://g.example/2", "source": "custom:greenhouse"}])},
        {"id": 3, "source": "custom:greenhouse", "url": "https://g.example/2", "notes": "x",
         "alt_urls": json.dumps([{"url": "https://www.linkedin.com/jobs/view/2", "source": "linkedin.com"}])},
    ]
    out = market_agent.analyze_sources(jobs)
    assert out == {"custom:greenhouse": 2, "linkedin.com": 2, "builtin": 1}


def _audit_db(path, builtin_n, builtin_linked, linkedin_linked=12):
    rows = []
    for i in range(builtin_n):
        rows.append({"id": 100 + i, "source": "builtin", "url": f"https://builtin.com/job/{i}",
                     **({"direct_url": f"https://jobs.lever.co/a/{i}", "direct_source": "lever"}
                        if i < builtin_linked else {})})
    for i in range(12):
        rows.append({"id": 200 + i, "source": "linkedin", "url": f"https://www.linkedin.com/jobs/view/{i}",
                     **({"direct_url": f"https://jobs.ashbyhq.com/a/{i}", "direct_source": "ashby"}
                        if i < linkedin_linked else {})})
    return make_db(path, rows)


def test_DA_13_audit_direct(tmp_path, capsys):
    sys.path.insert(0, str(ROOT / "qa"))
    try:
        import audit_direct
    finally:
        sys.path.remove(str(ROOT / "qa"))
    good = _audit_db(tmp_path / "good.db", 6, 1)
    h = hashlib.sha256(good.read_bytes()).hexdigest()
    assert audit_direct.audit(str(good), verbose=True, sample=10, seed=1) == []
    out = capsys.readouterr().out
    assert hashlib.sha256(good.read_bytes()).hexdigest() == h
    sample = [l for l in out.splitlines() if l.count(" | ") == 2]
    assert 1 <= len(sample) <= 10
    assert all("http" in l for l in sample)

    bad = _audit_db(tmp_path / "bad.db", 5, 0)
    fails = audit_direct.audit(str(bad), verbose=False)
    assert len(fails) == 1 and fails[0].startswith("A-01") and "builtin" in fails[0] and " 5 " in fails[0]
    four = _audit_db(tmp_path / "four.db", 4, 0)
    assert audit_direct.audit(str(four), verbose=False) == []

    old = tmp_path / "old.db"
    con = sqlite3.connect(str(old))
    con.execute(f"CREATE TABLE jobs ({COLUMNS})")
    con.commit()
    con.close()
    fails = audit_direct.audit(str(old), verbose=False)
    assert len(fails) == 1 and fails[0].startswith("A-00")


NEW_COLS = ("direct_url", "direct_source", "direct_checked", "alt_urls", "board_description",
            "board_posted_date", "board_salary_raw", "score_stale")


def test_DA_14_ensure_columns_settings_and_missing_targets(rd, tmp_path):
    import lifecycle
    from conftest import create_jobs_db
    old = create_jobs_db(tmp_path / "old.db", [{"id": 1}])
    con = sqlite3.connect(str(old))
    lifecycle.ensure_columns(con)
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    assert set(NEW_COLS) <= cols
    con.row_factory = sqlite3.Row
    r = dict(con.execute("SELECT * FROM jobs WHERE id=1").fetchone())
    assert all(r[c] is None for c in NEW_COLS)
    schema = con.execute("SELECT sql FROM sqlite_master WHERE name='jobs'").fetchone()[0]
    snap = [tuple(x) for x in con.execute("SELECT * FROM jobs")]
    lifecycle.ensure_columns(con)
    assert con.execute("SELECT sql FROM sqlite_master WHERE name='jobs'").fetchone()[0] == schema
    assert [tuple(x) for x in con.execute("SELECT * FROM jobs")] == snap
    con.close()

    # custom_targets.json missing: the resolver runs; a guessed slug that verifies
    # is saved to a new file only on apply.
    m, db, routes = rd
    make_db(db, [{"id": 1, "company": "Acme"}])
    routes({gh_api("acme"): (200, {"jobs": [gh_job(5, "Senior Technical Program Manager")]})})
    m.resolve_board_jobs(verbose=False, today=T)
    assert not m.TARGETS_FILE.exists()
    m.resolve_board_jobs(apply=True, verbose=False, today=T)
    t = json.loads(m.TARGETS_FILE.read_text())
    assert [v["name"] for v in t.values()] == ["Acme"]
    assert list(t.values())[0]["platform"] == "greenhouse"
    # Existing entries are never changed.
    existing = {"acme": {"name": "Acme", "career_url": "https://acme.example/jobs", "platform": "generic"},
                "zeta": {"name": "Zeta", "career_url": "https://zeta.example", "platform": "generic"}}
    m.TARGETS_FILE.write_text(json.dumps(existing))
    added = m.save_new_targets({"acme": {"name": "Acme", "career_url": "https://boards.greenhouse.io/acme",
                                         "platform": "greenhouse"},
                                "new": {"name": "Newco", "career_url": "https://jobs.lever.co/newco",
                                        "platform": "lever"}}, verbose=False)
    t = json.loads(m.TARGETS_FILE.read_text())
    assert added == 1 and t["acme"] == existing["acme"] and t["zeta"] == existing["zeta"]
    assert t["newco"]["career_url"] == "https://jobs.lever.co/newco"


def _profile_values(tmp_path, job_search):
    import yaml
    data = yaml.safe_load((ROOT / "profile.yml.example").read_text(encoding="utf-8")) or {}
    js = dict(data.get("job_search") or {})
    js.pop("direct_retry_days", None)
    js.pop("direct_fail_cap", None)
    js.update(job_search)
    data["job_search"] = js
    p = tmp_path / f"profile_{len(job_search)}.yml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); import profile; "
            "print(profile.DIRECT_RETRY_DAYS, profile.DIRECT_FAIL_CAP)")
    env = {**os.environ, "PROFILE_PATH": str(p)}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                         cwd=str(tmp_path), timeout=60)
    assert out.returncode == 0, out.stderr
    return out.stdout.split()


def test_DA_14_profile_settings_default_to_7_and_3(tmp_path):
    assert _profile_values(tmp_path, {}) == ["7", "3"]
    assert _profile_values(tmp_path, {"direct_retry_days": 14, "direct_fail_cap": 5}) == ["14", "5"]


def test_DA_15_pipeline_step_and_row_query(rd):
    src = (ROOT / "run_full_pipeline.py").read_text(encoding="utf-8")
    step = src.split("Step 6.6", 1)[1].split("Step 6.7", 1)[0]
    assert re.search(r"resolve_board_jobs\([^)]*apply=True", step)

    m, db, routes = rd
    rows, i = [], 0
    expect = set()
    for src_name in ("linkedin", "builtin", "builtinboston.com", "indeed", "dice", "custom:greenhouse"):
        for tier, extra in (("act", {}), ("kept", {"status": "applied", "status_changed_date": ago(1)}),
                            ("arch", {"found_date": ago(60), "posted_date": ago(60)})):
            i += 1
            name = "Co" + re.sub(r"[^a-z]", "", src_name) + tier
            rows.append({"id": i, "company": name.capitalize(), "source": src_name,
                         "url": f"https://board.example/{i}", **extra})
            if tier in ("act", "kept") and not src_name.startswith("custom:"):
                expect.add(name.lower())
    make_db(db, rows)
    r = routes()
    m.resolve_board_jobs(verbose=False, today=T, merge=False)
    looked = {re.search(r"boards/([a-z]+)/jobs", u).group(1) for u in r.hits("boards-api.greenhouse.io")}
    assert looked == expect


# ── Spot check 2026-11-28: precision fixes (DA-16 to DA-20) ─────────────────

def wd_routes(tenant, site, path, title):
    """A Workday tenant whose search and detail answer with one job."""
    base = f"https://{tenant}.wd1.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}/jobs"
    return {
        api: (200, {"jobPostings": [{"title": title, "externalPath": path, "locationsText": "Remote"}]}),
        f"{base}/wday/cxs/{tenant}/{site}{path}": (200, {"jobPostingInfo": {
            "title": title, "externalUrl": f"{base}/{site}{path}", "jobDescription": f"<p>{LONG}</p>",
            "location": "Remote", "startDate": T}}),
    }


DOCKER_BOARD = "https://www.builtinboston.com/job/senior-operations-engineering-program-manager/11431473"


def docker_like_routes(company_slug):
    """A BuiltIn job filed under one company whose page links another company's
    profile (CyrusOne), whose site embeds CyrusOne's Workday."""
    title = "Senior Operations Engineering Program Manager"
    return {
        DOCKER_BOARD: (200, f'<html><h1>{title}</h1><a href="/company/{company_slug}">CyrusOne</a></html>'),
        f"https://www.builtinboston.com/company/{company_slug}":
            (200, '<html><a class="company-website" href="https://www.cyrusone.com">Website</a></html>'),
        "https://www.cyrusone.com/careers":
            (200, '<html><title>CyrusOne careers</title>'
                  '<a href="https://cyrusone.wd1.myworkdayjobs.com/CyrusOneCareerPortal">Open roles</a></html>'),
        **wd_routes("cyrusone", "CyrusOneCareerPortal", "/job/Remote/Senior-Operations_R0008157", title),
    }


def test_DA_16_company_check_on_every_path(rd):
    m, db, routes = rd
    wd = "https://cyrusone.wd1.myworkdayjobs.com/CyrusOneCareerPortal/job/Remote/X_R0008157"
    assert not m._url_matches_company(wd, "Docker, Inc")
    assert not m._url_matches_company("https://www.cyrusone.com/careers", "Docker, Inc")
    assert m._url_matches_company(wd, "CyrusOne")
    assert m._url_matches_company("https://docker.wd1.myworkdayjobs.com/Ext", "Docker, Inc")
    assert m._url_matches_company("https://www.docker.com/careers", "Docker, Inc")
    assert m._url_matches_company("https://jobs.ashbyhq.com/andurilindustries", "Anduril Industries")
    assert m._url_matches_company("https://jobs.ashbyhq.com/komodo", "Komodo Health")
    assert m._url_matches_company("https://boards.greenhouse.io/caredxinc", "CareDx, Inc.")
    assert not m._url_matches_company("https://boards.greenhouse.io/opploans", "OppFi")
    assert not m._url_matches_company("https://jobs.ashbyhq.com/ab", "Abacus")

    # Docker's BuiltIn job really links CyrusOne's site and Workday: rejected,
    # and no careers target is queued for Docker.
    make_db(db, [{"id": 1, "company": "Docker, Inc", "source": "builtinboston.com", "url": DOCKER_BOARD,
                  "title": "Senior Operations Engineering Program Manager"}])
    routes(docker_like_routes("cyrusone"))
    s = m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False)
    r = row(db, 1)
    assert not r["direct_url"] and r["direct_checked"] == T
    assert s["linked"] == 0 and s["targets_added"] == 0
    assert not (db.parent / "custom_targets.json").exists()

    # The same pages for a row filed under CyrusOne link (the fixture is live).
    make_db(db.with_name("b.db"), [{"id": 1, "company": "CyrusOne", "source": "builtinboston.com",
                                    "url": DOCKER_BOARD,
                                    "title": "Senior Operations Engineering Program Manager"}])
    m._RUN = m._RunState()
    routes(docker_like_routes("cyrusone"))
    m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False, db_path=db.with_name("b.db"))
    assert "cyrusone.wd1.myworkdayjobs.com" in (row(db.with_name("b.db"), 1)["direct_url"] or "")

    # An ATS linked from the company's own domain is trusted whatever its slug.
    make_db(db.with_name("c.db"), [{"id": 1, "company": "OppFi", "title": "Product Manager"}])
    m._RUN = m._RunState()
    routes({"https://www.oppfi.com/careers":
            (200, '<html><title>OppFi careers</title><a href="https://boards.greenhouse.io/opploans">Jobs</a></html>'),
            gh_api("opploans"): (200, {"jobs": [gh_job(7, "Product Manager", slug="opploans", company="OppFi")]})})
    m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False, db_path=db.with_name("c.db"))
    assert row(db.with_name("c.db"), 1)["direct_url"] == "https://job-boards.greenhouse.io/opploans/jobs/7"


def test_DA_17_stricter_titles(rd):
    m, db, routes = rd
    tm = m._title_matches
    assert not tm("Technical Project Manager, VP", "Artificial Intelligence / Machine Learning, VP")
    assert not tm("Technical Project Manager, VP", "Senior Technical Project Manager, VP")
    assert not tm("Product Manager II", "Product Manager III")
    assert not tm("Product Manager", "Principal Product Manager")
    assert not tm("Sr Technical Program Manager, Battlespace", "Senior Technical Program Manager")
    assert not tm("Senior Technical Program Manager", "Senior Technical Program Manager, Payments")
    assert not tm("Senior Technical Program Manager, Cloud Infrastructure Platform",
                  "Senior Technical Program Manager, Cloud")          # Jaccard 5/7 < 0.8
    assert tm("Sr Technical Project Manager", "Senior Technical Project Manager")
    assert tm("Technical Project Manager, Vice President", "Technical Project Manager, VP")
    assert tm("Product Manager 2", "Product Manager II")
    assert tm("Senior Technical Program Manager", "Senior Technical Program Manager (R6371)")
    assert tm("Technical Project Manager , VP", "Technical Project Manager, VP")    # exact normalized

    make_db(db, [{"id": 1, "company": "State Street", "title": "Technical Project Manager , VP"}])
    routes({gh_api("statestreet"): (200, {"jobs": [
        gh_job(1, "Artificial Intelligence / Machine Learning, VP", slug="statestreet", company="State Street"),
        gh_job(2, "Senior Technical Project Manager, VP", slug="statestreet", company="State Street")]})})
    m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False)
    assert not row(db, 1)["direct_url"]


def test_DA_18_one_posting_per_board_job(rd):
    m, db, routes = rd
    make_db(db, [
        {"id": 1, "title": "Technical Program Manager, Platform"},
        {"id": 2, "title": "Technical Program Manager, Platform Engineering"},
        # 3 and 4: the same job on two boards (dedup rules): both keep the link.
        {"id": 3, "title": "Senior Technical Program Manager", "source": "linkedin"},
        {"id": 4, "title": "Sr. Technical Program Manager", "source": "builtinboston.com",
         "url": "https://www.builtinboston.com/job/x/4"},
    ])
    routes({gh_api("acme"): (200, {"jobs": [gh_job(22, "Technical Program Manager, Platform Engineering"),
                                            gh_job(33, "Senior Technical Program Manager")]})})
    s = m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False)
    got = {jid: r["direct_url"] for jid, r in rows_of(db).items()}
    assert got[1] is None and row(db, 1)["direct_checked"] == T
    assert got[2] == "https://job-boards.greenhouse.io/acme/jobs/22"
    assert got[3] == got[4] == "https://job-boards.greenhouse.io/acme/jobs/33"
    assert s["contested"] == 1 and s["linked"] == 3

    # A posting already held by a verified board row with the exact title is not
    # handed to a looser title in a later run.
    make_db(db.with_name("b.db"), [
        {"id": 1, "title": "Technical Program Manager, Platform Engineering",
         "direct_url": "https://job-boards.greenhouse.io/acme/jobs/22", "direct_source": "greenhouse",
         "direct_checked": T},
        {"id": 2, "title": "Technical Program Manager, Platform"},
    ])
    m._RUN = m._RunState()
    routes({gh_api("acme"): (200, {"jobs": [gh_job(22, "Technical Program Manager, Platform Engineering")]})})
    m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False, db_path=db.with_name("b.db"))
    assert not row(db.with_name("b.db"), 2)["direct_url"]
    assert row(db.with_name("b.db"), 1)["direct_url"] == "https://job-boards.greenhouse.io/acme/jobs/22"


def test_DA_19_careers_page_match_is_a_job_detail_url(rd):
    m, db, routes = rd
    d = m.is_job_detail_url
    assert not d("https://kensho.com/careers")
    assert not d("https://kensho.com/careers/", "https://kensho.com/careers")
    assert not d("https://kensho.com/careers", "https://kensho.com/careers")
    assert not d("https://kensho.com/jobs")
    assert not d("https://kensho.com/")
    assert not d("https://kensho.com/careers/open-positions")
    assert d("https://kensho.com/careers/jobs/4321")
    assert d("https://kensho.com/careers?gh_jid=4321")
    assert d("https://kensho.com/careers/product-manager-new-york")
    assert d("https://acme.com/jobs/5f0e6a52-1c0d-4d2b-9a2f-0b7e7a1c2d3e")

    (db.parent / "custom_targets.json").write_text(json.dumps({"kensho": {
        "name": "Kensho Technologies", "career_url": "https://kensho.com/careers", "platform": "generic"}}),
        encoding="utf-8")
    listing = ('<html><a href="#product-manager">Product Manager</a>'
               '<a href="/careers">Product Manager</a></html>')
    make_db(db, [{"id": 1, "company": "Kensho Technologies", "title": "Product Manager"}])
    routes({"https://kensho.com/careers": (200, listing)})
    m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False)
    assert not row(db, 1)["direct_url"]

    # A real job page on the same site links.
    m._RUN = m._RunState()
    make_db(db.with_name("b.db"), [{"id": 1, "company": "Kensho Technologies", "title": "Product Manager"}])
    routes({"https://kensho.com/careers": (200, listing + '<a href="/careers/jobs/4321">Product Manager</a>'),
            "https://kensho.com/careers/jobs/4321": (200, f"<html><h1>Product Manager</h1><p>{LONG}</p></html>")})
    m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False, db_path=db.with_name("b.db"))
    assert row(db.with_name("b.db"), 1)["direct_url"] == "https://kensho.com/careers/jobs/4321"


def test_DA_20_careers_target_names(rd):
    m, db, routes = rd
    c = m.clean_company_name
    assert c("Clutch Withclutchcom") == "Clutch"
    assert c("Summit Summithqcom") == "Summit"
    assert c("Docker, Inc") == "Docker"
    assert c("CareDx, Inc.") == "CareDx"
    assert c("Acme Robotics LLC") == "Acme Robotics"
    assert c("Formation Bio") == "Formation Bio"
    assert c("Withings") == "Withings"
    v = m.valid_target_name
    assert not v("") and not v("Inc") and not v("Inc.") and not v("LLC") and not v("AB")
    assert v("Acme") and v("IBM")

    added = m.save_new_targets({
        "a": {"name": "Inc", "career_url": "https://boards.greenhouse.io/inc", "platform": "greenhouse"},
        "b": {"name": "", "career_url": "https://jobs.ashbyhq.com/x", "platform": "ashby"},
        "c": {"name": "Clutch Withclutchcom", "career_url": "https://jobs.ashbyhq.com/clutch",
              "platform": "ashby"}}, verbose=False)
    saved = json.loads((db.parent / "custom_targets.json").read_text(encoding="utf-8"))
    assert added == 1 and [t["name"] for t in saved.values()] == ["Clutch"]

    # End to end: the board's squashed name still finds the company's board,
    # and the target is saved under the clean name.
    (db.parent / "custom_targets.json").unlink()
    m._RUN = m._RunState()
    make_db(db, [{"id": 1, "company": "Summit Summithqcom", "title": "Technical Project Manager"}])
    routes({gh_api("summit"): (200, {"jobs": [gh_job(5, "Technical Project Manager", slug="summit",
                                                     company="Summit")]})})
    s = m.resolve_board_jobs(apply=True, verbose=False, today=T, merge=False)
    assert row(db, 1)["direct_url"] == "https://job-boards.greenhouse.io/summit/jobs/5"
    saved = json.loads((db.parent / "custom_targets.json").read_text(encoding="utf-8"))
    assert s["targets_added"] == 1 and [t["name"] for t in saved.values()] == ["Summit"]
