"""
Posting dates (qa/test_cases.md, section "Posting dates", PD-01..PD-12).

On 2026-11-27 every job in the real jobs.db had an empty posted_date: the
scrapers dropped it, and Amazon's was cut to 10 characters so the lifecycle
migration blanked it. These cases cover the page-level date extraction, the
truncated/relative forms, the Step 6.9 fetch, the insert paths, the restore
script, the live-data audit and the lossless migration.

No network: describe.fetch_page is monkeypatched, every DB is under tmp_path.
"""
import importlib
import json
import sqlite3
import sys
import types
from datetime import date, timedelta
from pathlib import Path

import pytest

from conftest import create_jobs_db, fetch_job

ROOT = Path(__file__).resolve().parents[1]

EXTRA_COLUMNS = [
    ("notes", "TEXT"), ("status_changed_date", "TEXT"), ("rejected_stage", "TEXT"),
    ("last_seen", "TEXT"), ("reposted_from", "INTEGER"), ("repost_count", "INTEGER DEFAULT 0"),
    ("work_type", "TEXT"), ("level", "TEXT"), ("team", "TEXT"), ("posted_date", "TEXT"),
    ("job_id", "TEXT"), ("direct_url", "TEXT"), ("date_checked", "TEXT"),
    # Apply direct columns (lifecycle.ensure_columns, docs/specs/direct_apply.md)
    ("direct_source", "TEXT"), ("direct_checked", "TEXT"), ("alt_urls", "TEXT"),
    ("board_description", "TEXT"), ("board_posted_date", "TEXT"),
    ("board_salary_raw", "TEXT"), ("score_stale", "INTEGER"),
    # BuiltIn company check (describe.verify_board_companies)
    ("company_checked", "TEXT"), ("board_company", "TEXT"),
]


def ago(days):
    return (date.today() - timedelta(days=days)).isoformat()


TODAY = ago(0)


@pytest.fixture(autouse=True)
def default_thresholds(monkeypatch):
    """ACTIVE_DAYS=30, ARCHIVE_DAYS=360, FRESH_HOURS=48, whatever profile.yml says."""
    import lifecycle
    monkeypatch.setattr(lifecycle, "ACTIVE_DAYS", 30)
    monkeypatch.setattr(lifecycle, "ARCHIVE_DAYS", 360)
    monkeypatch.setattr(lifecycle, "FRESH_HOURS", 48)


def make_db(path, rows=(), unique_url=False, extra=EXTRA_COLUMNS):
    """jobs table with the lifecycle and date columns. Each row's `age` (days)
    sets found_date and last_seen."""
    create_jobs_db(path)
    con = sqlite3.connect(str(path))
    for name, decl in extra:
        con.execute(f"ALTER TABLE jobs ADD COLUMN {name} {decl}")
    if unique_url:
        con.execute("CREATE UNIQUE INDEX idx_jobs_url ON jobs(url)")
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


def dump(path):
    con = sqlite3.connect(str(path))
    rows = con.execute("SELECT * FROM jobs ORDER BY id").fetchall()
    schema = con.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall()
    con.close()
    return rows, schema


def col(path, name):
    con = sqlite3.connect(str(path))
    out = dict(con.execute(f"SELECT id, {name} FROM jobs"))
    con.close()
    return out


def _import(name):
    try:
        return importlib.import_module(name)
    except BaseException as e:  # linkedin_scraper calls sys.exit on ImportError
        pytest.skip(f"{name} can't be imported here (needs Playwright/other deps): "
                    f"{type(e).__name__}: {e}")


# ── HTML fixtures ─────────────────────────────────────────────────────────────

LINKEDIN_GUEST_PAGE = """<!DOCTYPE html><html><head>
<title>Staff Technical Program Manager - Suno - LinkedIn</title>
<script type="application/ld+json">
{"@context":"http://schema.org","@type":"JobPosting","title":"Staff Technical Program Manager",
 "hiringOrganization":{"@type":"Organization","name":"Suno"},
 "datePosted":"2026-11-20T15:04:11.000Z","validThrough":"2026-12-20T15:04:11.000Z",
 "employmentType":"FULL_TIME","jobLocation":{"@type":"Place","address":{"addressLocality":"Boston"}}}
</script></head><body>
<h1 class="top-card-layout__title">Staff Technical Program Manager</h1>
<span class="posted-time-ago__text topcard__flavor--metadata">1 day ago</span>
<time datetime="2026-11-26">footer</time>
<div class="description__text">Lead programs across teams.</div>
</body></html>"""

BUILTIN_PAGE = """<!DOCTYPE html><html><head><title>Senior TPM | Acme | Built In Boston</title>
<script>window.dataLayer = [{"page":"job"}];</script></head><body>
<h1>Senior Technical Program Manager</h1>
<div class="d-flex"><span>Boston, MA</span>
<span class="font-barlow text-gray-03">Posted 7 Days Ago</span></div>
<div class="job-description">Drive delivery of the platform roadmap.</div>
</body></html>"""

TIME_TAG_PAGE = """<html><body><h1>TPM</h1>
<p>Listed <time datetime="2026-11-18T09:00:00-05:00">Nov 18</time></p></body></html>"""

ITEMPROP_CONTENT_PAGE = """<html><body><div itemscope itemtype="http://schema.org/JobPosting">
<meta itemprop="datePosted" content="2026-11-19"><h1 itemprop="title">TPM</h1></div></body></html>"""

ITEMPROP_REVERSED_PAGE = """<html><body>
<span content="2026-11-17" itemprop="datePosted">Nov 17</span></body></html>"""

NO_DATE_PAGE = """<html><head><script type="application/ld+json">
{"@type":"JobPosting","title":"TPM"}</script></head><body>
<h1>Technical Program Manager</h1><p>We work 40 hours/week, 3 days in office.</p>
<p>Posted by the recruiting team.</p></body></html>"""


def jsonld_page(date_posted, body="Lead programs across teams. " * 10):
    return (f'<html><head><script type="application/ld+json">'
            f'{json.dumps({"@type": "JobPosting", "datePosted": date_posted})}</script></head>'
            f'<body><main><h1>TPM</h1><p>{body}</p></main></body></html>')


# ── PD-01 .. PD-03: extract_posted_date ───────────────────────────────────────

def test_PD_01_linkedin_guest_jsonld_wins_over_other_hints():
    import describe
    assert describe.extract_posted_date(LINKEDIN_GUEST_PAGE, "2026-11-27") == "2026-11-20"
    # A block that is not strict JSON still yields datePosted via the regex fallback.
    broken = ('<script type="application/ld+json">{"@type":"JobPosting", "datePosted": "2026-11-21",}'
              '</script>')
    assert describe.extract_posted_date(broken, "2026-11-27") == "2026-11-21"
    # datePosted nested in an @graph list.
    graph = ('<script type="application/ld+json">{"@graph":[{"@type":"WebPage"},'
             '{"@type":"JobPosting","datePosted":"2026-11-22"}]}</script>')
    assert describe.extract_posted_date(graph, "2026-11-27") == "2026-11-22"


@pytest.mark.parametrize("text,want", [
    ("Posted 7 Days Ago", "2026-11-20"),          # the user's BuiltIn Boston example
    ("Posted on Nov 20, 2026", "2026-11-20"),
    ("Reposted 2 weeks ago", "2026-11-13"),
    ("Posted a week ago", "2026-11-20"),
    ("Posted Today", "2026-11-27"),
    ("Posted Yesterday", "2026-11-26"),
    ("Posted: 11/20/2026", "2026-11-20"),
])
def test_PD_02_visible_posted_text(text, want):
    import describe
    if text == "Posted 7 Days Ago":
        assert describe.extract_posted_date(BUILTIN_PAGE, "2026-11-27") == want
    page = f"<html><body><h1>TPM</h1><span>{text}</span><p>About the role</p></body></html>"
    assert describe.extract_posted_date(page, "2026-11-27") == want


def test_PD_03_time_itemprop_linkedin_class_and_no_date():
    import describe
    ref = "2026-11-27"
    assert describe.extract_posted_date(TIME_TAG_PAGE, ref) == "2026-11-18"
    assert describe.extract_posted_date(ITEMPROP_CONTENT_PAGE, ref) == "2026-11-19"
    assert describe.extract_posted_date(ITEMPROP_REVERSED_PAGE, ref) == "2026-11-17"
    li = '<div><span class="posted-time-ago__text">3 days ago</span></div>'
    assert describe.extract_posted_date(li, ref) == "2026-11-24"
    # itemprop beats a later <time> tag.
    assert describe.extract_posted_date(ITEMPROP_CONTENT_PAGE + TIME_TAG_PAGE, ref) == "2026-11-19"
    # No date anywhere: "40 hours/week", "3 days in office", "Posted by" are not dates.
    assert describe.extract_posted_date(NO_DATE_PAGE, ref) == ""
    assert describe.extract_posted_date("", ref) == ""
    assert describe.extract_posted_date(None, ref) == ""


# ── PD-04: normalize_date, truncated Amazon values and "a week ago" ──────────

PD04_CASES = [
    # Amazon rows cut at 10 characters: year inferred, on or before ref.
    ("August 31,", "2026-11-27", "2026-08-31"),
    ("June 17, 2", "2026-11-27", "2026-06-17"),
    ("Nov 20, 20", "2026-11-27", "2026-11-20"),
    ("May 5, 202", "2026-11-27", "2026-05-05"),
    ("December 1", "2026-11-27", "2025-12-01"),     # Dec 1 2026 is after ref
    ("November 27,", "2026-11-27", "2026-11-27"),   # equal to ref is allowed
    ("December 15,", "2027-01-05", "2026-12-15"),   # found in January
    ("Posted on Nov 20, 2026", "2026-11-27", "2026-11-20"),
    ("November 20, 2026", "2026-11-27", "2026-11-20"),   # full value (scraper.py no longer cuts it)
    # Relative forms with a/an/one.
    ("a week ago", "2026-11-27", "2026-11-20"),
    ("an hour ago", "2026-11-27", "2026-11-27"),
    ("a day ago", "2026-11-27", "2026-11-26"),
    ("a month ago", "2026-11-27", "2026-10-28"),
    ("one week ago", "2026-11-27", "2026-11-20"),
    ("Reposted 2 weeks ago", "2026-11-27", "2026-11-13"),
    ("Reposted a week ago", "2026-11-27", "2026-11-20"),
    ("Posted 7 Days Ago", "2026-11-27", "2026-11-20"),
    # Still junk.
    ("a few weeks", "2026-11-27", ""),
    ("June", "2026-11-27", ""),
]


@pytest.mark.parametrize("raw,ref,want", PD04_CASES, ids=[repr(c[0]) for c in PD04_CASES])
def test_PD_04_normalize_truncated_and_a_week_ago(raw, ref, want):
    import lifecycle
    assert lifecycle.normalize_date(raw, ref) == want


@pytest.mark.parametrize("raw,ref,want", [
    ("February 29,", "2028-03-05", "2028-02-29"),   # leap day, year cut off
    ("Feb 29, 2", "2028-03-05", "2028-02-29"),
    ("February 29,", "2026-11-27", "2024-02-29"),   # latest Feb 29 on or before ref
], ids=["Feb29-2028", "Feb29-short", "Feb29-prior-leap-year"])
def test_PD_04_normalize_truncated_leap_day(raw, ref, want):
    import lifecycle
    assert lifecycle.normalize_date(raw, ref) == want


def test_PD_04_normalize_a_minute_ago():
    # describe.extract_posted_date's visible-text regex accepts "a minute ago";
    # normalize_date must read it too.
    import lifecycle
    assert lifecycle.normalize_date("a minute ago", "2026-11-27") == "2026-11-27"
    assert lifecycle.normalize_date("Posted a minute ago", "2026-11-27") == "2026-11-27"


# ── PD-05 .. PD-07: fetch_posted_dates ────────────────────────────────────────

@pytest.fixture
def describe_env(tmp_path, monkeypatch):
    import describe
    db = tmp_path / "jobs.db"
    monkeypatch.setattr(describe, "DB_PATH", db)
    monkeypatch.setattr(describe.time, "sleep", lambda s: None)
    pages, fetched = {}, []

    def fake_fetch_page(url, source="", browser=None):
        fetched.append(url)
        return pages.get(url)
    monkeypatch.setattr(describe, "fetch_page", fake_fetch_page)
    return describe, db, pages, fetched


def U(i):
    return f"https://example.invalid/job/{i}"


def test_PD_05_fetch_posted_dates_active_new_only_once_a_day(describe_env):
    describe, db, pages, fetched = describe_env
    make_db(db, [
        {"id": 1, "age": 2, "description": "Existing description."},           # active new
        {"id": 2, "age": 60, "description": None},                               # archived
        {"id": 3, "age": 1, "status": "applied", "description": None},          # kept (status)
        {"id": 4, "age": 1, "notes": "call recruiter", "description": None},    # kept (notes)
        {"id": 5, "age": 1, "posted_date": ago(3), "description": "x"},          # already has ISO date
        {"id": 6, "age": 1, "description": "Existing description."},            # page shows no date
        {"id": 7, "age": 1, "description": None},                                # empty description
        {"id": 8, "age": 1, "date_checked": TODAY, "description": None},         # checked today
        {"id": 9, "age": 1, "posted_date": "Recently", "description": "x"},      # non-ISO: retried
        {"id": 10, "age": 1, "status": "expired", "description": None},          # expired: archive
    ])
    for i in range(1, 11):
        pages[U(i)] = jsonld_page(ago(5))
    pages[U(6)] = NO_DATE_PAGE
    before = {i: fetch_job(db, i) for i in (2, 3, 4, 5, 8, 10)}

    got = describe.fetch_posted_dates(verbose=False)
    assert sorted(fetched) == sorted([U(1), U(6), U(7), U(9)])
    assert got == 3
    posted, checked = col(db, "posted_date"), col(db, "date_checked")
    assert posted[1] == posted[7] == posted[9] == ago(5)
    assert not posted[6] and checked[6] == TODAY        # checked, nothing found
    assert all(checked[i] == TODAY for i in (1, 6, 7, 9))
    # Archived, Kept, already-dated and already-checked rows are untouched.
    for i, row in before.items():
        assert fetch_job(db, i) == row, i
    # Empty description filled from the same page; a stored one is kept.
    desc = col(db, "description")
    assert "Lead programs across teams" in (desc[7] or "")
    assert desc[1] == desc[6] == "Existing description."

    # Same day again: nothing is re-checked.
    fetched.clear()
    assert describe.fetch_posted_dates(verbose=False) == 0
    assert fetched == []
    # Next day: the jobs still without a date are retried (6 found none
    # yesterday; 8 was marked checked before this run and its page has one).
    assert describe.fetch_posted_dates(verbose=False, today=ago(-1)) == 1
    assert sorted(fetched) == [U(6), U(8)]
    assert col(db, "posted_date")[8] == ago(5) and col(db, "date_checked")[6] == ago(-1)


def test_PD_05_fetch_failure_is_retried_and_ids_filter(describe_env):
    """A page that didn't load isn't marked checked, so the next run retries it."""
    describe, db, pages, fetched = describe_env
    make_db(db, [{"id": 1, "age": 1}, {"id": 2, "age": 1}, {"id": 3, "age": 1}])
    pages[U(2)] = jsonld_page(ago(4))         # U(1) is missing: fetch_page returns None
    assert describe.fetch_posted_dates(verbose=False, ids=[1, 2]) == 1
    assert sorted(fetched) == [U(1), U(2)]
    checked, posted = col(db, "date_checked"), col(db, "posted_date")
    assert checked[1] is None and checked[2] == TODAY and checked[3] is None
    assert posted[2] == ago(4) and not posted[1] and not posted[3]


def test_PD_06_relative_page_text_resolves_against_the_day_it_is_read(describe_env):
    """the user's example: a BuiltIn page read on 2026-11-27 that says "Posted 7 Days
    Ago" was posted on 2026-11-20, however long ago the job was first found."""
    describe, db, pages, fetched = describe_env
    make_db(db, [{"id": 1, "age": 0}, {"id": 2, "age": 3}])
    pages[U(1)] = pages[U(2)] = BUILTIN_PAGE
    describe.fetch_posted_dates(verbose=False)
    posted = col(db, "posted_date")
    assert posted[1] == ago(7)
    assert posted[2] == ago(7), (
        f"found {ago(3)}, page read {TODAY} says 'Posted 7 Days Ago': want {ago(7)}, got {posted[2]}")


def test_PD_07_fetched_posted_date_gives_date_basis_posted(describe_env, monkeypatch):
    describe, db, pages, fetched = describe_env
    import lifecycle
    import server
    monkeypatch.setattr(server, "DB_PATH", db)
    # Found today on a board never scraped before: basis "unknown" until checked.
    make_db(db, [{"id": 1, "age": 0, "source": "builtin.com"},
                 {"id": 2, "age": 0, "source": "builtin.com"}])
    con = sqlite3.connect(str(db))
    lifecycle.ensure_columns(con)
    scrapes = lifecycle.recent_scrapes(con)
    con.close()
    assert lifecycle.freshness(fetch_job(db, 1), scrapes)["date_basis"] == "unknown"

    pages[U(1)] = jsonld_page(ago(1))
    pages[U(2)] = BUILTIN_PAGE
    describe.fetch_posted_dates(verbose=False)
    f1 = lifecycle.freshness(fetch_job(db, 1), scrapes)
    f2 = lifecycle.freshness(fetch_job(db, 2), scrapes)
    assert f1 == {"age_days": 1, "fresh": True, "date_basis": "posted"}
    assert f2 == {"age_days": 7, "fresh": False, "date_basis": "posted"}

    rows = {r["id"]: r for r in server.app.test_client().get("/api/jobs").get_json()}
    assert rows[1]["date_basis"] == "posted" and rows[1]["fresh"] is True
    assert rows[1]["posted_on"] == ago(1) and rows[1]["date_checked"] == TODAY
    assert rows[2]["date_basis"] == "posted" and rows[2]["age_days"] == 7


# ── PD-08: job_boards.upsert_job ──────────────────────────────────────────────

SLUG = "https://www.linkedin.com/jobs/view/staff-tpm-at-suno-4470504346"
PLAIN = "https://www.linkedin.com/jobs/view/4470504346/"


def _upsert(mod, db, url, posted=""):
    con = sqlite3.connect(str(db))
    try:
        return mod.upsert_job(con, "Staff TPM", "Suno", "Boston, MA", url, "", None, None,
                              "linkedin", posted_date=posted)
    finally:
        con.close()


@pytest.mark.parametrize("stored,incoming", [
    (PLAIN, SLUG),
    (SLUG, PLAIN),
    (SLUG + "/", PLAIN),
    (PLAIN, SLUG + "?trk=public_jobs_topcard-title&refId=abc"),
], ids=["plain-then-slug", "slug-then-plain", "slug-slash-then-plain", "plain-then-slug-tracking"])
def test_PD_08_upsert_job_linkedin_id_dedup(stored, incoming, tmp_path, monkeypatch):
    mod = _import("job_boards")
    db = make_db(tmp_path / "jobs.db", [{"id": 1, "age": 5, "url": stored}], unique_url=True)
    monkeypatch.setattr(mod, "DB_PATH", str(db) if isinstance(mod.DB_PATH, str) else db)
    assert _upsert(mod, db, incoming) is False
    assert sorted(col(db, "url")) == [1]
    assert fetch_job(db, 1)["last_seen"] == TODAY
    # A different LinkedIn id is a different job.
    assert _upsert(mod, db, "https://www.linkedin.com/jobs/view/4470504347/") is True
    assert len(col(db, "url")) == 2


def test_PD_08_upsert_job_inserts_normalized_posted_date(tmp_path, monkeypatch):
    mod = _import("job_boards")
    db = make_db(tmp_path / "jobs.db", unique_url=True)
    monkeypatch.setattr(mod, "DB_PATH", str(db) if isinstance(mod.DB_PATH, str) else db)
    assert _upsert(mod, db, "https://www.linkedin.com/jobs/view/1000001/", "2026-11-20T10:00:00Z")
    assert _upsert(mod, db, "https://www.linkedin.com/jobs/view/1000002/", "1 week ago")
    assert _upsert(mod, db, "https://www.linkedin.com/jobs/view/1000003/", "")
    assert _upsert(mod, db, "https://www.linkedin.com/jobs/view/1000004/", "Recently")
    con = sqlite3.connect(str(db))
    got = dict(con.execute("SELECT url, posted_date FROM jobs"))
    con.close()
    assert got == {
        "https://www.linkedin.com/jobs/view/1000001/": "2026-11-20",
        "https://www.linkedin.com/jobs/view/1000002/": ago(7),
        "https://www.linkedin.com/jobs/view/1000003/": None,
        "https://www.linkedin.com/jobs/view/1000004/": None,
    }


# ── PD-09: linkedin_scraper._parse_card and save_jobs ─────────────────────────

@pytest.fixture
def linkedin(monkeypatch):
    """Import linkedin_scraper. It sys.exits without Playwright, which the
    parser never uses, so a stub playwright.sync_api stands in when the real
    one is missing. Skips if BeautifulSoup itself is missing."""
    pytest.importorskip("bs4")
    try:
        importlib.import_module("playwright.sync_api")
    except ImportError:
        pw = types.ModuleType("playwright")
        api = types.ModuleType("playwright.sync_api")
        api.sync_playwright = lambda: (_ for _ in ()).throw(RuntimeError("stub: no browser in tests"))
        pw.sync_api = api
        monkeypatch.setitem(sys.modules, "playwright", pw)
        monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
        monkeypatch.delitem(sys.modules, "linkedin_scraper", raising=False)
    mod = _import("linkedin_scraper")
    yield mod
    # Don't leave a module bound to the stub for other tests.
    sys.modules.pop("linkedin_scraper", None)


def _card(inner):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(f"<ul><li>{inner}</li></ul>", "html.parser")
    return soup.select_one("a[href*='/jobs/view/']")


def test_PD_09_parse_card_reads_time_tag_and_company(linkedin):
    a = _card('<div data-job-id="4470504346">'
              '<a href="/jobs/view/4470504346/?trk=x" aria-label="Staff Technical Program Manager with verification">x</a>'
              '<div class="artdeco-entity-lockup__subtitle"><span>Suno</span></div>'
              '<div class="artdeco-entity-lockup__caption"><ul><li><span>Boston, MA (Hybrid)</span></li></ul></div>'
              '<time datetime="2026-11-20">1 week ago</time></div>')
    j = linkedin._parse_card(a)
    assert j["company"] == "Suno"
    assert j["posted_date"] == "2026-11-20"
    assert j["url"] == PLAIN and j["job_id"] == "4470504346"
    assert j["title"] == "Staff Technical Program Manager"


def test_PD_09_parse_card_ago_text_and_fallback_company(linkedin):
    a = _card('<a href="https://www.linkedin.com/jobs/view/4470504399/" aria-label="Senior TPM">x</a>'
              '<h4 class="base-search-card__subtitle">Acme Robotics</h4>'
              '<span class="job-search-card__listdate">3 days ago</span>')
    j = linkedin._parse_card(a)
    assert j["company"] == "Acme Robotics"
    assert j["posted_date"] == ago(3)
    # <time> with only text.
    a = _card('<a href="/jobs/view/4470504400/" aria-label="Senior TPM">x</a>'
              '<div class="job-card-container__company-name">Beta</div><time>2 weeks ago</time>')
    j = linkedin._parse_card(a)
    assert j["company"] == "Beta" and j["posted_date"] == ago(14)
    # No date at all.
    a = _card('<a href="/jobs/view/4470504401/" aria-label="Senior TPM">x</a><h4>Gamma</h4>')
    assert linkedin._parse_card(a)["posted_date"] == ""


def test_PD_09_save_jobs_dedups_on_numeric_id_and_stores_posted_date(linkedin, tmp_path, monkeypatch):
    db = make_db(tmp_path / "jobs.db", [{"id": 1, "age": 5, "url": SLUG, "source": "linkedin"}],
                 unique_url=True)
    monkeypatch.setattr(linkedin, "DB_PATH", db)
    base = {"title": "Staff TPM", "company": "Suno", "location": "Boston, MA", "work_type": "",
            "level": "", "salary_min": None, "salary_max": None, "salary_raw": "",
            "source": "linkedin.com", "found_date": TODAY}
    new, updated = linkedin.save_jobs([
        {**base, "url": PLAIN, "job_id": "4470504346", "posted_date": "2026-11-20"},
        {**base, "url": "https://www.linkedin.com/jobs/view/4470504999/", "job_id": "4470504999",
         "posted_date": ago(2)},
    ])
    assert new == 1
    assert sorted(col(db, "url")) == [1, 2]
    assert fetch_job(db, 1)["posted_date"] == "2026-11-20"   # filled on the existing row
    assert fetch_job(db, 1)["last_seen"] == TODAY
    assert fetch_job(db, 2)["posted_date"] == ago(2)


# ── PD-10: scripts/restore_posted_dates.py ────────────────────────────────────

def _restore_mod():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        return importlib.import_module("restore_posted_dates")
    finally:
        sys.path.remove(str(ROOT / "scripts"))


def _restore_dbs(tmp_path):
    rows = [  # (id, backup value, current value, found_date)
        (1, "August 31,", "", "2026-11-20"),
        (2, "June 17, 2", None, "2026-11-20"),
        (3, "Nov 20, 2026", "2026-11-21", "2026-11-25"),   # has a value now: untouched
        (4, "junk", "", "2026-11-20"),                     # unreadable: not restorable
        (5, "December 1", "", "2026-11-20"),               # year inferred: 2025
    ]
    backup = make_db(tmp_path / "jobs.backup_20261127_124945.db",
                     [{"id": i, "posted_date": b, "found_date": f} for i, b, _, f in rows]
                     + [{"id": 6, "posted_date": "May 5, 202", "found_date": "2026-11-20"}])  # gone now
    db = make_db(tmp_path / "jobs.db",
                 [{"id": i, "posted_date": c, "found_date": f} for i, _, c, f in rows])
    return backup, db


def test_PD_10_restore_dry_run_changes_nothing(tmp_path):
    mod = _restore_mod()
    backup, db = _restore_dbs(tmp_path)
    before, bk_before = dump(db), dump(backup)
    files = set(tmp_path.iterdir())
    out = mod.restore(str(backup), str(db), apply=False, verbose=False)
    assert out["restorable"] == 3 and out["applied"] == 0 and out["backup"] == ""
    assert dump(db) == before and dump(backup) == bk_before
    assert set(tmp_path.iterdir()) == files


def test_PD_10_restore_apply_only_empty_rows_and_backs_up(tmp_path):
    mod = _restore_mod()
    backup, db = _restore_dbs(tmp_path)
    before = dump(db)
    out = mod.restore(str(backup), str(db), apply=True, verbose=False)
    assert out["applied"] == 3
    assert col(db, "posted_date") == {1: "2026-08-31", 2: "2026-06-17", 3: "2026-11-21",
                                      4: "", 5: "2025-12-01"}
    bk = Path(out["backup"])
    assert bk.exists() and bk.parent == tmp_path and bk.name.startswith("jobs.backup_restore_")
    assert dump(bk) == before
    # Running it again finds nothing more to restore and makes no new backup.
    files = set(tmp_path.iterdir())
    again = mod.restore(str(backup), str(db), apply=True, verbose=False)
    assert again["restorable"] == 0 and again["backup"] == ""
    assert set(tmp_path.iterdir()) == files


# ── PD-11: qa/audit_dates.py ──────────────────────────────────────────────────

def _audit():
    sys.path.insert(0, str(ROOT / "qa"))
    try:
        return importlib.import_module("audit_dates").audit
    finally:
        sys.path.remove(str(ROOT / "qa"))


def _good_rows():
    rows = [{"id": i, "age": 2, "source": "builtin", "posted_date": ago(4)} for i in range(1, 6)]
    rows += [{"id": 6, "age": 2, "source": "builtin", "date_checked": TODAY},   # checked, none on page
             {"id": 7, "age": 0, "source": "greenhouse", "date_checked": TODAY},  # found today, page checked
             {"id": 8, "age": 90, "source": "amazon", "posted_date": "2026-08-31"},
             {"id": 9, "age": 2, "source": "x", "status": "applied", "posted_date": None}]
    return rows


def test_PD_11_audit_passes_on_good_db_and_is_read_only(tmp_path):
    audit = _audit()
    db = make_db(tmp_path / "jobs.db", _good_rows())
    before = dump(db)
    mtime = db.stat().st_mtime_ns
    assert audit(str(db), verbose=False) == []
    assert dump(db) == before and db.stat().st_mtime_ns == mtime


@pytest.mark.parametrize("empty", [None, ""], ids=["NULL", "empty-string"])
def test_PD_11_audit_D01_unchecked_job_without_date(tmp_path, empty):
    audit = _audit()
    db = make_db(tmp_path / "jobs.db", _good_rows() + [
        {"id": 20, "age": 1, "source": "builtin", "posted_date": empty}])
    fails = audit(str(db), verbose=False)
    assert [f for f in fails if f.startswith("D-01")], fails
    assert not [f for f in fails if f.startswith(("D-02", "D-03"))], fails


def test_PD_11_audit_D02_source_with_no_dates(tmp_path):
    audit = _audit()
    # Pages checked (so D-01 doesn't apply), five jobs, none with a date.
    db = make_db(tmp_path / "jobs.db", _good_rows() + [
        {"id": 30 + i, "age": 0, "source": "dice.com", "date_checked": TODAY} for i in range(5)])
    fails = audit(str(db), verbose=False)
    assert any(f.startswith("D-02") and "dice.com" in f for f in fails), fails
    assert not [f for f in fails if f.startswith(("D-01", "D-03"))], fails
    # Four such jobs are below the threshold.
    db2 = make_db(tmp_path / "jobs2.db", _good_rows() + [
        {"id": 30 + i, "age": 0, "source": "dice.com", "date_checked": TODAY} for i in range(4)])
    assert audit(str(db2), verbose=False) == []


def test_PD_11_audit_D03_non_iso_value(tmp_path):
    audit = _audit()
    db = make_db(tmp_path / "jobs.db", _good_rows() + [
        {"id": 40, "age": 1, "source": "builtin", "posted_date": "August 31,", "date_checked": TODAY}])
    fails = audit(str(db), verbose=False)
    assert any(f.startswith("D-03") for f in fails), fails
    assert not [f for f in fails if f.startswith(("D-01", "D-02"))], fails


def test_PD_11_audit_D01_counts_jobs_first_seen_today(tmp_path):
    """The user's card: "Posting date unknown, first seen today". A job found today
    whose page was never read is a D-01 failure, not exempt."""
    audit = _audit()
    db = make_db(tmp_path / "jobs.db", _good_rows() + [
        {"id": 21, "age": 0, "source": "builtinboston.com", "posted_date": ""}])
    fails = audit(str(db), verbose=False)
    assert [f for f in fails if f.startswith("D-01")], fails


@pytest.mark.parametrize("company", [None, "", "Unknown", " unknown "])
def test_PD_11_audit_D04_unknown_company(tmp_path, company):
    audit = _audit()
    db = make_db(tmp_path / "jobs.db", _good_rows() + [
        {"id": 50, "age": 0, "source": "linkedin.com", "company": company,
         "posted_date": ago(5)}])
    fails = audit(str(db), verbose=False)
    assert any(f.startswith("D-04") for f in fails), fails
    assert not [f for f in fails if f.startswith(("D-01", "D-02", "D-03"))], fails


# ── PD-13: company recovered from the job page ───────────────────────────────

LINKEDIN_LOGGED_OUT_PAGE = """<html><head>
<title>Staff Technical Program Manager at Suno · Boston, MA | LinkedIn Jobs</title>
</head><body><h1>Staff Technical Program Manager</h1>
<span class="posted-time-ago__text">5 days ago</span></body></html>"""


@pytest.mark.parametrize("page, want", [
    (LINKEDIN_GUEST_PAGE, ("Suno", "")),
    (LINKEDIN_LOGGED_OUT_PAGE, ("Suno", "Boston, MA")),
    ("<html><title>Staff TPM - WHOOP - LinkedIn</title></html>", ("WHOOP", "")),
    ("<html><title>Staff TPM at WHOOP — Boston, MA | LinkedIn</title></html>", ("WHOOP", "Boston, MA")),
    (BUILTIN_PAGE, ("", "")),
    (NO_DATE_PAGE, ("", "")),
    ("", ("", "")),
])
def test_PD_13_extract_company(page, want):
    import describe
    assert describe.extract_company(page) == want


def test_PD_13_fetch_posted_dates_fills_unknown_company(describe_env):
    """Job 8784: a LinkedIn card with no company was stored as "Unknown".
    Reading its page fills the company (and an empty location) and the date;
    a known company is never overwritten. A dated job with an Unknown
    company is still read, for the company."""
    describe, db, pages, fetched = describe_env
    make_db(db, [
        {"id": 1, "age": 0, "company": "Unknown", "location": ""},
        {"id": 2, "age": 0, "company": "Acme"},
        {"id": 3, "age": 0, "company": "Unknown", "posted_date": ago(2)},
    ])
    for i in (1, 2, 3):
        pages[U(i)] = LINKEDIN_LOGGED_OUT_PAGE
    describe.fetch_posted_dates(verbose=False)
    company, location, posted = col(db, "company"), col(db, "location"), col(db, "posted_date")
    assert company == {1: "Suno", 2: "Acme", 3: "Suno"}
    assert location[1] == "Boston, MA" and location[2] == "Boston, MA"
    assert posted[1] == posted[2] == ago(5)
    assert posted[3] == ago(2)          # an existing date is kept


# ── PD-14: bot-check / rate-limit pages are not "checked, no date" ─────────
# Job 8802 (Compass, BuiltIn): BuiltIn answered 429 and Playwright got
# Cloudflare's "Just a moment..." page. That was stored as checked with no
# date, so the card said "Posting date unknown" and D-01 stayed green.

CLOUDFLARE_PAGE = ("<!DOCTYPE html><html><head><title>Just a moment...</title>"
                   "<style>*{box-sizing:border-box}</style></head><body>"
                   "<script src='/cdn-cgi/challenge-platform/h/b/orchestrate/jsch/v1'></script>"
                   "<p>Enable JavaScript and cookies to continue</p></body></html>")


@pytest.mark.parametrize("page, blocked", [
    (CLOUDFLARE_PAGE, True),
    ("<html><head><title>Attention Required! | Cloudflare</title></head></html>", True),
    ("<html><head><title>429 Too Many Requests</title></head></html>", False),
    ("<html><head><title>Too Many Requests</title></head></html>", True),
    (BUILTIN_PAGE, False),
    (LINKEDIN_GUEST_PAGE, False),
    ("", False),
    (None, False),
])
def test_PD_14_is_block_page(page, blocked):
    import describe
    assert describe.is_block_page(page) is blocked


def test_PD_14_fetch_page_returns_none_for_block_pages(monkeypatch):
    import describe
    real = BUILTIN_PAGE.replace("Drive delivery", "Drive delivery " + "of programs " * 40)
    monkeypatch.setattr(describe, "_fetch_html_requests", lambda url: None)       # 429
    monkeypatch.setattr(describe, "_fetch_html_playwright", lambda url, b=None: CLOUDFLARE_PAGE)
    assert describe.fetch_page("https://www.builtinboston.com/job/x/1", "builtinboston.com") is None
    monkeypatch.setattr(describe, "_fetch_html_playwright", lambda url, b=None: real)
    assert describe.fetch_page("https://www.builtinboston.com/job/x/1", "builtinboston.com") == real
    monkeypatch.setattr(describe, "_fetch_html_requests", lambda url: CLOUDFLARE_PAGE)
    assert describe.fetch_page("https://www.builtinboston.com/job/x/1", "builtinboston.com") == real


def test_PD_14_blocked_host_is_left_unchecked_and_skipped(describe_env):
    """Three failed pages in a row on one host: the rest of that host waits for
    the next run (not marked checked); other hosts carry on."""
    describe, db, pages, fetched = describe_env
    blocked = [f"https://blocked.invalid/job/{i}" for i in range(1, 6)]
    make_db(db, [{"id": i, "age": 0, "url": u} for i, u in enumerate(blocked, 1)]
            + [{"id": 9, "age": 0}])
    pages[U(9)] = BUILTIN_PAGE           # blocked.invalid pages: fetch_page gives None
    assert describe.fetch_posted_dates(verbose=False) == 1
    assert len([u for u in fetched if "blocked.invalid" in u]) == 3
    checked = col(db, "date_checked")
    assert all(checked[i] is None for i in range(1, 6))
    assert checked[9] == TODAY and col(db, "posted_date")[9] == ago(7)


# ── PD-15: Greenhouse dates from the board API ────────────────────────────────
# boards.greenhouse.io/<board>/jobs/<id> redirects to the company's careers
# page (Airbnb, Samsara ...), which shows no date: 132 To review jobs stayed
# undated. The public board API has first_published.

class _Resp:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        return self._data


def test_PD_15_greenhouse_posted_date(monkeypatch):
    import describe
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        if url.endswith("/airbnb/jobs/8286207"):
            return _Resp(200, {"first_published": "2026-10-15T13:27:41-04:00",
                               "updated_at": "2026-11-10T17:52:22-05:00"})
        if url.endswith("/acme/jobs/2"):
            return _Resp(200, {"updated_at": "2026-11-01T00:00:00Z"})
        return _Resp(404, {})
    monkeypatch.setattr(describe.requests, "get", fake_get)
    assert describe.greenhouse_posted_date("https://boards.greenhouse.io/airbnb/jobs/8286207") == "2026-10-15"
    assert calls[-1] == "https://boards-api.greenhouse.io/v1/boards/airbnb/jobs/8286207"
    assert describe.greenhouse_posted_date("https://job-boards.greenhouse.io/acme/jobs/2?gh_src=x") == "2026-11-01"
    assert describe.greenhouse_posted_date("https://boards.greenhouse.io/gone/jobs/3") == ""
    n = len(calls)
    assert describe.greenhouse_posted_date("https://example.invalid/job/1") == ""
    assert len(calls) == n                      # not a Greenhouse link: no request


def test_PD_15_fetch_posted_dates_uses_greenhouse_api(describe_env, monkeypatch):
    describe, db, pages, fetched = describe_env
    gh = "https://boards.greenhouse.io/airbnb/jobs/8286207"
    make_db(db, [{"id": 1, "age": 0, "url": gh, "source": "custom:greenhouse"}])
    monkeypatch.setattr(describe, "greenhouse_posted_date",
                        lambda url: "2026-10-15" if url == gh else "")
    assert describe.fetch_posted_dates(verbose=False) == 1
    assert fetched == []                        # the redirecting page isn't loaded
    assert col(db, "posted_date")[1] == "2026-10-15" and col(db, "date_checked")[1] == TODAY


# ── PD-12: ensure_columns migration is lossless ───────────────────────────────

def test_PD_12_migration_is_lossless_and_adds_date_columns(tmp_path):
    import lifecycle
    # A DB from before the lifecycle columns, but with raw scraped posted_date values.
    db = make_db(tmp_path / "old.db", extra=[("posted_date", "TEXT")])
    values = {
        1: ("August 31,", "2026-11-20", "2026-08-31"),
        2: ("June 17, 2", "2026-11-20", "2026-06-17"),
        3: ("Posted on Nov 20, 2026", "2026-11-27", "2026-11-20"),
        4: ("a week ago", "2026-11-27", "2026-11-20"),
        5: ("2026-11-19", "2026-11-27", "2026-11-19"),
        6: ("junk", "2026-11-27", "junk"),
        7: ("Recently", "2026-11-27", "Recently"),
        8: (None, "2026-11-27", None),
        9: ("", "2026-11-27", ""),
    }
    con = sqlite3.connect(str(db))
    for jid, (raw, found, _) in values.items():
        con.execute("INSERT INTO jobs (id, url, found_date, status, posted_date) VALUES (?, ?, ?, 'new', ?)",
                    (jid, U(jid), found, raw))
    con.commit()
    lifecycle.ensure_columns(con)
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    assert {"posted_date", "date_checked", "last_seen"} <= cols
    got = dict(con.execute("SELECT id, posted_date FROM jobs"))
    assert got == {jid: want for jid, (_, _, want) in values.items()}, got
    first = con.execute("SELECT * FROM jobs ORDER BY id").fetchall()
    lifecycle.ensure_columns(con)
    assert con.execute("SELECT * FROM jobs ORDER BY id").fetchall() == first
    con.close()

    # Without a posted_date column at all: both date columns are added.
    db2 = tmp_path / "older.db"
    create_jobs_db(db2, [{"id": 1}])
    con = sqlite3.connect(str(db2))
    lifecycle.ensure_columns(con)
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    con.close()
    assert {"posted_date", "date_checked"} <= cols
