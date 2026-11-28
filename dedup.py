"""
dedup.py — Job deduplication
=============================
Finds and removes duplicate jobs in jobs.db.

Two jobs are considered duplicates if they share the same
(company, title) case-insensitively. Only untouched Active jobs are ever
deleted (see lifecycle.py); older rows are kept and a new posting that
matches one is linked as a repost. Among Active duplicates, the kept row is
the one with:
  - the best source (custom: ATS > linkedin > other)
  - the highest score (if scored)
  - the fullest description

Usage:
    python dedup.py              # dry run — shows what would be removed
    python dedup.py --apply      # actually delete duplicates
    python dedup.py --apply --verbose
"""

import re
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "jobs.db"

# Spelling/abbreviation variants of the SAME level, canonicalized so "Sr.
# Technical Program Manager" and "Senior Technical Program Manager" match —
# but level words are never deleted outright. An earlier version stripped
# level words entirely (senior/staff/principal/etc all -> ""), which collapsed
# "Program Manager" and "Principal Program Manager" into one dedup group and
# silently deleted one of two genuinely distinct, differently-leveled postings
# (caught in review, not observed in production data — but a real data-loss
# risk). Canonicalizing spelling preserves the level distinction while still
# catching the actual repost pattern (same role, abbreviated differently).
_LEVEL_SPELLING = [
    (re.compile(r"\bsr\.?\b", re.IGNORECASE), "senior"),
    (re.compile(r"\bjr\.?\b", re.IGNORECASE), "junior"),
]


def _normalize_title(title: str) -> str:
    t = title or ""
    for pat, canonical in _LEVEL_SPELLING:
        t = pat.sub(canonical, t)
    t = re.sub(r"[^\w\s]", "", t)  # strip punctuation
    t = re.sub(r"\s+", " ", t).strip().lower()
    return t

# Source priority — higher = preferred (keep this row, delete others)
_SOURCE_PRIORITY = {
    "custom:greenhouse": 10,
    "greenhouse_api": 10,
    "custom:boards.greenhouse.io": 10,
    "custom:ashby": 10,
    "custom:lever": 10,
    "amazon.jobs": 9,
    "careers.google.com": 9,
    "custom:workday": 8,
    "custom:oracle": 8,
    "custom:smartrecruiters": 8,
    "linkedin.com/top-picks": 5,
    "builtinboston.com": 4,
    "linkedin.com": 3,
}


# A same-title job last seen less than this many days before a new posting
# is the same live posting (another source), not a repost.
REPOST_GAP_DAYS = 14


def _days_between(earlier: str, later: str) -> int:
    from datetime import date
    try:
        return (date.fromisoformat(later[:10]) - date.fromisoformat(earlier[:10])).days
    except (TypeError, ValueError):
        return REPOST_GAP_DAYS  # unknown dates: treat as a repost, never delete Kept rows
def _source_score(source: str) -> int:
    return _SOURCE_PRIORITY.get(source or "", 1)


def get_db():
    con = sqlite3.connect(str(DB_PATH))
    con.row_factory = sqlite3.Row
    return con


def _carry_direct(keep: dict, removed: list[dict]) -> dict:
    """Apply direct fields (docs/specs/direct_apply.md R4) to carry from rows
    about to be deleted onto the kept row: direct_url with its direct_source
    when the kept row has no company link, and the union of alt_urls."""
    from lifecycle import merge_alt_urls
    out = {}
    if not keep.get("direct_url"):
        for r in removed:
            if r.get("direct_url"):
                out["direct_url"] = r["direct_url"]
                out["direct_source"] = r.get("direct_source")
                break
    if any(r.get("alt_urls") for r in removed):
        merged = merge_alt_urls(keep.get("alt_urls"), *[r.get("alt_urls") for r in removed])
        if merged and merged != keep.get("alt_urls"):
            out["alt_urls"] = merged
    return out


def find_duplicates(con: sqlite3.Connection, today=None) -> list[dict]:
    """
    Return list of duplicate groups.
    Each group: {'keep_id', 'delete_ids', 'migrate', 'company', 'title', ...}

    Tier-aware (docs/specs/job_lifecycle.md, R4 and R8):
      * Only untouched Active jobs can ever be deleted, and only as duplicates
        of another Active job in the same group.
      * Kept (touched), Archive and Cold rows are never deleted. They are the
        memory that repost detection needs.
      * When the surviving Active job matches an older row in another tier,
        it is a repost: it gets reposted_from = that row's id and
        repost_count = that row's repost_count + 1.
    """
    from lifecycle import ensure_columns, linked_job_ids, tier_of
    ensure_columns(con)
    linked = linked_job_ids(con)
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    want = ["id", "company", "title", "source", "score", "description", "url", "found_date",
            "last_seen", "posted_date", "status", "notes", "status_changed_date", "reposted_from",
            "repost_count", "salary_min", "salary_max", "salary_raw",
            "direct_url", "direct_source", "alt_urls"]
    rows = con.execute(
        f"SELECT {', '.join(c for c in want if c in cols)} FROM jobs ORDER BY company, title"
    ).fetchall()

    # Group by (lower(company), normalized title)
    groups: dict[tuple, list] = {}
    for row in rows:
        key = ((row["company"] or "").lower().strip(), _normalize_title(row["title"]))
        groups.setdefault(key, []).append(dict(row))

    def seen(r):
        return r.get("last_seen") or r.get("found_date") or ""

    def rank(r):
        # source priority > score > description > recency
        return (
            _source_score(r.get("source", "")),
            r.get("score") or 0,
            len(r.get("description") or ""),
            seen(r),
        )

    duplicates = []
    for key, group in groups.items():
        if len(group) <= 1:
            continue
        for r in group:
            r["tier"] = tier_of(r, linked, today)
        active = [r for r in group if r["tier"] == "active"]
        older = [r for r in group if r["tier"] != "active"]
        if not active:
            continue  # nothing deletable; archive/kept rows are left alone

        active.sort(key=rank, reverse=True)
        keep = active[0]
        delete_ids = [r["id"] for r in active[1:]]

        # A Kept (touched) row seen within REPOST_GAP_DAYS of this posting is
        # the same live job seen through another source, not a repost: the
        # untouched copies are redundant, so they go (as dedup always did).
        recent_kept = [r for r in older if r["tier"] == "kept"
                       and _days_between(seen(r), keep.get("found_date") or seen(keep)) < REPOST_GAP_DAYS]
        if recent_kept:
            if not keep.get("reposted_from"):
                delete_ids = [r["id"] for r in active]
                duplicates.append({
                    "company": keep["company"], "title": keep["title"],
                    "keep_id": recent_kept[0]["id"], "keep_source": recent_kept[0].get("source", ""),
                    "delete_ids": delete_ids,
                    # Only the company link carries over to the touched row
                    # (docs/specs/direct_apply.md R3/R4); nothing else of it changes.
                    "migrate": _carry_direct(recent_kept[0], active),
                    "repost_of": None,
                    "count": len(group),
                })
            continue

        migrate = {}
        # Repost link (spec R4). Prefer the newest touched match, so the card
        # can say "you applied to this"; otherwise the newest earlier match.
        # Matches seen within REPOST_GAP_DAYS are the same live posting.
        earlier = [r for r in older
                   if _days_between(seen(r), keep.get("found_date") or seen(keep)) >= REPOST_GAP_DAYS]
        if earlier and not keep.get("reposted_from"):
            kept_rows = [r for r in earlier if r["tier"] == "kept"]
            prev = max(kept_rows or earlier, key=seen)
            migrate["reposted_from"] = prev["id"]
            migrate["repost_count"] = max((r.get("repost_count") or 0) for r in earlier) + 1

        # Migrate richer fields from rows about to be deleted onto the kept row
        # (and, below, the company link: direct_url, direct_source, alt_urls)
        for field in ("salary_min", "salary_max", "salary_raw", "description"):
            if not keep.get(field):
                for r in active[1:]:
                    if r.get(field):
                        migrate[field] = r[field]
                        break

        if delete_ids:
            migrate.update(_carry_direct(keep, active[1:]))

        if not delete_ids and not migrate:
            continue

        duplicates.append({
            "company": keep["company"],
            "title":   keep["title"],
            "keep_id": keep["id"],
            "keep_source": keep.get("source", ""),
            "delete_ids": delete_ids,
            "migrate": migrate,
            "repost_of": migrate.get("reposted_from"),
            "count": len(group),
        })

    return duplicates


def run_dedup(apply: bool = False, verbose: bool = True) -> dict:
    """
    Find and optionally remove duplicate jobs.

    Args:
        apply:   If True, delete duplicates from DB. If False, dry run only.
        verbose: Print results.

    Returns:
        {'groups': int, 'removed': int, 'dry_run': bool}
    """
    con = get_db()
    duplicates = find_duplicates(con)

    total_removable = sum(len(d["delete_ids"]) for d in duplicates)

    if verbose:
        reposts = sum(1 for d in duplicates if d.get("repost_of"))
        print(f"  Dedup: found {len(duplicates)} duplicate groups ({total_removable} redundant rows, "
              f"{reposts} reposts linked)")
        for d in duplicates[:10]:
            print(f"    [{d['count']}x] {d['company']} — {d['title'][:50]}")
            print(f"         keep={d['keep_id']} ({d['keep_source']}), remove={d['delete_ids']}")

    removed = 0
    if apply and duplicates:
        for d in duplicates:
            if d.get("migrate"):
                set_clause = ", ".join(f"{k}=?" for k in d["migrate"])
                con.execute(
                    f"UPDATE jobs SET {set_clause} WHERE id=?",
                    list(d["migrate"].values()) + [d["keep_id"]]
                )
            for del_id in d["delete_ids"]:
                con.execute("DELETE FROM jobs WHERE id=?", (del_id,))
                removed += 1
        con.commit()
        if verbose:
            print(f"  Dedup: removed {removed} duplicate rows")
    elif not apply and verbose:
        print(f"  Dedup: dry run — use --apply to delete {total_removable} rows")

    con.close()
    return {"groups": len(duplicates), "removed": removed, "dry_run": not apply}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Deduplicate jobs in jobs.db")
    parser.add_argument("--apply",   action="store_true", help="Actually delete duplicates (default: dry run)")
    parser.add_argument("--verbose", action="store_true", default=True)
    args = parser.parse_args()
    run_dedup(apply=args.apply, verbose=args.verbose)
