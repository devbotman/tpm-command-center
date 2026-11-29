"""
describe.py — Job description fetcher
======================================
Fetches and stores job descriptions for jobs that have a URL but no description.
Uses requests for static pages, Playwright for JS-rendered pages.

Usage:
    python describe.py              # fetch descriptions for top 30 unscored new jobs
    python describe.py --limit 100  # fetch more
    python describe.py --scored     # fetch for already-scored jobs (to improve re-scoring)

Called by scorer.py before scoring to give the LLM richer signal.
"""

import re
import sqlite3
import time
from pathlib import Path

import requests

from common import parse_salary

DB_PATH = Path(__file__).parent / "jobs.db"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

# Sources that are always JS-rendered — skip requests, go straight to Playwright
PLAYWRIGHT_SOURCES = {
    "amazon.jobs", "careers.google.com", "linkedin.com",
    "linkedin.com/top-picks", "careers.tiktok.com",
}

# Sources where requests works fine
REQUESTS_OK_SOURCES = {
    "custom:greenhouse", "custom:boards.greenhouse.io", "greenhouse_api",
    "custom:ashby", "custom:lever",
}

# Tags whose content we want to extract (in priority order)
_DESC_SELECTORS = [
    "div.job-description",
    "div[class*='description']",
    "div[class*='job-detail']",
    "div[class*='content']",
    "section[class*='description']",
    "article",
    "main",
]

# How many chars to store (truncate to save DB space)
MAX_CHARS = 4000


def get_db():
    con = sqlite3.connect(str(DB_PATH))
    con.row_factory = sqlite3.Row
    return con


# LinkedIn shows an unauthenticated scraper the same login-wall chrome twice
# ("Join or sign in to find your next job", the login form, cookie-policy
# links) before the actual job text — this can eat 1000-1500 of the first
# MAX_CHARS budget on pure noise, starving anything downstream (keyword
# extraction, scoring) that only reads the first N characters. Stripped by
# phrase match rather than by DOM selector since we only ever see rendered
# text here, not the original markup.
_LINKEDIN_BOILERPLATE = [
    r"Skip to main content\s*LinkedIn\s*",
    r"Expand search\s*Jobs This button displays the currently selected search type\.\s*"
    r"When expanded it provides a list of search options that will switch the search "
    r"inputs to match the current selection\.\s*",
    r"Jobs People Learning\s*",
    r"(?:Clear text\s*){1,10}",
    r"Sign in\s*Join now\s*",
    r"Join or sign in to (?:find your next job|save this job)",
    r"Join to (?:apply for|save) the .{0,120}? role at .{0,80}?(?=\s)",
    r"Email or phone\s*Password\s*Show\s*Forgot password\?\s*Sign in\s*Sign in with Email or\s*",
    r"New to LinkedIn\?\s*Join now",
    r"By clicking Continue to join or sign in, you agree to LinkedIn.{0,10}s User Agreement\s*,\s*Privacy Policy\s*,\s*and Cookie Policy\s*\.",
    r"Be among the first \d+ applicants",
    r"See who .{0,80}? has hired for this role",
    r"Apply Save\s+",
    r"Save\s+Report this job",
]


def _strip_linkedin_boilerplate(text: str) -> str:
    for pattern in _LINKEDIN_BOILERPLATE:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


def _extract_text(html: str, source: str = "") -> str:
    """Strip HTML tags and collapse whitespace."""
    text = re.sub(r"<script[^>]*>.*?</script>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if "linkedin" in source.lower():
        text = _strip_linkedin_boilerplate(text)
    return text[:MAX_CHARS]


# ── Posting date from the job page ──────────────────────────────────────────
# Most job pages publish when they were posted: schema.org JobPosting
# "datePosted" (LinkedIn, BuiltIn, Greenhouse, Workday, Lever, Ashby ...),
# a <time datetime=...> tag, or visible text such as "Posted 7 Days Ago".

def _walk_date_posted(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "datePosted" and isinstance(v, (str, int, float)) and str(v).strip():
                return str(v)
            got = _walk_date_posted(v)
            if got:
                return got
    elif isinstance(obj, list):
        for v in obj:
            got = _walk_date_posted(v)
            if got:
                return got
    return None


def extract_posted_date(html: str, ref: str | None = None) -> str:
    """Best-effort posting date (YYYY-MM-DD) from a job page's HTML, or ""."""
    import json
    from lifecycle import normalize_date
    if not html:
        return ""
    # 1. JSON-LD JobPosting.datePosted
    for block in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>",
                            html, flags=re.DOTALL | re.IGNORECASE):
        try:
            raw = _walk_date_posted(json.loads(block.strip()))
        except Exception:
            m = re.search(r'"datePosted"\s*:\s*"([^"]+)"', block)
            raw = m.group(1) if m else None
        if raw:
            d = normalize_date(raw, ref)
            if d:
                return d
    # 2. microdata / meta
    m = re.search(r'itemprop=["\']datePosted["\'][^>]*?(?:content|datetime)=["\']([^"\']+)', html, re.I) \
        or re.search(r'(?:content|datetime)=["\']([^"\']+)["\'][^>]*itemprop=["\']datePosted', html, re.I)
    if m:
        d = normalize_date(m.group(1), ref)
        if d:
            return d
    # 3. LinkedIn's "posted-time-ago" text, then a <time datetime> tag
    m = re.search(r'class="[^"]*posted-time-ago[^"]*"[^>]*>\s*([^<]{2,40}?)\s*<', html, re.I)
    if m:
        d = normalize_date(m.group(1), ref)
        if d:
            return d
    m = re.search(r"<time[^>]+datetime=[\"']([^\"']+)", html, re.I)
    if m:
        d = normalize_date(m.group(1), ref)
        if d:
            return d
    # 4. Visible text: "Posted 7 Days Ago", "Posted on Nov 20, 2026", "Reposted 2 weeks ago"
    text = re.sub(r"<script[^>]*>.*?</script>|<style[^>]*>.*?</style>", " ", html, flags=re.DOTALL | re.I)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
    m = re.search(r"\b(?:re)?posted\s*(?:on\s*)?:?\s*((?:\d+\+?|an?)\s*(?:minutes?|hours?|days?|weeks?|months?)\s+ago"
                  r"|today|yesterday|[A-Z][a-z]{2,8}\.? \d{1,2},? \d{4}|\d{1,2}/\d{1,2}/\d{4})", text, re.I)
    if m:
        d = normalize_date(m.group(1).replace(".", ""), ref)
        if d:
            return d
    return ""


def _fetch_html_requests(url: str) -> str | None:
    try:
        r = requests.get(url, headers=HEADERS, timeout=10)
        if r.status_code == 200 and len(r.text) > 500:
            return r.text
    except Exception as e:
        print(f"    describe: requests fetch failed for {url}: {e}")
    return None


def _fetch_html_playwright(url: str, browser=None) -> str | None:
    """Render with Playwright. Reuses `browser` when given (much faster in a loop)."""
    try:
        if browser is not None:
            page = browser.new_page(user_agent=HEADERS["User-Agent"])
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=20000)
                time.sleep(1.5)
                return page.content()
            finally:
                page.close()
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            try:
                return _fetch_html_playwright(url, b)
            finally:
                b.close()
    except Exception as e:
        print(f"    describe: Playwright fetch failed for {url}: {e}")
        return None


def _needs_playwright(url: str, source: str) -> bool:
    s = (source or "").lower()
    return any(x in s or x in (url or "").lower() for x in PLAYWRIGHT_SOURCES)


_BLOCK_TITLES = re.compile(
    r"<title[^>]*>\s*(?:just a moment|attention required|access denied|too many requests|"
    r"are you a robot|security check|please wait|request blocked)", re.I)


def is_block_page(html: str | None) -> bool:
    """A bot-check / rate-limit page (Cloudflare "Just a moment...", 429 ...),
    not the job. It must not count as "page read, no date on it"."""
    if not html:
        return False
    return bool(_BLOCK_TITLES.search(html[:5000])
                or ("challenge-platform" in html and len(_extract_text(html)) < 2000))


def fetch_page(url: str, source: str = "", browser=None) -> str | None:
    """Raw HTML of a job page: requests first, Playwright for JS-only sources or
    thin pages. None when the page didn't load or is a bot-check page."""
    if not url or not url.startswith("http"):
        return None
    if not _needs_playwright(url, source):
        html = _fetch_html_requests(url)
        if html and not is_block_page(html) and len(_extract_text(html, source)) > 200:
            return html
    html = _fetch_html_playwright(url, browser)
    return None if is_block_page(html) else html


def _fetch_requests(url: str, source: str = "") -> str | None:
    """Try fetching with requests. Returns extracted text or None."""
    html = _fetch_html_requests(url)
    return _extract_text(html, source) if html else None


def _fetch_playwright(url: str, source: str = "") -> str | None:
    """Render with Playwright and extract text. Returns None on failure."""
    html = _fetch_html_playwright(url)
    return _extract_text(html, source) if html else None


def fetch_description(url: str, source: str = "") -> str | None:
    """
    Fetch job description for a given URL.
    Tries requests first (fast), falls back to Playwright for JS sources.
    Returns plain text or None if fetch fails.
    """
    if not url or not url.startswith("http"):
        return None

    source_lower = source.lower()

    # Always use Playwright for known JS-only sources
    if any(s in source_lower or s in url.lower() for s in PLAYWRIGHT_SOURCES):
        return _fetch_playwright(url, source)

    # Try requests first
    text = _fetch_requests(url, source)
    if text and len(text) > 200:
        return text

    # Fall back to Playwright if requests got too little content
    return _fetch_playwright(url, source)


def fetch_descriptions_for_jobs(limit: int = 30, scored_only: bool = False,
                                 verbose: bool = True, ids=None) -> int:
    """
    Fetch descriptions for jobs that have a URL but no description stored.

    Args:
        limit:       Max jobs to process
        scored_only: Only fetch for already-scored jobs (for re-scoring improvement)
        verbose:     Print progress
        ids:         Optional list of job ids. When given, fetch only those jobs
                     (used by scorer.py so it fetches exactly the batch it is
                     about to score, not just the newest N jobs in the DB).

    Returns:
        Number of descriptions successfully fetched
    """
    con = get_db()

    if ids:
        ids = [int(i) for i in ids]
        placeholders = ",".join("?" * len(ids))
        query = f"""SELECT id, company, title, url, source FROM jobs
                   WHERE url != '' AND (description IS NULL OR description = '')
                   AND id IN ({placeholders}) LIMIT ?"""
        jobs = [dict(r) for r in con.execute(query, (*ids, limit)).fetchall()]
    else:
        # Never fetch for archived jobs (lifecycle.py, spec R5): scored_only
        # covers Kept + Active jobs, the default covers Active only.
        from lifecycle import ensure_columns, tier_where
        ensure_columns(con)
        tier_sql, tier_params = tier_where(con, "visible" if scored_only else "active")
        if scored_only:
            query = f"""SELECT id, company, title, url, source FROM jobs
                   WHERE url != '' AND (description IS NULL OR description = '')
                   AND score IS NOT NULL AND {tier_sql}
                   ORDER BY score DESC LIMIT ?"""
        else:
            query = f"""SELECT id, company, title, url, source FROM jobs
                   WHERE url != '' AND (description IS NULL OR description = '')
                   AND status = 'new' AND {tier_sql}
                   ORDER BY found_date DESC LIMIT ?"""
        jobs = [dict(r) for r in con.execute(query, (*tier_params, limit)).fetchall()]
    con.close()

    if not jobs:
        if verbose:
            print("  Describe: no jobs need descriptions.")
        return 0

    if verbose:
        print(f"  Describe: fetching descriptions for {len(jobs)} jobs...")

    fetched = 0
    for i, job in enumerate(jobs, 1):
        url = job.get("url", "")
        source = job.get("source", "")
        if verbose and i % 5 == 0:
            print(f"    {i}/{len(jobs)} — {job['company']}: {job['title'][:40]}")

        desc = fetch_description(url, source)
        if desc and len(desc) > 100:
            sal_min, sal_max, sal_raw = parse_salary(desc)
            con = get_db()
            if sal_raw:
                con.execute(
                    "UPDATE jobs SET description=?, salary_min=?, salary_max=?, salary_raw=? "
                    "WHERE id=? AND (salary_raw IS NULL OR salary_raw='')",
                    (desc, sal_min, sal_max, sal_raw, job["id"])
                )
            else:
                con.execute("UPDATE jobs SET description=? WHERE id=?", (desc, job["id"]))
            con.commit()
            con.close()
            fetched += 1
        else:
            if verbose:
                print(f"    ✗ {job['company']}: {job['title'][:40]} — no description fetched")

        time.sleep(0.3)  # polite rate limiting

    if verbose:
        print(f"  Describe: {fetched}/{len(jobs)} descriptions fetched successfully")

    return fetched


# ── Company name from the job page ──────────────────────────────────────────
# Some LinkedIn card layouts carry no company, so the scraper stores "Unknown".
# The job page names it: JSON-LD hiringOrganization, or the <title>
# ("Staff TPM at Suno · Boston, MA | LinkedIn" / "Staff TPM - Suno - LinkedIn").

UNKNOWN_COMPANY_SQL = "(company IS NULL OR TRIM(company) IN ('', 'Unknown', 'unknown', 'N/A'))"


def _is_unknown_company(name) -> bool:
    return not (name or "").strip() or name.strip().lower() in ("unknown", "n/a")


def _walk_hiring_org(obj):
    if isinstance(obj, dict):
        org = obj.get("hiringOrganization")
        if isinstance(org, dict) and str(org.get("name") or "").strip():
            return str(org["name"]).strip()
        if isinstance(org, str) and org.strip():
            return org.strip()
        for v in obj.values():
            got = _walk_hiring_org(v)
            if got:
                return got
    elif isinstance(obj, list):
        for v in obj:
            got = _walk_hiring_org(v)
            if got:
                return got
    return None


def extract_company(html: str) -> tuple[str, str]:
    """Best-effort (company, location) from a job page's HTML; "" when not found."""
    import html as _html
    import json
    if not html:
        return "", ""
    for block in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>",
                            html, flags=re.DOTALL | re.IGNORECASE):
        try:
            name = _walk_hiring_org(json.loads(block.strip()))
        except Exception:
            m = re.search(r'"hiringOrganization"\s*:\s*\{[^}]*?"name"\s*:\s*"([^"]+)"', block)
            name = m.group(1) if m else None
        if name and not _is_unknown_company(name):
            return _html.unescape(name).strip(), ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.DOTALL | re.IGNORECASE)
    title = _html.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""
    # "Staff TPM at Suno · Boston, MA | LinkedIn"  (LinkedIn logged-out view)
    m = re.search(r"\bat\s+(.+?)(?:\s*[\u00b7\u2022\u2013\u2014]\s*(.*?))?\s*\|\s*LinkedIn", title)
    if m and not _is_unknown_company(m.group(1)):
        loc = (m.group(2) or "").strip()
        return m.group(1).strip(), loc
    # "Staff TPM - Suno - LinkedIn"  (LinkedIn guest page)
    m = re.search(r"^.+?\s+-\s+(.+?)\s+-\s+LinkedIn\s*$", title)
    if m and not _is_unknown_company(m.group(1)):
        return m.group(1).strip(), ""
    return "", ""


_GREENHOUSE_JOB = re.compile(
    r"greenhouse\.io/(?:embed/job_app\?for=)?([A-Za-z0-9_-]+)/jobs/(\d+)", re.I)


def greenhouse_posted_date(url: str) -> str:
    """Greenhouse job links (boards.greenhouse.io/<board>/jobs/<id>) usually
    redirect to the company's own careers page, which shows no date. The public
    board API has it: first_published. "" when the API has nothing."""
    from lifecycle import normalize_date
    m = _GREENHOUSE_JOB.search(url or "")
    if not m:
        return ""
    try:
        r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}",
                         headers=HEADERS, timeout=10)
        if r.status_code != 200:
            return ""
        data = r.json()
    except Exception:
        return ""
    raw = data.get("first_published") or data.get("updated_at") or ""
    return normalize_date(str(raw)[:10]) if raw else ""


# ── Pacing: job boards block bursts of page reads ───────────────────────────
# BuiltIn answers "429 Too Many Requests" or a Cloudflare check page after a few
# dozen quick reads, so reads from the same board are spaced out.
PACE_SECONDS = {"builtin": 5.0, "linkedin.com": 3.0}
DEFAULT_PACE = 0.3
_last_hit: dict = {}


def host_pace(url: str) -> None:
    """Sleep so reads from one board are at least its PACE_SECONDS apart."""
    from urllib.parse import urlparse
    host = urlparse(url or "").netloc.lower()
    gap = next((v for k, v in PACE_SECONDS.items() if k in host), DEFAULT_PACE)
    last = _last_hit.get(host)
    if last is not None:
        wait = gap - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
    _last_hit[host] = time.monotonic()


# ── Company check for board jobs ────────────────────────────────────────────
# BuiltIn's search cards sometimes show the wrong company, or squash the
# company's web address onto its name ("Clutch Withclutchcom"). The job page's
# JSON-LD hiringOrganization is the company that actually posted it.

def _is_builtin(url: str, source: str = "") -> bool:
    from urllib.parse import urlparse
    host = urlparse(url or "").netloc.lower()
    return "builtin" in host or "builtin" in (source or "").lower()


def _is_squashed(name: str) -> bool:
    """True for a name with its web address glued on ("Clutch Withclutchcom")."""
    from resolve_direct import _SQUASHED_DOMAIN, _ref_key
    words = (name or "").split()
    if len(words) < 2:
        return False
    m = _SQUASHED_DOMAIN.match(words[-1].lower())
    first = _ref_key(words[0])
    return bool(m and first and m.group(1).startswith(first))


# Trailing words that don't make a different company ("Kensho" = "Kensho Technologies").
_GENERIC_TAIL = {"technologies", "technology", "tech", "labs", "lab", "group", "software",
                 "systems", "holdings", "solutions", "company", "co", "corporation", "global",
                 "usa", "us", "international", "the"}


def _norm_company(name: str) -> str:
    try:
        from resolve_direct import clean_company_name
        name = clean_company_name(name)
    except Exception:
        pass
    words = re.findall(r"[a-z0-9]+", (name or "").lower())
    while len(words) > 1 and words[-1] in _GENERIC_TAIL:
        words.pop()
    return "".join(words)


def _page_company_change(stored: str, page_co: str, touched: bool) -> str | None:
    """The page's company when it should replace the stored one, else None.
    Shared by the real run and the dry run so both report the same changes."""
    if not page_co or touched:
        return None
    try:
        from resolve_direct import clean_company_name
        page_co = clean_company_name(page_co) or page_co
    except Exception:
        pass
    if _norm_company(page_co) == _norm_company(stored) and not _is_squashed(stored):
        return None  # same company, maybe written differently ("Docker" vs "Docker, Inc")
    if _norm_company(page_co).startswith("builtin"):
        return None  # the board itself ("Built In"), not the employer
    return page_co


def fix_company_from_page(con, job: dict, html: str, today: str, touched: bool) -> str | None:
    """
    Compare a board job's stored company with the job page's hiringOrganization.
    Untouched jobs get the page's company (the old name is kept in board_company).
    Jobs the user acted on are never changed. Sets company_checked=today.
    Returns the new company name when it changed, else None.
    """
    page_co, _ = extract_company(html or "")
    con.execute("UPDATE jobs SET company_checked=? WHERE id=?", (today, job["id"]))
    stored = job.get("company") or ""
    page_co = _page_company_change(stored, page_co, touched)
    if not page_co:
        return None
    from lifecycle import touched_sql
    # Re-checked in SQL: with board pacing a run takes minutes, and the user may
    # keep the job in the dashboard after it was selected.
    cur = con.execute(f"UPDATE jobs SET board_company=COALESCE(board_company, ?), company=? "
                      f"WHERE id=? AND NOT {touched_sql(con)}", (stored, page_co, job["id"]))
    if not cur.rowcount:
        return None
    if _norm_company(page_co) != _norm_company(stored):
        # A different employer: a "no company posting found" answer was for the
        # old name, so apply direct looks again on its next run.
        cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
        if {"direct_checked", "direct_url"} <= cols:
            con.execute("UPDATE jobs SET direct_checked=NULL WHERE id=? AND COALESCE(direct_url,'')=''",
                        (job["id"],))
    return page_co


def _db_for(apply: bool):
    """Read-write connection with the new columns, or a read-only one for a dry run."""
    from lifecycle import ensure_columns
    if apply:
        con = get_db()
        ensure_columns(con)
        return con
    con = sqlite3.connect(f"file:{Path(DB_PATH).as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def verify_board_companies(limit: int = 60, apply: bool = True, verbose: bool = True,
                           today: str | None = None) -> dict:
    """
    Check the company on BuiltIn jobs in To review (Active tier; jobs the user
    acted on are never changed, so they aren't read) against each job page. Pages are read slowly (host_pace) and
    a board that blocks 3 reads in a row is left for the next run.
    apply=False is a dry run: it reads pages and reports, but writes nothing.
    """
    from datetime import date as _date
    from lifecycle import tier_where, touched_sql
    today = today or _date.today().isoformat()
    con = _db_for(apply)
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    unchecked = "company_checked IS NULL" if "company_checked" in cols else "1"
    act, ap = tier_where(con, "active")
    tch = touched_sql(con)
    rows = [dict(r) for r in con.execute(
        f"SELECT id, company, title, url, source, ({tch}) AS touched FROM jobs "
        f"WHERE url LIKE 'http%' AND {unchecked} AND {act} "
        f"AND (source LIKE '%builtin%' OR url LIKE '%builtin%') ORDER BY found_date DESC, id DESC LIMIT ?",
        (*ap, limit)).fetchall()]
    stats = {"checked": 0, "changed": [], "blocked": 0, "skipped": 0}
    from urllib.parse import urlparse
    fails = {}
    for job in rows:
        host = urlparse(job["url"]).netloc.lower()
        if fails.get(host, 0) >= 3:
            stats["skipped"] += 1
            continue
        host_pace(job["url"])
        html = _fetch_html_requests(job["url"])
        if not html or is_block_page(html):
            fails[host] = fails.get(host, 0) + 1
            stats["blocked"] += 1
            continue
        fails[host] = 0
        stats["checked"] += 1
        if apply:
            new = fix_company_from_page(con, job, html, today, bool(job["touched"]))
            con.commit()
        else:
            new = _page_company_change(job["company"] or "", extract_company(html)[0], bool(job["touched"]))
        if new:
            stats["changed"].append((job["id"], job["company"], new))
    con.close()
    if verbose:
        mode = "" if apply else " (dry run)"
        print(f"  Company check{mode}: {stats['checked']} BuiltIn pages read, "
              f"{len(stats['changed'])} companies corrected, {stats['blocked']} blocked, "
              f"{stats['skipped']} left for next run")
        for jid, old, new in stats["changed"][:20]:
            print(f"    #{jid}: {old!r} -> {new!r}")
    return stats


def clean_squashed_company_names(apply: bool = True, verbose: bool = True) -> list:
    """
    No network. Untouched board jobs whose company has a web address squashed
    on ("Clutch Withclutchcom") get the clean name; the old one goes to
    board_company. Returns [(id, old, new)].
    """
    from lifecycle import touched_sql
    con = _db_for(apply)
    tch = touched_sql(con)
    out = []
    for r in con.execute(f"SELECT id, company FROM jobs WHERE company LIKE '% %' AND NOT ({tch})").fetchall():
        if _is_squashed(r["company"]):
            new = " ".join(r["company"].split()[:-1])
            out.append((r["id"], r["company"], new))
            if apply:
                con.execute("UPDATE jobs SET board_company=COALESCE(board_company, company), company=? WHERE id=?",
                            (new, r["id"]))
    if apply:
        con.commit()
    con.close()
    if verbose:
        print(f"  Company names: {len(out)} squashed web addresses removed" + ("" if apply else " (dry run)"))
    return out


def _is_iso_date(value) -> bool:
    return bool(re.match(r"^\d{4}-\d{2}-\d{2}", str(value or "")))


def fetch_posted_dates(limit: int = 400, verbose: bool = True, ids=None, today: str | None = None) -> int:
    """
    Fill in posted_date for Active "To review" jobs that don't have one, by
    reading the job page (extract_posted_date). Each job is tried at most once
    a day (date_checked). Fills an empty description from the same page.
    Returns the number of jobs that got a posting date.
    """
    from datetime import date as _date
    from lifecycle import ensure_columns, tier_where
    today = today or _date.today().isoformat()
    con = get_db()
    ensure_columns(con)
    tier_sql, tier_params = tier_where(con, "active")
    where = ("url LIKE 'http%' AND COALESCE(status,'new')='new' "
             "AND ((posted_date IS NULL OR posted_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*') "
             f"OR {UNKNOWN_COMPANY_SQL}) "
             "AND (date_checked IS NULL OR date_checked != ?)")
    params = [today]
    if ids:
        ids = [int(i) for i in ids]
        where += f" AND id IN ({','.join('?' * len(ids))})"
        params += ids
    jobs = [dict(r) for r in con.execute(
        f"SELECT id, company, location, title, url, source, found_date, description, posted_date FROM jobs "
        f"WHERE {where} AND {tier_sql} ORDER BY found_date DESC, id DESC LIMIT ?",
        (*params, *tier_params, limit)).fetchall()]
    con.close()
    if not jobs:
        if verbose:
            print("  Posting dates: every To review job has one.")
        return 0
    if verbose:
        print(f"  Posting dates: checking {len(jobs)} job pages...")

    from urllib.parse import urlparse
    got = 0
    failed_in_a_row = {}   # host -> consecutive pages that didn't load / were blocked
    skipped = 0
    pw = browser = None
    try:
        for i, job in enumerate(jobs, 1):
            url, source = job["url"], job.get("source") or ""
            host = urlparse(url).netloc.lower()
            if failed_in_a_row.get(host, 0) >= 3:
                # The site is rate-limiting or bot-checking us: stop hitting it this
                # run. The jobs stay unchecked, so the next run retries them.
                skipped += 1
                continue
            gh_date = greenhouse_posted_date(url) if "greenhouse.io" in url.lower() else ""
            if gh_date and not _is_unknown_company(job.get("company")):
                con = get_db()
                con.execute("UPDATE jobs SET date_checked=? WHERE id=?", (today, job["id"]))
                if not _is_iso_date(job.get("posted_date")):
                    con.execute("UPDATE jobs SET posted_date=? WHERE id=?", (gh_date, job["id"]))
                    got += 1
                con.commit()
                con.close()
                continue
            if _needs_playwright(url, source) and browser is None:
                try:
                    from playwright.sync_api import sync_playwright
                    pw = sync_playwright().start()
                    browser = pw.chromium.launch(headless=True)
                except Exception as e:
                    print(f"    Posting dates: Playwright unavailable ({e})")
            host_pace(url)
            html = fetch_page(url, source, browser)
            failed_in_a_row[host] = 0 if html else failed_in_a_row.get(host, 0) + 1
            # Relative text ("Posted 7 Days Ago") is relative to today, when the page is read.
            posted = extract_posted_date(html or "", today)
            con = get_db()
            if html:   # a page that didn't load wasn't really checked; retry next run
                con.execute("UPDATE jobs SET date_checked=? WHERE id=?", (today, job["id"]))
            if posted and not _is_iso_date(job.get("posted_date")):
                con.execute("UPDATE jobs SET posted_date=? WHERE id=?", (posted, job["id"]))
                got += 1
            if html and _is_unknown_company(job.get("company")):
                company, location = extract_company(html)
                if company:
                    con.execute(f"UPDATE jobs SET company=? WHERE id=? AND {UNKNOWN_COMPANY_SQL}",
                                (company, job["id"]))
                    if location and not (job.get("location") or "").strip():
                        con.execute("UPDATE jobs SET location=? WHERE id=?", (location, job["id"]))
            if html and _is_builtin(url, source) and not _is_unknown_company(job.get("company")):
                from lifecycle import touched_sql
                t = con.execute(f"SELECT ({touched_sql(con)}) FROM jobs WHERE id=?", (job["id"],)).fetchone()
                fix_company_from_page(con, job, html, today, bool(t and t[0]))
            if html and not (job.get("description") or "").strip():
                desc = _extract_text(html, source)
                if len(desc) > 100:
                    con.execute("UPDATE jobs SET description=? WHERE id=? AND (description IS NULL OR description='')",
                                (desc, job["id"]))
            con.commit()
            con.close()
            if verbose and i % 25 == 0:
                print(f"    {i}/{len(jobs)} checked, {got} dates found")
    finally:
        try:
            if browser is not None:
                browser.close()
            if pw is not None:
                pw.stop()
        except Exception:
            pass
    if verbose:
        print(f"  Posting dates: found {got} of {len(jobs)}")
        if skipped:
            blocked = ", ".join(h for h, n in failed_in_a_row.items() if n >= 3)
            print(f"  Posting dates: {skipped} jobs left for the next run ({blocked} not loading or blocking us)")
    return got


def heal_salary_from_descriptions(limit: int = 100, verbose: bool = True) -> int:
    """
    Generic salary-healing pass: for jobs that already have a description
    but no salary (the common case for custom_targets.py-sourced jobs, which
    capture description at scrape time but historically never parsed salary
    out of it), run parse_salary against the existing description text.

    This is the source-agnostic replacement for scraper.py's Amazon-only
    heal_missing_salary() — it benefits every scraper, not just Amazon.
    """
    con = get_db()
    rows = con.execute(
        """SELECT id, company, title, description FROM jobs
           WHERE description IS NOT NULL AND description != ''
           AND (salary_raw IS NULL OR salary_raw = '')
           ORDER BY found_date DESC LIMIT ?""",
        (limit,)
    ).fetchall()
    con.close()

    if not rows:
        if verbose:
            print("  Describe: no jobs need salary healing from existing descriptions.")
        return 0

    healed = 0
    con = get_db()
    for row in rows:
        sal_min, sal_max, sal_raw = parse_salary(row["description"])
        if sal_raw:
            con.execute(
                "UPDATE jobs SET salary_min=?, salary_max=?, salary_raw=? WHERE id=?",
                (sal_min, sal_max, sal_raw, row["id"])
            )
            healed += 1
    con.commit()
    con.close()

    if verbose:
        print(f"  Describe: healed salary for {healed}/{len(rows)} jobs from existing descriptions")

    return healed


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Fetch job descriptions into DB")
    parser.add_argument("--limit",  type=int, default=30)
    parser.add_argument("--scored", action="store_true",
                        help="Fetch for already-scored jobs (re-scoring prep)")
    parser.add_argument("--dates", action="store_true",
                        help="Only fill in missing posting dates for To review jobs")
    args = parser.parse_args()
    if args.dates:
        fetch_posted_dates(limit=max(args.limit, 400))
        raise SystemExit(0)
    fetch_descriptions_for_jobs(limit=args.limit, scored_only=args.scored)
    heal_salary_from_descriptions(limit=args.limit * 3)
