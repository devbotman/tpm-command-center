"""
job_boards.py — Scrape public job aggregators for TPM roles
============================================================
Covers: LinkedIn Jobs, Indeed, Wellfound (AngelList), Dice
All searches are unauthenticated against public pages.

Usage:
    python job_boards.py                   # all boards, default location
    python job_boards.py --board linkedin  # one board only
    python job_boards.py --location "New York"
    python job_boards.py --verbose
"""

import argparse
import asyncio
import re
import sqlite3
import sys
import time
import random
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode, quote_plus

import requests
from bs4 import BeautifulSoup

# Playwright — used for sites that block plain requests (LinkedIn, Indeed, Wellfound)
try:
    from playwright.sync_api import sync_playwright
    PLAYWRIGHT_OK = True
except ImportError:
    PLAYWRIGHT_OK = False

from common import parse_salary, classify_role_type
from lifecycle import touch_seen, normalize_date

# ── config ─────────────────────────────────────────────────────────────────────
DB_PATH = Path(__file__).parent / "jobs.db"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# Search queries — broad enough to catch all TPM/PM variants
SEARCH_QUERIES = [
    "Technical Program Manager",
    "Senior Technical Program Manager",
    "Staff Technical Program Manager",
    "Principal Program Manager",
    "Engineering Program Manager",
]

LOCATIONS = ["Boston, MA", "Remote"]

def title_ok(title: str, company: str = "") -> bool:
    """True if title classifies as TPM or PM (via common.classify_role_type)."""
    return classify_role_type(title, company) is not None


def normalize(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip())


def strip_tracking(url: str) -> str:
    """Remove tracking/referral params before URL uniqueness check."""
    from urllib.parse import urlparse, urlencode, parse_qs
    STRIP = {
        "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
        "refId", "trackingId", "trk", "trkCode", "trkInfo",
        "from", "hl", "src", "ref", "gh_src",
    }
    try:
        p = urlparse(url)
        params = {k: v for k, v in parse_qs(p.query, keep_blank_values=False).items()
                  if k not in STRIP}
        return p._replace(query=urlencode({k: v[0] for k, v in params.items()})).geturl()
    except Exception:
        return url


# parse_salary now lives in common.py (shared across every scraper).


# ── DB helpers ─────────────────────────────────────────────────────────────────
def get_db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            title       TEXT,
            company     TEXT,
            location    TEXT,
            url         TEXT UNIQUE,
            salary_raw  TEXT,
            salary_min  INTEGER,
            salary_max  INTEGER,
            source      TEXT,
            found_date  TEXT,
            description TEXT,
            score       REAL,
            score_label TEXT,
            active      INTEGER DEFAULT 1
        )
    """)
    # add source column if missing (older DB schema)
    try:
        con.execute("ALTER TABLE jobs ADD COLUMN source TEXT")
    except Exception:
        pass
    con.commit()
    return con


def upsert_job(con, title, company, location, url, salary_raw,
               salary_min, salary_max, source, role_type=None, direct_url="",
               posted_date=""):
    """Insert job if URL not already present. Returns True if new."""
    if role_type is None:
        role_type = classify_role_type(title, company)
    clean_url = strip_tracking(url)
    # The same LinkedIn job shows up as /jobs/view/<id>/ and as
    # /jobs/view/<title>-at-<company>-<id>: treat them as one posting.
    m = re.search(r"linkedin\.com/jobs/view/(?:[^/?]*-)?(\d{6,})", clean_url or "")
    if m:
        jid = m.group(1)
        has_jid = any(r[1] == "job_id" for r in con.execute("PRAGMA table_info(jobs)"))
        row = con.execute(
            "SELECT url FROM jobs WHERE url != ? AND url LIKE '%linkedin.com/jobs/view/%' "
            "AND (url LIKE ? OR url LIKE ? OR url LIKE ? OR url LIKE ?"
            + (" OR job_id = ?" if has_jid else "") + ") LIMIT 1",
            (clean_url, f"%/{jid}/%", f"%/{jid}", f"%-{jid}", f"%-{jid}/", *([jid] if has_jid else []))).fetchone()
        if row:
            touch_seen(con, row[0])
            con.commit()
            return False
    try:
        con.execute("""
            INSERT INTO jobs (title, company, location, url, salary_raw,
                              salary_min, salary_max, role_type, direct_url,
                              source, found_date, status, posted_date)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (title, company, location, clean_url, salary_raw,
              salary_min, salary_max, role_type, direct_url, source,
              datetime.now().strftime("%Y-%m-%d"), "new",
              normalize_date(posted_date) or None))
        con.commit()
        return True
    except sqlite3.IntegrityError:
        touch_seen(con, clean_url)  # already stored: still posted
        con.commit()
        return False


def sleep(lo=1.5, hi=3.5):
    time.sleep(random.uniform(lo, hi))


# ── Playwright helper ──────────────────────────────────────────────────────────
def _pw_get(url, wait_selector=None, timeout=20000):
    """
    Load a URL with a headless browser, return (html, cookies_dict).
    Falls back gracefully if Playwright not installed.
    """
    if not PLAYWRIGHT_OK:
        return None, {}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ctx = browser.new_context(
                user_agent=HEADERS["User-Agent"],
                locale="en-US",
                viewport={"width": 1280, "height": 800},
            )
            page = ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            if wait_selector:
                try:
                    page.wait_for_selector(wait_selector, timeout=8000)
                except Exception:
                    pass
            else:
                page.wait_for_timeout(3000)
            html = page.content()
            cookies = {c["name"]: c["value"] for c in ctx.cookies()}
            browser.close()
            return html, cookies
    except Exception:
        return None, {}


# ══════════════════════════════════════════════════════════════════════════════
# LINKEDIN JOBS
# ══════════════════════════════════════════════════════════════════════════════
def scrape_linkedin(location="Boston, MA", verbose=False):
    """
    Scrapes LinkedIn public job search via Playwright (headless browser).
    Falls back to guest API if Playwright unavailable.
    """
    results = []

    # ── Try the guest (no-auth) JSON API first — fastest ──────────────────
    session = requests.Session()
    session.headers.update(HEADERS)
    for query in SEARCH_QUERIES[:3]:
        try:
            api_url = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
            params = {"keywords": query, "location": location,
                      "f_TPR": "r604800", "start": 0, "count": 25}
            r = session.get(api_url, params=params, timeout=15)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, "html.parser")
                for card in soup.select("li"):
                    title_el = card.select_one("h3")
                    company_el = card.select_one("h4")
                    link_el = card.select_one("a")
                    loc_el = card.select_one("span[class*='location']")
                    if not title_el:
                        continue
                    title = normalize(title_el.get_text())
                    if not title_ok(title):
                        continue
                    href = ""
                    if link_el:
                        href = link_el.get("href", "").split("?")[0]
                    time_el = card.select_one("time")
                    results.append({
                        "title": title,
                        "company": normalize(company_el.get_text()) if company_el else "",
                        "location": normalize(loc_el.get_text()) if loc_el else location,
                        "url": href,
                        "salary_raw": "",
                        "source": "linkedin",
                        "posted_date": (time_el.get("datetime") or time_el.get_text(" ", strip=True)) if time_el else "",
                    })
                if verbose:
                    print(f"    LinkedIn guest API '{query}': {len(results)} so far")
            else:
                if verbose:
                    print(f"    LinkedIn guest API {r.status_code} — trying Playwright")
                # Fall through to Playwright below
                raise Exception(f"HTTP {r.status_code}")
        except Exception:
            # ── Playwright fallback ────────────────────────────────────────
            if not PLAYWRIGHT_OK:
                if verbose:
                    print("    Playwright not available — skipping LinkedIn")
                break
            try:
                params = {
                    "keywords": query,
                    "location": location,
                    "f_TPR": "r604800",
                    "start": "0",
                }
                url = "https://www.linkedin.com/jobs/search/?" + urlencode(params)
                html, _ = _pw_get(url, wait_selector="ul.jobs-search__results-list", timeout=25000)
                if not html:
                    continue
                soup = BeautifulSoup(html, "html.parser")
                for card in (soup.select("div.base-card") or soup.select("li")):
                    title_el = card.select_one("h3") or card.select_one("[class*='title']")
                    company_el = card.select_one("h4") or card.select_one("[class*='company']")
                    loc_el = card.select_one("[class*='location']")
                    link_el = card.select_one("a[href*='/jobs/view/']") or card.select_one("a")
                    title = normalize(title_el.get_text()) if title_el else ""
                    if not title or not title_ok(title):
                        continue
                    href = link_el.get("href", "").split("?")[0] if link_el else ""
                    time_el = card.select_one("time")
                    results.append({
                        "title": title,
                        "company": normalize(company_el.get_text()) if company_el else "",
                        "location": normalize(loc_el.get_text()) if loc_el else location,
                        "url": href, "salary_raw": "", "source": "linkedin",
                        "posted_date": (time_el.get("datetime") or time_el.get_text(" ", strip=True)) if time_el else "",
                    })
            except Exception as e:
                if verbose:
                    print(f"    LinkedIn Playwright error: {e}")
        sleep(2, 4)

    seen = set()
    unique = []
    for j in results:
        if j["url"] and j["url"] not in seen:
            seen.add(j["url"])
            unique.append(j)
    return unique


# ══════════════════════════════════════════════════════════════════════════════
# INDEED
# ══════════════════════════════════════════════════════════════════════════════
def scrape_indeed(location="Boston, MA", verbose=False):
    """
    Scrapes Indeed via Playwright (Indeed blocks plain requests).
    """
    results = []
    if not PLAYWRIGHT_OK:
        if verbose:
            print("    Playwright not available — skipping Indeed")
        return results

    for query in SEARCH_QUERIES[:3]:
        params = {
            "q": query,
            "l": location,
            "fromage": "14",
            "sort": "date",
        }
        url = "https://www.indeed.com/jobs?" + urlencode(params)
        try:
            html, _ = _pw_get(url, wait_selector="div.job_seen_beacon", timeout=25000)
            if not html:
                continue
            soup = BeautifulSoup(html, "html.parser")

            # Extract embedded JSON (most reliable)
            import json as _json
            for script in soup.find_all("script"):
                txt = script.string or ""
                if "jobKeysWithTitles" in txt:
                    try:
                        m = re.search(r'"jobKeysWithTitles"\s*:\s*(\{[^}]+\})', txt)
                        if m:
                            for key, title in _json.loads(m.group(1)).items():
                                if title_ok(title):
                                    results.append({
                                        "title": title, "company": "",
                                        "location": location,
                                        "url": f"https://www.indeed.com/viewjob?jk={key}",
                                        "salary_raw": "", "source": "indeed",
                                    })
                    except Exception:
                        pass
                # Also try mosaic provider JSON
                if "mosaic-provider-jobcards" in txt:
                    try:
                        m = re.search(r'window\.mosaic\.providerData\["mosaic-provider-jobcards"\]\s*=\s*(\{.*?\});', txt, re.DOTALL)
                        if m:
                            data = _json.loads(m.group(1))
                            for job in data.get("metaData", {}).get("mosaicProviderJobCardsModel", {}).get("results", []):
                                title = job.get("title", "")
                                if not title_ok(title):
                                    continue
                                jk = job.get("jobkey", "")
                                company = job.get("company", "")
                                loc = job.get("formattedLocation", location)
                                sal_txt = job.get("salarySnippet", {}).get("text", "")
                                results.append({
                                    "title": title, "company": company,
                                    "location": loc,
                                    "url": f"https://www.indeed.com/viewjob?jk={jk}",
                                    "salary_raw": sal_txt, "source": "indeed",
                                })
                    except Exception:
                        pass

            # Fallback: card-based HTML parsing
            for card in soup.select("div.job_seen_beacon"):
                try:
                    title_el = (card.select_one("h2.jobTitle span[title]") or
                                card.select_one("h2.jobTitle span"))
                    company_el = (card.select_one("span[data-testid='company-name']") or
                                  card.select_one("span.companyName"))
                    loc_el = (card.select_one("div[data-testid='text-location']") or
                              card.select_one("div.companyLocation"))
                    salary_el = card.select_one("[class*='salary']")
                    link_el = card.select_one("a[data-jk]") or card.select_one("h2 a")
                    title = normalize(title_el.get("title") or title_el.get_text()) if title_el else ""
                    if not title or not title_ok(title):
                        continue
                    href = link_el.get("href", "") if link_el else ""
                    if href.startswith("/"):
                        href = "https://www.indeed.com" + href
                    results.append({
                        "title": title,
                        "company": normalize(company_el.get_text()) if company_el else "",
                        "location": normalize(loc_el.get_text()) if loc_el else location,
                        "url": href,
                        "salary_raw": normalize(salary_el.get_text()) if salary_el else "",
                        "source": "indeed",
                    })
                except Exception:
                    continue

            if verbose:
                print(f"    Indeed '{query}': {len(results)} so far")
        except Exception as e:
            if verbose:
                print(f"    Indeed error ({query}): {e}")
        sleep(3, 6)

    seen = set()
    return [j for j in results if j["url"] and not (seen.__contains__(j["url"]) or seen.add(j["url"]))]


# ══════════════════════════════════════════════════════════════════════════════
# WELLFOUND (AngelList Talent)
# ══════════════════════════════════════════════════════════════════════════════
def scrape_wellfound(verbose=False):
    """
    Scrapes Wellfound (AngelList Talent) via Playwright — requires JS.
    Best for startup/growth-stage TPM roles, often includes salary ranges.
    """
    results = []
    if not PLAYWRIGHT_OK:
        if verbose:
            print("    Playwright not available — skipping Wellfound")
        return results

    import json as _json
    queries = [
        ("technical-program-manager", "boston"),
        ("program-manager", "boston"),
        ("technical-program-manager", "remote"),
    ]
    for role_slug, loc_slug in queries:
        url = f"https://wellfound.com/role/l/{role_slug}/{loc_slug}"
        try:
            html, _ = _pw_get(url, wait_selector="[data-test='JobListings']", timeout=25000)
            if not html:
                continue
            soup = BeautifulSoup(html, "html.parser")

            # Primary: __NEXT_DATA__ JSON
            for script in soup.find_all("script", id="__NEXT_DATA__"):
                try:
                    data = _json.loads(script.string)
                    jobs_raw = (data.get("props", {}).get("pageProps", {})
                                    .get("jobListings") or
                                data.get("props", {}).get("pageProps", {})
                                    .get("results") or [])
                    for job in jobs_raw:
                        title = (job.get("title") or
                                 job.get("role", {}).get("name", ""))
                        company = (job.get("startup", {}).get("name") or
                                   job.get("company", {}).get("name") or "")
                        locs = job.get("locationNames") or []
                        loc = locs[0] if locs else loc_slug.title()
                        href = job.get("url") or job.get("applyUrl") or ""
                        if href and not href.startswith("http"):
                            href = "https://wellfound.com" + href
                        sal_min = job.get("compensation", {}).get("minSalary")
                        sal_max = job.get("compensation", {}).get("maxSalary")
                        sal_raw = f"${sal_min:,}-${sal_max:,}" if sal_min and sal_max else ""
                        if title and title_ok(title):
                            results.append({
                                "title": title, "company": company, "location": loc,
                                "url": href, "salary_raw": sal_raw, "source": "wellfound",
                            })
                except Exception:
                    pass

            # Fallback: rendered card HTML
            for card in (soup.select("div[class*='JobListing']") or
                         soup.select("div[data-test*='job']")):
                try:
                    title_el = card.select_one("a[class*='title']") or card.select_one("h2,h3")
                    company_el = card.select_one("a[class*='company'],span[class*='company']")
                    link_el = card.select_one("a[href*='/jobs/']") or card.select_one("a")
                    title = normalize(title_el.get_text()) if title_el else ""
                    if not title or not title_ok(title):
                        continue
                    href = (link_el.get("href", "") if link_el else "")
                    if href and not href.startswith("http"):
                        href = "https://wellfound.com" + href
                    results.append({
                        "title": title,
                        "company": normalize(company_el.get_text()) if company_el else "",
                        "location": loc_slug.title(),
                        "url": href, "salary_raw": "", "source": "wellfound",
                    })
                except Exception:
                    continue

            if verbose:
                print(f"    Wellfound {role_slug}/{loc_slug}: {len(results)} so far")
        except Exception as e:
            if verbose:
                print(f"    Wellfound error ({role_slug}): {e}")
        sleep(2, 4)

    seen = set()
    return [j for j in results if j["url"] and not (seen.__contains__(j["url"]) or seen.add(j["url"]))]


# ══════════════════════════════════════════════════════════════════════════════
# DICE
# ══════════════════════════════════════════════════════════════════════════════
def scrape_dice(location="Boston, MA", verbose=False):
    """
    Scrapes Dice.com — tech-focused board with salary data.
    Uses HTML search page (API returns 403; HTML returns 200).
    Extracts embedded JSON payload for structured data.
    """
    import json as _json
    results = []
    session = requests.Session()
    session.headers.update({**HEADERS, "Referer": "https://www.dice.com/"})

    for query in ["Technical Program Manager", "Senior Program Manager", "Engineering Program Manager"]:
        html_url = (f"https://www.dice.com/jobs?q={quote_plus(query)}"
                    f"&location={quote_plus(location)}&radius=30&radiusUnit=mi"
                    f"&filters.postedDate=SEVEN&filters.employmentType=FULLTIME")
        try:
            r = session.get(html_url, timeout=15)
            if r.status_code != 200:
                if verbose:
                    print(f"    Dice HTML {r.status_code} for '{query}'")
                continue

            soup = BeautifulSoup(r.text, "html.parser")

            # Try Next.js __NEXT_DATA__ embedded JSON
            for script in soup.find_all("script", id="__NEXT_DATA__"):
                try:
                    data = _json.loads(script.string)
                    jobs_list = (data.get("props", {})
                                     .get("pageProps", {})
                                     .get("initialResultsPayload", {})
                                     .get("data", []))
                    for job in jobs_list:
                        title = job.get("title", "")
                        if not title or not title_ok(title):
                            continue
                        company = job.get("company") or job.get("advertiser", {}).get("name", "")
                        loc = job.get("location") or location
                        apply_url = job.get("applyUrl") or ""
                        job_url = apply_url or job.get("jobDetailsPageUrl") or ""
                        if job_url and not job_url.startswith("http"):
                            job_url = "https://www.dice.com" + job_url
                        if apply_url and not apply_url.startswith("http"):
                            apply_url = "https://www.dice.com" + apply_url
                        sal_min = job.get("salaryMin") or job.get("compensationMin")
                        sal_max = job.get("salaryMax") or job.get("compensationMax")
                        sal_raw = (f"${int(sal_min):,}-${int(sal_max):,}"
                                   if sal_min and sal_max else "")
                        results.append({
                            "title": title, "company": company, "location": loc,
                            "url": job_url, "salary_raw": sal_raw,
                            "salary_min": int(sal_min) if sal_min else None,
                            "salary_max": int(sal_max) if sal_max else None,
                            # applyUrl (when present) is the employer's own apply link,
                            # not Dice's — capture it separately from the dedup `url`.
                            "direct_url": apply_url,
                            "source": "dice",
                        })
                except Exception:
                    pass

            # If no __NEXT_DATA__, page is fully JS-rendered — use Playwright
            if PLAYWRIGHT_OK:
                try:
                    html2, _ = _pw_get(html_url, wait_selector="[data-cy='search-result']", timeout=20000)
                    if html2:
                        soup2 = BeautifulSoup(html2, "html.parser")
                        for card in (soup2.select("[data-cy='search-result']") or
                                     soup2.select("div[class*='search-card']")):
                            try:
                                title_el = (card.select_one("a[data-cy='card-title-link']") or
                                            card.select_one("h5") or card.select_one("a"))
                                title = normalize(title_el.get_text()) if title_el else ""
                                if not title or not title_ok(title):
                                    continue
                                company_el = card.select_one("a[data-cy='employer-name-link']") or \
                                             card.select_one("[class*='employer']")
                                href = title_el.get("href", "") if title_el else ""
                                if href and not href.startswith("http"):
                                    href = "https://www.dice.com" + href
                                sal_el = card.select_one("[class*='salary']")
                                results.append({
                                    "title": title,
                                    "company": normalize(company_el.get_text()) if company_el else "",
                                    "location": location, "url": href,
                                    "salary_raw": normalize(sal_el.get_text()) if sal_el else "",
                                    "source": "dice",
                                })
                            except Exception:
                                continue
                except Exception as e:
                    if verbose:
                        print(f"    Dice Playwright error: {e}")

            if verbose:
                print(f"    Dice '{query}': {len(results)} so far")
        except Exception as e:
            if verbose:
                print(f"    Dice error ({query}): {e}")
        sleep(1, 2.5)

    seen = set()
    return [j for j in results if j["url"] and not (seen.__contains__(j["url"]) or seen.add(j["url"]))]


# ══════════════════════════════════════════════════════════════════════════════
# BUILTIN (nationwide, not just Boston)
# ══════════════════════════════════════════════════════════════════════════════
def scrape_builtin_national(verbose=False):
    """
    Scrapes BuiltIn.com nationwide remote TPM roles (supplements ma_scraper's BIB).
    """
    results = []
    session = requests.Session()
    session.headers.update(HEADERS)

    pages = [
        "https://builtin.com/jobs/remote/dev-engineering/technical-program-management",
        "https://builtin.com/jobs/remote/project-management",
    ]
    for page_url in pages:
        try:
            r = session.get(page_url, timeout=15)
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            for card in soup.select("a[data-id='job-card-title']"):
                title = normalize(card.get_text())
                if not title or not title_ok(title):
                    continue
                href = card.get("href", "")
                if href and not href.startswith("http"):
                    href = "https://builtin.com" + href
                # parent card for company/location
                parent = card
                for _ in range(6):
                    parent = parent.parent
                    if parent is None:
                        break
                company = ""
                loc = "Remote"
                if parent:
                    co_el = parent.select_one("a[data-id='company-title']") or parent.select_one("[class*='company']")
                    loc_el = parent.select_one("[class*='location']")
                    if co_el:
                        company = normalize(co_el.get_text())
                    if loc_el:
                        loc = normalize(loc_el.get_text())
                results.append({
                    "title": title, "company": company, "location": loc,
                    "url": href, "salary_raw": "", "source": "builtin_national",
                })
        except Exception as e:
            if verbose:
                print(f"  BuiltIn national error: {e}")
        sleep(1, 2)

    seen = set()
    return [j for j in results if not seen.__contains__(j["url"]) and not seen.add(j["url"])]


# ══════════════════════════════════════════════════════════════════════════════
# REMOTEOK
# ══════════════════════════════════════════════════════════════════════════════
def scrape_remoteok(verbose=False):
    """
    Scrapes RemoteOK public JSON API for remote TPM roles.
    No auth required. Often includes salary ranges.
    """
    import json as _json
    results = []
    url = "https://remoteok.com/api?tag=manager"
    try:
        r = requests.get(url, headers={**HEADERS, "Accept": "application/json"}, timeout=20)
        if r.status_code != 200:
            if verbose:
                print(f"    RemoteOK: HTTP {r.status_code}")
            return results
        jobs = r.json()
        # First item is a legal notice dict
        if jobs and isinstance(jobs[0], dict) and not jobs[0].get("position"):
            jobs = jobs[1:]
        for job in jobs:
            title = job.get("position", "")
            if not title or not title_ok(title):
                continue
            company = job.get("company", "")
            sal_min = job.get("salary_min") or job.get("min")
            sal_max = job.get("salary_max") or job.get("max")
            sal_raw = ""
            if sal_min and sal_max:
                sal_raw = f"${int(sal_min):,}-${int(sal_max):,}"
            job_url = (job.get("apply_url") or job.get("url") or
                       f"https://remoteok.com/l/{job.get('id', '')}")
            results.append({
                "title": title, "company": company, "location": "Remote",
                "url": job_url, "salary_raw": sal_raw,
                "salary_min": int(sal_min) if sal_min else None,
                "salary_max": int(sal_max) if sal_max else None,
                "source": "remoteok",
            })
        if verbose:
            print(f"    RemoteOK: {len(results)} TPM roles found")
    except Exception as e:
        if verbose:
            print(f"    RemoteOK error: {e}")
    return results


# ══════════════════════════════════════════════════════════════════════════════
# HACKER NEWS "WHO IS HIRING?"
# ══════════════════════════════════════════════════════════════════════════════
def scrape_hn_hiring(verbose=False):
    """
    Scrapes Hacker News monthly 'Who is Hiring?' thread via Algolia API.
    Uses HN Firebase API to find the latest thread, then Algolia to search
    comments. Free, no auth. High signal for staff-level tech roles.
    """
    results = []

    # Step 1: Get latest thread ID from whoishiring's Firebase submissions
    try:
        r = requests.get(
            "https://hacker-news.firebaseio.com/v0/user/whoishiring.json",
            headers=HEADERS, timeout=15,
        )
        if r.status_code != 200:
            return results
        submitted = r.json().get("submitted", [])
        if not submitted:
            return results
        thread_id = submitted[0]
        # Fetch thread title for logging
        tr = requests.get(
            f"https://hacker-news.firebaseio.com/v0/item/{thread_id}.json",
            headers=HEADERS, timeout=15,
        )
        thread_title = tr.json().get("title", "") if tr.status_code == 200 else ""
        if verbose:
            print(f"    HN Hiring: thread {thread_id} — '{thread_title[:60]}'")
    except Exception as e:
        if verbose:
            print(f"    HN Hiring: thread lookup error — {e}")
        return results

    # Fetch comments (job postings) — pages until exhausted or limit
    tpm_keywords = [
        "technical program manager", "engineering program manager",
        "staff tpm", "principal tpm", "program manager",
        "tpm |", "| tpm", ", tpm", "tpm,",
        "senior product manager", "staff product manager",
        "principal product manager", "group product manager",
        "technical product manager",
    ]

    for page in range(6):  # max 600 comments
        try:
            url = (
                f"https://hn.algolia.com/api/v1/search"
                f"?tags=comment,story_{thread_id}&hitsPerPage=100&page={page}"
            )
            r = requests.get(url, headers=HEADERS, timeout=15)
            if r.status_code != 200:
                break
            data = r.json()
            comments = data.get("hits", [])

            for comment in comments:
                raw_html = comment.get("comment_text", "") or ""
                text_lower = raw_html.lower()
                if not any(k in text_lower for k in tpm_keywords):
                    continue

                # Strip HTML tags to get plain text
                soup = BeautifulSoup(raw_html, "html.parser")
                plain = soup.get_text(" ", strip=True)

                # Extract any hyperlinks as the apply URL
                links = [a.get("href") for a in soup.find_all("a", href=True)
                         if a.get("href", "").startswith("http")]
                job_url = links[0] if links else (
                    f"https://news.ycombinator.com/item?id={comment.get('objectID')}"
                )

                # Parse "Company | Location | Role | ..." format
                # HN comments vary widely; scan all pipe-delimited parts
                first_line = plain.split("\n")[0].strip()
                parts = [p.strip() for p in first_line.split("|")]

                company = parts[0] if parts else ""
                if not company or len(company) > 80:
                    continue

                # Find the title in any pipe-delimited part
                title = ""
                location = ""
                for i, part in enumerate(parts[1:], 1):
                    if title_ok(part) and not title:
                        title = part[:100]
                    elif not location and i == 1 and not title_ok(part):
                        # Second part that isn't a job title is likely location
                        loc_lower = part.lower()
                        if any(x in loc_lower for x in
                               ["remote", "ma", "boston", "new york", "sf",
                                "san francisco", "seattle", "austin", "ca", "ny", "wa"]):
                            location = part[:80]

                if not title:
                    # Scan full text for TPM keyword
                    for kw in tpm_keywords:
                        if kw in text_lower:
                            title = "Technical Program Manager"
                            break
                if not title:
                    continue

                results.append({
                    "title": title, "company": company[:80],
                    "location": location[:80] if location else "Remote",
                    "url": job_url, "salary_raw": "", "source": "hn_hiring",
                })

            if data.get("nbPages", 0) <= page + 1:
                break
            sleep(0.5, 1.5)

        except Exception as e:
            if verbose:
                print(f"    HN Hiring: page {page} error — {e}")
            break

    if verbose:
        print(f"    HN Hiring: {len(results)} TPM mentions found")

    # Deduplicate by URL
    seen = set()
    return [j for j in results if j["url"] not in seen and not seen.add(j["url"])]


# ══════════════════════════════════════════════════════════════════════════════
# MAIN RUNNER
# ══════════════════════════════════════════════════════════════════════════════
def run(boards=None, location="Boston, MA", verbose=False):
    """
    Run all (or specified) job board scrapers and save results to jobs.db.
    Returns dict of {board: count_new_jobs}.
    """
    if boards is None:
        boards = ["linkedin", "indeed", "wellfound", "dice", "builtin_national",
                  "remoteok", "hn_hiring"]

    con = get_db()
    counts = {}

    scraper_map = {
        "linkedin":         lambda: scrape_linkedin(location, verbose),
        "indeed":           lambda: scrape_indeed(location, verbose),
        "wellfound":        lambda: scrape_wellfound(verbose),
        "dice":             lambda: scrape_dice(location, verbose),
        "builtin_national": lambda: scrape_builtin_national(verbose),
        "remoteok":         lambda: scrape_remoteok(verbose),
        "hn_hiring":        lambda: scrape_hn_hiring(verbose),
    }

    for board in boards:
        if board not in scraper_map:
            print(f"  Unknown board: {board}")
            continue
        if verbose:
            print(f"\n  Scraping {board}...")
        try:
            jobs = scraper_map[board]()
        except Exception as e:
            print(f"  {board} scraper crashed: {e}")
            counts[board] = 0
            continue

        new_count = 0
        for j in jobs:
            sal_min = j.get("salary_min")
            sal_max = j.get("salary_max")
            if sal_min is None or sal_max is None:
                sal_min, sal_max, _ = parse_salary(j.get("salary_raw", ""))
            is_new = upsert_job(
                con,
                j["title"], j["company"], j["location"],
                j["url"], j.get("salary_raw", ""),
                sal_min, sal_max, board,
                role_type=j.get("role_type"),
                direct_url=j.get("direct_url", ""),
                posted_date=j.get("posted_date", ""),
            )
            if is_new:
                new_count += 1
                if verbose:
                    sal_str = f"  {j.get('salary_raw','')}" if j.get("salary_raw") else ""
                    print(f"    + {j['title']} @ {j['company']} ({j['location']}){sal_str}")

        counts[board] = new_count
        if verbose:
            print(f"  {board}: {len(jobs)} found, {new_count} new")

    con.close()
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Scrape job boards for TPM roles")
    parser.add_argument("--board", nargs="+",
                        choices=["linkedin", "indeed", "wellfound", "dice",
                                 "builtin_national", "remoteok", "hn_hiring"],
                        help="Which boards to scrape (default: all)")
    parser.add_argument("--location", default="Boston, MA")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    print(f"\nJob board scraper — {datetime.now():%Y-%m-%d %H:%M}")
    print(f"Location: {args.location}")
    print("=" * 50)

    counts = run(boards=args.board, location=args.location, verbose=True)

    print("\n" + "=" * 50)
    total = sum(counts.values())
    for board, n in counts.items():
        print(f"  {board:20s} {n:4d} new jobs")
    print(f"  {'TOTAL':20s} {total:4d} new jobs")
