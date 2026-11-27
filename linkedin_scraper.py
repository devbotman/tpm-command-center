"""
linkedin_scraper.py — LinkedIn Job Scraper (Authenticated)
===========================================================
Logs into LinkedIn with real browser, scrapes Jobs tab for TPM/PM roles.

Setup: Create C:\\TPM\\.env with:
    LINKEDIN_EMAIL=your@email.com
    LINKEDIN_PASSWORD=yourpassword

Run: python linkedin_scraper.py
     python linkedin_scraper.py --dry-run
"""
import json, os, re, sqlite3, sys, time
from datetime import datetime
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
    from bs4 import BeautifulSoup
except ImportError:
    print("[!] pip install playwright beautifulsoup4"); sys.exit(1)

from common import classify_role_type
from lifecycle import touch_seen, normalize_date

DB_PATH      = Path(__file__).parent / "jobs.db"
SESSION_FILE = Path(__file__).parent / "linkedin_session.json"
CREDS_FILE   = Path(__file__).parent / ".env"

QUERIES = [
    "technical program manager",
    "technical project manager",
    "product manager",
    "TPM",
    "business operations manager",
]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")


def load_creds():
    email = os.environ.get("LINKEDIN_EMAIL","")
    pw    = os.environ.get("LINKEDIN_PASSWORD","")
    if not (email and pw) and CREDS_FILE.exists():
        for line in CREDS_FILE.read_text().splitlines():
            if line.startswith("LINKEDIN_EMAIL="):
                email = line.split("=",1)[1].strip().strip('"')
            elif line.startswith("LINKEDIN_PASSWORD="):
                pw = line.split("=",1)[1].strip().strip('"')
    if not (email and pw):
        print("\n[!] Create C:\\TPM\\.env:\n    LINKEDIN_EMAIL=you@email.com\n    LINKEDIN_PASSWORD=pass\n")
        sys.exit(1)
    return email, pw


def is_tpm_title(title, company=""):
    """Backward-compatible wrapper — True for TPM or PM match (common.classify_role_type)."""
    return classify_role_type(title, company) is not None


def detect_level(title):
    t = title.lower()
    if any(w in t for w in ["principal","distinguished"]): return "Principal"
    if "staff" in t: return "Staff"
    if any(w in t for w in ["senior","sr.","lead"]): return "Senior"
    if any(w in t for w in ["director","head of","vp"]): return "Director+"
    return "Mid"


def _parse_card(link, source="linkedin.com") -> dict | None:
    """
    Parse a LinkedIn job card. Confirmed selectors from live HTML:
      Company:  .artdeco-entity-lockup__subtitle span
      Location: .artdeco-entity-lockup__caption li span
      Salary:   .artdeco-entity-lockup__metadata li span  ($134K/yr - $184K/yr)
      Title:    aria-label on the <a> tag (strip 'with verification')
    """
    try:
        href = link.get("href", "")
        jid_m = re.search(r"/jobs/view/(\d+)", href)
        if not jid_m:
            return None
        jid = jid_m.group(1)

        # Title from aria-label
        aria = link.get("aria-label", "")
        raw  = re.sub(r"\s+with\s+verification.*$", "", aria, flags=re.I).strip()
        if not raw:
            raw = link.get_text(" ", strip=True)
            raw = re.sub(r"\s+with\s+verification.*$", "", raw, flags=re.I).strip()
        # Remove duplicated segments "Foo Bar, Foo Bar" -> "Foo Bar"
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) >= 2 and parts[0].lower() == parts[1].lower():
            parts = parts[1:]
        title = parts[0].strip() if parts else raw

        if not title:
            return None

        card = link.find_parent(attrs={"data-job-id": True}) or link.find_parent("li")
        company = "Unknown"
        location = ""
        sal_min = sal_max = None
        sal_raw = ""

        posted_raw = ""
        if card:
            sub = card.select_one(".artdeco-entity-lockup__subtitle span")
            if sub:
                company = sub.get_text(strip=True)
            if not company or company == "Unknown":
                # Other LinkedIn card layouts (guest search, older markup)
                for sel in (".job-card-container__primary-description",
                            ".job-card-container__company-name",
                            ".base-search-card__subtitle", "h4"):
                    el = card.select_one(sel)
                    if el and el.get_text(strip=True):
                        company = el.get_text(" ", strip=True)
                        break
            # Posting date: <time datetime="2026-11-20">1 week ago</time>
            t = card.select_one("time")
            if t is not None:
                posted_raw = t.get("datetime") or t.get_text(" ", strip=True)
            if not posted_raw:
                pm = re.search(r"(\d+\+?|an?)\s+(minutes?|hours?|days?|weeks?|months?)\s+ago",
                               card.get_text(" ", strip=True), re.I)
                if pm:
                    posted_raw = pm.group(0)

            cap = card.select_one(".artdeco-entity-lockup__caption li span")
            if cap:
                location = cap.get_text(strip=True)

            meta = card.select_one(".artdeco-entity-lockup__metadata li span")
            if meta:
                sal_text = meta.get_text(strip=True)
                m = re.search(r"\$?([\d.]+)[kK](?:/yr)?.*?[-\u2013]\s*\$?([\d.]+)[kK]", sal_text, re.I)
                if m:
                    sal_min = int(float(m.group(1)) * 1000)
                    sal_max = int(float(m.group(2)) * 1000)
                    sal_raw = f"${sal_min//1000}k\u2013${sal_max//1000}k"

        loc_l = location.lower()
        wt = "Remote" if "remote" in loc_l else "Hybrid" if "hybrid" in loc_l else "On-site" if "on-site" in loc_l else ""

        return {
            "company":    company,
            "title":      title,
            "location":   location,
            "work_type":  wt,
            "level":      detect_level(title),
            "role_type":  classify_role_type(title, company),
            "salary_min": sal_min,
            "salary_max": sal_max,
            "salary_raw": sal_raw,
            "url":        f"https://www.linkedin.com/jobs/view/{jid}/",
            "source":     source,
            "job_id":     jid,
            "found_date": datetime.now().strftime("%Y-%m-%d"),
            "posted_date": normalize_date(posted_raw),
        }
    except Exception:
        return None


def _scroll_and_load(page, max_scrolls=20, pause_ms=2000):
    """
    Scroll to bottom repeatedly until no new job links appear.
    Also clicks 'See more jobs' / 'Show more' buttons if present.
    Returns total job link count found.
    """
    prev_count = 0
    stale_rounds = 0

    for i in range(max_scrolls):
        # Scroll to bottom
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(pause_ms)

        # Try clicking "See more jobs" or "Show more results" buttons
        for btn_sel in [
            "button.infinite-scroller__show-more-button",
            "button[aria-label*='more jobs']",
            "button[aria-label*='See more']",
            "button.see-more-jobs",
            ".jobs-search-results-list__load-more button",
        ]:
            try:
                btn = page.query_selector(btn_sel)
                if btn and btn.is_visible():
                    btn.click()
                    page.wait_for_timeout(1500)
            except Exception:
                pass

        # Count current job links
        count = page.evaluate("document.querySelectorAll(\"a[href*='/jobs/view/']\").length")
        if count == prev_count:
            stale_rounds += 1
            if stale_rounds >= 3:
                break  # no new cards after 3 scrolls — we're done
        else:
            stale_rounds = 0
        prev_count = count

    return prev_count


def scrape_top_picks(page, limit=50) -> list[dict]:
    """
    Scrape LinkedIn Top Picks — personalized recommendations.
    Scrolls aggressively until no new cards load.
    """
    jobs = []
    seen = set()
    try:
        page.goto(
            "https://www.linkedin.com/jobs/collections/recommended/"
            "?discover=recommended&discoveryOrigin=JOBS_HOME_JYMBII",
            timeout=25000, wait_until="domcontentloaded"
        )
        page.wait_for_timeout(3000)

        # Scroll until no new cards appear
        total_links = _scroll_and_load(page, max_scrolls=15, pause_ms=2000)
        print(f"    [Top Picks] {total_links} job links after scrolling")

        soup = BeautifulSoup(page.content(), "html.parser")
        for link in soup.select("a[href*='/jobs/view/']"):
            job = _parse_card(link, source="linkedin.com/top-picks")
            if job and job["job_id"] not in seen:
                seen.add(job["job_id"])
                jobs.append(job)
                if len(jobs) >= limit:
                    break
    except Exception as e:
        print(f"    [Top Picks] error: {e}")
    return jobs


def scrape_query(page, query, limit=30):
    """
    Scrape LinkedIn job search results with pagination.
    LinkedIn search paginates with &start=0, &start=25, &start=50, etc.
    Each page shows ~25 results. We scroll each page fully then paginate.
    """
    jobs = []
    seen = set()
    pages_to_scrape = max(1, (limit + 24) // 25)  # ceil(limit/25)

    for page_num in range(pages_to_scrape):
        if len(jobs) >= limit:
            break
        try:
            start = page_num * 25
            url = (
                "https://www.linkedin.com/jobs/search/"
                f"?keywords={query.replace(' ','%20')}"
                f"&location=United%20States&f_TPR=r604800&sortBy=DD&start={start}"
            )
            page.goto(url, timeout=25000, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)

            # Scroll this page until all cards load
            total_links = _scroll_and_load(page, max_scrolls=10, pause_ms=1500)

            if page_num == 0:
                print(f"    [{query}] page 1: {total_links} links found")

            soup = BeautifulSoup(page.content(), "html.parser")
            page_jobs = 0
            for link in soup.select("a[href*='/jobs/view/']"):
                job = _parse_card(link, source="linkedin.com")
                if not job:
                    continue
                if not is_tpm_title(job["title"], job["company"]):
                    continue
                if job["job_id"] in seen:
                    continue
                seen.add(job["job_id"])
                jobs.append(job)
                page_jobs += 1
                if len(jobs) >= limit:
                    break

            # If this page had 0 new matching jobs, no point paginating further
            if page_jobs == 0 and page_num > 0:
                break

            time.sleep(1)

        except Exception as e:
            print(f"    [{query}] page {page_num+1} error: {e}")
            break

    return jobs


def save_jobs(jobs):
    """
    Upsert jobs — insert new ones, update existing with better data.
    Matches on job_id (LinkedIn's numeric job ID).
    Updates: company, location, work_type, salary fields if currently empty/Unknown.
    """
    con = sqlite3.connect(str(DB_PATH))
    new = updated = 0
    for j in jobs:
        try:
            # Check if job already exists by job_id or url
            # LinkedIn's numeric id also appears in other URL forms
            # (/jobs/view/staff-tpm-at-suno-4470504346), so match on it too.
            jid = str(j.get("job_id", "") or "")
            existing = con.execute(
                "SELECT id, company, location, work_type, salary_raw FROM jobs "
                "WHERE job_id=? OR url=? OR (? != '' AND url LIKE '%linkedin.com/jobs/view/%' AND "
                "(url LIKE ? OR url LIKE ? OR url LIKE ?))",
                (jid, j.get("url",""), jid, f"%/{jid}/%", f"%-{jid}", f"%-{jid}/")
            ).fetchone()

            if existing is None:
                con.execute(
                    "INSERT INTO jobs (company,title,location,work_type,level,role_type,"
                    "salary_min,salary_max,salary_raw,url,source,job_id,found_date,posted_date) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (j["company"],j["title"],j["location"],j["work_type"],j["level"],
                     j.get("role_type") or classify_role_type(j["title"], j["company"]),
                     j["salary_min"],j["salary_max"],j["salary_raw"],
                     j["url"],j["source"],j["job_id"],j["found_date"],
                     j.get("posted_date") or None)
                )
                new += 1
            else:
                row_id, old_co, old_loc, old_wt, old_sal = existing
                touch_seen(con, job_pk=row_id)  # already stored: still posted
                updates = {}
                # Update fields that were missing/Unknown before
                if (not old_co or old_co == "Unknown") and j["company"] and j["company"] != "Unknown":
                    updates["company"] = j["company"]
                if not old_loc and j["location"]:
                    updates["location"] = j["location"]
                if not old_wt and j["work_type"]:
                    updates["work_type"] = j["work_type"]
                if not old_sal and j["salary_raw"]:
                    updates["salary_raw"] = j["salary_raw"]
                    updates["salary_min"] = j["salary_min"]
                    updates["salary_max"] = j["salary_max"]
                if j.get("posted_date") and not con.execute(
                        "SELECT 1 FROM jobs WHERE id=? AND posted_date GLOB '[0-9][0-9][0-9][0-9]-*'", (row_id,)).fetchone():
                    updates["posted_date"] = j["posted_date"]
                if updates:
                    set_clause = ", ".join(f"{k}=?" for k in updates)
                    con.execute(f"UPDATE jobs SET {set_clause} WHERE id=?",
                                list(updates.values()) + [row_id])
                    updated += 1
        except Exception:
            pass
    con.commit()
    con.close()
    return new, updated


def _make_browser(p):
    """Launch Chrome with anti-detection flags."""
    import shutil as _sh
    chrome_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    chrome_exe = next((c for c in chrome_paths if _sh.os.path.exists(c)), None)
    args = ["--disable-blink-features=AutomationControlled", "--start-maximized"]
    browser = (p.chromium.launch(headless=False, executable_path=chrome_exe, args=args)
               if chrome_exe else p.chromium.launch(headless=False, args=args))
    ctx = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 800})
    ctx.add_init_script(
        "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
        "Object.defineProperty(navigator,'plugins',{get:()=>[1,2,3]});"
        "Object.defineProperty(navigator,'languages',{get:()=>['en-US','en']});"
    )
    if chrome_exe:
        print(f"  Using Chrome: {chrome_exe}")
    return browser, ctx


def run_linkedin_scrape(limit=30, dry_run=False):
    email, pw = load_creds()
    print(f"\n  LinkedIn Scraper — {datetime.now():%H:%M:%S}")

    all_jobs = []
    with sync_playwright() as p:
        browser, ctx = _make_browser(p)
        page = ctx.new_page()

        # ── Try auto-login with saved session ─────────────────────────────────
        logged_in = False
        if SESSION_FILE.exists():
            try:
                state = json.loads(SESSION_FILE.read_text())
                ctx.add_cookies(state.get("cookies", []))
                print("  Trying saved session...")
                page.goto("https://www.linkedin.com/feed/",
                          timeout=15000, wait_until="domcontentloaded")
                page.wait_for_timeout(3000)
                cur = page.url
                if any(x in cur for x in ["feed", "mynetwork", "jobs", "/in/"]):
                    print("  Auto-login successful!")
                    logged_in = True
                else:
                    print(f"  Session expired (landed on {cur}) — need fresh login.")
                    SESSION_FILE.unlink()
            except Exception as e:
                print(f"  Session load failed: {e}")

        # ── Auto-submit credentials if not logged in ───────────────────────────
        if not logged_in:
            print("  Logging in automatically...")
            page.goto("https://www.linkedin.com/login",
                      timeout=20000, wait_until="domcontentloaded")
            page.wait_for_timeout(1500)
            try:
                page.fill("#username", email)
                page.wait_for_timeout(400)
                page.fill("#password", pw)
                page.wait_for_timeout(400)
                page.click('[type="submit"]')
                page.wait_for_timeout(5000)
                print("  Credentials submitted.")
            except Exception as e:
                print(f"  Auto-submit failed: {e}")

            cur = page.url
            # Handle 2FA / security challenge
            if any(x in cur for x in ["checkpoint", "challenge", "security-verification"]):
                print()
                print("  ╔═══════════════════════════════════════════════╗")
                print("  ║  Complete 2FA/verification in the browser,   ║")
                print("  ║  then press ENTER here.                      ║")
                print("  ╚═══════════════════════════════════════════════╝")
                input("  >>> Press ENTER after completing verification: ")
                page.wait_for_timeout(3000)
                cur = page.url

            # Final check
            if any(x in cur for x in ["feed", "mynetwork", "jobs", "/in/"]):
                logged_in = True
                print("  Logged in! Saving session...")
                SESSION_FILE.write_text(json.dumps(ctx.storage_state()))
            else:
                # Last resort — ask user
                print(f"  Current URL: {cur}")
                print("  If the browser shows your feed, press ENTER to continue.")
                print("  Otherwise press Ctrl+C to abort.")
                input("  >>> Press ENTER when ready: ")
                page.wait_for_timeout(2000)
                if any(x in page.url for x in ["feed", "mynetwork", "jobs", "/in/"]):
                    logged_in = True
                    SESSION_FILE.write_text(json.dumps(ctx.storage_state()))

        if not logged_in:
            print("  [!] Could not confirm login — aborting.")
            browser.close()
            return 0

        print("  Starting searches...\n")

        # ── Scrape Top Picks ───────────────────────────────────────────────────
        print("  Scraping Top Picks...")
        top = scrape_top_picks(page, limit=limit)
        print(f"    → {len(top)} top pick jobs")
        all_jobs.extend(top)
        time.sleep(2)

        # ── Scrape keyword searches ────────────────────────────────────────────
        for q in QUERIES:
            print(f"  Searching: '{q}'")
            jobs = scrape_query(page, q, limit=limit)
            print(f"    → {len(jobs)} jobs")
            all_jobs.extend(jobs)
            time.sleep(2)

        browser.close()

    # Deduplicate
    seen = set()
    unique = []
    for j in all_jobs:
        if j["job_id"] not in seen:
            seen.add(j["job_id"])
            unique.append(j)

    print(f"\n  Unique jobs found: {len(unique)}")
    if dry_run:
        for j in unique[:5]:
            print(f"  {j['company']} — {j['title']}")
        return len(unique)

    new, updated = save_jobs(unique)
    print(f"  Saved {new} new, updated {updated} existing LinkedIn jobs\n")
    return new


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--limit",   type=int, default=30)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    run_linkedin_scrape(args.limit, args.dry_run)
