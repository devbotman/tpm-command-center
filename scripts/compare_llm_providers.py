"""
compare_llm_providers.py — score the same jobs with Ollama and Claude, side by side
====================================================================================
Read-only on jobs.db: opens it with mode=ro and never writes scores. Results go
to comparisons/llm_compare_<timestamp>.json and .md (gitignored, holds job data).

Uses scorer.score_jobs(), the exact prompt, batching and retry logic that real
scoring uses, so the numbers reflect what you'd get in production.

    python scripts/compare_llm_providers.py                         # 50 jobs, Ollama vs Claude Haiku
    python scripts/compare_llm_providers.py --n 20 --providers ollama,claude:claude-haiku-5-5,claude:claude-sonnet-5-5

Each provider spec is "ollama[:model]" or "claude[:model]". The first one is the
baseline the others are compared against.
"""
import argparse
import json
import random
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import llm      # noqa: E402
import scorer   # noqa: E402

OUT_DIR = ROOT / "comparisons"


# ── Sampling ──────────────────────────────────────────────────────────────────
def sample_jobs(db_path: Path, n: int, seed: int, ids=None) -> list[dict]:
    """Pick n jobs with real descriptions, a fixed random sample so reruns match.
    Read-only connection: this script never changes jobs.db."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    if ids:
        ph = ",".join("?" * len(ids))
        rows = con.execute(f"SELECT * FROM jobs WHERE id IN ({ph})", tuple(ids)).fetchall()
    else:
        where = "description IS NOT NULL AND length(description) > 200"
        rows = con.execute(f"SELECT * FROM jobs WHERE {where} ORDER BY id").fetchall()
    con.close()
    jobs = [dict(r) for r in rows]
    for j in jobs:
        for c in ("role_type", "salary_raw", "fit_score", "want_score", "score"):
            j.setdefault(c, None)
    if not ids and len(jobs) > n:
        jobs = random.Random(seed).sample(jobs, n)
    jobs.sort(key=lambda j: j["id"])
    return jobs


# ── Metrics ───────────────────────────────────────────────────────────────────
def final_scores(job: dict, s: dict) -> dict:
    """Apply the same deterministic location cap production uses."""
    loc_ctx = ((job.get("location") or "") + " " + (job.get("title") or "")).lower()
    want, _ = scorer._location_score_adjustment(s["want_score"], loc_ctx)
    return {"fit": s["fit_score"], "want": want, "score": min(s["fit_score"], want)}


def _rank(vals):
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def spearman(a, b):
    if len(a) < 3:
        return None
    ra, rb = _rank(a), _rank(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    den = (sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb)) ** 0.5
    return round(num / den, 3) if den else None


def agreement(a: dict, b: dict, key: str) -> dict:
    common = sorted(set(a) & set(b))
    if not common:
        return {"n": 0}
    x = [a[i][key] for i in common]
    y = [b[i][key] for i in common]
    diffs = [abs(p - q) for p, q in zip(x, y)]
    return {
        "n": len(common),
        "exact_pct": round(100 * sum(d == 0 for d in diffs) / len(diffs), 1),
        "within1_pct": round(100 * sum(d <= 1 for d in diffs) / len(diffs), 1),
        "mean_abs_diff": round(sum(diffs) / len(diffs), 2),
        "spearman": spearman(x, y),
    }


def strong_match_agreement(a: dict, b: dict, threshold=8) -> dict:
    common = set(a) & set(b)
    sa = {i for i in common if a[i]["score"] >= threshold}
    sb = {i for i in common if b[i]["score"] >= threshold}
    return {"both": len(sa & sb), "only_baseline": len(sa - sb), "only_other": len(sb - sa)}


_SENIOR_TPM = re.compile(r"\b(staff|principal|distinguished)\b.*\b(technical program manager|tpm)\b", re.I)
_WRONG_ROLE = re.compile(r"\b(recruiter|sourcer|account executive|sales representative|"
                         r"accountant|paralegal|administrative assistant)\b", re.I)


def rule_checks(jobs: list, raw: dict) -> dict:
    """Objective checks against the prompt's own fit rules. Lower is better."""
    v = {"senior_tpm_fit_below_8": [], "wrong_role_fit_above_3": [],
         "missing_salary_estimate": 0, "needs_estimate": 0}
    for j in jobs:
        s = raw.get(j["id"])
        if not s:
            continue
        title = j.get("title") or ""
        if (j.get("role_type") or "TPM") == "TPM" and _SENIOR_TPM.search(title) and s["fit_score"] < 8:
            v["senior_tpm_fit_below_8"].append(j["id"])
        if _WRONG_ROLE.search(title) and s["fit_score"] > 3:
            v["wrong_role_fit_above_3"].append(j["id"])
        if not j.get("salary_raw"):
            v["needs_estimate"] += 1
            if not (s.get("est_salary_min") and s.get("est_salary_max")):
                v["missing_salary_estimate"] += 1
    return v


# ── Run ───────────────────────────────────────────────────────────────────────
def parse_spec(spec: str):
    provider, _, model = spec.partition(":")
    provider = provider.strip().lower()
    if provider not in ("ollama", "claude"):
        raise SystemExit(f"Unknown provider in '{spec}' (use ollama[:model] or claude[:model])")
    return provider, (model.strip() or llm.default_model(provider))


def run_provider(jobs, provider, model, verbose=True) -> dict:
    calls: list = []
    t0 = time.perf_counter()
    raw = scorer.score_jobs(jobs, provider=provider, model=model, verbose=verbose, calls=calls,
                            purpose="comparison")
    wall = time.perf_counter() - t0
    in_tok = sum(c.input_tokens for c in calls)
    out_tok = sum(c.output_tokens for c in calls)
    cost = sum(c.cost_usd for c in calls)
    n_scored = len(raw)
    return {
        "provider": provider, "model": model, "raw": raw,
        "final": {jid: final_scores(next(j for j in jobs if j["id"] == jid), s) for jid, s in raw.items()},
        "stats": {
            "jobs": len(jobs), "scored": n_scored,
            "coverage_pct": round(100 * n_scored / len(jobs), 1) if jobs else 0,
            "calls": len(calls),
            "failed_calls": sum(1 for c in calls if not c.ok),
            "fallback_calls": sum(1 for c in calls if c.extra.get("fell_back")),
            "batch_calls_missing_jobs": sum(1 for c in calls if c.ok and c.extra.get("n_jobs", 0) > 1
                                            and c.extra.get("n_parsed", 0) < c.extra.get("n_jobs", 0)),
            "wall_seconds": round(wall, 1),
            "seconds_per_job": round(wall / len(jobs), 2) if jobs else 0,
            "input_tokens": in_tok, "output_tokens": out_tok,
            "cost_usd": round(cost, 5),
            "cost_per_1000_jobs_usd": round(1000 * cost / n_scored, 3) if n_scored else None,
            "errors": sorted({c.error for c in calls if c.error})[:5],
        },
        "rule_checks": rule_checks(jobs, raw),
    }


def build_report(jobs, runs, db_scores) -> dict:
    base = runs[0]
    rep = {"generated": datetime.now().isoformat(timespec="seconds"),
           "n_jobs": len(jobs), "providers": [], "vs_baseline": [], "disagreements": []}
    for r in runs:
        rep["providers"].append({"label": f"{r['provider']}:{r['model']}", **r["stats"],
                                 "rule_checks": {k: (len(v) if isinstance(v, list) else v)
                                                 for k, v in r["rule_checks"].items()},
                                 "vs_saved_db_scores": {
                                     "score": agreement(db_scores, r["final"], "score"),
                                     "fit": agreement(db_scores, r["final"], "fit")}})
    by_id = {j["id"]: j for j in jobs}
    for r in runs[1:]:
        rep["vs_baseline"].append({
            "baseline": f"{base['provider']}:{base['model']}",
            "other": f"{r['provider']}:{r['model']}",
            "fit": agreement(base["final"], r["final"], "fit"),
            "want": agreement(base["final"], r["final"], "want"),
            "score": agreement(base["final"], r["final"], "score"),
            "strong_matches": strong_match_agreement(base["final"], r["final"]),
        })
        common = set(base["final"]) & set(r["final"])
        worst = sorted(common, key=lambda i: -abs(base["final"][i]["score"] - r["final"][i]["score"]))[:10]
        for i in worst:
            j = by_id[i]
            rep["disagreements"].append({
                "id": i, "company": j["company"], "title": j["title"], "location": j.get("location"),
                "role_type": j.get("role_type") or "TPM",
                "baseline": {**base["final"][i], "fit_reason": base["raw"][i].get("fit_reason"),
                             "want_reason": base["raw"][i].get("want_reason")},
                "other_label": f"{r['provider']}:{r['model']}",
                "other": {**r["final"][i], "fit_reason": r["raw"][i].get("fit_reason"),
                          "want_reason": r["raw"][i].get("want_reason")},
            })
    # Every job, every provider, for spot checks
    rep["jobs"] = [{"id": j["id"], "company": j["company"], "title": j["title"],
                    "location": j.get("location"), "role_type": j.get("role_type") or "TPM",
                    "saved_db": db_scores.get(j["id"]),
                    **{f"{r['provider']}:{r['model']}": ({**r["final"][j["id"]],
                                                          "fit_reason": r["raw"][j["id"]].get("fit_reason"),
                                                          "want_reason": r["raw"][j["id"]].get("want_reason")}
                                                         if j["id"] in r["final"] else None)
                       for r in runs}} for j in jobs]
    return rep


def render_markdown(rep: dict) -> str:
    L = [f"# LLM provider comparison ({rep['generated']})", "",
         f"{rep['n_jobs']} jobs, same prompt and batching as production scoring.", "",
         "| Provider | Scored | Failed calls | Fallbacks | Time | s/job | Cost | $/1000 jobs | Senior TPM fit<8 | Wrong role fit>3 | Missing salary est. |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for p in rep["providers"]:
        rc = p["rule_checks"]
        L.append(f"| {p['label']} | {p['scored']}/{p['jobs']} | {p['failed_calls']}/{p['calls']} | "
                 f"{p['fallback_calls']} | {p['wall_seconds']}s | {p['seconds_per_job']} | "
                 f"${p['cost_usd']:.4f} | {p['cost_per_1000_jobs_usd'] if p['cost_per_1000_jobs_usd'] is not None else '-'} | "
                 f"{rc['senior_tpm_fit_below_8']} | {rc['wrong_role_fit_above_3']} | "
                 f"{rc['missing_salary_estimate']}/{rc['needs_estimate']} |")
    L += ["", "## Agreement with baseline", "",
          "| Compared | Metric | Exact | Within 1 | Mean diff | Rank corr. |", "|---|---|---|---|---|---|"]
    for v in rep["vs_baseline"]:
        for m in ("fit", "want", "score"):
            a = v[m]
            if a.get("n"):
                L.append(f"| {v['other']} vs {v['baseline']} | {m} | {a['exact_pct']}% | "
                         f"{a['within1_pct']}% | {a['mean_abs_diff']} | {a['spearman']} |")
        sm = v["strong_matches"]
        L.append(f"| {v['other']} vs {v['baseline']} | strong matches (>=8) | both {sm['both']} | "
                 f"baseline only {sm['only_baseline']} | other only {sm['only_other']} | |")
    L += ["", "## Agreement with scores already saved in jobs.db", "",
          "| Provider | Exact | Within 1 | Mean diff | Rank corr. |", "|---|---|---|---|---|"]
    for p in rep["providers"]:
        a = p["vs_saved_db_scores"]["score"]
        if a.get("n"):
            L.append(f"| {p['label']} | {a['exact_pct']}% | {a['within1_pct']}% | {a['mean_abs_diff']} | {a['spearman']} |")
    L += ["", "## Biggest disagreements", ""]
    for d in rep["disagreements"]:
        L.append(f"**[{d['id']}] {d['company']} — {d['title']}** ({d.get('location') or 'no location'}, {d['role_type']})")
        L.append(f"- baseline: score {d['baseline']['score']} (fit {d['baseline']['fit']}, want {d['baseline']['want']}). "
                 f"{d['baseline']['fit_reason']} / {d['baseline']['want_reason']}")
        L.append(f"- {d['other_label']}: score {d['other']['score']} (fit {d['other']['fit']}, want {d['other']['want']}). "
                 f"{d['other']['fit_reason']} / {d['other']['want_reason']}")
        L.append("")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--providers", default="ollama,claude:claude-haiku-5-5")
    ap.add_argument("--db", default=str(scorer.DB_PATH))
    ap.add_argument("--out", default=str(OUT_DIR))
    ap.add_argument("--ids", default="", help="comma-separated job ids instead of a random sample")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    # A Claude failure must count as a failure here, not quietly become an
    # Ollama score, or the comparison would mix the two.
    import os
    os.environ["TPM_LLM_FALLBACK"] = "0"
    ids = [int(x) for x in args.ids.split(",") if x.strip()] or None
    jobs = sample_jobs(Path(args.db), args.n, args.seed, ids)
    if not jobs:
        raise SystemExit("No jobs with descriptions found.")
    db_scores = {j["id"]: {"fit": j["fit_score"], "want": j["want_score"], "score": j["score"]}
                 for j in jobs if j.get("score") is not None and j.get("fit_score") is not None
                 and j.get("want_score") is not None}

    runs = []
    for spec in args.providers.split(","):
        provider, model = parse_spec(spec)
        if not args.quiet:
            print(f"== {provider}:{model} on {len(jobs)} jobs")
        r = run_provider(jobs, provider, model, verbose=not args.quiet)
        if not args.quiet:
            s = r["stats"]
            print(f"   scored {s['scored']}/{s['jobs']} in {s['wall_seconds']}s, "
                  f"{s['failed_calls']} failed calls, ${s['cost_usd']:.4f}")
        runs.append(r)

    rep = build_report(jobs, runs, db_scores)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    jp, mp = out / f"llm_compare_{stamp}.json", out / f"llm_compare_{stamp}.md"
    jp.write_text(json.dumps(rep, indent=2, default=str), encoding="utf-8")
    mp.write_text(render_markdown(rep), encoding="utf-8")
    if not args.quiet:
        print(f"Wrote {jp}\nWrote {mp}")
    return rep, jp, mp


if __name__ == "__main__":
    main()
