"""
deep_eval.py — On-demand, career-ops-style deep job evaluation
=================================================================
A single, much richer LLM pass for ONE job at a time, triggered by the
user via a button — never run in bulk or across the full corpus (that's
what scorer.py's fast batched Fit/Want scoring is for).

Sections produced, inspired by career-ops' modes/oferta.md A-H evaluation
blocks but scoped to what the candidate actually wants tracked:
  - role_summary:   plain 1-2 sentence read of the role
  - cv_match:       must-have/nice-to-have weighted keyword match against
                     the resume (upgrade over ats_check.py's flat matching)
  - level_fit:      seniority assessment (under/match/stretch/over)
  - comp:           LLM salary estimate, anchored to real market_agent.py
                     comp data for similar roles rather than guessing cold
  - legitimacy:     ghost-job / recruiter-mill / scam risk signals
  - work_auth_flag: visa/clearance/citizenship blockers in the posting
  - personalization: one concrete talking-point angle for this posting

No Flask dependency — pure functions, importable standalone or from server.py.

Uses the Claude API (not local Ollama) — this call is on-demand/one-job-at-a-
time by design, never bulk, so the per-call cost is negligible while the
quality/instruction-following gain over a small local model is real. Bulk
scoring (scorer.py) and keyword extraction (ats_check.py) stay on Ollama,
where free/local matters because they run across hundreds of jobs.
Requires ANTHROPIC_API_KEY in C:\\TPM\\.env or the environment.
"""
import json
import os
import re
import time
from pathlib import Path

import llm

# One job per click, so a stronger model is affordable here (about 1-3 cents a
# run). Override with TPM_CLAUDE_DEEP_MODEL in .env.
CLAUDE_MODEL = llm.setting("TPM_CLAUDE_DEEP_MODEL", llm.DEFAULT_DEEP_MODEL)


def _load_api_key() -> str:
    return llm.load_api_key()

_DEEP_EVAL_PROMPT = """You are a career strategist doing a DEEP, single-job evaluation for the \
candidate — not a quick triage score, a thorough one-job read. Be specific and evidence-based, \
citing actual phrases from the job posting and resume where you can.

CANDIDATE'S RESUME:
{resume_text}

MARKET COMP CONTEXT (real salary data from similar roles already in the candidate's database, use this \
to anchor your estimate rather than guessing cold — do not just repeat these numbers, use them \
as a sanity check):
{comp_context}

JOB POSTING — {company} | {title} | {location}
{job_description}

Respond with ONLY this exact JSON structure, no other text:
{{
  "role_summary": "1-2 sentence plain read of what this role actually is",
  "cv_match": {{
    "must_have": [{{"term": "short phrase", "present": true|false, "evidence": "if present: short quote from resume. if absent: one sentence on what the resume is missing, never blank"}}],
    "nice_to_have": [{{"term": "short phrase", "present": true|false, "evidence": "if present: short quote from resume. if absent: one sentence on what the resume is missing, never blank"}}],
    "weighted_score": 0-100
  }},
  "level_fit": {{"assessment": "one sentence", "verdict": "under|match|stretch|over"}},
  "comp": {{"llm_estimate_min": 000000, "llm_estimate_max": 000000, "notes": "one sentence, reference the market context above"}},
  "legitimacy": {{"risk": "low|medium|high", "signals": ["short signal", "..."]}},
  "work_auth_flag": {{"blocker": true|false, "detail": "one sentence, or empty string if no blocker"}},
  "personalization": {{"angle": "one concrete talking point tying the candidate's real background to this specific posting"}}
}}

Rules:
- must_have: list 5-8 REQUIRED qualifications from the posting (skills, years of experience, \
domain knowledge, tools). Weight these heavily in weighted_score — each present must-have is \
worth roughly 3x a present nice-to-have.
- nice_to_have: list 3-5 preferred-but-not-required qualifications.
- evidence is REQUIRED on every item, present or not. Never leave it blank and never write just \
"not found" — if present=false, say specifically what's missing or why the resume doesn't \
support this term (e.g. "resume shows stakeholder management but not this specific tool/domain"), \
so a false verdict is always checkable, not just an unexplained miss.
- weighted_score: must_have coverage should dominate; a resume missing most must-haves should \
score well under 50 even with strong nice-to-have coverage.
- legitimacy signals to look for: vague/generic description, no real compensation info, \
suspiciously broad location ("Remote - Anywhere" for a role that should be scoped), posting \
age/repost patterns you can infer from the text, generic "fast-paced environment" boilerplate \
with no specifics, third-party recruiter/staffing-agency language.
- work_auth_flag: only set blocker=true if the posting explicitly requires a status the candidate likely \
doesn't have (e.g. active government security clearance, no visa sponsorship AND foreign-national \
language, US citizenship required for ITAR/defense work). Do not flag ordinary "must be authorized \
to work in the US" boilerplate — assume the candidate is authorized to work in the US.
- comp: only estimate if the posting has no clear salary already stated in the description; if a \
real salary range IS visible in the description, mirror those numbers instead of inventing new ones."""


def _sanity_bound_salary(raw_min, raw_max):
    """Same sanity-bounding pattern as scorer.py:345-358 — a local model can
    return per-thousand values (150 instead of 150000) or a swapped min/max."""
    try:
        raw_min = int(raw_min) if raw_min else None
        raw_max = int(raw_max) if raw_max else None
    except (TypeError, ValueError):
        return None, None
    if raw_min and raw_min < 1000:
        raw_min *= 1000
    if raw_max and raw_max < 1000:
        raw_max *= 1000
    if (raw_min and raw_max and 30000 <= raw_min <= 800000
            and 30000 <= raw_max <= 800000 and raw_min <= raw_max):
        return raw_min, raw_max
    return None, None


def _format_comp_context(comp: dict) -> str:
    if not comp or comp.get("note"):
        return "No comparable salary data on file yet for this role type."
    return (
        f"Across {comp.get('jobs_with_salary', 0)} similar roles with known salary: "
        f"avg range ${comp.get('avg_min', 0):,}-${comp.get('avg_max', 0):,}, "
        f"median top-of-range ${comp.get('median_max', 0):,}."
    )


def run_deep_eval(job: dict, resume_text: str, comp_context: dict, model: str = CLAUDE_MODEL) -> dict:
    """
    One LLM call producing the full deep-evaluation JSON for a single job.
    Raises on unparseable LLM output, or a missing API key — caller
    (server.py) is responsible for surfacing that as an SSE error event.
    """
    import anthropic

    api_key = _load_api_key()
    if not api_key:
        raise RuntimeError(
            "ANTHROPIC_API_KEY not set — add it to C:\\TPM\\.env (ANTHROPIC_API_KEY=sk-ant-...) "
            "to use Deep Evaluation."
        )

    prompt = _DEEP_EVAL_PROMPT.format(
        resume_text=resume_text[:4000],
        comp_context=_format_comp_context(comp_context),
        company=job.get("company") or "",
        title=job.get("title") or "",
        location=job.get("location") or "Remote",
        job_description=(job.get("description") or "")[:4000],
    )
    client = anthropic.Anthropic(api_key=api_key)
    # max_tokens covers thinking as well as the answer on current models, so
    # leave room; effort "medium" keeps a single eval to a few seconds.
    t0 = time.perf_counter()
    try:
        resp = client.messages.create(
            model=model,
            max_tokens=16000,
            output_config={"effort": "medium"},
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as e:
        llm.log_usage(llm.LLMResult(provider="claude", model=model, ok=False,
                                    error=type(e).__name__, seconds=time.perf_counter() - t0),
                      "deep_eval")
        raise
    u = resp.usage
    in_tok = (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) \
        + (getattr(u, "cache_creation_input_tokens", 0) or 0)
    out_tok = u.output_tokens or 0
    llm.log_usage(llm.LLMResult(provider="claude", model=model, ok=resp.stop_reason != "refusal",
                                input_tokens=in_tok, output_tokens=out_tok,
                                cost_usd=llm.cost_usd(model, in_tok, out_tok),
                                seconds=time.perf_counter() - t0),
                  "deep_eval")
    if resp.stop_reason == "refusal":
        raise ValueError("Deep eval: Claude declined this request")
    raw = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()

    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        raise ValueError("Deep eval: LLM did not return parseable JSON")
    result = json.loads(match.group())

    comp = result.get("comp") or {}
    est_min, est_max = _sanity_bound_salary(comp.get("llm_estimate_min"), comp.get("llm_estimate_max"))
    comp["llm_estimate_min"] = est_min
    comp["llm_estimate_max"] = est_max
    result["comp"] = comp

    cv_match = result.get("cv_match") or {}
    try:
        cv_match["weighted_score"] = max(0, min(100, int(cv_match.get("weighted_score", 0))))
    except (TypeError, ValueError):
        cv_match["weighted_score"] = 0
    result["cv_match"] = cv_match

    return result
