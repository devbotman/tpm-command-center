"""
audit_dates.py: read-only check of posting dates on the REAL database.

Unit tests use made-up rows, so they can't see a scraper that silently drops
a field. This audit looks at what is actually stored. The QA agent runs it on
the PC after every pipeline run (qa/qa-agent.md, step "Live data audit").

    python qa/audit_dates.py            # report; exit 1 if a check fails
    python qa/audit_dates.py --db other.db

Checks (To review = Active tier, status new):
  D-01  Every To review job has a posting date, or its page was checked and
        shows none (date_checked set). Jobs first seen today count too: the
        pipeline's posting-date step reads their pages in the same run.
  D-02  Per source: share of To review jobs with a posting date. A source at
        0% with 5+ jobs fails: its scraper and the page check both miss dates.
  D-03  No posted_date value is stored in a non-ISO form.
  D-04  No To review job has an unknown company (NULL, empty, "Unknown").
  D-05  No To review job's company still has a web address squashed onto it
        ("Clutch Withclutchcom", describe._is_squashed): the BuiltIn company
        check (Step 6.55) should have cleaned it.
"""
import argparse
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ISO = "COALESCE(posted_date,'') GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*'"


def audit(db: str, today: str | None = None, verbose: bool = True) -> list[str]:
    from lifecycle import tier_where
    today = today or date.today().isoformat()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    fails = []
    if "posted_date" not in cols:
        return ["D-00 jobs table has no posted_date column"]
    checked = "date_checked IS NOT NULL" if "date_checked" in cols else "0"
    act, p = tier_where(con, "active")
    base = f"FROM jobs WHERE {act} AND COALESCE(status,'new')='new'"
    total = con.execute(f"SELECT COUNT(*) {base}", p).fetchone()[0]
    missing = con.execute(
        f"SELECT COUNT(*) {base} AND NOT ({ISO}) AND NOT ({checked})", p).fetchone()[0]
    if missing:
        fails.append(f"D-01 {missing} of {total} To review jobs have no posting date and their page was never checked")
    rows = con.execute(
        f"SELECT COALESCE(source,''), COUNT(*), SUM(CASE WHEN {ISO} THEN 1 ELSE 0 END) {base} GROUP BY 1 ORDER BY 2 DESC",
        p).fetchall()
    for src, n, have in rows:
        if n >= 5 and not have:
            fails.append(f"D-02 source '{src}': 0 of {n} To review jobs have a posting date")
    bad = con.execute(
        f"SELECT COUNT(*) FROM jobs WHERE posted_date IS NOT NULL AND posted_date != '' AND NOT ({ISO})").fetchone()[0]
    if bad:
        fails.append(f"D-03 {bad} posted_date values are not YYYY-MM-DD")
    unknown = con.execute(
        f"SELECT COUNT(*) {base} AND (company IS NULL OR LOWER(TRIM(company)) IN ('', 'unknown', 'n/a'))",
        p).fetchone()[0]
    if unknown:
        fails.append(f"D-04 {unknown} To review jobs have an unknown company")
    from describe import _is_squashed
    con.create_function("is_squashed", 1, lambda s: 1 if _is_squashed(s or "") else 0)
    squashed = con.execute(f"SELECT COUNT(*) {base} AND is_squashed(company)", p).fetchone()[0]
    if squashed:
        fails.append(f"D-05 {squashed} To review jobs have a web address squashed onto the company name")
    con.close()
    if verbose:
        print(f"  To review jobs: {total}")
        for src, n, have in rows:
            print(f"    {src or '(none)':32s} {have or 0:4d}/{n:<4d} with a posting date")
        print("  " + ("PASS: all date checks" if not fails else "FAIL:\n    " + "\n    ".join(fails)))
    return fails


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(ROOT / "jobs.db"))
    a = ap.parse_args()
    sys.exit(1 if audit(a.db) else 0)
