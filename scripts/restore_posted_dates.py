"""
restore_posted_dates.py: put back posting dates that the 2026-11-27 lifecycle
migration blanked.

Older Amazon rows stored their posting date cut off at 10 characters
("August 31,"). The migration couldn't read those and set them to "". This
reads the raw values from a backup taken before the migration, parses them
(the year is inferred from found_date), and writes them back.

Only rows whose posted_date is empty now are changed. Dry run by default.

    python scripts/restore_posted_dates.py jobs.backup_20261127_124945.db
    python scripts/restore_posted_dates.py jobs.backup_20261127_124945.db --apply
"""
import argparse
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from lifecycle import normalize_date  # noqa: E402


def restore(backup: str, db: str | None = None, apply: bool = False, verbose: bool = True) -> dict:
    db = db or str(ROOT / "jobs.db")
    src = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
    raw = {r[0]: (r[1], r[2]) for r in src.execute(
        "SELECT id, posted_date, found_date FROM jobs WHERE posted_date IS NOT NULL AND posted_date != ''")}
    src.close()
    con = sqlite3.connect(db)
    plan = []
    for jid, (pd, found) in raw.items():
        row = con.execute("SELECT posted_date FROM jobs WHERE id=?", (jid,)).fetchone()
        if row is None or (row[0] or "") != "":
            continue
        norm = normalize_date(pd, found)
        if norm:
            plan.append((norm, jid))
    out = {"in_backup": len(raw), "restorable": len(plan), "applied": 0, "backup": ""}
    if apply and plan:
        bk = f"{db[:-3] if db.endswith('.db') else db}.backup_restore_{datetime.now():%Y%m%d_%H%M%S}.db"
        b = sqlite3.connect(bk); con.backup(b); b.close()
        out["backup"] = bk
        con.executemany("UPDATE jobs SET posted_date=? WHERE id=?", plan)
        con.commit()
        out["applied"] = len(plan)
    con.close()
    if verbose:
        mode = "APPLIED" if apply else "DRY RUN"
        print(f"  {mode}: {out['restorable']} of {out['in_backup']} backed-up posting dates can be restored"
              + (f"; restored {out['applied']} (backup {out['backup']})" if apply else ""))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("backup")
    ap.add_argument("--db", default=None)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    restore(a.backup, a.db, a.apply)
