"""
audit_direct.py: read-only check of "Apply direct" links on the REAL database.

Spec: docs/specs/direct_apply.md (Measures). Unit tests use made-up rows, so
they can't see a resolver that silently links nothing (on 2026-11-27, BuiltIn
had 0 of 86 To review jobs linked). This audit looks at what is actually
stored. The QA agent runs it on the PC after every pipeline run
(qa/qa-agent.md, step "Live data audit").

    python qa/audit_direct.py              # report; exit 1 if a check fails
    python qa/audit_direct.py --db other.db --seed 7

Checks (To review = Active tier, status new; board = LinkedIn, BuiltIn and
other aggregator sources, resolve_direct.is_board_source):
  A-01  Per board source: share of To review jobs with a verified company link
        (direct_url with direct_source). A source at 0% with 5+ jobs fails.
Reported, not failed:
  * overall coverage against the 60% target;
  * links with no direct_source (older, unverified; the next resolver run
    re-verifies or discards them);
  * a random sample of 10 verified matches (title, company, direct_url) for
    the manual precision check: none of them may be wrong.
"""
import argparse
import random
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

VERIFIED = "COALESCE(direct_url,'') != '' AND COALESCE(direct_source,'') != ''"
UNVERIFIED = "COALESCE(direct_url,'') != '' AND COALESCE(direct_source,'') = ''"
TARGET = 0.60
MIN_JOBS = 5


def audit(db: str, verbose: bool = True, sample: int = 10, seed=None) -> list[str]:
    from lifecycle import tier_where
    from resolve_direct import _board_sql
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    missing = [c for c in ("direct_url", "direct_source") if c not in cols]
    if missing:
        con.close()
        return [f"A-00 jobs table has no {', '.join(missing)} column (run the pipeline once to migrate)"]
    fails = []
    act, p = tier_where(con, "active")
    board, bp = _board_sql()
    base = f"FROM jobs WHERE {act} AND COALESCE(status,'new')='new' AND {board}"
    rows = con.execute(
        f"SELECT COALESCE(source,''), COUNT(*), SUM(CASE WHEN {VERIFIED} THEN 1 ELSE 0 END), "
        f"SUM(CASE WHEN {UNVERIFIED} THEN 1 ELSE 0 END) {base} GROUP BY 1 ORDER BY 2 DESC",
        (*p, *bp)).fetchall()
    for src, n, have, _ in rows:
        if n >= MIN_JOBS and not have:
            fails.append(f"A-01 source '{src}': 0 of {n} To review jobs have a verified company link")
    total = sum(r[1] for r in rows)
    linked = sum(r[2] or 0 for r in rows)
    unverified = sum(r[3] or 0 for r in rows)
    vis, vp = tier_where(con, "visible")
    matches = con.execute(
        f"SELECT title, company, direct_url FROM jobs WHERE {vis} AND {board} AND {VERIFIED} ORDER BY id",
        (*vp, *bp)).fetchall()
    con.close()
    picked = random.Random(seed).sample(matches, min(sample, len(matches)))
    if verbose:
        share = f"{linked / total:.0%}" if total else "n/a"
        print(f"  To review board jobs: {total}, with a verified company link: {linked} ({share}; "
              f"target over {TARGET:.0%})")
        for src, n, have, unv in rows:
            pct = f"{(have or 0) / n:.0%}" if n else "-"
            print(f"    {src or '(none)':32s} {have or 0:4d}/{n:<4d} {pct:>4s}"
                  + (f"  ({unv} unverified)" if unv else ""))
        if unverified:
            print(f"  {unverified} links have no direct_source yet (unverified; re-checked next run)")
        print(f"  Precision sample ({len(picked)} of {len(matches)} matches; check each by hand):")
        for title, company, url in picked:
            print(f"    {company} | {title} | {url}")
        print("  " + ("PASS: all apply-direct checks" if not fails else "FAIL:\n    " + "\n    ".join(fails)))
    return fails


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(ROOT / "jobs.db"))
    ap.add_argument("--sample", type=int, default=10)
    ap.add_argument("--seed", type=int, default=None)
    a = ap.parse_args()
    sys.exit(1 if audit(a.db, sample=a.sample, seed=a.seed) else 0)
