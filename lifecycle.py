"""
lifecycle.py: job lifecycle tiers (Kept / Active / Archive / Cold).

Spec: docs/specs/job_lifecycle.md (approved 2026-11-27).

    Kept     The user has touched the job (status other than new/expired, notes,
             a status change, or a linked resume/cover letter/prep/eval).
             Shown forever, never deleted.
    Active   Untouched 'new' job posted <= ACTIVE_DAYS ago. Shown in
             "To review" and scored. Jobs posted within FRESH_HOURS are
             flagged fresh: applications should go out within 48 hours.
    Archive  Untouched, and either 'new' posted between ACTIVE_DAYS and
             ARCHIVE_DAYS ago, or 'expired'. Hidden by default, never scored.
             Kept for market analysis, dedup and repost detection.
    Cold     Untouched, posted > ARCHIVE_DAYS ago. Deleted by
             purge_cold_jobs(), which backs up jobs.db first.

Age is measured from the posting date: the ATS posted_date when it is a
valid YYYY-MM-DD earlier than found_date, otherwise found_date (the day the
platform first saw it). Seeing a job again never makes it younger: a job
first found 21 days ago is 21 days old even if this is the first run in 20
days (user decision, 2026-11-27). last_seen is still recorded for liveness and
repost detection. Tiers are computed, not stored, so retuning the
thresholds never rewrites data.

CLI:
    python lifecycle.py                    # tier counts
    python lifecycle.py --purge            # dry run: how many Cold jobs would go
    python lifecycle.py --purge --apply    # back up jobs.db, then delete them
"""

import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

DB_PATH = Path(__file__).parent / "jobs.db"

try:
    from profile import ACTIVE_DAYS, ARCHIVE_DAYS
except Exception:  # no profile.yml, or an older profile.py
    ACTIVE_DAYS, ARCHIVE_DAYS = 30, 360
try:
    from profile import FRESH_HOURS
except Exception:
    FRESH_HOURS = 48
ARCHIVE_DAYS = max(ARCHIVE_DAYS, ACTIVE_DAYS + 1)  # archive must outlast active

KEEP_PURGE_BACKUPS = 5

TIERS = ("kept", "active", "archive", "cold")

# Statuses the system sets on its own. Every other status means the user acted.
SYSTEM_STATUSES = ("new", "expired")

# Tables whose job_id link means the user did work on that job.
_LINK_TABLES = ("resumes", "cover_letters", "interview_prep", "deep_evals")

_ISO_GLOB = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*"


def age_date_sql(con: sqlite3.Connection, alias: str = "") -> str:
    """SQL for a job's posting date (YYYY-MM-DD), the base for its age."""
    a = f"{alias}." if alias else ""
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    found = f"NULLIF({a}found_date, '')"
    if "posted_date" not in cols:
        return found
    pd = f"substr({a}posted_date, 1, 10)"
    return (f"(CASE WHEN {a}posted_date GLOB '{_ISO_GLOB}' "
            f"AND ({found} IS NULL OR {pd} < {found}) THEN {pd} ELSE {found} END)")


def normalize_date(raw, ref: str | None = None) -> str:
    """
    Turn a scraped posting date into YYYY-MM-DD, or "" if it can't be read.
    Handles ISO strings/timestamps, epoch milliseconds (Lever createdAt),
    "November 25, 2026" (Amazon), "11/25/2026", and relative forms such as
    "3d", "Posted 3 Days Ago", "today", "yesterday", "30+ days ago"
    (resolved against ref, the day it was scraped; default today).
    """
    import re
    if raw is None or raw == "":
        return ""
    ref_d = date.today()
    if ref:
        try:
            ref_d = date.fromisoformat(str(ref)[:10])
        except ValueError:
            pass
    if isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.isdigit() and len(raw) >= 10):
        v = float(raw)
        if v > 1e11:      # milliseconds
            v /= 1000
        if v < 1e9:       # before 2001: not a real posting timestamp
            return ""
        try:
            return datetime.fromtimestamp(v, timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    s = str(raw).strip()
    try:
        return date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        pass
    s = re.sub(r"^(?:re)?posted\s*(?:on\s*)?:?\s*", "", s, flags=re.I).strip()
    s1 = re.sub(r"\s+", " ", s).strip(" ,")
    s1 = re.sub(r",\s*\d{1,3}$", "", s1)   # "June 17, 2": year cut off
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y", "%m/%d/%Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(s1, fmt).date().isoformat()
        except ValueError:
            pass
    # "August 31" with no year (older Amazon rows were cut off at 10 chars):
    # the latest such date on or before ref.
    for fmt in ("%B %d", "%b %d"):
        try:   # parse in a leap year so "February 29" works
            md = datetime.strptime(s1 + " 2000", fmt + " %Y")
        except ValueError:
            continue
        for y in range(ref_d.year, ref_d.year - 5, -1):   # 5 years covers Feb 29
            try:
                d = date(y, md.month, md.day)
            except ValueError:
                continue
            if d <= ref_d:
                return d.isoformat()
    low = re.sub(r"\b(?:an?|one)\s+(?=(?:minute|hour|day|week|month)s?\s+ago)", "1 ", s.lower())
    # Relative ages must look like a posting age: "5h", "3d" on their own, or
    # "... 3 days ago". "40 hours/week" or "3 days in office" are not dates.
    rel = lambda units: (rf"^\s*(\d+)\+?\s*({units})\s*$|(\d+)\+?\s*({units})\s+ago\b")
    if "today" in low or "just now" in low or re.search(rel(r"h|hr|hrs|hours?|m|mins?|minutes?"), low):
        return ref_d.isoformat()
    if "yesterday" in low:
        return (ref_d - timedelta(days=1)).isoformat()
    m = re.search(rel(r"d|days?|w|weeks?|mo|months?"), low)
    if m:
        n, unit = int(m.group(1) or m.group(3)), (m.group(2) or m.group(4))
        days = n * (7 if unit.startswith("w") else 30 if unit.startswith("mo") else 1)
        return (ref_d - timedelta(days=days)).isoformat()
    return ""


def posting_date(row: dict) -> str:
    """Python twin of age_date_sql."""
    found = row.get("found_date") or ""
    pd = (row.get("posted_date") or "")[:10]
    try:
        date.fromisoformat(pd)
        if not found or pd < found:
            return pd
    except ValueError:
        pass
    return found


def age_days(row: dict, today: date | None = None) -> int | None:
    d = posting_date(row)
    try:
        return ((today or date.today()) - date.fromisoformat(d[:10])).days
    except ValueError:
        return None


def posted_known(row: dict) -> bool:
    """True when the age comes from the board's own posting date."""
    pd = (row.get("posted_date") or "")[:10]
    return _is_iso(pd) and posting_date(row) == pd


def _is_iso(s: str) -> bool:
    try:
        date.fromisoformat(s[:10])
        return True
    except ValueError:
        return False


def recent_scrapes(con: sqlite3.Connection) -> set:
    """(source, YYYY-MM-DD) pairs on which each source found or re-saw a job."""
    out = set()
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    for col in ("found_date", "last_seen"):
        if col in cols:
            out |= {(r[0] or "", (r[1] or "")[:10])
                    for r in con.execute(f"SELECT DISTINCT source, {col} FROM jobs WHERE {col} IS NOT NULL")}
    # last_seen is overwritten on every scrape, so keep a per-day log as well.
    if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scrape_log'").fetchone():
        out |= {(r[0] or "", r[1] or "") for r in con.execute("SELECT source, day FROM scrape_log")}
    return out


def freshness(row: dict, scrapes: set | None = None, today: date | None = None) -> dict:
    """
    Freshness of a job (spec R12). Returns
      {"age_days": int|None, "fresh": bool, "date_basis": "posted"|"first_seen"|"unknown"}
    fresh  = age under FRESH_HOURS, AND we can trust the age: either the board
             gave a posting date, or the same source was also scraped within
             FRESH_HOURS before the job was first seen (so "first seen" really
             means "new"). After a break, or on a newly added board, first-seen
             jobs are "unknown" rather than fresh.
    Whole days are used, so the effective window is between FRESH_HOURS-24h
    and FRESH_HOURS: it errs on the early side.
    """
    age = age_days(row, today)
    if posted_known(row):
        basis = "posted"
    else:
        basis = "first_seen"
        found = (row.get("found_date") or "")[:10]
        if scrapes is not None and found and _is_iso(found):
            fd = date.fromisoformat(found)
            window = max(FRESH_HOURS // 24, 1)
            src = row.get("source") or ""
            prior = any((src, (fd - timedelta(days=k)).isoformat()) in scrapes
                        for k in range(1, window + 1))
            if not prior:
                basis = "unknown"
    fresh = age is not None and age * 24 < FRESH_HOURS and basis != "unknown"
    return {"age_days": age, "fresh": fresh, "date_basis": basis}


# ── Schema ────────────────────────────────────────────────────────────────────

def ensure_columns(con: sqlite3.Connection) -> None:
    """Add the lifecycle and apply-direct columns if missing (idempotent), backfill last_seen."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    added = False
    for name, decl in (("last_seen", "TEXT"), ("reposted_from", "INTEGER"),
                       ("repost_count", "INTEGER DEFAULT 0"), ("posted_date", "TEXT"),
                       ("date_checked", "TEXT"),
                       # Apply direct (docs/specs/direct_apply.md): the company's
                       # own posting, and the board's version kept alongside.
                       ("direct_url", "TEXT"), ("direct_source", "TEXT"),
                       ("company_checked", "TEXT"), ("board_company", "TEXT"),
                       ("direct_checked", "TEXT"), ("alt_urls", "TEXT"),
                       ("board_description", "TEXT"), ("board_posted_date", "TEXT"),
                       ("board_salary_raw", "TEXT"), ("score_stale", "INTEGER")):
        if name not in cols:
            con.execute(f"ALTER TABLE jobs ADD COLUMN {name} {decl}")
            added = True
    # Which sources were scraped on which days (feeds freshness()).
    con.execute("CREATE TABLE IF NOT EXISTS scrape_log (source TEXT, day TEXT, PRIMARY KEY (source, day))")
    if added or "last_seen" not in cols:
        con.execute("UPDATE jobs SET last_seen = found_date "
                    "WHERE (last_seen IS NULL OR last_seen = '') AND found_date IS NOT NULL")
    # Normalize scraped posting dates ("November 25, 2026", "3d", ...) to
    # YYYY-MM-DD so they can drive a job's age. Only touches non-ISO values,
    # so after the first pass it finds nothing; unreadable ones become "".
    if "posted_date" in cols:
        rows = con.execute("SELECT id, posted_date, found_date FROM jobs "
                           "WHERE posted_date IS NOT NULL AND posted_date != '' "
                           "AND posted_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*'").fetchall()
        for jid, raw, found in rows:
            norm = normalize_date(raw, found)
            # Lossless: an unreadable value is left as it was, never blanked.
            if norm and norm != raw:
                con.execute("UPDATE jobs SET posted_date=? WHERE id=?", (norm, jid))
    con.commit()


def parse_alt_urls(value) -> list[dict]:
    """jobs.alt_urls (a JSON list of {"url", "source"}) as a list. Other
    postings of the same job (docs/specs/direct_apply.md, R4). Accepts a list,
    plain URL strings and junk (-> [])."""
    import json
    if not value:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    out = []
    for a in value if isinstance(value, list) else []:
        if isinstance(a, str) and a:
            out.append({"url": a, "source": ""})
        elif isinstance(a, dict) and a.get("url"):
            out.append({"url": a["url"], "source": a.get("source") or ""})
    return out


def merge_alt_urls(*values) -> str | None:
    """Union of alt_urls values (by url, first one wins), as JSON; None if empty."""
    import json
    seen, out = set(), []
    for v in values:
        for a in parse_alt_urls(v):
            if a["url"] not in seen:
                seen.add(a["url"])
                out.append(a)
    return json.dumps(out) if out else None


def touch_seen(con: sqlite3.Connection, url: str = "", today: str | None = None,
               job_pk: int | None = None) -> None:
    """
    Record that a scraper saw an already-stored posting again: last_seen = today.
    Match by url, or by the row's primary key (job_pk) when the caller has it.
    This never changes a job's age or tier (age comes from the posting date).
    """
    if not url and job_pk is None:
        return
    today = today or date.today().isoformat()
    where, key = ("id = ?", job_pk) if job_pk is not None else ("url = ?", url)
    sql = f"UPDATE jobs SET last_seen = ? WHERE {where}"
    log = f"INSERT OR IGNORE INTO scrape_log (source, day) SELECT source, ? FROM jobs WHERE {where}"
    try:
        con.execute(sql, (today, key))
        con.execute(log, (today, key))
    except sqlite3.OperationalError:
        ensure_columns(con)
        con.execute(sql, (today, key))
        con.execute(log, (today, key))


# ── Tier SQL ──────────────────────────────────────────────────────────────────

def _existing_link_tables(con) -> list[str]:
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return [t for t in _LINK_TABLES if t in names]


def touched_sql(con: sqlite3.Connection, alias: str = "") -> str:
    """SQL boolean expression: the job row has been touched by the user."""
    a = f"{alias}." if alias else ""
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    parts = [f"COALESCE({a}status, 'new') NOT IN ('new', 'expired')"]
    if "notes" in cols:
        parts.append(f"COALESCE(TRIM({a}notes), '') != ''")
    if "status_changed_date" in cols:
        parts.append(f"COALESCE({a}status_changed_date, '') != ''")
    for t in _existing_link_tables(con):
        parts.append(f"{a}id IN (SELECT job_id FROM {t} WHERE job_id IS NOT NULL)")
    return "(" + " OR ".join(parts) + ")"


def cutoffs(today: date | None = None) -> tuple[str, str]:
    """(active_cutoff, cold_cutoff) as YYYY-MM-DD strings."""
    d = today or date.today()
    return ((d - timedelta(days=ACTIVE_DAYS)).isoformat(),
            (d - timedelta(days=ARCHIVE_DAYS)).isoformat())


def tier_where(con: sqlite3.Connection, tier: str, today: date | None = None,
               alias: str = "") -> tuple[str, list]:
    """
    (sql_fragment, params) selecting rows in a tier. tier is one of TIERS,
    or 'visible' (kept + active: the default dashboard view).
    """
    a = f"{alias}." if alias else ""
    touched = touched_sql(con, alias)
    age = age_date_sql(con, alias)
    active_cut, cold_cut = cutoffs(today)
    not_cold = f"({age} IS NULL OR {age} >= ?)"
    if tier == "kept":
        return touched, []
    st = f"COALESCE({a}status, 'new')"
    if tier == "active":
        return (f"(NOT {touched} AND {st} = 'new' AND ({age} IS NULL OR {age} >= ?))",
                [active_cut])
    if tier == "archive":
        return (f"(NOT {touched} AND {not_cold} AND "
                f"({st} = 'expired' OR ({st} = 'new' AND {age} < ?)))",
                [cold_cut, active_cut])
    if tier == "cold":
        return f"(NOT {touched} AND {age} < ?)", [cold_cut]
    if tier == "visible":
        frag, params = tier_where(con, "active", today, alias)
        return f"({touched} OR {frag})", params
    raise ValueError(f"unknown tier: {tier}")


def tier_counts(con: sqlite3.Connection, today: date | None = None) -> dict:
    out = {}
    for t in TIERS:
        frag, params = tier_where(con, t, today)
        out[t] = con.execute(f"SELECT COUNT(*) FROM jobs WHERE {frag}", params).fetchone()[0]
    return out


# ── Python-side tier (used by dedup) ─────────────────────────────────────────

def linked_job_ids(con: sqlite3.Connection) -> set[int]:
    ids = set()
    for t in _existing_link_tables(con):
        ids |= {r[0] for r in con.execute(f"SELECT job_id FROM {t} WHERE job_id IS NOT NULL")}
    return ids


def tier_of(row: dict, linked_ids: set | None = None, today: date | None = None) -> str:
    """Same rules as tier_where, for a row dict."""
    status = row.get("status") or "new"
    if (status not in SYSTEM_STATUSES
            or (row.get("notes") or "").strip()
            or row.get("status_changed_date")
            or (linked_ids and row.get("id") in linked_ids)):
        return "kept"
    active_cut, cold_cut = cutoffs(today)
    age = posting_date(row)
    if age and age < cold_cut:
        return "cold"
    if status == "expired":
        return "archive"
    if age and age < active_cut:
        return "archive"
    return "active"


# ── Purge (Cold tier) ─────────────────────────────────────────────────────────

def purge_cold_jobs(db_path: Path | None = None, apply: bool = False,
                    verbose: bool = True, today: date | None = None) -> int:
    """
    Delete untouched jobs posted (or first found) more than ARCHIVE_DAYS ago. Backs up the
    database first, and only when there is something to delete. Returns the
    number of jobs that were (or, on a dry run, would be) deleted.
    """
    db_path = Path(db_path or DB_PATH)
    con = sqlite3.connect(str(db_path))
    ensure_columns(con)
    frag, params = tier_where(con, "cold", today)
    n = con.execute(f"SELECT COUNT(*) FROM jobs WHERE {frag}", params).fetchone()[0]
    if not n:
        con.close()
        if verbose:
            print(f"  Lifecycle: no untouched jobs older than {ARCHIVE_DAYS} days to purge")
        return 0
    if not apply:
        con.close()
        if verbose:
            print(f"  Lifecycle: {n} untouched jobs older than {ARCHIVE_DAYS} days would be purged "
                  f"(dry run; use --apply)")
        return n
    # SQLite's online backup API gives a consistent copy even while the
    # dashboard server has the database open.
    backup = db_path.with_name(f"jobs.backup_purge_{datetime.now():%Y%m%d_%H%M%S}.db")
    dst = sqlite3.connect(str(backup))
    con.backup(dst)
    dst.close()
    con.execute(f"DELETE FROM jobs WHERE {frag}", params)
    con.commit()
    con.close()
    # Keep only the newest KEEP_PURGE_BACKUPS purge backups (these are our own
    # automatic copies; the user's other backups are never touched).
    old = sorted(db_path.parent.glob("jobs.backup_purge_*.db"))[:-KEEP_PURGE_BACKUPS]
    for f in old:
        try:
            f.unlink()
        except OSError:
            pass
    if verbose:
        print(f"  Lifecycle: purged {n} untouched jobs older than {ARCHIVE_DAYS} days "
              f"(backup: {backup.name})")
    return n


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Job lifecycle tiers")
    ap.add_argument("--purge", action="store_true", help="Purge Cold jobs (dry run unless --apply)")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    if args.purge:
        purge_cold_jobs(apply=args.apply)
    else:
        con = sqlite3.connect(str(DB_PATH))
        ensure_columns(con)
        print(f"Active <= {ACTIVE_DAYS} days, Archive <= {ARCHIVE_DAYS} days")
        for t, n in tier_counts(con).items():
            print(f"  {t:8s} {n:6d}")
        con.close()
