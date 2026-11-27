"""
reset_fake_scores.py: clear placeholder scores so the jobs get scored again.

Before the 2026-11-27 scorer fix, any job the LLM failed to return was saved
with a placeholder score of 5 ("Score unavailable") and never retried. This
script finds those rows and sets score / fit_score / want_score back to NULL
so the next `python scorer.py` run scores them properly.

A row is treated as a placeholder when status is 'new' AND either
  * score = 5 and fit_score IS NULL (older scorer, whose only 5s with no
    fit/want split were the fallback), or
  * a saved digest in digests/ shows it with reason "Score unavailable".

Applied/rejected/expired jobs are never touched.

Usage:
    python scripts/reset_fake_scores.py            # dry run, shows counts
    python scripts/reset_fake_scores.py --apply    # backs up jobs.db, then resets
"""

import argparse
import glob
import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB_PATH = BASE / "jobs.db"
DIGEST_DIR = BASE / "digests"


def unavailable_ids_from_digests(digest_dir: Path | None = None) -> set[int]:
    digest_dir = digest_dir or DIGEST_DIR
    ids = set()
    for f in sorted(glob.glob(str(digest_dir / "digest_*.json"))):
        try:
            data = json.loads(Path(f).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for item in data if isinstance(data, list) else []:
            reason = f"{item.get('fit_reason', '')} {item.get('reason', '')}".lower()
            if "score unavailable" in reason:
                try:
                    ids.add(int(item["id"]))
                except (KeyError, TypeError, ValueError):
                    pass
    return ids


def find_placeholder_ids(con: sqlite3.Connection, digest_ids: set[int]) -> list[int]:
    rows = con.execute(
        "SELECT id FROM jobs WHERE status='new' AND score=5 AND fit_score IS NULL"
    ).fetchall()
    ids = {r[0] for r in rows}
    if digest_ids:
        placeholders = ",".join("?" * len(digest_ids))
        rows = con.execute(
            f"SELECT id FROM jobs WHERE status='new' AND score IS NOT NULL "
            f"AND id IN ({placeholders})", tuple(digest_ids)
        ).fetchall()
        ids |= {r[0] for r in rows}
    return sorted(ids)


def main(db_path: Path = DB_PATH, apply: bool = False) -> int:
    con = sqlite3.connect(str(db_path))
    ids = find_placeholder_ids(con, unavailable_ids_from_digests())
    print(f"Found {len(ids)} jobs with placeholder scores.")
    if not apply:
        print("Dry run. Re-run with --apply to reset them.")
        con.close()
        return len(ids)
    if ids:
        con.close()
        backup = db_path.with_name(f"jobs.backup_{datetime.now():%Y%m%d_%H%M%S}.db")
        shutil.copy2(db_path, backup)
        print(f"Backed up database to {backup.name}")
        con = sqlite3.connect(str(db_path))
        con.executemany(
            "UPDATE jobs SET score=NULL, fit_score=NULL, want_score=NULL WHERE id=?",
            [(i,) for i in ids],
        )
        con.commit()
        print(f"Reset {len(ids)} jobs. Run `python scorer.py --limit 100` to score them.")
    con.close()
    return len(ids)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--apply", action="store_true", help="Actually reset (default: dry run)")
    args = ap.parse_args()
    main(apply=args.apply)
