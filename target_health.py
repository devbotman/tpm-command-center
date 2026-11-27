"""
target_health.py: track which company targets actually work.

Before this, custom_targets.json only updated `last_scraped` when a scrape
found jobs, so a dead board (404, DNS failure, empty generic page) looked the
same as one that had never been tried. It was re-scraped on every run
forever, and nothing reported it.

Each scrape attempt now records, per target:
    last_attempt        date of the last attempt (YYYY-MM-DD)
    last_ok             date of the last attempt that returned >= 1 job
    consecutive_empty   attempts in a row that returned 0 jobs or errored
    last_error          short reason for the last empty/failed attempt
    paused_until        date before which the target is skipped

After PAUSE_AFTER empty attempts in a row, the target is paused for
PAUSE_DAYS, then retried. Each later empty attempt pauses it again, so a dead
board costs one attempt a week instead of one every run. Any successful
scrape clears the pause. Boards with no TPM roles today also count as "empty",
which is why this pauses and retries instead of deleting.

CLI:
    python target_health.py              # print report, write digests/target_health_<date>.md
    python target_health.py --unpause X  # clear the pause on targets whose name contains X
"""

import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path

PAUSE_AFTER = 5
PAUSE_DAYS = 7

BASE = Path(__file__).parent
TARGETS_FILE = BASE / "custom_targets.json"
REPORT_DIR = BASE / "digests"


def _today(today=None) -> date:
    return today or date.today()


def record_attempt(t: dict, jobs_found: int, error: str | None = None, today=None) -> dict:
    """Update a target dict in place after one scrape attempt. Returns it."""
    d = _today(today)
    t["last_attempt"] = d.isoformat()
    if jobs_found > 0 and not error:
        t["last_ok"] = d.isoformat()
        t["consecutive_empty"] = 0
        t.pop("last_error", None)
        t.pop("paused_until", None)
        return t
    t["consecutive_empty"] = int(t.get("consecutive_empty") or 0) + 1
    t["last_error"] = (error or "0 matching jobs")[:200]
    if t["consecutive_empty"] >= PAUSE_AFTER:
        t["paused_until"] = (d + timedelta(days=PAUSE_DAYS)).isoformat()
    return t


def is_paused(t: dict, today=None) -> bool:
    until = t.get("paused_until")
    if not until:
        return False
    try:
        return _today(today) < datetime.strptime(until, "%Y-%m-%d").date()
    except ValueError:
        return False


def unpause(t: dict) -> dict:
    t.pop("paused_until", None)
    t["consecutive_empty"] = 0
    return t


def classify(t: dict, today=None) -> str:
    """One of: healthy, paused, failing, never_tried, no_url."""
    if not t.get("career_url"):
        return "no_url"
    if is_paused(t, today):
        return "paused"
    if int(t.get("consecutive_empty") or 0) > 0:
        return "failing"
    if t.get("last_ok") or (t.get("job_count") or 0) > 0:
        return "healthy"
    return "never_tried"


def build_report(targets: dict, today=None) -> dict:
    groups = {"healthy": [], "failing": [], "paused": [], "never_tried": [], "no_url": []}
    for key, t in targets.items():
        groups[classify(t, today)].append(key)
    error_counts: dict[str, int] = {}
    for key in groups["failing"] + groups["paused"]:
        err = targets[key].get("last_error", "unknown")
        bucket = err.split(":")[0][:60]
        error_counts[bucket] = error_counts.get(bucket, 0) + 1
    return {"counts": {k: len(v) for k, v in groups.items()},
            "groups": groups, "errors": dict(sorted(error_counts.items(), key=lambda x: -x[1]))}


def render_markdown(targets: dict, report: dict, today=None) -> str:
    d = _today(today).isoformat()
    c = report["counts"]
    lines = [f"# Target health, {d}", "",
             f"{len(targets)} targets: {c['healthy']} healthy, {c['failing']} failing, "
             f"{c['paused']} paused, {c['never_tried']} never tried, {c['no_url']} with no URL.", ""]
    if report["errors"]:
        lines += ["## Most common failure reasons", ""]
        lines += [f"- {err}: {n}" for err, n in report["errors"].items()]
        lines.append("")
    for group, title in (("paused", "Paused (needs a URL or platform fix)"),
                         ("failing", "Failing (will pause after "
                                     f"{PAUSE_AFTER} empty runs in a row)")):
        keys = report["groups"][group]
        if not keys:
            continue
        lines += [f"## {title}", "", "| Company | Platform | Empty runs | Last error | URL |",
                  "|---|---|---|---|---|"]
        for k in sorted(keys, key=lambda k: -int(targets[k].get("consecutive_empty") or 0)):
            t = targets[k]
            lines.append(f"| {t.get('name', k)} | {t.get('platform') or '?'} | "
                         f"{t.get('consecutive_empty', 0)} | "
                         f"{(t.get('last_error') or '').replace('|', '/')} | {t.get('career_url', '')} |")
        lines.append("")
    return "\n".join(lines)


def write_report(targets: dict, today=None) -> Path:
    REPORT_DIR.mkdir(exist_ok=True)
    report = build_report(targets, today)
    path = REPORT_DIR / f"target_health_{_today(today).isoformat()}.md"
    path.write_text(render_markdown(targets, report, today), encoding="utf-8")
    return path


def main():
    ap = argparse.ArgumentParser(description="Report on custom target health")
    ap.add_argument("--unpause", help="Clear the pause on targets whose name contains this text")
    args = ap.parse_args()
    targets = json.loads(TARGETS_FILE.read_text(encoding="utf-8"))
    if args.unpause:
        hits = [k for k, t in targets.items() if args.unpause.lower() in t.get("name", k).lower()]
        for k in hits:
            unpause(targets[k])
        TARGETS_FILE.write_text(json.dumps(targets, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Unpaused {len(hits)} target(s): {', '.join(hits) or 'none matched'}")
        return
    report = build_report(targets)
    print(json.dumps(report["counts"], indent=2))
    for err, n in list(report["errors"].items())[:10]:
        print(f"  {n:4d}  {err}")
    print(f"Report written to {write_report(targets)}")


if __name__ == "__main__":
    main()
