"""
scorer.py — Standalone job scoring module
==========================================
Scores unscored jobs in jobs.db against the candidate's profile using an LLM.
The provider is a setting (see llm.py): local Ollama by default, or the Claude
API when TPM_LLM_PROVIDER=claude is set in .env. Called by:
  - run_full_pipeline.py  (--score flag)
  - server.py             (_run_scout SSE handler)
  - CLI: python scorer.py [--limit N] [--all]

Returns a list of scored job dicts sorted by score desc.
"""

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

DB_PATH    = Path(__file__).parent / "jobs.db"
DIGEST_DIR = Path(__file__).parent / "digests"
MODEL      = "llama3.1:8b"   # Ollama default; override with TPM_OLLAMA_MODEL (see llm.py)

# Jobs per Ollama call. Sending 50 jobs in one prompt overflowed Ollama's
# default context window (2k-4k tokens), so the model only saw part of the
# list and many ids came back missing. Those jobs used to be saved with a
# placeholder score of 5 and were never retried. Small batches plus an
# explicit num_ctx keep each prompt inside the window.
BATCH_SIZE  = 10
NUM_CTX     = 8192
MAX_RETRIES = 1   # extra attempts, one job at a time, for ids still missing

# Role-specific profile + scoring-rule blocks. The candidate applies to both TPM and
# Product Manager roles; scoring must not penalize PM titles as "wrong discipline"
# when the batch is actually PM-targeted.
#
# Fit/Want split (borrowed from JobLedger's model, reviewed 2026-08-26): a single
# blended score conflated "can the candidate do this job" with "do they want it" — a
# perfect-fit role in Seattle and a mediocre-fit remote role could land the same
# score for different reasons, with no way to tell which. Fit is judged on role/
# domain match alone; Want carries location, comp, and company appeal. The candidate can
# see both and decide for themselves rather than trusting one collapsed number.
_ROLE_BLOCKS = {
    "TPM": """You are a TPM career coach. Score these job postings for the candidate.

The candidate's profile:
- Distinguished Technical Program Manager, 10 years experience
- E2E architecture, 5G/telecom, GCP/AWS cloud infrastructure, hardware/software delivery
- Lab testing, UAT, staging, pilot programs, release management
- Executive reporting, stakeholder management, cross-functional leadership
- Target roles: Staff TPM, Principal TPM, Associate Director of Engineering Programs
- Salary target: $150k-$200k
- Location: Boston MA area (Cambridge, Waltham, Somerville, etc.) OR fully Remote. NOT willing to relocate.

FIT SCORING RULES — can the candidate plausibly do this job? Judge ONLY role/domain/seniority match —
location and comp do NOT affect Fit, that's covered separately by Want.

  9-10: Staff/Principal/Distinguished TPM, Engineering Program Director — exact title match
  7-8:  Senior TPM, Sr Program Manager — strong title match
  5-6:  Program Manager (no Senior), adjacent PM/PMO roles
  3-4:  Project Manager, Product Manager, Operations Manager — wrong discipline
  1-2:  Clearly wrong role (recruiter, sales, finance, admin)

  DOMAIN bonus (+1 to Fit if role score ≥ 6): telecom/5G/network, cloud infra
  (GCP/AWS/Azure), hardware delivery, semiconductor, IoT, platform engineering""",

    "PM": """You are a Product Management career coach. Score these job postings for the candidate,
who is pursuing Product Manager roles alongside their primary TPM track.

The candidate's profile:
- Distinguished Technical Program Manager background, 10 years experience, applying to Senior+ Product Manager roles
- E2E architecture, 5G/telecom, GCP/AWS cloud infrastructure, hardware/software delivery
- Cross-functional leadership, stakeholder management, roadmap and execution experience
- Target roles: Senior/Staff/Principal/Group Product Manager, Technical Product Manager
- Salary target: $150k-$200k
- Location: Boston MA area (Cambridge, Waltham, Somerville, etc.) OR fully Remote. NOT willing to relocate.

FIT SCORING RULES — can the candidate plausibly do this job? Judge ONLY role/domain/seniority match —
location and comp do NOT affect Fit, that's covered separately by Want.

  9-10: Senior/Staff/Principal/Group Product Manager, Technical Product Manager — exact title match
  7-8:  Product Manager (no Senior) at a strong company, Product Lead — good title match
  5-6:  Associate Product Manager, adjacent PM/PMO roles
  3-4:  Technical Program Manager, Project Manager, Operations Manager — wrong discipline
  1-2:  Clearly wrong role (recruiter, sales, finance, admin)

  DOMAIN bonus (+1 to Fit if role score ≥ 6): telecom/5G/network, cloud infra
  (GCP/AWS/Azure), hardware delivery, semiconductor, IoT, platform engineering""",
}

_COMMON_SCORING_TAIL = """

WANT SCORING RULES — does the candidate actually want this role? Start from 10 and apply location
(these are mandatory caps, apply in order):
  - Boston/Cambridge/MA/Waltham/Somerville/Needham/Burlington/Marlborough + any work type → no cap
  - "Remote" or "Remote US" or "Hybrid" with no specific city → no cap
  - US city that is NOT MA (New York, Seattle, Austin, San Francisco, Sunnyvale, etc.) → cap at 6
  - International only (India, Ireland, UK, Germany, etc.) → cap at 3
  - No location listed → assume remote-possible, no cap
Then adjust for company/team appeal within whatever the location cap allows (strong company
brand, exciting domain, growth-stage vs. legacy = higher within the cap; the opposite = lower).

SALARY estimate — for any job marked "[NEEDS SALARY ESTIMATE]" (no salary was found in the
posting), estimate a realistic base salary range in USD for that exact title, level, company,
and location using your general knowledge of market comp. Be a realistic market analyst, not
optimistic — if you're not confident, still give your best single estimate rather than omitting it.
Do NOT estimate for jobs that already have a salary_raw shown — only for ones flagged.

Jobs to score:
{job_list}

For each job, respond in this EXACT JSON format (array):
[
  {{"id": JOB_ID, "fit_score": 1-10, "fit_reason": "one sentence on role/domain/seniority match", "want_score": 1-10, "want_reason": "one sentence on location/comp/company appeal", "flag": "relocation required / too junior / wrong domain / or empty", "est_salary_min": 000000 or null, "est_salary_max": 000000 or null}},
  ...
]
Only set est_salary_min/est_salary_max for jobs flagged "[NEEDS SALARY ESTIMATE]"; use null for jobs that already had a salary.

Respond with ONLY the JSON array, no other text:"""


# JSON schema for Claude's structured output. Guarantees every job comes back
# with both scores and both reasons (Haiku sometimes left want_reason out).
# Ollama ignores it and relies on parse_scores.
_NULLABLE_INT = {"anyOf": [{"type": "integer"}, {"type": "null"}]}
SCORE_SCHEMA = {
    "type": "object",
    "properties": {
        "scores": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "fit_score": {"type": "integer"},
                    "fit_reason": {"type": "string"},
                    "want_score": {"type": "integer"},
                    "want_reason": {"type": "string"},
                    "flag": {"type": "string"},
                    "est_salary_min": _NULLABLE_INT,
                    "est_salary_max": _NULLABLE_INT,
                },
                "required": ["id", "fit_score", "fit_reason", "want_score", "want_reason",
                             "flag", "est_salary_min", "est_salary_max"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["scores"],
    "additionalProperties": False,
}


def _build_prompt(role_type: str, job_list: str) -> str:
    role_block = _ROLE_BLOCKS.get(role_type, _ROLE_BLOCKS["TPM"])
    return (role_block + _COMMON_SCORING_TAIL).format(job_list=job_list)


# ── Deterministic location adjustment (applied after LLM score) ───────────────
# This overrides LLM inconsistencies — location scoring must be reliable.
def _location_score_adjustment(llm_score: int, location: str) -> tuple[int, str]:
    """
    Returns (adjusted_score, reason_suffix) based on location.
    Caps LLM scores for non-local, non-remote jobs.
    """
    if not location:
        return llm_score, ""  # unknown = assume remote-possible, no penalty

    loc = location.lower()

    # Boston / MA metro — ideal, no cap
    MA_KEYWORDS = [
        "boston", "cambridge", "massachusetts", " ma,", ", ma ", "ma usa",
        "waltham", "somerville", "burlington", "needham", "marlborough",
        "bedford", "lexington", "newton", "natick", "framingham", "woburn",
        "watertown", "quincy", "braintree", "norwood", "canton", "medford",
        "wilmington", "andover", "lowell", "billerica", "westborough",
    ]
    if any(k in loc for k in MA_KEYWORDS):
        return llm_score, ""

    # Remote / hybrid — no cap
    if "remote" in loc or "hybrid" in loc:
        return llm_score, ""

    # International only — hard cap 3
    INTERNATIONAL = [
        "india", "ireland", "united kingdom", " uk", "germany", "france", "canada",
        "australia", "singapore", "netherlands", "poland", "austria", "finland",
        "japan", "brazil", "mexico", "spain", "italy", "sweden", "denmark",
        "emea", "apac", "latam", "ksa", "saudi", "uae", "israel",
        "london", "toronto", "vancouver", "montreal", "berlin", "paris", "amsterdam",
        "dublin", "stockholm", "munich", "zurich", "sydney", "melbourne",
    ]
    is_intl = any(k in loc for k in INTERNATIONAL)
    # Check if there's also a US location (multi-location jobs)
    US_STATES = [
        "alabama", "alaska", "arizona", "arkansas", "california", "colorado",
        "connecticut", "delaware", "florida", "georgia", "hawaii", "idaho",
        "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana",
        "maine", "maryland", "michigan", "minnesota", "mississippi", "missouri",
        "montana", "nebraska", "nevada", "new hampshire", "new jersey", "new mexico",
        "new york", "north carolina", "north dakota", "ohio", "oklahoma", "oregon",
        "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee",
        "texas", "utah", "vermont", "virginia", "washington", "west virginia",
        "wisconsin", "wyoming",
        # Abbreviations
        " ca", " wa", " tx", " ny", " va", " ga", " co", " il", " or",
        " nc", " nj", " fl", " md", " pa", " oh", " tn", " az", " mi",
        " mn", " mo", " wi", " ia", " ks", " nv", " in", " ut", " ky",
    ]
    has_us = "usa" in loc or "united states" in loc or any(s in loc for s in US_STATES)

    if is_intl and not has_us:
        cap = 3
        if llm_score > cap:
            return cap, f" (capped {llm_score}->{cap}: international only)"
        return llm_score, ""

    # US but non-MA, non-remote — cap at 6
    NON_MA_US_CITIES = [
        "sunnyvale", "mountain view", "seattle", "austin", "san francisco",
        "kirkland", "redmond", "bellevue", "mclean", "reston", "arlington",
        "new york city", "brooklyn", "chicago", "denver", "atlanta",
        "dallas", "houston", "phoenix", "los angeles", "san jose", "san diego",
        "minneapolis", "charlotte", "nashville", "memphis", "portland",
        "salt lake", "richmond", "raleigh", "durham", "pittsburgh", "detroit",
    ]
    if has_us or any(k in loc for k in NON_MA_US_CITIES):
        cap = 6
        if llm_score > cap:
            return cap, f" (capped {llm_score}->{cap}: non-MA US location)"
        return llm_score, ""

    return llm_score, ""


def _clamp_score(v):
    """Coerce a model-provided score to an int in 1-10, or None if unusable."""
    try:
        n = int(round(float(v)))
    except (TypeError, ValueError):
        return None
    return max(1, min(10, n))


def parse_scores(raw: str, valid_ids=None) -> dict:
    """
    Parse the model's JSON array into {job_id: score_dict}.

    Entries are only kept if they have a usable id and both fit_score and
    want_score. Anything else is dropped, so the caller can tell which jobs
    were genuinely scored and retry the rest. If valid_ids is given, ids not
    in that set (hallucinated by the model) are dropped too.
    """
    out = {}
    if not raw:
        return out
    match = re.search(r'\[.*\]', raw, re.DOTALL)
    if not match:
        return out
    try:
        items = json.loads(match.group())
    except (ValueError, TypeError):
        return out
    if not isinstance(items, list):
        return out
    for s in items:
        if not isinstance(s, dict):
            continue
        # The model sometimes returns id as a string ("999") instead of an int.
        try:
            jid = int(s["id"])
        except (KeyError, TypeError, ValueError):
            continue
        if valid_ids is not None and jid not in valid_ids:
            continue
        fit = _clamp_score(s.get("fit_score"))
        want = _clamp_score(s.get("want_score"))
        if fit is None or want is None:
            continue
        s = dict(s)
        s["fit_score"], s["want_score"] = fit, want
        out[jid] = s
    return out


def _job_line(j):
    """One job as a prompt line, with a description snippet when available."""
    base = f"[{j['id']}] {j['company']} | {j['title']} | {j.get('location') or 'Remote'}"
    if j.get("salary_raw"):
        base += f" | Salary: {j['salary_raw']}"
    else:
        base += " [NEEDS SALARY ESTIMATE]"
    desc = j.get("description") or ""
    if desc:
        # Include first 300 chars of description as context
        snippet = desc[:300].replace("\n", " ").strip()
        return f"{base}\n    Description: {snippet}"
    return base


def _score_chunk(role_type: str, chunk: list, verbose: bool,
                 provider: str = None, model: str = None, calls: list = None,
                 purpose: str = "scoring", run_id: str = None):
    """One LLM call for a chunk of jobs. Returns {job_id: score_dict},
    or None if the call itself failed (Ollama down, no API key, etc.).
    If `calls` is a list, the call's LLMResult is appended to it."""
    import llm
    prompt = _build_prompt(role_type, "\n".join(_job_line(j) for j in chunk))
    if provider is None:
        provider = llm.get_provider()
    if model is None and provider == "ollama":
        model = llm.setting("TPM_OLLAMA_MODEL", MODEL)
    res = llm.complete(prompt, provider, model, num_ctx=NUM_CTX, json_schema=SCORE_SCHEMA,
                       purpose=purpose, run_id=run_id)
    res.extra["n_jobs"] = len(chunk)
    if calls is not None:
        calls.append(res)
    if not res.ok:
        if verbose:
            print(f"  Scorer: {res.provider} error ({role_type}, {len(chunk)} jobs) — {res.error}")
        return None
    if res.extra.get("fell_back") and verbose:
        print(f"  Scorer: Claude failed ({res.extra.get('claude_error')}), used Ollama for this batch")
    parsed = parse_scores(res.text, valid_ids={j["id"] for j in chunk})
    res.extra["n_parsed"] = len(parsed)
    return parsed


def score_jobs(jobs: list, provider: str = None, model: str = None,
               verbose: bool = False, calls: list = None, purpose: str = "scoring") -> dict:
    """
    LLM scoring only, no database reads or writes. Returns {job_id: score_dict}
    with the model's raw fit/want scores (before the location cap).

    Scores TPM and PM jobs separately, each against its own role-appropriate
    profile/rules (see _ROLE_BLOCKS). Jobs with no role_type classification
    score against TPM (the app's original default) rather than being dropped.
    First pass in BATCH_SIZE chunks, then anything the model skipped is
    retried one job at a time.
    """
    import llm
    run_id = llm.new_run_id()   # groups this run's Claude calls in llm_usage.jsonl
    groups: dict[str, list] = {}
    for j in jobs:
        rt = j.get("role_type") or "TPM"
        groups.setdefault(rt, []).append(j)

    score_map = {}
    for role_type, group_jobs in groups.items():
        pending = group_jobs
        for attempt, size in enumerate([BATCH_SIZE] + [1] * MAX_RETRIES):
            if not pending:
                break
            calls_ok = 0
            for i in range(0, len(pending), size):
                chunk = pending[i:i + size]
                result = _score_chunk(role_type, chunk, verbose, provider, model, calls,
                                      purpose=purpose, run_id=run_id)
                if result is not None:
                    calls_ok += 1
                    score_map.update(result)
            if calls_ok == 0:
                break  # the LLM is unreachable; retrying one by one won't help
            pending = [j for j in pending if j["id"] not in score_map]
            if pending and verbose and attempt == 0:
                print(f"  Scorer: {len(pending)} {role_type} jobs missing from model output, retrying one at a time")
    return score_map


def get_db():
    con = sqlite3.connect(str(DB_PATH))
    con.row_factory = sqlite3.Row
    return con


def _rows_to_list(rows):
    return [dict(r) for r in rows]


def score_new_jobs(limit: int = 50, score_all: bool = False,
                   fetch_descriptions: bool = True, verbose: bool = True) -> list[dict]:
    """
    Score unscored new jobs, and re-score ones marked score_stale. Returns sorted digest list.

    Args:
        limit:              Max jobs to score per run (default 50)
        score_all:          If True, re-score already-scored jobs too
        fetch_descriptions: Pre-fetch job descriptions to improve scoring accuracy
        verbose:            Print progress to stdout
    """
    con = get_db()
    if score_all:
        query = "SELECT * FROM jobs WHERE status='new' AND {active} ORDER BY {agedate} DESC, found_date DESC LIMIT ?"
    else:
        # score_stale=1: the description changed (the company's own posting was
        # merged in, docs/specs/direct_apply.md R6). The old score stays until
        # the new one is saved.
        query = ("SELECT * FROM jobs WHERE status='new' AND (score IS NULL OR COALESCE(score_stale, 0) = 1) "
                 "AND {active} ORDER BY {agedate} DESC, found_date DESC LIMIT ?")

    # Archived jobs (untouched, not seen for ACTIVE_DAYS) are never scored.
    # See lifecycle.py and docs/specs/job_lifecycle.md (R5).
    from lifecycle import ensure_columns, tier_where
    ensure_columns(con)
    active_sql, active_params = tier_where(con, "active")
    from lifecycle import age_date_sql
    # Newest postings first, so fresh jobs get a Fit score inside the 48h window.
    query = query.replace("{active}", active_sql).replace("{agedate}", age_date_sql(con))
    jobs = _rows_to_list(con.execute(query, (*active_params, limit)).fetchall())
    con.close()

    if not jobs:
        if verbose:
            print("  Scorer: no unscored new jobs found.")
        return []

    # Pre-fetch descriptions for jobs that don't have one (improves scoring quality)
    # and heal missing salary from description text — benefits every source, not
    # just Amazon (see scraper.py:heal_missing_salary docstring for context).
    if fetch_descriptions:
        needs_desc = [j for j in jobs if not j.get("description")]
        needs_salary = [j for j in jobs if j.get("description") and not j.get("salary_raw")]
        if needs_desc and verbose:
            print(f"  Scorer: fetching descriptions for {len(needs_desc)} jobs first...")
        try:
            from describe import fetch_descriptions_for_jobs, heal_salary_from_descriptions
            if needs_desc:
                fetch_descriptions_for_jobs(limit=len(needs_desc), verbose=verbose,
                                            ids=[j["id"] for j in needs_desc])
            if needs_salary:
                heal_salary_from_descriptions(limit=len(needs_salary), verbose=verbose)
            if needs_desc or needs_salary:
                # Reload jobs from DB to pick up newly fetched descriptions/salary
                con = get_db()
                ids = tuple(j["id"] for j in jobs)
                placeholders = ",".join("?" * len(ids))
                jobs = _rows_to_list(con.execute(
                    f"SELECT * FROM jobs WHERE id IN ({placeholders})", ids
                ).fetchall())
                con.close()
        except Exception as e:
            if verbose:
                print(f"  Scorer: description/salary fetch skipped — {e}")

    if verbose:
        print(f"  Scorer: scoring {len(jobs)} jobs...")

    score_map = score_jobs(jobs, verbose=verbose)

    unscored = [j for j in jobs if j["id"] not in score_map]
    if unscored and verbose:
        print(f"  Scorer: {len(unscored)} jobs could not be scored this run. "
              f"They stay unscored and will be retried next run.")

    digest = []
    for j in jobs:
        s = score_map.get(j["id"])
        if s is None:
            # Never persist a placeholder score. Leaving score NULL means the
            # job is picked up again on the next run.
            continue
        fit_score  = s["fit_score"]
        want_score = s["want_score"]
        location   = j.get("location") or ""
        # Combine location + title for adjustment — catches embedded location in scraped titles
        loc_context = (location + " " + (j.get("title") or "")).lower()
        # Location only affects Want (can the candidate live with this location), never
        # Fit (can the candidate do this job) — see _ROLE_BLOCKS docstring above.
        adj_want, adj_note = _location_score_adjustment(want_score, loc_context)
        want_reason = s.get("want_reason", "")
        if adj_note:
            want_reason = want_reason.rstrip(".") + adj_note
        fit_reason = s.get("fit_reason", "")
        title_only = not (j.get("description") or "").strip()
        if title_only:
            fit_reason = fit_reason.rstrip(".") + " (scored from title only, no description)"
        # Composite score kept for backward-compat with existing sort/filter
        # code that predates the Fit/Want split (dashboard colVal(), etc).
        adj_score = min(fit_score, adj_want)

        # LLM-estimated salary — only applies when the job had none scraped.
        # Sanity-bound and order-check the same way common.parse_salary does —
        # a small local model can return per-thousand values (150 instead of
        # 150000) or a swapped min/max, which would otherwise land in the DB
        # unchecked and render as "~$0k-$0k (est.)" with no visible signal
        # that something went wrong.
        est_min = est_max = None
        if not j.get("salary_raw"):
            try:
                raw_min = int(s["est_salary_min"]) if s.get("est_salary_min") else None
                raw_max = int(s["est_salary_max"]) if s.get("est_salary_max") else None
                if raw_min and raw_min < 1000:  # model returned "150" meaning "150000"
                    raw_min *= 1000
                if raw_max and raw_max < 1000:
                    raw_max *= 1000
                if (raw_min and raw_max and 30000 <= raw_min <= 800000
                        and 30000 <= raw_max <= 800000 and raw_min <= raw_max):
                    est_min, est_max = raw_min, raw_max
            except (TypeError, ValueError):
                est_min = est_max = None

        digest.append({
            "id":         j["id"],
            "company":    j["company"],
            "title":      j["title"],
            "location":   location,
            "url":        j.get("url") or "",
            "score":      adj_score,
            "fit_score":  fit_score,
            "fit_reason": fit_reason,
            "want_score": adj_want,
            "want_reason": want_reason,
            "reason":     f"Fit: {fit_reason} | Want: {want_reason}",
            "flag":       s.get("flag", ""),
            "title_only": title_only,
            "role_type":  j.get("role_type") or "TPM",
            "salary_raw": j.get("salary_raw") or "",
            "est_salary_min": est_min,
            "est_salary_max": est_max,
        })

    digest.sort(key=lambda x: x["score"], reverse=True)

    # Persist scores (and any LLM salary estimates) to DB
    con = get_db()
    for item in digest:
        if item["est_salary_min"] and item["est_salary_max"]:
            con.execute(
                "UPDATE jobs SET score=?, fit_score=?, want_score=?, salary_min=?, salary_max=?, "
                "salary_raw=?, salary_estimated=1, score_stale=0 WHERE id=?",
                (item["score"], item["fit_score"], item["want_score"],
                 item["est_salary_min"], item["est_salary_max"],
                 f"~${item['est_salary_min']//1000}k-${item['est_salary_max']//1000}k (est.)",
                 item["id"])
            )
        else:
            con.execute("UPDATE jobs SET score=?, fit_score=?, want_score=?, score_stale=0 WHERE id=?",
                        (item["score"], item["fit_score"], item["want_score"], item["id"]))
    con.commit()
    con.close()

    if not digest:
        # Don't overwrite today's digest with an empty list when the LLM is down.
        return digest

    # Save digest JSON
    DIGEST_DIR.mkdir(exist_ok=True)
    date_str = datetime.now().strftime("%Y-%m-%d")
    digest_path = DIGEST_DIR / f"digest_{date_str}.json"
    digest_path.write_text(json.dumps(digest, indent=2))

    strong = [d for d in digest if d["score"] >= 8]
    if verbose:
        print(f"  Scorer: {len(digest)} scored -- {len(strong)} strong matches (score >= 8)")
        if strong:
            print("  Top picks:")
            for d in strong[:5]:
                print(f"    [{d['score']}] {d['company']} — {d['title']} ({d['location'] or 'Remote'})")

    return digest


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Score unscored jobs in jobs.db")
    parser.add_argument("--limit", type=int, default=50, help="Max jobs to score")
    parser.add_argument("--all",   action="store_true", help="Re-score already-scored jobs too")
    args = parser.parse_args()
    score_new_jobs(limit=args.limit, score_all=args.all)
