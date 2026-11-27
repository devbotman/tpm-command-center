"""Turn a scraped job description into a short, readable summary.

Scraped descriptions are often one long string: page navigation, sign-in
prompts, cookie banners and the company's "about us" section mixed in with the
actual role. This module:

1. clean_description(): strips HTML and boilerplate, and drops repeated sentences.
2. build_prompt() / parse_summary(): asks the local LLM for the core of the job
   as strict JSON, then validates it.
3. summarize_job(): the two steps together, given any chat function.

The result is cached in jobs.jd_summary (JSON) by server.py, so each job is
summarized once. Tests: tests/test_jd_summary.py (JD-xx in qa/test_cases.md).
"""
import html
import json
import re

# Phrases that only appear in page chrome, never in the job itself.
BOILERPLATE = [
    r"skip to main content", r"sign in", r"sign up", r"log in", r"join now", r"apply now",
    r"show more", r"show less", r"see who .{0,40} has hired", r"user agreement",
    r"privacy policy", r"cookie policy", r"cookies?", r"forgot password", r"email or phone",
    r"save job", r"report this job", r"clear text", r"talent community", r"page is loaded",
    r"search for jobs", r"\d+ applicants", r"be among the first", r"similar jobs",
    r"people also viewed", r"get notified", r"set alert", r"equal opportunity employer",
    r"reasonable accommodation", r"e-verify", r"by clicking", r"expand search",
    r"when expanded", r"report this job", r"use ai to assess", r"am i a good fit",
    r"join to apply", r"to find your next job", r"ai-powered advice", r"job requisition id",
    r"time type", r"posted on", r"search options",
]
_BOILER_RE = re.compile("|".join(BOILERPLATE), re.I)
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9•\-])|\s*[•·▪●]\s*|\n+")

MAX_PROMPT_CHARS = 6000


def clean_description(text: str) -> str:
    """Plain text with page chrome removed, one sentence or bullet per line."""
    if not text:
        return ""
    t = re.sub(r"<\s*br\s*/?>|</p>|</li>|<li[^>]*>", "\n", text, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = html.unescape(t).replace(" ", " ")
    out, seen = [], set()
    for piece in _SENT_SPLIT.split(t):
        s = re.sub(r"\s+", " ", piece).strip(" -–—|")
        if len(s) < 25:
            continue  # nav labels, button text, fragments
        hits = list(_BOILER_RE.finditer(s))
        if hits:
            # Page chrome glued onto real text: keep what follows the last match.
            tail = s[hits[-1].end():].strip(" -–—|:")
            tail = re.sub(r"^(?:[A-Z][\w-]*\s+){0,12}?(?=(?:As|In|You|We|The|This|Our|Join)\b)", "", tail)
            if len(tail) < 60:
                continue
            s = tail
        key = re.sub(r"\W+", "", s.lower())[:120]
        if key in seen:
            continue  # companies often paste their blurb twice
        seen.add(key)
        out.append(s)
    return "\n".join(out)


def build_prompt(title: str, company: str, cleaned: str) -> str:
    return f"""You are reading a job posting for: {title} at {company}.
Pull out only the core of the job. Ignore company marketing, benefits boilerplate and legal text.

Return ONLY a JSON object with exactly these keys:
{{
  "summary": "1-2 plain sentences: what this person will own and why it matters",
  "responsibilities": ["up to 5 short bullets, each under 15 words"],
  "must_haves": ["up to 5 required qualifications, each under 15 words"],
  "nice_to_haves": ["up to 3 preferred qualifications"],
  "experience": "years of experience required, e.g. '8+ years', or ''",
  "pay": "salary range if stated, e.g. '$180k-$230k', or ''"
}}
Use only facts in the posting. Use "" or [] when the posting doesn't say.

POSTING:
{cleaned[:MAX_PROMPT_CHARS]}"""


LIST_KEYS = {"responsibilities": 5, "must_haves": 5, "nice_to_haves": 3}
TEXT_KEYS = ("summary", "experience", "pay")


def parse_summary(raw: str):
    """Validated summary dict, or None if the model gave nothing usable."""
    if not raw:
        return None
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    out = {}
    for k in TEXT_KEYS:
        v = data.get(k, "")
        out[k] = re.sub(r"\s+", " ", v).strip() if isinstance(v, str) else ""
    for k, cap in LIST_KEYS.items():
        v = data.get(k, [])
        if isinstance(v, str):
            v = [v]
        items = [re.sub(r"\s+", " ", x).strip(" -•") for x in v if isinstance(x, str)] if isinstance(v, list) else []
        out[k] = [x for x in items if x][:cap]
    if not out["summary"] and not out["responsibilities"] and not out["must_haves"]:
        return None
    return out


def summarize_job(job: dict, chat_fn):
    """chat_fn(prompt) -> raw model text. Returns a summary dict or None."""
    cleaned = clean_description(job.get("description") or "")
    if len(cleaned) < 120:
        return None  # not enough real text to summarize; caller shows "no description"
    raw = chat_fn(build_prompt(job.get("title") or "", job.get("company") or "", cleaned))
    return parse_summary(raw)
