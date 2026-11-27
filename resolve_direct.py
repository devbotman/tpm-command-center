"""
resolve_direct.py — Verify aggregator jobs against the company's own ATS
==========================================================================
For jobs scraped from LinkedIn (or other aggregators), find the matching
posting directly on the company's own Greenhouse/Lever/Ashby board — this
confirms the role is still live and pulls the real salary when the company's
own listing states one but the aggregator card didn't show it.

Example that motivated this: LinkedIn surfaced "Staff/Sr Staff Technical
Program Manager, Hardware Systems @ Lightmatter" with no salary. The same
role lives at https://job-boards.greenhouse.io/lightmatter/jobs/5378723008
with a stated salary. greenhouse.io/{company-name-lowercase} is directly
guessable for most companies — no search engine needed.

NOTE on approach: an earlier version of this tried Googling "{company}
{title}" via headless Playwright (mirroring how a person would do it
manually) but Google served a hard reCAPTCHA to the automated browser on the
very first request in this environment, and Bing's `site:` operator didn't
reliably restrict results either — search-engine scraping is too fragile to
run unattended at pipeline scale. Direct ATS API calls (no search engine
involved) are fast and don't get CAPTCHA'd; they just need accurate title
matching, which is what actually broke the first version (see below).

Usage:
    python resolve_direct.py --limit 100
    python resolve_direct.py --limit 100 --verbose
"""
import html
import json
import re
import sqlite3
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from common import parse_salary

DB_PATH = Path(__file__).parent / "jobs.db"
TARGETS_FILE = Path(__file__).parent / "custom_targets.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

# Core role phrases — at least one must appear in BOTH titles for a match to
# count. This is the fix for the false positive that shipped first: naive
# word-overlap matched "Hardware Systems Technical Lead" against "Staff/Sr
# Staff Technical Program Manager, Hardware Systems" because both share
# "hardware"/"systems"/"technical" once level words are stripped — but they're
# different roles. Requiring a shared core phrase (not just word overlap)
# rules that out: "technical lead" contains no "program manager"/"product
# manager", so it correctly fails to match a TPM/PM posting.
_CORE_PHRASES = [
    "technical program manager", "technical project manager", "program manager",
    "project manager", "product manager", "engineering program manager",
    "technical product manager",
]


def _normalize(title: str) -> str:
    t = title.lower()
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _title_matches(want: str, candidate: str) -> bool:
    """
    True only if both titles share a core role phrase AND have meaningful
    overall word overlap (Jaccard similarity, not just overlap/min-length).

    Two bugs found in earlier versions, both from the same root cause (too
    permissive a similarity measure):
      1. Word overlap / min(len) let "Hardware Systems Technical Lead" match
         "Staff/Sr Staff Technical Program Manager, Hardware Systems" — fixed
         by requiring a shared core role phrase first.
      2. That core-phrase gate alone was still too loose: "Partner Program
         Manager" and "Senior Technical Program Manager" both contain the
         literal phrase "program manager", so the gate passed, and overlap/min
         length (2 shared words / 3-word min = 0.67) cleared the old 0.5
         threshold. Jaccard similarity (shared / union) penalizes this
         correctly: 2 shared / 8 union words = 0.25, well below threshold —
         while a real match like "Staff Technical Program Manager, Hardware
         Systems" against the same target scores 6/7 = 0.86.
      3. Caught in peer review: Jaccard over the WHOLE title still passed two
         different team-scoped roles at the same level, e.g. "Technical
         Program Manager, Payments" vs "Technical Program Manager, Search" —
         the shared "technical program manager" prefix dominates the word set
         so the team-specific suffix barely moves the score. Fixed by
         separately requiring the comma-qualifier (the part identifying WHICH
         team/product) to share at least one word when both titles have one —
         "payments" vs "search" share nothing and correctly fail, while
         "Hardware Systems" vs "Hardware Systems" (or any real overlap) passes.
    """
    w_norm, c_norm = _normalize(want), _normalize(candidate)
    shared_core = [p for p in _CORE_PHRASES if p in w_norm and p in c_norm]
    if not shared_core:
        return False
    w_words, c_words = set(w_norm.split()), set(c_norm.split())
    if not w_words or not c_words:
        return False
    jaccard = len(w_words & c_words) / len(w_words | c_words)
    if jaccard < 0.5:
        return False

    # Qualifier check: if both titles have a comma-separated team/product
    # suffix, they must share at least one word — otherwise two same-level
    # roles on different teams (e.g. "..., Payments" vs "..., Search") match.
    w_parts, c_parts = want.split(",", 1), candidate.split(",", 1)
    if len(w_parts) > 1 and len(c_parts) > 1:
        w_qual = set(_normalize(w_parts[1]).split())
        c_qual = set(_normalize(c_parts[1]).split())
        if w_qual and c_qual and not (w_qual & c_qual):
            return False

    return True


def _slug_candidates(company: str) -> list[str]:
    """Guess likely ATS board slugs from a company name, most-likely first."""
    base = company.lower().strip()
    base = re.sub(r"\b(inc|corp|corporation|co|ltd|llc|plc)\b\.?", "", base).strip()
    no_space = re.sub(r"[^a-z0-9]+", "", base)
    hyphenated = re.sub(r"[^a-z0-9]+", "-", base).strip("-")
    seen, out = set(), []
    for c in (no_space, hyphenated):
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def _known_slug(company: str) -> tuple | None:
    """Check custom_targets.json for an already-known Greenhouse/Lever/Ashby slug."""
    try:
        targets = json.loads(TARGETS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    company_lower = company.lower()
    for t in targets.values():
        if t.get("name", "").lower() != company_lower:
            continue
        platform = t.get("platform")
        cfg = t.get("platform_cfg") or {}
        url = t.get("career_url") or ""
        if platform == "greenhouse":
            slug = cfg.get("board_id") or url.rstrip("/").split("/")[-1]
            if slug:
                return ("greenhouse", slug)
        elif platform == "lever" and "jobs.lever.co" in url:
            return ("lever", url.rstrip("/").split("/")[-1])
        elif platform == "ashby" and "ashbyhq.com" in url:
            return ("ashby", url.rstrip("/").split("/")[-1])
    return None


def _try_greenhouse(slug: str, title: str) -> dict | None:
    try:
        r = requests.get(
            f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
            headers=HEADERS, timeout=10
        )
        if r.status_code != 200:
            return None
        for item in r.json().get("jobs", []):
            if _title_matches(title, item.get("title", "")):
                content = item.get("content", "") or ""
                # Greenhouse double-HTML-escapes content — unescape before parsing
                # or entities like &mdash; (salary range separator) never decode.
                text = BeautifulSoup(html.unescape(content), "html.parser").get_text(" ", strip=True)
                sal_min, sal_max, sal_raw = parse_salary(text)
                return {"url": item.get("absolute_url", ""),
                        "salary_min": sal_min, "salary_max": sal_max, "salary_raw": sal_raw}
    except Exception:
        pass
    return None


def _try_lever(slug: str, title: str) -> dict | None:
    try:
        r = requests.get(f"https://api.lever.co/v0/postings/{slug}?mode=json",
                         headers=HEADERS, timeout=10)
        if r.status_code != 200:
            return None
        for item in r.json():
            if _title_matches(title, item.get("text", "")):
                desc = item.get("descriptionPlain", "") or item.get("description", "") or ""
                sal_min, sal_max, sal_raw = parse_salary(desc)
                return {"url": item.get("hostedUrl", ""),
                        "salary_min": sal_min, "salary_max": sal_max, "salary_raw": sal_raw}
    except Exception:
        pass
    return None


def _try_ashby(slug: str, title: str) -> dict | None:
    try:
        r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
                         headers=HEADERS, timeout=10)
        if r.status_code != 200:
            return None
        data = r.json()
        for item in data.get("jobs", []) if isinstance(data, dict) else []:
            title_field = item.get("title", "") or item.get("name", "")
            if _title_matches(title, title_field):
                comp = item.get("compensation") or {}
                sal_min, sal_max, sal_raw = parse_salary(
                    comp.get("compensationTierSummary", "") if isinstance(comp, dict) else ""
                )
                job_id = item.get("id") or ""
                return {"url": f"https://jobs.ashbyhq.com/{slug}/{job_id}",
                        "salary_min": sal_min, "salary_max": sal_max, "salary_raw": sal_raw}
    except Exception:
        pass
    return None


def resolve_company_ats(company: str, title: str) -> dict | None:
    """
    Try to find this exact role on the company's own ATS.
    Checks custom_targets.json for a known board first, then falls back to
    guessing Greenhouse/Lever/Ashby slugs from the company name.
    Returns {'url', 'salary_min', 'salary_max', 'salary_raw'} or None.
    Workday/generic-site companies aren't reachable this way (no public
    slug-guessable API) — they simply won't resolve, which is fine, not
    a silent wrong match.
    """
    known = _known_slug(company)
    if known:
        platform, slug = known
        fn = {"greenhouse": _try_greenhouse, "lever": _try_lever, "ashby": _try_ashby}.get(platform)
        if fn:
            result = fn(slug, title)
            if result:
                return result

    for slug in _slug_candidates(company):
        for fn in (_try_greenhouse, _try_lever, _try_ashby):
            result = fn(slug, title)
            if result:
                return result
            time.sleep(0.2)

    return None


def verify_linkedin_jobs(limit: int = 100, verbose: bool = True) -> int:
    """
    For LinkedIn-sourced jobs without a direct_url yet, try to resolve them
    against the company's own ATS. Populates direct_url when found; backfills
    salary only if the job currently has none.
    """
    con = sqlite3.connect(str(DB_PATH))
    con.row_factory = sqlite3.Row
    # Active jobs only: archived ones aren't worth network calls (lifecycle.py).
    from lifecycle import ensure_columns, tier_where
    ensure_columns(con)
    act_sql, act_params = tier_where(con, "active")
    rows = con.execute(
        f"""SELECT id, company, title, salary_raw FROM jobs
           WHERE source LIKE 'linkedin%'
           AND (direct_url IS NULL OR direct_url = '')
           AND status = 'new' AND {act_sql}
           ORDER BY found_date DESC LIMIT ?""",
        (*act_params, limit)
    ).fetchall()

    if not rows:
        if verbose:
            print("  Resolve: no LinkedIn jobs need ATS verification.")
        con.close()
        return 0

    if verbose:
        print(f"  Resolve: verifying {len(rows)} LinkedIn jobs against company ATS boards...")

    verified = 0
    for row in rows:
        result = resolve_company_ats(row["company"], row["title"])
        if result:
            updates = {"direct_url": result["url"]}
            if not row["salary_raw"] and result.get("salary_raw"):
                updates["salary_min"] = result["salary_min"]
                updates["salary_max"] = result["salary_max"]
                updates["salary_raw"] = result["salary_raw"]
            set_clause = ", ".join(f"{k}=?" for k in updates)
            con.execute(f"UPDATE jobs SET {set_clause} WHERE id=?",
                       list(updates.values()) + [row["id"]])
            con.commit()
            verified += 1
            if verbose:
                sal = f" | {result['salary_raw']}" if result.get("salary_raw") else ""
                print(f"    verified: {row['company']} - {row['title'][:50]}{sal}")
        time.sleep(0.3)

    con.close()
    if verbose:
        print(f"  Resolve: verified {verified}/{len(rows)} against company ATS")
    return verified


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Verify LinkedIn jobs against company ATS boards")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--verbose", action="store_true", default=True)
    args = parser.parse_args()
    verify_linkedin_jobs(limit=args.limit, verbose=args.verbose)
