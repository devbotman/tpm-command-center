"""
One-off cleanup: merge duplicate-name entries in custom_targets.json.

Same company appears under multiple dict keys (different casing/format,
e.g. "Bose" vs "bose", "Rocket Software" vs "rocket_software"). Each
duplicate gets scraped independently every pipeline run, wasting time
and creating redundant DB rows. This merges each group into one entry.

Heuristic per group, in order:
  1. Prefer the entry with last_scraped set AND job_count > 0 (proven working).
  2. Else prefer the entry with more populated top-level fields (location,
     industry, scraper_notes, priority) — these are the more curated,
     hand-researched entries.
  3. Else keep the first one encountered.

Rocket Software gets its platform forced to "generic" on the kept entry
regardless of which one wins (Lever endpoint is confirmed dead).

Run once: python scripts/merge_duplicate_targets.py
Writes a report of every merge decision to scripts/merge_report.json
before overwriting custom_targets.json, so decisions are reviewable.
"""
import json
import re
from pathlib import Path

TARGETS_PATH = Path(__file__).parent.parent / "custom_targets.json"
REPORT_PATH = Path(__file__).parent / "merge_report.json"


def norm(name: str) -> str:
    n = name.lower().strip()
    n = re.sub(r"[^a-z0-9]+", " ", n)
    n = re.sub(r"\b(inc|corp|corporation|llc|co|company|the)\b", "", n)
    return re.sub(r"\s+", " ", n).strip()


def score(entry: dict) -> tuple:
    proven = 1 if (entry.get("last_scraped") and (entry.get("job_count") or 0) > 0) else 0
    richness = sum(1 for f in ("location", "industry", "scraper_notes", "priority") if entry.get(f))
    return (proven, richness)


def main():
    data = json.loads(TARGETS_PATH.read_text(encoding="utf-8"))
    groups: dict[str, list[str]] = {}
    for key, entry in data.items():
        nk = norm(entry.get("name", key))
        groups.setdefault(nk, []).append(key)

    dups = {k: v for k, v in groups.items() if len(v) > 1}
    report = []
    to_remove = []

    for nk, keys in dups.items():
        ranked = sorted(keys, key=lambda k: score(data[k]), reverse=True)
        keep, drop = ranked[0], ranked[1:]
        report.append({
            "group": nk,
            "keep": keep,
            "keep_score": score(data[keep]),
            "dropped": [{"key": k, "score": score(data[k])} for k in drop],
        })
        to_remove.extend(drop)

    # Force Rocket Software off the dead Lever endpoint regardless of which entry won
    for key, entry in data.items():
        if key in to_remove:
            continue
        if norm(entry.get("name", key)) == "rocket software":
            entry["platform"] = "generic"
            if "platform_cfg" in entry:
                del entry["platform_cfg"]
            entry["scraper_notes"] = (entry.get("scraper_notes") or "").rstrip() + \
                " [platform forced to generic 2026-08-25: Lever endpoint confirmed dead]"

    before = len(data)
    for key in to_remove:
        del data[key]
    after = len(data)

    REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    TARGETS_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")

    print(f"Duplicate groups merged: {len(dups)}")
    print(f"Entries: {before} -> {after} (removed {len(to_remove)})")
    print(f"Report written to {REPORT_PATH}")


if __name__ == "__main__":
    main()
