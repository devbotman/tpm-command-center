"""
content_export.py — Weekly Substack content pack
=================================================
Reads jobs.db and writes a public-safe content pack for the Substack
(ContentCreation project): headline stats, SVG charts, a curated job list,
and draft posts for the free and paid tiers.

Public-safety rules (enforced in code, covered by tests/test_content_export.py):
  * Only the `jobs` table is read. Recruiters, resumes, cover letters,
    evals and the `notes` / `status` columns are never touched.
  * Job URLs are reduced to scheme + host + path (no query strings / tokens).
  * Output contains aggregates and public job postings only.

Usage:
    python content_export.py                     # last 7 days -> content_feed/<date>/
    python content_export.py --days 30
    python content_export.py --top 25 --out content_feed
    python content_export.py --llm               # polish drafts with local Ollama
    python content_export.py --no-png            # SVG only (PNG copies need Playwright)
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

HERE = Path(__file__).parent
DB_PATH = HERE / "jobs.db"
OUT_DIR = HERE / "content_feed"

# Placeholders until the candidate picks them (see content-creation plan doc).
NEWSLETTER_NAME = "{{NEWSLETTER_NAME}}"
AUTHOR_LINE = "{{AUTHOR_LINE}}"

# Columns that are safe to publish. Anything else is never selected.
PUBLIC_COLUMNS = [
    "id", "company", "title", "location", "url", "direct_url", "found_date",
    "work_type", "level", "role_type", "salary_min", "salary_max",
    "salary_estimated", "score", "description",
]

KEYWORDS = [
    "ai", "machine learning", "cloud", "infrastructure", "platform",
    "security", "aws", "azure", "gcp", "kubernetes", "data center",
    "hardware", "networking", "compliance", "agile", "sql", "python",
    "cross-functional", "stakeholder", "roadmap", "launch", "5g",
]

SALARY_BANDS = [
    ("<$130k", 0, 130_000),
    ("$130–160k", 130_000, 160_000),
    ("$160–200k", 160_000, 200_000),
    ("$200–250k", 200_000, 250_000),
    ("$250k+", 250_000, 10**9),
]

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


# ── Data ────────────────────────────────────────────────────────────────────

def load_jobs(db_path: Path, days: int, today: date | None = None) -> list[dict]:
    today = today or date.today()
    since = (today - timedelta(days=days)).isoformat()
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    select = ", ".join(c for c in PUBLIC_COLUMNS if c in cols)
    rows = con.execute(
        f"SELECT {select} FROM jobs WHERE found_date >= ? "
        "AND COALESCE(status,'new') != 'expired'",
        (since,),
    ).fetchall()
    con.close()
    return [dict(r) for r in rows]


def clean_url(url: str | None) -> str:
    if not url:
        return ""
    p = urlsplit(url)
    if p.scheme not in ("http", "https"):
        return ""
    return urlunsplit((p.scheme, p.netloc, p.path, "", ""))


def scrub(text: str | None) -> str:
    return EMAIL_RE.sub("[email removed]", text or "")


def _has_kw(kw: str, text: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", text) is not None


def work_type_of(job: dict) -> str:
    wt = (job.get("work_type") or "").strip().lower()
    loc = (job.get("location") or "").lower()
    if "remote" in wt or "remote" in loc:
        return "Remote"
    if "hybrid" in wt or "hybrid" in loc:
        return "Hybrid"
    if wt in ("on-site", "onsite", "in office"):
        return "On-site"
    return "Not stated"


def region_of(loc: str | None) -> str:
    l = (loc or "").lower()
    if "remote" in l:
        return "Remote"
    if any(s in l for s in ("boston", "cambridge", ", ma", "massachusetts")):
        return "Boston / MA"
    if any(s in l for s in ("seattle", "bellevue", "redmond", ", wa")):
        return "Seattle / WA"
    if any(s in l for s in ("new york", ", ny")):
        return "New York"
    if any(s in l for s in (", ca", "california", "san francisco", "mountain view", "sunnyvale")):
        return "California"
    if any(s in l for s in (", tx", "texas", "austin")):
        return "Texas"
    return "Other"


def compute_stats(jobs: list[dict]) -> dict:
    n = len(jobs)
    salaried = [j for j in jobs if (j.get("salary_max") or 0) > 0 and not j.get("salary_estimated")]
    maxes = sorted(j["salary_max"] for j in salaried)
    bands = {label: 0 for label, *_ in SALARY_BANDS}
    for m in maxes:
        for label, lo, hi in SALARY_BANDS:
            if lo <= m < hi:
                bands[label] += 1
                break

    def avg(xs):
        return int(sum(xs) / len(xs)) if xs else None

    by_role = {}
    for role in ("TPM", "PM"):
        xs = [j["salary_max"] for j in salaried if j.get("role_type") == role]
        by_role[role] = {"count": len(xs), "avg_max": avg(xs)}

    kw = Counter()
    for j in jobs:
        text = f"{j.get('title','')} {j.get('description') or ''}".lower()
        for k in KEYWORDS:
            if _has_kw(k, text):
                kw[k] += 1

    return {
        "total_jobs": n,
        "companies": len({j["company"] for j in jobs}),
        "top_companies": Counter(j["company"] for j in jobs).most_common(10),
        "work_type": dict(Counter(work_type_of(j) for j in jobs).most_common()),
        "regions": dict(Counter(region_of(j.get("location")) for j in jobs).most_common()),
        "salary": {
            "posted_count": len(maxes),
            "avg_max": avg(maxes),
            "median_max": maxes[len(maxes) // 2] if maxes else None,
            "over_200k_share": round(sum(m >= 200_000 for m in maxes) / len(maxes), 3) if maxes else None,
            "bands": bands,
            "by_role": by_role,
        },
        "keywords": kw.most_common(12),
        "ai_share": round(kw["ai"] / n, 3) if n else None,
        "with_description": sum(1 for j in jobs if (j.get("description") or "").strip()),
        "warnings": data_warnings(n, len(maxes), sum(1 for j in jobs if (j.get("description") or "").strip())),
    }


def data_warnings(n: int, salaried: int, described: int) -> list[str]:
    """Flag samples too thin to publish as-is."""
    w = []
    if n < 50:
        w.append(f"Only {n} jobs in window; consider --days 30 or a fresh pipeline run.")
    if salaried < 20:
        w.append(f"Only {salaried} jobs list pay; salary claims are not reliable.")
    if n and described / n < 0.5:
        w.append(f"Only {described}/{n} jobs have descriptions; skill and AI shares undercount. Run describe.py.")
    return w


def top_jobs(jobs: list[dict], k: int) -> list[dict]:
    def key(j):
        return (j.get("score") or 0, j.get("salary_max") or 0, j.get("found_date") or "")

    seen, out = set(), []
    for j in sorted(jobs, key=key, reverse=True):
        sig = (j["company"].lower(), j["title"].lower())
        if sig in seen:
            continue
        seen.add(sig)
        out.append({
            "company": j["company"],
            "title": j["title"],
            "location": j.get("location") or "",
            "work_type": work_type_of(j),
            "salary": fmt_range(j.get("salary_min"), j.get("salary_max"), j.get("salary_estimated")),
            "url": clean_url(j.get("direct_url") or j.get("url")),
            "found_date": j.get("found_date") or "",
        })
        if len(out) >= k:
            break
    return out


def fmt_money(v) -> str:
    return f"${round(v / 1000)}k" if v else "n/a"


def fmt_range(lo, hi, estimated=0) -> str:
    if not hi:
        return "Not posted"
    s = f"{fmt_money(lo)}–{fmt_money(hi)}" if lo else f"up to {fmt_money(hi)}"
    return s + (" (est.)" if estimated else "")


# ── Charts (dependency-free SVG) ────────────────────────────────────────────

def bar_chart_svg(title: str, items: list[tuple[str, int]], width: int = 1080) -> str:
    bar_h, gap, left, top = 44, 16, 260, 110
    height = top + len(items) * (bar_h + gap) + 60
    peak = max((v for _, v in items), default=1) or 1
    plot_w = width - left - 120
    esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;")
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="Helvetica, Arial, sans-serif">',
        f'<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="40" y="64" font-size="34" font-weight="700" fill="#1a1a1a">{esc(title)}</text>',
    ]
    for i, (label, v) in enumerate(items):
        y = top + i * (bar_h + gap)
        w = max(2, int(plot_w * v / peak))
        parts += [
            f'<text x="{left - 16}" y="{y + bar_h * 0.68}" font-size="22" text-anchor="end" fill="#333">{esc(label)}</text>',
            f'<rect x="{left}" y="{y}" width="{w}" height="{bar_h}" rx="6" fill="#2f6fde"/>',
            f'<text x="{left + w + 12}" y="{y + bar_h * 0.68}" font-size="22" fill="#333">{v}</text>',
        ]
    parts.append(f'<text x="40" y="{height - 24}" font-size="18" fill="#888">{esc(NEWSLETTER_NAME)}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def write_charts(stats: dict, out: Path) -> list[str]:
    charts = {
        "salary_bands.svg": ("Posted salary (top of range)", list(stats["salary"]["bands"].items())),
        "top_skills.svg": ("Most-requested skills", stats["keywords"][:8]),
        "work_type.svg": ("Remote, hybrid or on-site", list(stats["work_type"].items())),
        "top_companies.svg": ("Who's hiring TPMs", stats["top_companies"][:8]),
    }
    (out / "charts").mkdir(parents=True, exist_ok=True)
    for name, (title, items) in charts.items():
        (out / "charts" / name).write_text(bar_chart_svg(title, items), encoding="utf-8")
    return list(charts)


def svgs_to_png(chart_dir: Path) -> int:
    """Substack image uploads need PNG/JPG, so render each SVG with Playwright (already a dependency)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[content_export] PNG export skipped: playwright not installed")
        return 0
    n = 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for svg in sorted(chart_dir.glob("*.svg")):
            m = re.search(r'width="(\d+)" height="(\d+)"', svg.read_text(encoding="utf-8"))
            w, h = (int(m.group(1)), int(m.group(2))) if m else (1080, 600)
            page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=2)
            page.goto(svg.resolve().as_uri())
            page.screenshot(path=str(svg.with_suffix(".png")))
            page.close()
            n += 1
        browser.close()
    return n


# ── Drafts ──────────────────────────────────────────────────────────────────

def pct(x) -> str:
    return f"{round(x * 100)}%" if x is not None else "n/a"


def free_post(stats: dict, days: int, end: date) -> str:
    s = stats["salary"]
    top3 = ", ".join(f"{c} ({n})" for c, n in stats["top_companies"][:3])
    skills = ", ".join(k for k, _ in stats["keywords"][:5])
    wt = stats["work_type"]
    return f"""# TPM Market Pulse: week of {end:%b %d, %Y}

*{AUTHOR_LINE}*

Every week I scan 250+ company job boards for Technical Program Manager and PM roles. Here's what the last {days} days looked like.

## The numbers

- **{stats['total_jobs']} new roles** across **{stats['companies']} companies**
- **Who posted most:** {top3}
- **Posted pay:** median top of range {fmt_money(s['median_max'])}; {pct(s['over_200k_share'])} of salaried postings top out at $200k+ ({s['posted_count']} posting{'s' if s['posted_count'] != 1 else ''} listed pay)
- **AI** shows up in **{pct(stats['ai_share'])}** of postings
- **Work type:** {wt.get('Remote', 0)} remote, {wt.get('Hybrid', 0)} hybrid, {wt.get('On-site', 0)} on-site, {wt.get('Not stated', 0)} not stated

![Salary bands](charts/salary_bands.png)

## Skills that keep showing up

{skills}. If those aren't in the top third of your resume, that's the first edit to make this week.

![Top skills](charts/top_skills.png)

## What I'd do with this

<!-- EDIT: one or two sentences of your take. -->

---

Paid subscribers get this week's hand-picked list of the best TPM roles, with pay and remote status, plus interview prep for the companies hiring most. [Subscribe]
"""


def paid_post(stats: dict, jobs: list[dict], end: date) -> str:
    lines = [
        f"# This week's best TPM roles ({end:%b %d, %Y})",
        "",
        f"*{AUTHOR_LINE}*",
        "",
        f"{len(jobs)} roles worth your time, picked from {stats['total_jobs']} new postings this week.",
        "",
        "| # | Role | Company | Location | Pay |",
        "|---|------|---------|----------|-----|",
    ]
    for i, j in enumerate(jobs, 1):
        title = f"[{j['title']}]({j['url']})" if j["url"] else j["title"]
        loc = f"{j['location']} ({j['work_type']})" if j["work_type"] != "Not stated" else j["location"]
        lines.append(f"| {i} | {title} | {j['company']} | {loc} | {j['salary']} |")
    lines += [
        "",
        "## Interview prep spotlight",
        "",
        f"<!-- EDIT: prep notes for {stats['top_companies'][0][0] if stats['top_companies'] else 'the top hiring company'}: loop format, likely questions, a story framework. -->",
        "",
    ]
    return "\n".join(lines)


def llm_polish(markdown: str) -> str:
    """Optional: tighten a draft with the local Ollama model. Falls back to the input."""
    try:
        import requests
        r = requests.post(
            "http://localhost:11434/api/chat",
            json={
                "model": "llama3.1:8b",
                "stream": False,
                "messages": [
                    {"role": "system", "content": "Edit this Substack draft for clarity and a confident, practical tone. Keep every number, link, table and placeholder exactly. Return markdown only."},
                    {"role": "user", "content": markdown},
                ],
            },
            timeout=180,
        )
        return r.json()["message"]["content"].strip() or markdown
    except Exception as e:  # noqa: BLE001
        print(f"[content_export] LLM polish skipped: {e}")
        return markdown


# ── Main ────────────────────────────────────────────────────────────────────

def export(db_path: Path = DB_PATH, out_root: Path = OUT_DIR, days: int = 7,
           top: int = 20, llm: bool = False, png: bool = True, today: date | None = None) -> Path:
    end = today or date.today()
    jobs = load_jobs(db_path, days, end)
    for j in jobs:
        j["description"] = scrub(j.get("description"))
    stats = compute_stats(jobs)
    picks = top_jobs(jobs, top)

    out = out_root / end.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    meta = {"generated": datetime.now().isoformat(timespec="seconds"), "days": days, "end": end.isoformat()}
    (out / "stats.json").write_text(json.dumps({**meta, **stats}, indent=2), encoding="utf-8")

    with open(out / "top_jobs.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["company", "title", "location", "work_type", "salary", "url", "found_date"])
        w.writeheader()
        w.writerows(picks)

    charts = write_charts(stats, out)
    if png:
        svgs_to_png(out / "charts")
    free, paid = free_post(stats, days, end), paid_post(stats, picks, end)
    if llm:
        free, paid = llm_polish(free), llm_polish(paid)
    (out / "post_free_market_pulse.md").write_text(free, encoding="utf-8")
    (out / "post_paid_top_jobs.md").write_text(paid, encoding="utf-8")

    for w in stats["warnings"]:
        print(f"[content_export] WARNING: {w}")
    print(f"[content_export] {stats['total_jobs']} jobs, {len(picks)} picks, {len(charts)} charts -> {out}")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    ap.add_argument("--db", type=Path, default=DB_PATH)
    ap.add_argument("--llm", action="store_true", help="polish drafts with local Ollama")
    ap.add_argument("--no-png", action="store_true", help="skip PNG copies of the SVG charts")
    a = ap.parse_args()
    export(a.db, a.out, a.days, a.top, a.llm, png=not a.no_png)


if __name__ == "__main__":
    main()
