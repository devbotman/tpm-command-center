"""
One-off repair: every custom:greenhouse job scraped before the html.unescape
fix (see custom_targets.py scrape_greenhouse) has a corrupted description —
BeautifulSoup parsed Greenhouse's double-HTML-escaped content field as plain
text, so literal "<p>" tags and undecoded entities (e.g. "&mdash;") ended up
stored verbatim instead of clean text. Re-fetches each job directly from the
Greenhouse API (slug + job_id parsed from the stored URL) and regenerates a
clean description + re-attempts salary parsing.

Run once: python scripts/fix_greenhouse_descriptions.py
"""
import html
import re
import sqlite3
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from common import parse_salary

DB_PATH = Path(__file__).parent.parent / "jobs.db"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


def main():
    con = sqlite3.connect(str(DB_PATH))
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT id, url, salary_raw, salary_estimated FROM jobs WHERE source='custom:greenhouse' "
        "AND url LIKE '%greenhouse.io%'"
    ).fetchall()
    print(f"Repairing {len(rows)} custom:greenhouse job descriptions...")

    fixed = 0
    sal_found = 0
    for row in rows:
        m = re.search(r"greenhouse\.io/([^/]+)/jobs/(\d+)", row["url"])
        if not m:
            continue
        slug, job_id = m.groups()
        try:
            r = requests.get(
                f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}",
                headers=HEADERS, timeout=10
            )
            if r.status_code != 200:
                continue
            content = r.json().get("content", "") or ""
            clean_text = BeautifulSoup(html.unescape(content), "html.parser").get_text(" ", strip=True)
            if not clean_text:
                continue

            updates = {"description": clean_text[:2000]}
            # Try for real salary if there's none, OR if what's there is only
            # an LLM estimate (salary_estimated=1) — real data should win.
            if not row["salary_raw"] or row["salary_estimated"]:
                sal_min, sal_max, sal_raw = parse_salary(clean_text)
                if sal_raw:
                    updates["salary_min"] = sal_min
                    updates["salary_max"] = sal_max
                    updates["salary_raw"] = sal_raw
                    updates["salary_estimated"] = 0
                    sal_found += 1

            set_clause = ", ".join(f"{k}=?" for k in updates)
            con.execute(f"UPDATE jobs SET {set_clause} WHERE id=?",
                       list(updates.values()) + [row["id"]])
            con.commit()
            fixed += 1
        except Exception as e:
            print(f"  id={row['id']} failed: {e}")
        time.sleep(0.2)

    con.close()
    print(f"Done. Repaired {fixed}/{len(rows)} descriptions, found salary for {sal_found} previously-empty jobs.")


if __name__ == "__main__":
    main()
