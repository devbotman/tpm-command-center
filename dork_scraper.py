"""
dork_scraper.py — Native ATS platform scrapers for Lever, Ashby, SmartRecruiters
==================================================================================
Supplements scraper.py by handling ATS platforms not covered there.
Reads custom_targets.json to find known companies on these platforms,
then calls each platform's public job listing API (no auth required).

Also includes a fallback web-search-based discovery for finding new
companies on these platforms (if a search API key is configured).

Platforms covered:
  - Lever     (api.lever.co/v0/postings/{slug})
  - Ashby     (api.ashbyhq.com/posting-api/job-board/{slug}/published-jobs)
  - SmartRecruiters (api.smartrecruiters.com/v1/companies/{slug}/postings)
  - iCIMS     (public career page HTML scraping)

Usage:
    python dork_scraper.py [--verbose] [--dry-run]
"""

import json
import re
import sqlite3
import sys
import time
import random
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, urlencode, parse_qs, quote_plus, unquote

import requests
from bs4 import BeautifulSoup

from common import parse_salary, classify_role_type
from lifecycle import touch_seen

DB_PATH      = Path(__file__).parent / "jobs.db"
TARGETS_FILE = Path(__file__).parent / "custom_targets.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "application/json, text/html, */*",
}

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
    "refId", "trackingId", "trk", "trkCode", "trkInfo",
    "from", "hl", "src", "ref", "gh_src",
}


def title_ok(title: str, company: str = "") -> bool:
    """True if title classifies as TPM or PM (via common.classify_role_type)."""
    return classify_role_type(title, company) is not None


def sleep(lo=1.0, hi=2.5):
    time.sleep(random.uniform(lo, hi))


def strip_tracking(url: str) -> str:
    try:
        p = urlparse(url)
        params = {k: v for k, v in parse_qs(p.query, keep_blank_values=False).items()
                  if k not in TRACKING_PARAMS}
        return p._replace(query=urlencode({k: v[0] for k, v in params.items()})).geturl()
    except Exception:
        return url


def get_db():
    con = sqlite3.connect(str(DB_PATH))
    con.row_factory = sqlite3.Row
    return con


def upsert(con, title, company, location, url, salary_raw, source,
           salary_min=None, salary_max=None, role_type=None):
    if role_type is None:
        role_type = classify_role_type(title, company)
    try:
        con.execute("""
            INSERT INTO jobs
                (title, company, location, url, salary_min, salary_max, salary_raw,
                 role_type, source, found_date, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new')
        """, (title, company, location, strip_tracking(url),
              salary_min, salary_max, salary_raw, role_type, source,
              datetime.now().strftime("%Y-%m-%d")))
        con.commit()
        return True
    except sqlite3.IntegrityError:
        touch_seen(con, strip_tracking(url))  # already stored: still posted
        con.commit()
        return False


def load_targets() -> dict:
    try:
        return json.loads(TARGETS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ── Lever ─────────────────────────────────────────────────────────────────────
def slug_from_lever_url(url: str) -> str:
    """Extract company slug from https://jobs.lever.co/slug URL."""
    return url.rstrip("/").split("jobs.lever.co/")[-1].split("/")[0]


def scrape_lever_company(slug: str, company_name: str, verbose=False) -> list[dict]:
    """
    Fetch all public jobs for a Lever company via their public API.
    Returns list of matching job dicts.
    """
    api = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    try:
        r = requests.get(api, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            if verbose:
                print(f"    Lever {slug}: HTTP {r.status_code}")
            return []
        postings = r.json()
    except Exception as e:
        if verbose:
            print(f"    Lever {slug}: error — {e}")
        return []

    results = []
    for p in postings:
        title = p.get("text", "")
        if not title or not title_ok(title, company_name):
            continue
        cats = p.get("categories", {})
        location = cats.get("location") or ""
        all_locs = cats.get("allLocations") or []
        if not location and all_locs:
            location = "; ".join(all_locs)
        posting_url = p.get("hostedUrl") or f"https://jobs.lever.co/{slug}/{p.get('id','')}"
        desc_text = p.get("descriptionPlain") or p.get("description") or ""
        sal_min, sal_max, sal_raw = parse_salary(desc_text)
        results.append({
            "title": title,
            "company": company_name,
            "location": location,
            "url": posting_url,
            "salary_min": sal_min,
            "salary_max": sal_max,
            "salary_raw": sal_raw,
            "role_type": classify_role_type(title, company_name),
            "source": "lever",
        })
    return results


# ── Ashby ─────────────────────────────────────────────────────────────────────
def slug_from_ashby_url(url: str) -> str:
    """Extract company handle from https://jobs.ashby.com/handle URL."""
    return url.rstrip("/").split("jobs.ashbyhq.com/")[-1].split("/")[0]


def scrape_ashby_company(slug: str, company_name: str, verbose=False) -> list[dict]:
    """
    Fetch all published jobs for an Ashby company via their public API.
    Endpoint: https://api.ashbyhq.com/posting-api/job-board/{slug}
    Returns {"jobs": [...]} with location and secondaryLocations.
    """
    api = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    try:
        r = requests.get(api, headers={**HEADERS, "Accept": "application/json"}, timeout=15)
        if r.status_code != 200:
            if verbose:
                print(f"    Ashby {slug}: HTTP {r.status_code}")
            return []
        data = r.json()
        postings = data.get("jobs", []) if isinstance(data, dict) else []
    except Exception as e:
        if verbose:
            print(f"    Ashby {slug}: error — {e}")
        return []

    results = []
    for p in (postings or []):
        title = p.get("title", "") or p.get("name", "")
        if not title or not title_ok(title, company_name):
            continue
        # Primary location string (e.g. "Remote (US)", "San Francisco, CA")
        location = p.get("location") or ""
        # If no location, build from secondaryLocations
        if not location:
            sec = p.get("secondaryLocations") or []
            parts = [s.get("location", "") for s in sec if s.get("location")]
            location = "; ".join(parts)
        job_id = p.get("id") or ""
        job_url = f"https://jobs.ashbyhq.com/{slug}/{job_id}"
        comp = p.get("compensation") or {}
        sal_min, sal_max, sal_raw = parse_salary(
            comp.get("compensationTierSummary", "") if isinstance(comp, dict) else ""
        )
        results.append({
            "title": title,
            "company": company_name,
            "location": location,
            "url": job_url,
            "salary_min": sal_min,
            "salary_max": sal_max,
            "salary_raw": sal_raw,
            "role_type": classify_role_type(title, company_name),
            "source": "ashby",
        })
    return results


# ── SmartRecruiters ───────────────────────────────────────────────────────────
def slug_from_smartrecruiters_url(url: str) -> str:
    """Extract company slug from https://jobs.smartrecruiters.com/Slug URL."""
    return url.rstrip("/").split("jobs.smartrecruiters.com/")[-1].split("/")[0]


def scrape_smartrecruiters_company(slug: str, company_name: str, verbose=False) -> list[dict]:
    """
    Fetch jobs from SmartRecruiters public API.
    """
    api = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
    try:
        r = requests.get(api, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            if verbose:
                print(f"    SmartRecruiters {slug}: HTTP {r.status_code}")
            return []
        data = r.json()
        postings = data.get("content", [])
    except Exception as e:
        if verbose:
            print(f"    SmartRecruiters {slug}: error — {e}")
        return []

    results = []
    for p in (postings or []):
        title = p.get("name", "")
        if not title or not title_ok(title, company_name):
            continue
        loc = p.get("location", {})
        if isinstance(loc, dict):
            city = loc.get("city") or ""
            region = loc.get("region") or ""
            remote = loc.get("remote", False)
            location = ", ".join(x for x in [city, region] if x) or ("Remote" if remote else "")
        else:
            location = ""
        job_id = p.get("id") or p.get("uuid") or ""
        job_url = f"https://jobs.smartrecruiters.com/{slug}/{job_id}"
        results.append({
            "title": title,
            "company": company_name,
            "location": location,
            "url": job_url,
            "salary_min": None,
            "salary_max": None,
            "salary_raw": "",
            "role_type": classify_role_type(title, company_name),
            "source": "smartrecruiters",
        })
    return results


# ── iCIMS ─────────────────────────────────────────────────────────────────────
def scrape_icims_page(career_url: str, company_name: str, verbose=False) -> list[dict]:
    """
    Scrape iCIMS career page HTML for TPM/PM roles.
    iCIMS doesn't have a simple public API, so we scrape the search results page.
    Some iCIMS tenants (e.g. Waters Corporation) return 405 for plain requests —
    likely server-side blocking of non-browser clients. Fall back to a Playwright
    render (matches the pattern already used for Workday) when that happens.
    """
    # Build search URL with TPM keyword
    base = career_url.rstrip("/")
    search_terms = ["technical+program+manager", "engineering+program+manager"]
    results = []
    session = requests.Session()
    session.headers.update(HEADERS)
    got_405 = False

    for term in search_terms:
        try:
            # iCIMS search URL pattern
            if "icims.com" in base:
                url = f"{base}?searchCategory=&searchLocation=&searchKeyword={term}"
            else:
                url = base
            r = session.get(url, timeout=15)
            if r.status_code == 405:
                got_405 = True
                continue
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            # iCIMS job listings
            for row in (soup.select("article.iCIMS_JobsTable_Job") or
                        soup.select("li[class*='job']") or
                        soup.select("div[class*='job-result']")):
                title_el = (row.select_one("a[class*='title']") or
                            row.select_one("h2") or row.select_one("h3") or
                            row.select_one("a"))
                if not title_el:
                    continue
                title = title_el.get_text(strip=True)
                if not title or not title_ok(title, company_name):
                    continue
                href = title_el.get("href", "")
                if href and not href.startswith("http"):
                    from urllib.parse import urljoin
                    href = urljoin(url, href)
                loc_el = row.select_one("[class*='location']") or row.select_one("[class*='Location']")
                location = loc_el.get_text(strip=True) if loc_el else ""
                results.append({
                    "title": title, "company": company_name,
                    "location": location, "url": href,
                    "salary_min": None, "salary_max": None, "salary_raw": "",
                    "role_type": classify_role_type(title, company_name),
                    "source": "icims",
                })
        except Exception as e:
            if verbose:
                print(f"    iCIMS {company_name}: error — {e}")
        sleep(1.5, 3)

    if got_405 and not results:
        if verbose:
            print(f"    iCIMS {company_name}: got 405 via requests, falling back to Playwright")
        try:
            from custom_targets import scrape_generic_playwright
            pw_jobs = scrape_generic_playwright(company_name, base)
            for j in pw_jobs:
                title = j.get("title", "")
                if not title or not title_ok(title, company_name):
                    continue
                results.append({
                    "title": title, "company": company_name,
                    "location": j.get("location", ""), "url": j.get("url", ""),
                    "salary_min": None, "salary_max": None, "salary_raw": "",
                    "role_type": classify_role_type(title, company_name),
                    "source": "icims",
                })
        except Exception as e:
            if verbose:
                print(f"    iCIMS {company_name}: Playwright fallback failed — {e}")

    seen = set()
    return [j for j in results if j["url"] and j["url"] not in seen and not seen.add(j["url"])]


# ── Playwright helper (re-use job_boards._pw_get if available) ────────────────
def _pw_get(url, wait_selector=None, timeout=25000):
    try:
        from job_boards import _pw_get as jb_pw_get
        return jb_pw_get(url, wait_selector=wait_selector, timeout=timeout)
    except Exception:
        return None, {}


# ── Add new company to custom_targets.json ────────────────────────────────────
def _add_to_targets(slug: str, platform: str, career_url: str):
    """Add a newly discovered company to custom_targets.json if not already present."""
    try:
        targets = load_targets()
        key = re.sub(r"[^a-z0-9]+", "_", slug.lower()).strip("_")
        if key in targets:
            return
        name = slug.replace("-", " ").title()
        targets[key] = {
            "name": name,
            "career_url": career_url,
            "platform": platform,
            "platform_cfg": None,
            "last_scraped": None,
            "job_count": 0,
            "added": datetime.now().strftime("%Y-%m-%d"),
            "discovery": {"source": "dork_scraper:discover"},
        }
        TARGETS_FILE.write_text(json.dumps(targets, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════════════════════
# DISCOVERY: Google Playwright → new Lever + Ashby companies
# ══════════════════════════════════════════════════════════════════════════════
GOOGLE_DORK_QUERIES = {
    "lever": [
        'site:jobs.lever.co "technical program manager" "boston" OR "remote"',
        'site:jobs.lever.co "engineering program manager" OR "staff TPM" "remote"',
    ],
    "ashby": [
        'site:jobs.ashbyhq.com "technical program manager" "remote" OR "boston"',
        'site:jobs.ashbyhq.com "engineering program manager" OR "staff TPM"',
    ],
}


def discover_via_google(verbose=False) -> list[dict]:
    """
    Playwright + Google site: search for Lever/Ashby companies we don't know about.
    Google returns result links even on soft CAPTCHA pages.
    Adds newly found companies to custom_targets.json automatically.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        if verbose:
            print("    Discovery: Playwright not available")
        return []

    targets = load_targets()
    known = {
        "lever": {slug_from_lever_url(t.get("career_url", ""))
                  for t in targets.values() if "jobs.lever.co" in str(t.get("career_url", ""))},
        "ashby": {slug_from_ashby_url(t.get("career_url", ""))
                  for t in targets.values() if "ashbyhq.com" in str(t.get("career_url", ""))},
    }

    discovered_jobs = []
    DOMAINS = {"lever": "jobs.lever.co", "ashby": "jobs.ashbyhq.com"}

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        ctx = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            locale="en-US",
            viewport={"width": 1280, "height": 800},
        )
        page = ctx.new_page()

        for platform, queries in GOOGLE_DORK_QUERIES.items():
            domain = DOMAINS[platform]
            found_urls: set[str] = set()

            for query in queries:
                try:
                    page.goto(
                        f"https://www.google.com/search?q={quote_plus(query)}",
                        wait_until="domcontentloaded", timeout=20000,
                    )
                    page.wait_for_timeout(2000)
                    html = page.content()
                    soup = BeautifulSoup(html, "html.parser")

                    for a in soup.find_all("a", href=True):
                        href = a["href"]
                        if "/url?q=" in href:
                            clean = unquote(href.split("/url?q=")[1].split("&")[0])
                            if domain in clean:
                                found_urls.add(clean.split("#")[0])
                        elif domain in href and href.startswith("http"):
                            found_urls.add(href.split("#")[0])

                    if verbose:
                        print(f"    Google [{platform}] '{query[:55]}...' → {len(found_urls)} URLs")
                except Exception as e:
                    if verbose:
                        print(f"    Google [{platform}] error: {e}")
                sleep(8, 12)  # polite delay

            # Resolve each new URL → fetch jobs for new companies
            for url in found_urls:
                if not is_job_url(url, platform):
                    continue
                slug = (slug_from_lever_url(url) if platform == "lever"
                        else slug_from_ashby_url(url))
                if not slug or slug in known[platform]:
                    continue
                # New company — fetch all their TPM postings
                if platform == "lever":
                    jobs = scrape_lever_company(slug, slug.replace("-", " ").title(), verbose=False)
                else:
                    jobs = scrape_ashby_company(slug, slug.replace("-", " ").title(), verbose=False)
                if jobs:
                    discovered_jobs.extend(jobs)
                    known[platform].add(slug)
                    _add_to_targets(slug, platform, f"https://{domain}/{slug}")
                    if verbose:
                        print(f"    + NEW [{platform}] {slug}: {len(jobs)} TPM role(s)")
                sleep(1, 2)

        browser.close()

    return discovered_jobs


# ══════════════════════════════════════════════════════════════════════════════
# DISCOVERY: SmartRecruiters global job search
# ══════════════════════════════════════════════════════════════════════════════
def discover_smartrecruiters_global(verbose=False) -> list[dict]:
    """
    Use Playwright to render SmartRecruiters global search, finding TPM roles
    across ALL companies on their platform (not just our 402 targets).
    Adds new companies to custom_targets.json automatically.
    """
    targets = load_targets()
    known_sr = {
        slug_from_smartrecruiters_url(t.get("career_url", ""))
        for t in targets.values()
        if "smartrecruiters.com" in str(t.get("career_url", ""))
    }

    results = []
    for query in ["technical program manager", "engineering program manager"]:
        url = f"https://jobs.smartrecruiters.com/search?keyword={quote_plus(query)}"
        html, _ = _pw_get(url, timeout=25000)
        if not html:
            continue
        soup = BeautifulSoup(html, "html.parser")

        # SR renders jobs in li.job-ad or similar
        cards = (soup.select("li.job-ad") or
                 soup.select("[class*='jobResult']") or
                 soup.select("article[class*='job']"))
        if verbose:
            print(f"    SR global '{query}': {len(cards)} cards")

        for card in cards:
            title_el = (card.select_one("h4.job-ad-title") or
                        card.select_one("h3") or card.select_one("h4") or
                        card.select_one("a"))
            link_el = card.select_one("a[href]")
            company_el = (card.select_one("[class*='company']") or
                          card.select_one("[class*='employer']"))
            if not title_el:
                continue
            title = title_el.get_text(strip=True)
            if not title or not title_ok(title):
                continue
            href = link_el.get("href", "") if link_el else ""
            if href and not href.startswith("http"):
                href = "https://jobs.smartrecruiters.com" + href
            slug = slug_from_smartrecruiters_url(href) if href else ""
            company = (company_el.get_text(strip=True) if company_el
                       else slug.replace("-", " ").title())
            loc_el = card.select_one("[class*='location']")
            location = loc_el.get_text(strip=True) if loc_el else ""
            results.append({
                "title": title, "company": company, "location": location,
                "url": href, "salary_min": None, "salary_max": None, "salary_raw": "",
                "role_type": classify_role_type(title, company), "source": "smartrecruiters",
            })
            if slug and slug not in known_sr:
                _add_to_targets(slug, "smartrecruiters",
                                f"https://jobs.smartrecruiters.com/{slug}")
                known_sr.add(slug)
                if verbose:
                    print(f"    + NEW [SR] {slug}")
        sleep(3, 5)

    return results


# ══════════════════════════════════════════════════════════════════════════════
# DISCOVERY: Y Combinator WorkAtAStartup
# ══════════════════════════════════════════════════════════════════════════════
def discover_yc(verbose=False) -> list[dict]:
    """
    Scrape Y Combinator WorkAtAStartup job board for TPM roles via Playwright.
    High signal for growth-stage YC companies hiring Staff-level TPMs.
    """
    results = []
    url = ("https://www.workatastartup.com/jobs"
           "?jobType=fulltime&search=program+manager&remote=any")
    html, _ = _pw_get(url, timeout=30000)
    if not html:
        if verbose:
            print("    YC: no HTML returned")
        return results

    soup = BeautifulSoup(html, "html.parser")

    # WorkAtAStartup renders job rows with company + role info
    for card in (soup.select("div.job") or
                 soup.select("div[class*='JobCard']") or
                 soup.select("li[class*='job']") or
                 soup.select("div[class*='listing']")):
        title_el = (card.select_one("a[href*='/jobs/']") or
                    card.select_one("h3") or card.select_one("h4"))
        company_el = (card.select_one("a[href*='/companies/']") or
                      card.select_one("[class*='company']") or card.select_one("h2"))
        if not title_el:
            continue
        title = title_el.get_text(strip=True)
        if not title or not title_ok(title):
            continue
        href = title_el.get("href", "") if hasattr(title_el, "get") else ""
        if href and not href.startswith("http"):
            href = "https://www.workatastartup.com" + href
        company = company_el.get_text(strip=True) if company_el else ""
        loc_el = card.select_one("[class*='location']") or card.select_one("[class*='remote']")
        location = loc_el.get_text(strip=True) if loc_el else "Remote"
        results.append({
            "title": title, "company": company, "location": location,
            "url": href or url, "salary_min": None, "salary_max": None, "salary_raw": "",
            "role_type": classify_role_type(title, company), "source": "yc_hiring",
        })

    if verbose:
        print(f"    YC WorkAtAStartup: {len(results)} TPM roles found")
    return results


# ══════════════════════════════════════════════════════════════════════════════
# DISCOVERY RUNNER (weekly cadence)
# ══════════════════════════════════════════════════════════════════════════════
DISCOVERY_STAMP = Path(__file__).parent / ".last_ats_discovery"


def discover(verbose=False, force=False) -> dict:
    """
    Run all discovery scrapers to find new companies and jobs.
    Runs at most once per 6 days unless force=True.
    Returns {source: new_jobs_count}.
    """
    if not force and DISCOVERY_STAMP.exists():
        age_days = (time.time() - DISCOVERY_STAMP.stat().st_mtime) / 86400
        if age_days < 6:
            if verbose:
                print(f"    ATS Discovery: skipping (ran {age_days:.1f}d ago)")
            return {}

    con = get_db()
    counts: dict[str, int] = {}

    if verbose:
        print("    ATS Discovery: Google Playwright (Lever + Ashby)...")
    google_jobs = discover_via_google(verbose)
    for j in google_jobs:
        src = j.get("source", "lever")
        if upsert(con, j["title"], j["company"], j["location"],
                  j["url"], j.get("salary_raw", ""), src):
            counts[src] = counts.get(src, 0) + 1

    if verbose:
        print("    ATS Discovery: SmartRecruiters global search...")
    for j in discover_smartrecruiters_global(verbose):
        if upsert(con, j["title"], j["company"], j["location"],
                  j["url"], j.get("salary_raw", ""), "smartrecruiters"):
            counts["smartrecruiters"] = counts.get("smartrecruiters", 0) + 1

    if verbose:
        print("    ATS Discovery: YC WorkAtAStartup...")
    for j in discover_yc(verbose):
        if upsert(con, j["title"], j["company"], j["location"],
                  j["url"], j.get("salary_raw", ""), "yc_hiring"):
            counts["yc_hiring"] = counts.get("yc_hiring", 0) + 1

    con.close()
    DISCOVERY_STAMP.write_text(datetime.now().isoformat())

    total = sum(counts.values())
    if verbose:
        print(f"    ATS Discovery complete: {total} new jobs, "
              f"{sum(1 for v in counts.values() if v)} sources with hits")
    return counts


# ── Main runner ────────────────────────────────────────────────────────────────
def run(verbose=False, dry_run=False) -> dict:
    """
    Scrape all Lever/Ashby/SmartRecruiters/iCIMS companies from custom_targets.json.
    Returns {platform: new_jobs_count}.
    """
    targets = load_targets()
    con = get_db()
    counts = {"lever": 0, "ashby": 0, "smartrecruiters": 0, "icims": 0}

    for key, t in targets.items():
        platform = str(t.get("platform") or "")
        name = t.get("name") or key.replace("_", " ").title()
        career_url = t.get("career_url") or ""

        if platform == "lever" and "jobs.lever.co" in career_url:
            slug = slug_from_lever_url(career_url)
            if not slug:
                continue
            if verbose:
                print(f"    Lever: {name} ({slug})")
            jobs = [] if dry_run else scrape_lever_company(slug, name, verbose)
            for j in jobs:
                if upsert(con, j["title"], j["company"], j["location"],
                          j["url"], j["salary_raw"], "lever",
                          j.get("salary_min"), j.get("salary_max"), j.get("role_type")):
                    counts["lever"] += 1
                    if verbose:
                        print(f"      + {j['title']} ({j['location']})")
            sleep(0.8, 1.5)

        elif platform == "ashby" and "ashbyhq.com" in career_url:
            slug = slug_from_ashby_url(career_url)
            if not slug:
                continue
            if verbose:
                print(f"    Ashby: {name} ({slug})")
            jobs = [] if dry_run else scrape_ashby_company(slug, name, verbose)
            for j in jobs:
                if upsert(con, j["title"], j["company"], j["location"],
                          j["url"], j["salary_raw"], "ashby",
                          j.get("salary_min"), j.get("salary_max"), j.get("role_type")):
                    counts["ashby"] += 1
                    if verbose:
                        print(f"      + {j['title']} ({j['location']})")
            sleep(0.8, 1.5)

        elif platform == "smartrecruiters" and "smartrecruiters.com" in career_url:
            slug = slug_from_smartrecruiters_url(career_url)
            if not slug:
                continue
            if verbose:
                print(f"    SmartRecruiters: {name} ({slug})")
            jobs = [] if dry_run else scrape_smartrecruiters_company(slug, name, verbose)
            for j in jobs:
                if upsert(con, j["title"], j["company"], j["location"],
                          j["url"], j["salary_raw"], "smartrecruiters",
                          j.get("salary_min"), j.get("salary_max"), j.get("role_type")):
                    counts["smartrecruiters"] += 1
                    if verbose:
                        print(f"      + {j['title']} ({j['location']})")
            sleep(0.8, 1.5)

        elif platform == "icims" and "icims.com" in career_url:
            if verbose:
                print(f"    iCIMS: {name}")
            jobs = [] if dry_run else scrape_icims_page(career_url, name, verbose)
            for j in jobs:
                if upsert(con, j["title"], j["company"], j["location"],
                          j["url"], j["salary_raw"], "icims",
                          j.get("salary_min"), j.get("salary_max"), j.get("role_type")):
                    counts["icims"] += 1
                    if verbose:
                        print(f"      + {j['title']} ({j['location']})")

    con.close()
    return counts


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(
        description="ATS platform scrapers + discovery: Lever, Ashby, SmartRecruiters, iCIMS, YC"
    )
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--dry-run", action="store_true",
                        help="List known companies only, don't fetch or save")
    parser.add_argument("--discover", action="store_true",
                        help="Run discovery scrapers (Google/SR/YC) to find NEW companies")
    parser.add_argument("--force-discover", action="store_true",
                        help="Force discovery even if ran recently")
    args = parser.parse_args()

    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    print(f"\nATS Platform Scraper — {datetime.now():%Y-%m-%d %H:%M}")
    print("=" * 50)

    all_counts: dict[str, int] = {}

    # Known-company scraping (always runs)
    known_counts = run(verbose=args.verbose, dry_run=args.dry_run)
    all_counts.update(known_counts)

    # Discovery (opt-in or forced)
    if args.discover or args.force_discover:
        print("\n  Running discovery scrapers...")
        disc_counts = discover(verbose=True, force=args.force_discover)
        for k, v in disc_counts.items():
            all_counts[f"discovery_{k}"] = all_counts.get(f"discovery_{k}", 0) + v

    print("\n" + "=" * 50)
    total = sum(all_counts.values())
    for src, n in all_counts.items():
        if n or args.verbose:
            print(f"  {src:24s} {n:4d} new jobs")
    print(f"  {'TOTAL':24s} {total:4d} new jobs")
