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


def _fetch_requests(url: str, source: str = "") -> str | None:
    """Try fetching with requests. Returns extracted text or None."""
    try:
        r = requests.get(url, headers=HEADERS, timeout=10)
        if r.status_code == 200 and len(r.text) > 500:
            return _extract_text(r.text, source)
    except Exception as e:
        print(f"    describe: requests fetch failed for {url}: {e}")
    return None


def _fetch_playwright(url: str, source: str = "") -> str | None:
    """Render with Playwright and extract text. Returns None on failure."""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(user_agent=HEADERS["User-Agent"])
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            time.sleep(1.5)
            content = page.content()
            browser.close()
        return _extract_text(content, source)
    except Exception as e:
        print(f"    describe: Playwright fetch failed for {url}: {e}")
        return None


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
    args = parser.parse_args()
    fetch_descriptions_for_jobs(limit=args.limit, scored_only=args.scored)
    heal_salary_from_descriptions(limit=args.limit * 3)
