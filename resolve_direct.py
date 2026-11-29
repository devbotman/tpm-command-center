"""
resolve_direct.py — Apply direct: match board jobs to the company's own posting
================================================================================
Spec: docs/specs/direct_apply.md (approved 2026-11-28, v3).

For jobs found on LinkedIn, BuiltIn and other aggregators, find the same
posting on the company's own careers site, verify it, and link it:
`direct_url` / `direct_source`, with the company's details merged in and the
board's versions kept alongside (one merged profile, both versions kept).

R1  Where to look, in order (stop at the first verified hit):
      * the company's own ATS, searched by title: Greenhouse, Lever and Ashby
        (a slug known from custom_targets.json, then slugs guessed from the
        company name), plus Workday, SmartRecruiters and the company's careers
        page when the company is in custom_targets.json;
      * a company that isn't known yet gets its careers page looked up once
        per run (from the board's company page or the company's domain), and
        what's found is saved to custom_targets.json (on --apply) so later
        jobs from that company resolve instantly.
    No match: `direct_checked` = today; retried after DIRECT_RETRY_DAYS. A site
    that fails DIRECT_FAIL_CAP times in a row is paused until the next run (the
    jobs it would have checked stay unchecked, like describe.fetch_posted_dates).
R2  Verify before linking: `_title_matches`, the company maps to the board
    (custom_targets / `_known_slug`, or the guessed slug plus the board's own
    company name where the ATS gives one), and the posting is live. Anything
    unverified is discarded, including an older `direct_url` with no
    `direct_source` that no longer verifies (on untouched rows only: a touched
    row's existing link is never cleared).
R3  Merge: untouched rows take description, salary, location and work type
    from the company posting (board versions kept in board_description,
    board_salary_raw, board_posted_date); the company's posting date is used
    unless it would move the job to another tier. Touched (Kept) rows only get
    direct_url and direct_source.
R4  The company posting is already its own row: merge_company_rows() merges or
    links the two (dry run by default, backs up jobs.db before applying).
R6  An untouched row whose description changed gets score_stale=1.

All network access goes through _fetch() (one function, easy to monkeypatch).

Example that motivated the first version: LinkedIn surfaced "Staff/Sr Staff
Technical Program Manager, Hardware Systems @ Lightmatter" with no salary. The
same role lives at https://job-boards.greenhouse.io/lightmatter/jobs/5378723008
with a stated salary. greenhouse.io/{company-name-lowercase} is directly
guessable for most companies — no search engine needed.

NOTE on approach: an earlier version of this tried Googling "{company}
{title}" via headless Playwright (mirroring how a person would do it
manually) but Google served a hard reCAPTCHA to the automated browser on the
very first request in this environment, and Bing's `site:` operator didn't
reliably restrict results either — search-engine scraping is too fragile to
run unattended at pipeline scale. Direct ATS API calls (no search engine
involved) are fast and don't get CAPTCHA'd; they just need accurate title
matching, which is what actually broke the first version (see below).

Usage:
    python resolve_direct.py                 # dry run: what would be linked or merged
    python resolve_direct.py --apply         # link, then merge (backs up jobs.db first)
    python resolve_direct.py --limit 100 --source linkedin
    python resolve_direct.py --merge-only    # R4 only (dry run unless --apply)
"""
import html
import json
import re
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from common import parse_salary

DB_PATH = Path(__file__).parent / "jobs.db"
TARGETS_FILE = Path(__file__).parent / "custom_targets.json"

try:
    from profile import DIRECT_RETRY_DAYS, DIRECT_FAIL_CAP
except Exception:  # no profile.yml, or an older profile.py
    DIRECT_RETRY_DAYS, DIRECT_FAIL_CAP = 7, 3

KEEP_MERGE_BACKUPS = 5
MAX_DESC_CHARS = 4000   # same cap as describe.MAX_CHARS

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

# Sources that are job boards / aggregators (a copy of someone else's posting),
# matched as substrings of jobs.source. Company ATS sources (custom:*,
# greenhouse_api, amazon.jobs, ...) are the company's own posting already.
BOARD_MARKERS = (
    "linkedin", "builtin", "indeed", "glassdoor", "dice", "wellfound", "remoteok",
    "ziprecruiter", "simplyhired", "monster", "google jobs", "hn_hiring", "yc_hiring",
)
# Hosts that are boards, social sites or the ATS vendors themselves: never a
# company's own website.
_NOT_COMPANY_HOSTS = (
    "linkedin.com", "builtin.com", "builtinboston.com", "indeed.com", "glassdoor.com",
    "dice.com", "wellfound.com", "angel.co", "ziprecruiter.com", "google.com",
    "facebook.com", "twitter.com", "x.com", "instagram.com", "youtube.com",
    "crunchbase.com", "github.com", "licdn.com", "bit.ly",
)
_ATS_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com",
              "smartrecruiters.com")


def is_board_source(source: str) -> bool:
    """True for jobs scraped from a job board / aggregator (spec R1)."""
    s = (source or "").lower()
    if s.startswith("custom:") or "verified:" in s:
        return False
    return any(m in s for m in BOARD_MARKERS)


def _board_sql(sources=None) -> tuple[str, list]:
    markers = [m.lower() for m in (sources or BOARD_MARKERS)]
    frag = " OR ".join("LOWER(COALESCE(source,'')) LIKE ?" for _ in markers)
    return (f"(({frag}) AND LOWER(COALESCE(source,'')) NOT LIKE 'custom:%' "
            f"AND LOWER(COALESCE(source,'')) NOT LIKE '%verified:%')",
            [f"%{m}%" for m in markers])


# Core role phrases — at least one must appear in BOTH titles for a match to
# count. This is the fix for the false positive that shipped first: naive
# word-overlap matched "Hardware Systems Technical Lead" against "Staff/Sr
# Staff Technical Program Manager, Hardware Systems" because both share
# "hardware"/"systems"/"technical" once level words are stripped — but they're
# different roles. Requiring a shared core phrase (not just word overlap)
# rules that out: "technical lead" contains no "program manager"/"product
# manager", so it correctly fails to match a TPM/PM posting.
_CORE_PHRASES = [
    "technical program manager", "technical project manager", "program manager",
    "project manager", "product manager", "engineering program manager",
    "technical product manager",
]


def _normalize(title: str) -> str:
    t = title.lower()
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


TITLE_JACCARD_MIN = 0.8

# Level and qualifier words: two titles that differ in any of these are
# different jobs ("Technical Project Manager, VP" is not "... Senior ...").
_LEVEL_WORDS = {"senior", "staff", "principal", "director", "lead", "vp", "svp", "evp", "avp",
                "associate", "junior", "head", "chief", "distinguished", "executive", "intern",
                "entry", "mid", "i", "ii", "iii", "iv", "v", "officer", "fellow"}
_LEVEL_CANON = [
    (re.compile(r"\bsr\b"), "senior"), (re.compile(r"\bsnr\b"), "senior"),
    (re.compile(r"\bjr\b"), "junior"),
    (re.compile(r"\bsenior vice president\b"), "svp"),
    (re.compile(r"\bexecutive vice president\b"), "evp"),
    (re.compile(r"\bassistant vice president\b"), "avp"),
    (re.compile(r"\bvice president\b"), "vp"),
    (re.compile(r"\b1\b"), "i"), (re.compile(r"\b2\b"), "ii"),
    (re.compile(r"\b3\b"), "iii"), (re.compile(r"\b4\b"), "iv"),
]


def _canon_title(title: str) -> str:
    """_normalize plus one spelling per level word (Sr = Senior, Vice
    President = VP, 2 = II), for comparing titles."""
    t = _normalize(title or "")
    for pat, canon in _LEVEL_CANON:
        t = pat.sub(canon, t)
    return re.sub(r"\s+", " ", t).strip()


def _title_score(want: str, candidate: str) -> tuple:
    """(exact, Jaccard) of two titles' canonical words: higher is a closer match."""
    w, c = _canon_title(want), _canon_title(candidate)
    ws, cs = set(w.split()), set(c.split())
    return (w == c and bool(w), len(ws & cs) / len(ws | cs) if (ws | cs) else 0.0)


def _title_matches(want: str, candidate: str) -> bool:
    """
    True only if both titles share a core role phrase AND have meaningful
    overall word overlap (Jaccard similarity, not just overlap/min-length).

    Two bugs found in earlier versions, both from the same root cause (too
    permissive a similarity measure):
      1. Word overlap / min(len) let "Hardware Systems Technical Lead" match
         "Staff/Sr Staff Technical Program Manager, Hardware Systems" — fixed
         by requiring a shared core role phrase first.
      2. That core-phrase gate alone was still too loose: "Partner Program
         Manager" and "Senior Technical Program Manager" both contain the
         literal phrase "program manager", so the gate passed, and overlap/min
         length (2 shared words / 3-word min = 0.67) cleared the old 0.5
         threshold. Jaccard similarity (shared / union) penalizes this
         correctly: 2 shared / 8 union words = 0.25, well below threshold —
         while a real match like "Staff Technical Program Manager, Hardware
         Systems" against the same target scores 6/7 = 0.86.
      3. Caught in peer review: Jaccard over the WHOLE title still passed two
         different team-scoped roles at the same level, e.g. "Technical
         Program Manager, Payments" vs "Technical Program Manager, Search" —
         the shared "technical program manager" prefix dominates the word set
         so the team-specific suffix barely moves the score. Fixed by
         separately requiring the comma-qualifier (the part identifying WHICH
         team/product) to share at least one word when both titles have one —
         "payments" vs "search" share nothing and correctly fail, while
         "Hardware Systems" vs "Hardware Systems" (or any real overlap) passes.
      4. Spot check 2026-11-28 (spec DA-17): Jaccard 0.5 was still too loose
         for linking. Now an exact normalized title always matches; anything
         else needs the same core phrase, the SAME level/qualifier words
         (Senior, Staff, Principal, VP, II, ...; "Sr" = "Senior") and
         Jaccard >= TITLE_JACCARD_MIN (0.8).
    """
    w_norm, c_norm = _canon_title(want), _canon_title(candidate)
    if not w_norm or not c_norm:
        return False
    if w_norm == c_norm:
        return True
    shared_core = [p for p in _CORE_PHRASES if p in w_norm and p in c_norm]
    if not shared_core:
        return False
    w_words, c_words = set(w_norm.split()), set(c_norm.split())
    if (w_words & _LEVEL_WORDS) != (c_words & _LEVEL_WORDS):
        return False
    jaccard = len(w_words & c_words) / len(w_words | c_words)
    if jaccard < TITLE_JACCARD_MIN:
        return False

    # Qualifier check: if both titles have a comma-separated team/product
    # suffix, they must share at least one word — otherwise two same-level
    # roles on different teams (e.g. "..., Payments" vs "..., Search") match.
    w_parts, c_parts = want.split(",", 1), candidate.split(",", 1)
    if len(w_parts) > 1 and len(c_parts) > 1:
        w_qual = set(_normalize(w_parts[1]).split())
        c_qual = set(_normalize(c_parts[1]).split())
        if w_qual and c_qual and not (w_qual & c_qual):
            return False
    elif len(w_parts) > 1 or len(c_parts) > 1:
        # Only one title names a team ("..., Battlespace" vs a plain "Senior
        # Technical Program Manager"): the team words must be in the other
        # title too, or they're different jobs (spot check 2026-11-28).
        qual, other = (w_parts[1], c_norm) if len(w_parts) > 1 else (c_parts[1], w_norm)
        q_words = set(_canon_title(qual).split()) - _LEVEL_WORDS
        if q_words - set(other.split()):
            return False

    return True


def _slug_candidates(company: str) -> list[str]:
    """Guess likely ATS board slugs from a company name, most-likely first."""
    base = company.lower().strip()
    base = re.sub(r"\b(inc|corp|corporation|co|ltd|llc|plc)\b\.?", "", base).strip()
    no_space = re.sub(r"[^a-z0-9]+", "", base)
    hyphenated = re.sub(r"[^a-z0-9]+", "-", base).strip("-")
    seen, out = set(), []
    for c in (no_space, hyphenated):
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def _known_slug(company: str) -> tuple | None:
    """Check custom_targets.json for an already-known Greenhouse/Lever/Ashby slug."""
    try:
        targets = json.loads(TARGETS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    company_lower = company.lower()
    for t in targets.values():
        if t.get("name", "").lower() != company_lower:
            continue
        platform = t.get("platform")
        cfg = t.get("platform_cfg") or {}
        url = t.get("career_url") or ""
        if platform == "greenhouse":
            slug = cfg.get("board_id") or url.rstrip("/").split("/")[-1]
            if slug:
                return ("greenhouse", slug)
        elif platform == "lever" and "jobs.lever.co" in url:
            return ("lever", url.rstrip("/").split("/")[-1])
        elif platform == "ashby" and "ashbyhq.com" in url:
            return ("ashby", url.rstrip("/").split("/")[-1])
    return None




def _ranked_matches(want: str, items, get_title) -> list:
    """Items whose title passes _title_matches, best first: an exact normalized
    title, then the highest Jaccard score (list order breaks ties)."""
    scored = []
    for i, item in enumerate(items or []):
        cand = get_title(item) or ""
        if not _title_matches(want, cand):
            continue
        exact, jac = _title_score(want, cand)
        scored.append((exact, jac, -i, item))
    scored.sort(key=lambda t: t[:3], reverse=True)
    return [t[3] for t in scored]


# ── Company names, targets ───────────────────────────────────────────────────

_SUFFIX_WORDS = {"inc", "corp", "corporation", "co", "ltd", "llc", "plc", "the", "company",
                 "technologies", "technology", "labs", "group", "holdings", "hq"}


def _company_tokens(name: str) -> list[str]:
    t = re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower().replace("&", " and "))
    return [w for w in t.split() if w not in _SUFFIX_WORDS]


def _same_company(a: str, b: str) -> bool:
    """Same company name: equal after dropping case, punctuation and suffixes
    (Inc, LLC, Corp, Technologies, Labs, ...). "Meta" never matches "Meta
    Materials"; a different spelling needs a custom_targets.json mapping
    (_known_slug / _known_target), which callers check separately."""
    ta, tb = _company_tokens(a), _company_tokens(b)
    return bool(ta and tb) and "".join(ta) == "".join(tb)


def _companies_map(a: str, b: str) -> bool:
    """_same_company, or both names map to the same custom_targets.json entry."""
    if _same_company(a, b):
        return True
    ta, tb = _known_target(a), _known_target(b)
    return ta is not None and ta is tb


def _ref_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _ref_matches_company(ref: str, company: str) -> bool:
    """An ATS slug/tenant or a domain label names this company: it contains the
    normalized name ("andurilindustries", "caredxinc" for CareDx), or it is the
    name's first word(s) and at least 4 letters ("komodo" for Komodo Health)."""
    r = _ref_key(ref)
    toks = _company_tokens(company)
    key = "".join(toks)
    if not r or not key:
        return False
    if key in r:
        return True
    return len(r) >= 4 and any("".join(toks[:k]) == r for k in range(1, len(toks)))


def _url_ref(url: str) -> str:
    """What names the company in a URL: the board slug (Greenhouse, Lever,
    Ashby, SmartRecruiters), the Workday tenant, or the site's domain label."""
    plat = _platform_of(url)
    if plat and plat[0] != "workday":
        return plat[1]
    host = urlparse(url or "").netloc.lower().split(":")[0]
    if plat:    # Workday: <tenant>.wd5.myworkdayjobs.com
        return host.split(".")[0]
    return _registrable(host).split(".")[0]


def _url_matches_company(url: str, company: str) -> bool:
    """Spec R2 company check for a URL found on the web (not one that
    custom_targets.json maps to the company): its slug, tenant or domain must
    name the company. Rejects e.g. a CyrusOne Workday site for Docker."""
    return _ref_matches_company(_url_ref(url), company)


_BARE_SUFFIXES = {"inc", "llc", "corp", "corporation", "ltd", "co", "plc", "company", "the",
                  "group", "holdings", "lp", "llp", "gmbh", "sa", "ag"}
_LEGAL_SUFFIX = re.compile(r"[\s,]+(?:inc|llc|l\.l\.c|corp|corporation|ltd|co|plc|lp|llp)\.?$", re.I)
_SQUASHED_DOMAIN = re.compile(r"^(?:with)?([a-z0-9]+?)(?:hq)?(?:com|io|ai|co|net|org)$")


def clean_company_name(company: str) -> str:
    """The company's name as a careers target is named: the board's company
    field without a domain the board squashed onto it ("Clutch Withclutchcom",
    "Summit Summithqcom") or a trailing legal suffix ("Docker, Inc")."""
    words = re.sub(r"\s+", " ", (company or "").strip()).split(" ")
    if len(words) >= 2:
        m = _SQUASHED_DOMAIN.match(words[-1].lower())
        first = _ref_key(words[0])
        if m and first and m.group(1).startswith(first):
            words = words[:-1]
    name = " ".join(words).strip()
    prev = None
    while prev != name:
        prev, name = name, _LEGAL_SUFFIX.sub("", name).strip(" ,")
    return name


def valid_target_name(name: str) -> bool:
    """Never save a careers target named "", "Inc", "AB", ..."""
    n = (name or "").strip().strip(".,").lower()
    return len(n) >= 3 and n not in _BARE_SUFFIXES


def _load_targets() -> dict:
    """custom_targets.json, or {} when it's missing or unreadable."""
    try:
        data = json.loads(Path(TARGETS_FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _known_target(company: str) -> dict | None:
    """The custom_targets.json entry for this company (any platform), or None.
    Includes careers pages found earlier in this run (saved on --apply)."""
    targets = {**_load_targets(), **{f"_run_{k}": v for k, v in _RUN.new_targets.items()}}
    low = (company or "").lower().strip()
    for t in targets.values():
        if isinstance(t, dict) and (t.get("name") or "").lower().strip() == low:
            return t
    key = "".join(_company_tokens(company))
    for t in targets.values():
        if isinstance(t, dict) and key and "".join(_company_tokens(t.get("name") or "")) == key:
            return t
    return None


def save_new_targets(new_targets: dict, verbose: bool = True) -> int:
    """Add careers pages found by the resolver to custom_targets.json. Existing
    entries are never changed. Creates the file when it's missing."""
    if not new_targets:
        return 0
    targets = _load_targets()
    added = 0
    for t in new_targets.values():
        t = {**t, "name": clean_company_name(t.get("name") or "")}
        if not valid_target_name(t["name"]) or _known_target_in(targets, t["name"]):
            continue
        url = t.get("career_url") or ""
        if not (_platform_of(url) or _is_company_host(url)):
            continue    # a board (BuiltIn on any domain, LinkedIn, ...) is never a company target
        key = t["name"].lower().replace(" ", "_")
        if key in targets:
            continue
        targets[key] = {
            "name": t["name"], "added": date.today().isoformat(),
            "career_url": t["career_url"], "platform": t["platform"],
            # custom_targets.scrape_all_custom fills platform_cfg from career_url.
            "platform_cfg": None, "last_scraped": None, "job_count": 0,
            "added_by": "resolve_direct",
        }
        added += 1
    if added:
        path = Path(TARGETS_FILE)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(targets, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        if verbose:
            print(f"  Resolve: saved {added} new careers page(s) to {path.name}")
    return added


def _known_target_in(targets: dict, name: str) -> bool:
    low = name.lower().strip()
    return any(isinstance(t, dict) and (t.get("name") or "").lower().strip() == low
               for t in targets.values())


# ── Network (the module's only network call is _fetch) ──────────────────────

class _RunState:
    """Per-run state: failures per site (fail cap), lookups done, targets found."""

    def __init__(self, fail_cap: int | None = None):
        self.fail_cap = int(fail_cap or DIRECT_FAIL_CAP)
        self.fails: dict[str, int] = {}
        self.paused: set[str] = set()
        self.incomplete = False      # a request in the current lookup failed or was skipped
        self.board_url = ""          # board page of the job being resolved
        self.lookups: dict[str, dict | None] = {}
        self.new_targets: dict[str, dict] = {}


_RUN = _RunState()


def _fetch(url: str, method: str = "GET", params=None, json_body=None,
           headers=None, session=None, timeout: int = 10) -> tuple[int, str, str]:
    """The one network call in this module: (status, body, final_url).
    status is 0 when the request didn't complete. Tests monkeypatch this."""
    try:
        r = (session or requests).request(
            method, url, params=params, json=json_body,
            headers={**HEADERS, **(headers or {})}, timeout=timeout, allow_redirects=True)
        return r.status_code, r.text or "", r.url or url
    except Exception:
        return 0, "", url


def _is_block(body: str) -> bool:
    try:
        from describe import is_block_page
        return is_block_page(body)
    except Exception:
        return False


def _get(url: str, **kw) -> tuple[int, str, str] | None:
    """_fetch with the per-site failure cap (same idea as describe.fetch_posted_dates).
    A request that fails, is rate-limited (429/403/5xx) or gets a bot-check page
    counts against the site; after DIRECT_FAIL_CAP in a row the site is paused
    for the rest of the run. Returns None for a failed or skipped request (and
    marks the current lookup incomplete, so the job is retried next run).
    A 404 is an answer ("not here"), not a failure."""
    host = urlparse(url).netloc.lower()
    if host in _RUN.paused:
        _RUN.incomplete = True
        return None
    if "builtin" in host or "linkedin.com" in host:
        from describe import host_pace
        host_pace(url)  # job boards block bursts; company ATS APIs are not paced
    status, body, final = _fetch(url, **kw)
    if status == 0 or status in (403, 429) or status >= 500 or (status == 200 and _is_block(body)):
        _RUN.fails[host] = _RUN.fails.get(host, 0) + 1
        _RUN.incomplete = True
        if _RUN.fails[host] >= _RUN.fail_cap:
            _RUN.paused.add(host)
            print(f"    Resolve: {host} failed {_RUN.fails[host]} times in a row, paused until the next run")
        return None
    _RUN.fails[host] = 0
    return status, body, final


def _get_json(url: str, **kw) -> tuple[int, object] | None:
    got = _get(url, **kw)
    if got is None:
        return None
    status, body, _ = got
    try:
        return status, json.loads(body) if status == 200 else None
    except ValueError:
        return status, None


# ── Parsing helpers ──────────────────────────────────────────────────────────

def _html_text(raw: str) -> str:
    if not raw:
        return ""
    text = BeautifulSoup(html.unescape(str(raw)), "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def _work_type(*texts) -> str:
    t = " ".join(str(x or "") for x in texts).lower()
    if "hybrid" in t:
        return "Hybrid"
    if "remote" in t:
        return "Remote"
    if re.search(r"on-?site|in[- ]office|onsite", t):
        return "On-site"
    return ""


def _result(url, source, title, text="", location="", work_type="", posted="",
            salary_text="", slug="") -> dict:
    from lifecycle import normalize_date
    sal_min, sal_max, sal_raw = parse_salary(salary_text) if salary_text else (None, None, "")
    if not sal_raw:
        sal_min, sal_max, sal_raw = parse_salary(text)
    return {
        "url": url or "", "source": source, "title": title or "",
        "salary_min": sal_min, "salary_max": sal_max, "salary_raw": sal_raw,
        "description": (text or "")[:MAX_DESC_CHARS], "location": location or "",
        "work_type": work_type or _work_type(location), "slug": slug,
        "posted_date": normalize_date(posted) if posted not in (None, "") else "",
    }


_GH_JOB = re.compile(r"greenhouse\.io/(?:embed/job_app\?for=)?([A-Za-z0-9_-]+)/jobs/(\d+)", re.I)


def _url_key(url: str) -> str:
    """A key that is equal for two URLs of the same posting (R4 matching):
    boards.greenhouse.io/x/jobs/1 and job-boards.greenhouse.io/x/jobs/1 are one job."""
    if not url:
        return ""
    u = url.strip()
    m = _GH_JOB.search(u) or re.search(r"[?&]gh_jid=(\d+)", u)
    if m:
        return f"greenhouse:{m.group(m.lastindex)}"
    m = re.search(r"lever\.co/([\w.-]+)/([0-9a-f-]{36})", u, re.I)
    if m:
        return f"lever:{m.group(2).lower()}"
    m = re.search(r"ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})", u, re.I)
    if m:
        return f"ashby:{m.group(2).lower()}"
    m = re.search(r"smartrecruiters\.com/([\w-]+)/(\d+)", u, re.I)
    if m:
        return f"smartrecruiters:{m.group(2)}"
    m = re.search(r"([\w-]+)\.wd\d+\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?[^/]+(/job/[^?#]+)", u)
    if m:
        return f"workday:{m.group(1).lower()}:{m.group(2).lower().rstrip('/')}"
    p = urlparse(u)
    host = p.netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    if not host:
        return ""
    # Keep the query: careers pages often name the job there (?id=1 vs ?id=2
    # are two jobs). Only tracking parameters are dropped.
    q = sorted((k, v) for k, vals in parse_qs(p.query, keep_blank_values=True).items()
               if not _TRACKING_PARAM.match(k) for v in vals)
    query = "&".join(f"{k}={v}" for k, v in q)
    return f"url:{host}{p.path.rstrip('/').lower()}" + (f"?{query}" if query else "")


_TRACKING_PARAM = re.compile(r"^(utm_.*|src|source|ref|referrer|gh_src|lever-source.*|lever-origin|"
                             r"trk|trkid|refid|fbclid|gclid|mc_cid|mc_eid|_hs.*)$", re.I)


def _platform_of(url: str) -> tuple[str, str] | None:
    """(platform, ref) for a company ATS URL: the board slug for Greenhouse,
    Lever, Ashby and SmartRecruiters; the URL itself for Workday."""
    if not url:
        return None
    u = url.strip()
    bad = {"v1", "embed", "api", "jobs", "boards", "posting-api", "v0", "companies", ""}
    for pat, plat in (
        (r"boards-api\.greenhouse\.io/v1/boards/([\w-]+)", "greenhouse"),
        (r"greenhouse\.io/embed/job_board(?:/js)?\?for=([\w-]+)", "greenhouse"),
        (r"greenhouse\.io/(?:embed/job_app\?for=)?([\w-]+)", "greenhouse"),
        (r"api\.lever\.co/v0/postings/([\w.-]+)", "lever"),
        (r"jobs\.(?:eu\.)?lever\.co/([\w.-]+)", "lever"),
        (r"api\.ashbyhq\.com/posting-api/job-board/([^/?#]+)", "ashby"),
        (r"jobs\.ashbyhq\.com/([^/?#]+)", "ashby"),
        (r"api\.smartrecruiters\.com/v1/companies/([\w-]+)", "smartrecruiters"),
        (r"(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)", "smartrecruiters"),
    ):
        m = re.search(pat, u, re.I)
        if m and m.group(1).lower() not in bad:
            return plat, unquote(m.group(1))
    if re.search(r"[\w-]+\.wd\d+\.myworkdayjobs\.com", u):
        return "workday", u
    return None


def _workday_cfg(url: str) -> dict | None:
    """API endpoints for a Workday careers URL (same layout custom_targets.detect_platform uses)."""
    m = re.search(r"(https://([\w-]+)\.wd\d+\.myworkdayjobs\.com)(/.*)?$", url or "")
    if not m:
        return None
    base, org = m.group(1), m.group(2)
    parts = [p for p in (m.group(3) or "").split("?")[0].strip("/").split("/")
             if p and not re.match(r"^[a-z]{2}(-[A-Z]{2})?$", p)]
    site = parts[0] if parts and parts[0] != "job" else "External"
    return {"api_url": f"{base}/wday/cxs/{org}/{site}/jobs", "session_url": f"{base}/{site}",
            "detail_base": f"{base}/wday/cxs/{org}/{site}", "url_template": f"{base}/{site}{{id}}"}


def _registrable(host: str) -> str:
    parts = (host or "").lower().split(":")[0].split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "ac") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


# BuiltIn runs one site per city on several TLDs: builtin.com, builtinnyc.com,
# builtinsf.com, builtinchicago.org, ... Every one of them is the board.
_BUILTIN_HOST = re.compile(r"(^|\.)builtin[a-z0-9-]*\.[a-z.]+$")


def _is_company_host(url: str) -> bool:
    host = urlparse(url or "").netloc.lower().split(":")[0]
    if not host or _BUILTIN_HOST.search(host):
        return False
    return not any(host == h or host.endswith("." + h) for h in _NOT_COMPANY_HOSTS)


_AUTH_PART = re.compile(r"(?:^|[/.?&=_-])(?:auth|oauth|login|log-in|signin|sign-in|sign_in|signup|"
                        r"sign-up|sign_up|register|sso)(?:$|[/.?&=_#-])", re.I)


def _is_auth_url(url: str) -> bool:
    """A login / sign-up page: matched on the host or a path segment, so
    "/authors/" or "author" in a slug is not a login page."""
    p = urlparse(url or "")
    return bool(_AUTH_PART.search(p.netloc.lower()) or _AUTH_PART.search(p.path))


# ── Board pages (R1: the board's company page; the dropped Apply link) ──────

def board_apply_link(page_html: str, board_url: str = "") -> str:
    """The company's own URL behind a board's Apply button, or "" when the
    page doesn't expose one. Checked 2026-11-28: logged out, BuiltIn's Apply
    goes to its login and LinkedIn hides the URL, so on today's pages this is
    "" (spec R1.1). Used only as a hint for where the company's ATS is; any
    link it gives is still verified by R2 before it's used."""
    if not page_html:
        return ""
    candidates = []
    # LinkedIn: .../jobs/view/externalApply/<id>?url=<encoded company URL>
    for m in re.finditer(r"externalApply/\d+\?([^\"'<>\s]+)", page_html):
        q = parse_qs(html.unescape(m.group(1)))
        candidates += q.get("url", [])
    # JSON blobs: "applyUrl": "https://...", "companyApplyUrl": ...
    for m in re.finditer(r'"(?:companyApplyUrl|applyUrl|externalApplyUrl|apply_url)"\s*:\s*"(https?:[^"]+)"',
                         page_html):
        candidates.append(m.group(1).replace("\\/", "/").replace("\\u002F", "/"))
    soup = BeautifulSoup(page_html, "html.parser")
    for a in soup.find_all("a", href=True):
        label = " ".join([a.get_text(" ", strip=True)] + [str(a.get(k) or "") for k in
                                                         ("class", "id", "data-tracking-control-name", "aria-label")])
        if re.search(r"apply", label, re.I):
            candidates.append(urljoin(board_url or "", a["href"]))
    for c in candidates:
        c = unquote(c) if "%3A%2F%2F" in c else c
        c = html.unescape(c).strip()
        if not c.startswith("http") or not _is_company_host(c):
            continue
        if _is_auth_url(c):
            continue
        return c
    return ""


def company_site_from_board(page_html: str, board_url: str = "") -> str:
    """The company's website (https://host) named on a board page: JSON-LD
    hiringOrganization sameAs/url, or a "website" link. "" when there's none."""
    if not page_html:
        return ""
    found = []
    for block in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>",
                            page_html, flags=re.DOTALL | re.I):
        try:
            data = json.loads(block.strip())
        except Exception:
            continue
        stack = [data]
        while stack:
            o = stack.pop()
            if isinstance(o, list):
                stack += o
            elif isinstance(o, dict):
                org = o.get("hiringOrganization")
                if isinstance(org, dict):
                    for k in ("sameAs", "url"):
                        v = org.get(k)
                        found += v if isinstance(v, list) else [v]
                stack += [v for v in o.values() if isinstance(v, (dict, list))]
    soup = BeautifulSoup(page_html, "html.parser")
    for a in soup.find_all("a", href=True):
        label = " ".join([a.get_text(" ", strip=True), str(a.get("class") or ""), str(a.get("aria-label") or "")])
        if re.search(r"website|company[-_ ]?url|visit site", label, re.I):
            found.append(urljoin(board_url or "", a["href"]))
    for u in found:
        if isinstance(u, str) and u.startswith("http") and _is_company_host(u):
            p = urlparse(u)
            return f"{p.scheme}://{p.netloc}"
    return ""


def _ats_link_in_html(page_html: str, base: str = "") -> str:
    """The first Greenhouse/Lever/Ashby/Workday/SmartRecruiters link on a page."""
    for m in re.finditer(r"""(?:href|src|data-url)\s*=\s*["']([^"']+)["']""", page_html or "", re.I):
        u = urljoin(base, html.unescape(m.group(1)))
        if any(h in urlparse(u).netloc.lower() for h in _ATS_HOSTS) and _platform_of(u):
            return u
    m = re.search(r"https?://[\w.-]*(?:greenhouse\.io|lever\.co|ashbyhq\.com|myworkdayjobs\.com|smartrecruiters\.com)/[^\s\"'<>]*",
                  page_html or "")
    return m.group(0) if m and _platform_of(m.group(0)) else ""


def find_company_careers(company: str, board_url: str = "") -> dict | None:
    """R1: look up a company's careers page once per run. Tries the board's job
    page (its Apply link and the company website it names; a BuiltIn company
    page one hop away), then the company's guessed domain. Returns
    {"name", "career_url", "platform"} or None, and queues what it found for
    custom_targets.json (written only on --apply)."""
    key = "".join(_company_tokens(company))
    if not key:
        return None
    if key in _RUN.lookups:
        return _RUN.lookups[key]
    lookup_incomplete, _RUN.incomplete = _RUN.incomplete, False
    try:
        return _find_company_careers(company, board_url, key)
    finally:
        _RUN.incomplete = _RUN.incomplete or lookup_incomplete


def _find_company_careers(company: str, board_url: str, key: str) -> dict | None:
    urls, trusted = [], set()
    if board_url and board_url.startswith("http"):
        # The board page is only a hint: if the board blocks us, the job still
        # counts as checked once the company's own sites have answered.
        was_incomplete = _RUN.incomplete
        got = _get(board_url, headers={"Accept": "text/html"})
        if got and got[0] == 200:
            page = got[1]
            link = board_apply_link(page, board_url)
            if link:
                urls.append(link)
                trusted.add(link)
            site = company_site_from_board(page, board_url)
            if not site:
                # BuiltIn: the job page links the company profile, which names the site.
                m = re.search(r'href="([^"]*/company/[\w-]+)"', page)
                if m and "builtin" in urlparse(board_url).netloc:
                    got2 = _get(urljoin(board_url, m.group(1)), headers={"Accept": "text/html"})
                    if got2 and got2[0] == 200:
                        site = company_site_from_board(got2[1], board_url)
            if site:
                for path in ("/careers", "/jobs", ""):
                    urls.append(site + path)
                    trusted.add(site + path)
        _RUN.incomplete = was_incomplete
    slug = re.sub(r"[^a-z0-9]+", "", " ".join(_company_tokens(company)))
    if slug:
        urls += [f"https://www.{slug}.com/careers", f"https://{slug}.com/careers"]
    target = None
    name = clean_company_name(company)
    for u in urls:
        # R2: every careers site found on the web must name the company: its
        # ATS slug/tenant or its domain (a board can attribute a job to the
        # wrong company, e.g. a CyrusOne posting listed under Docker).
        if not _url_matches_company(u, company):
            continue
        plat = _platform_of(u)
        if plat:
            target = {"name": name, "career_url": u, "platform": plat[0]}
            break
        got = _get(u, headers={"Accept": "text/html"})
        if not got or got[0] != 200:
            continue
        page, final = got[1], got[2]
        if not _url_matches_company(final, company):
            continue    # redirected to another company's site
        # A guessed domain must name the company (R2: the domain maps to the company).
        if u not in trusted and not _mentions_company(page, company):
            continue
        ats = _ats_link_in_html(page, final)
        if ats:
            # An ATS linked from the company's own site is the company's,
            # whatever its slug ("opploans" on oppfi.com).
            target = {"name": name, "career_url": ats, "platform": _platform_of(ats)[0]}
            break
        if _is_company_host(final) and re.search(
                r"\b(open (positions|roles)|job openings|current openings|careers|join (us|our team))\b",
                page, re.I):
            target = {"name": name, "career_url": final, "platform": "generic"}
            break
        time.sleep(0.2)
    # A lookup whose requests failed or were skipped (paused site) proved
    # nothing: don't cache it, so the next job retries and this one stays
    # unchecked (the caller sees _RUN.incomplete).
    if target or not _RUN.incomplete:
        _RUN.lookups[key] = target
    if target:
        _RUN.new_targets[key] = target
    return target


def _mentions_company(page_html: str, company: str) -> bool:
    m = re.search(r"<title[^>]*>(.*?)</title>", page_html or "", re.S | re.I)
    head = (m.group(1) if m else "") + " " + (page_html or "")[:20000]
    toks = _company_tokens(company)
    return bool(toks) and all(re.search(rf"\b{re.escape(t)}\b", head, re.I) for t in toks)


# ── Company ATS lookups (each returns a verified posting or None) ────────────

def _try_greenhouse(slug: str, title: str, company: str = "") -> dict | None:
    try:
        got = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
        if not got or got[0] != 200 or not isinstance(got[1], dict):
            return None
        for item in _ranked_matches(title, got[1].get("jobs", []), lambda j: j.get("title", "")):
            # R2: Greenhouse names the company on each job; it must be this one.
            cname = item.get("company_name") or ""
            if company and cname and not _same_company(company, cname):
                continue
            # Greenhouse double-HTML-escapes content — unescape before parsing
            # or entities like &mdash; (salary range separator) never decode.
            text = _html_text(item.get("content", "") or "")
            loc = (item.get("location") or {}).get("name", "") if isinstance(item.get("location"), dict) else ""
            return _result(item.get("absolute_url", ""), "greenhouse", item.get("title", ""), text,
                           location=loc, posted=item.get("first_published") or item.get("updated_at") or "",
                           slug=slug)
    except Exception:
        pass
    return None


def _try_lever(slug: str, title: str, company: str = "") -> dict | None:
    try:
        got = _get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json")
        if not got or got[0] != 200 or not isinstance(got[1], list):
            return None
        for item in _ranked_matches(title, got[1], lambda j: j.get("text", "")):
            parts = [item.get("descriptionPlain") or _html_text(item.get("description", ""))]
            for lst in item.get("lists") or []:
                parts.append(f"{lst.get('text', '')}: {_html_text(lst.get('content', ''))}")
            parts.append(item.get("additionalPlain") or "")
            text = " ".join(p for p in parts if p).strip()
            sr = item.get("salaryRange") or {}
            sal = item.get("salaryDescriptionPlain") or (
                f"${sr.get('min')} - ${sr.get('max')}" if sr.get("min") and sr.get("max") else "")
            cats = item.get("categories") or {}
            return _result(item.get("hostedUrl", ""), "lever", item.get("text", ""), text,
                           location=cats.get("location", ""),
                           work_type=_work_type(item.get("workplaceType"), cats.get("location")),
                           posted=item.get("createdAt") or "", salary_text=sal, slug=slug)
    except Exception:
        pass
    return None


def _try_ashby(slug: str, title: str, company: str = "") -> dict | None:
    try:
        got = _get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")
        if not got or got[0] != 200 or not isinstance(got[1], dict):
            return None
        for item in _ranked_matches(title, got[1].get("jobs", []),
                                    lambda j: j.get("title", "") or j.get("name", "")):
            title_field = item.get("title", "") or item.get("name", "")
            if item.get("isListed") is False:
                continue
            comp = item.get("compensation") or {}
            sal = ""
            if isinstance(comp, dict):
                sal = comp.get("scrapeableCompensationSalarySummary") or comp.get("compensationTierSummary") or ""
            job_id = item.get("id") or ""
            url = item.get("jobUrl") or f"https://jobs.ashbyhq.com/{slug}/{job_id}"
            text = item.get("descriptionPlain") or _html_text(item.get("descriptionHtml", ""))
            wt = _work_type(item.get("workplaceType"), "remote" if item.get("isRemote") else "")
            return _result(url, "ashby", title_field, text, location=item.get("location", ""),
                           work_type=wt, posted=item.get("publishedAt") or "", salary_text=sal, slug=slug)
    except Exception:
        pass
    return None


def _try_smartrecruiters(company_id: str, title: str, company: str = "") -> dict | None:
    try:
        api = f"https://api.smartrecruiters.com/v1/companies/{company_id}/postings"
        got = _get_json(api, params={"q": title, "limit": 100})
        if not got or got[0] != 200 or not isinstance(got[1], dict):
            return None
        for item in _ranked_matches(title, got[1].get("content", []), lambda j: j.get("name", "")):
            cname = (item.get("company") or {}).get("name", "")
            if company and cname and not _same_company(company, cname):
                continue
            pid = str(item.get("id", ""))
            detail = _get_json(f"{api}/{pid}")
            if not detail or detail[0] != 200 or not isinstance(detail[1], dict):
                continue    # not live (404) or couldn't check: don't link
            d = detail[1]
            if d.get("active") is False:
                continue
            secs = ((d.get("jobAd") or {}).get("sections") or {})
            text = " ".join(_html_text((secs.get(k) or {}).get("text", ""))
                            for k in ("jobDescription", "qualifications", "additionalInformation"))
            loc = d.get("location") or item.get("location") or {}
            location = ", ".join(x for x in (loc.get("city"), loc.get("region")) if x)
            wt = "Remote" if loc.get("remote") else ("Hybrid" if loc.get("hybrid") else "")
            url = d.get("postingUrl") or f"https://jobs.smartrecruiters.com/{company_id}/{pid}"
            return _result(url, "smartrecruiters", item.get("name", ""), text.strip(), location=location,
                           work_type=wt, posted=d.get("releasedDate") or item.get("releasedDate") or "",
                           slug=company_id)
    except Exception:
        pass
    return None


_CSRF_PATTERNS = [
    r'name=["\']?calypso[_-]?csrf[_-]?token["\']?\s+content=["\']([^"\']+)["\']',
    r'"csrfToken"\s*:\s*"([^"]+)"',
    r'CALYPSO_CSRF_TOKEN["\s:=]+["\']([^"\']+)["\']',
]


def _try_workday(cfg_or_url, title: str, company: str = "") -> dict | None:
    """Workday careers search by title (companies in custom_targets.json only)."""
    try:
        cfg = _workday_cfg(cfg_or_url) if isinstance(cfg_or_url, str) else dict(cfg_or_url or {})
        if cfg and not cfg.get("detail_base") and cfg.get("api_url"):
            cfg["detail_base"] = cfg["api_url"].rsplit("/jobs", 1)[0]
        if not cfg or not cfg.get("api_url"):
            return None
        session = requests.Session()
        hdrs = {"Content-Type": "application/json", "Accept": "application/json",
                "Referer": cfg.get("session_url") or cfg["api_url"]}
        body = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": title}
        got = _get(cfg["api_url"], method="POST", json_body=body, headers=hdrs, session=session)
        if got and got[0] in (400, 401, 422) and cfg.get("session_url"):
            # Newer tenants need the CSRF token from the careers page.
            page = _get(cfg["session_url"], headers={"Accept": "text/html"}, session=session)
            token = next((v for k, v in session.cookies.items() if "csrf" in k.lower()), "")
            for pat in _CSRF_PATTERNS:
                if token or not page:
                    break
                m = re.search(pat, page[1], re.I)
                token = m.group(1) if m else ""
            if token:
                hdrs["X-Calypso-CSRF-Token"] = token
                got = _get(cfg["api_url"], method="POST", json_body=body, headers=hdrs, session=session)
        if not got or got[0] != 200:
            return None
        data = json.loads(got[1])
        for item in _ranked_matches(title, data.get("jobPostings", []), lambda j: j.get("title", "")):
            path = item.get("externalPath", "")
            detail = _get_json(f"{cfg['detail_base']}{path}", headers={"Accept": "application/json"},
                               session=session)
            if not detail or detail[0] != 200 or not isinstance(detail[1], dict):
                continue    # gone (404) or couldn't check: don't link
            info = detail[1].get("jobPostingInfo") or {}
            if not info:
                continue
            url = info.get("externalUrl") or cfg.get("url_template", "").format(id=path)
            loc = info.get("location") or item.get("locationsText", "")
            return _result(url, "workday", info.get("title") or item.get("title", ""),
                           _html_text(info.get("jobDescription", "")), location=loc,
                           work_type=_work_type(info.get("remoteType"), loc),
                           posted=info.get("startDate") or item.get("postedOn") or "")
    except Exception:
        pass
    return None


_LISTING_SEGMENTS = {"careers", "career", "jobs", "job", "openings", "open-positions", "open-roles",
                     "positions", "roles", "join", "join-us", "joinus", "work-with-us", "opportunities",
                     "search", "search-results", "all", "all-jobs", "en", "en-us", "us", "company",
                     "about", "team", "life", "culture", "benefits", "teams", "departments", "apply"}
_JOB_ID_QUERY = re.compile(r"(?:^|&)(?:gh_jid|jobid|job_id|jid|id|req|reqid|requisition|posting|"
                           r"pid|jobreq|ref_id)=[\w-]{2,}", re.I)


def is_job_detail_url(url: str, listing_url: str = "") -> bool:
    """A single job's page on a careers site (spec DA-19): it has a job id (3+
    digits in the path, a UUID, or ?id=/gh_jid=...), or its last path segment
    is a hyphenated job slug under a parent path. Never the careers root, a
    listing page, or the listing page with only an #anchor."""
    p = urlparse(url or "")
    if not p.netloc:
        return False
    if listing_url:
        lp = urlparse(listing_url)
        if (p.netloc.lower().removeprefix("www."), p.path.rstrip("/").lower(), p.query) == \
           (lp.netloc.lower().removeprefix("www."), lp.path.rstrip("/").lower(), lp.query):
            return False
    segs = [s for s in p.path.split("/") if s]
    if _JOB_ID_QUERY.search(p.query or ""):
        return True
    if not segs:
        return False
    if re.search(r"\d{3,}|[0-9a-f]{8}-[0-9a-f]{4}-", p.path, re.I):
        return True
    last = segs[-1].lower().rsplit(".", 1)[0]
    return (len(segs) >= 2 and last not in _LISTING_SEGMENTS
            and len(re.findall(r"[a-z0-9]+", last)) >= 2 and re.search(r"[-_]", last) is not None)


def _try_careers_page(career_url: str, title: str, company: str = "") -> dict | None:
    """A company careers page from custom_targets.json: an ATS embedded in it is
    searched through its API; otherwise a link whose text matches the title is
    followed and must be a live page showing that title (static HTML only)."""
    try:
        got = _get(career_url, headers={"Accept": "text/html"})
        if not got or got[0] != 200:
            return None
        page, final = got[1], got[2]
        ats = _ats_link_in_html(page, final)
        if ats:
            plat, ref = _platform_of(ats)
            fn = _PLATFORM_FNS.get(plat)
            return fn(ref, title, company) if fn else None
        soup = BeautifulSoup(page, "html.parser")
        site = _registrable(urlparse(final).netloc)
        anchors = [a for a in soup.find_all("a", href=True) if a.get_text(" ", strip=True)]
        for a in _ranked_matches(title, anchors, lambda a: a.get_text(" ", strip=True)):
            text = a.get_text(" ", strip=True)
            href = urljoin(final, a["href"])
            if _registrable(urlparse(href).netloc) != site:
                continue
            if not is_job_detail_url(href.split("#")[0], final):
                continue    # the careers root, a listing or an anchor on it (spec DA-19)
            job = _get(href, headers={"Accept": "text/html"})
            if not job or job[0] != 200:
                continue
            if not is_job_detail_url((job[2] or href).split("#")[0], final):
                continue    # redirected back to a listing
            body = job[1]
            if _normalize(text) not in _normalize(_html_text(body)):
                continue    # not the job's page
            from describe import _extract_text, extract_posted_date
            desc = _extract_text(body)
            return _result(job[2], "careers", text, desc, posted=extract_posted_date(body) or "")
    except Exception:
        pass
    return None


_PLATFORM_FNS = {"greenhouse": _try_greenhouse, "lever": _try_lever, "ashby": _try_ashby,
                 "smartrecruiters": _try_smartrecruiters, "workday": _try_workday}


def _try_target(target: dict, company: str, title: str) -> dict | None:
    """Search a custom_targets.json entry (any platform) for the title."""
    platform = (target.get("platform") or "").lower()
    url = target.get("career_url") or ""
    cfg = target.get("platform_cfg") or {}
    if platform == "workday":
        return _try_workday(cfg if cfg.get("api_url") else url, title, company)
    if platform == "smartrecruiters":
        m = re.search(r"companies/([\w-]+)", cfg.get("api_url", "")) if cfg else None
        ref = m.group(1) if m else (_platform_of(url) or ("", ""))[1]
        return _try_smartrecruiters(ref, title, company) if ref else None
    plat = _platform_of(url)
    if plat and plat[0] in _PLATFORM_FNS:
        return _PLATFORM_FNS[plat[0]](plat[1], title, company)
    if url.startswith("http"):
        return _try_careers_page(url, title, company)
    return None


def resolve_company_ats(company: str, title: str) -> dict | None:
    """
    Find this exact role on the company's own careers site (spec R1, R2).
    Order: a Greenhouse/Lever/Ashby slug known from custom_targets.json, then
    the company's custom_targets entry on any platform (Workday,
    SmartRecruiters, careers page), then Greenhouse/Lever/Ashby slugs guessed
    from the company name, then (for a company not in custom_targets) its
    careers page looked up once per run.
    Returns {'url', 'source', 'title', 'salary_min', 'salary_max',
    'salary_raw', 'description', 'location', 'work_type', 'posted_date'} or None.
    A guessed slug that verifies is queued for custom_targets.json.
    """
    tried = set()
    known = _known_slug(company)
    if known:
        platform, slug = known
        fn = _PLATFORM_FNS.get(platform)
        if fn:
            tried.add((platform, slug.lower()))
            # custom_targets.json maps this slug to the company: that mapping is
            # the R2 company check, so the board's own name isn't compared.
            result = fn(slug, title, "")
            if result:
                return result

    target = _known_target(company)
    if target and (target.get("platform") or "").lower() not in ("greenhouse", "lever", "ashby"):
        result = _try_target(target, company, title)
        if result:
            return result

    for slug in _slug_candidates(company):
        for name in ("greenhouse", "lever", "ashby"):
            if (name, slug) in tried:
                continue
            result = _PLATFORM_FNS[name](slug, title, company)
            if result:
                if not target:
                    key = "".join(_company_tokens(company))
                    url = {"greenhouse": f"https://boards.greenhouse.io/{slug}",
                           "lever": f"https://jobs.lever.co/{slug}",
                           "ashby": f"https://jobs.ashbyhq.com/{slug}"}[name]
                    _RUN.new_targets.setdefault(key, {"name": clean_company_name(company),
                                                      "career_url": url, "platform": name})
                return result
            time.sleep(0.2)

    if not target:
        found = find_company_careers(company, _RUN.board_url)
        if found:
            result = _try_target(found, company, title)
            if result:
                return result

    return None


# ── R3: what a verified link changes on the row ──────────────────────────────

def plan_link(row: dict, res: dict, cols: set, linked_ids: set | None = None,
              today: str | None = None) -> tuple[dict, list[str]]:
    """Column updates for linking `row` to the verified company posting `res`
    (spec R3, R6). Returns (updates, notes). Touched rows (Kept) get only
    direct_url and direct_source."""
    from lifecycle import tier_of
    today_s = today or date.today().isoformat()
    today_d = date.fromisoformat(today_s[:10])
    upd = {"direct_url": res["url"], "direct_source": res["source"]}
    notes = []
    tier = tier_of(row, linked_ids, today_d)
    if tier == "kept":
        return upd, notes
    upd["direct_checked"] = today_s
    desc = (res.get("description") or "").strip()
    if len(desc) > 100 and desc != (row.get("description") or "").strip():
        if not row.get("board_description"):
            upd["board_description"] = row.get("description") or ""
        upd["description"] = desc
        upd["score_stale"] = 1
        if "jd_summary" in cols:
            upd["jd_summary"] = None    # the cached brief was of the board's text
    if res.get("salary_raw"):
        if not row.get("board_salary_raw"):
            upd["board_salary_raw"] = row.get("salary_raw") or ""
        upd.update(salary_min=res.get("salary_min"), salary_max=res.get("salary_max"),
                   salary_raw=res["salary_raw"])
        if "salary_estimated" in cols:
            upd["salary_estimated"] = 0
    if res.get("location") and "location" in cols:
        upd["location"] = res["location"]
    if res.get("work_type") and "work_type" in cols:
        upd["work_type"] = res["work_type"]
    pd = res.get("posted_date") or ""
    if pd and pd != (row.get("posted_date") or "")[:10] and "posted_date" in cols:
        if tier_of({**row, "posted_date": pd}, linked_ids, today_d) != tier:
            notes.append(f"company date {pd} would move it to another tier; kept the board date")
        else:
            if not row.get("board_posted_date"):
                upd["board_posted_date"] = row.get("posted_date") or ""
            upd["posted_date"] = pd
    return upd, notes


def _update(con, job_id: int, updates: dict) -> None:
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    updates = {k: v for k, v in updates.items() if k in cols}
    if updates:
        con.execute(f"UPDATE jobs SET {', '.join(f'{k}=?' for k in updates)} WHERE id=?",
                    [*updates.values(), job_id])


# ── R4: the company posting is already its own row ──────────────────────────

def _platform_name(row: dict) -> str:
    plat = _platform_of(row.get("url") or "")
    if plat:
        return plat[0]
    src = (row.get("source") or "").lower()
    return src.split(":", 1)[1] if src.startswith("custom:") else (src or "careers")


def plan_merges(con: sqlite3.Connection, pending: dict | None = None, today=None) -> dict:
    """
    Board rows (Active or Kept) whose direct_url is another row's url (spec R4),
    following the dedup rules: only an untouched Active row is ever deleted, a
    touched row wins, and the other's URL goes into alt_urls. Two touched rows
    (or a company row that is archived) are both kept and linked through
    alt_urls. Between two untouched Active rows the company's row wins and keeps
    the board's versions in board_*.
    pending: {job_id: {column: value}} not yet written (a dry run's links).
    Returns {"plans": [...], "updates": {id: {...}}, "deletes": [ids]}.
    """
    from lifecycle import ensure_columns, linked_job_ids, merge_alt_urls, parse_alt_urls, tier_of
    ensure_columns(con)
    con.row_factory = sqlite3.Row
    linked = linked_job_ids(con)
    rows = {r["id"]: dict(r) for r in con.execute("SELECT * FROM jobs")}
    for jid, upd in (pending or {}).items():
        if jid in rows:
            rows[jid].update(upd)
    by_key: dict[str, list[int]] = {}
    for r in rows.values():
        k = _url_key(r.get("url") or "")
        if k:
            by_key.setdefault(k, []).append(r["id"])
    updates: dict[int, dict] = {}
    deletes: list[int] = []
    plans = []

    def cur(jid, col):
        return updates.get(jid, {}).get(col, rows[jid].get(col))

    survivors: set[int] = set()    # rows another row was merged into (never deleted later)

    def add_alt(jid, other):
        updates.setdefault(jid, {})["alt_urls"] = merge_alt_urls(
            cur(jid, "alt_urls"), [{"url": other["url"], "source": other.get("source") or ""}])

    def absorb(keep_id, gone):
        """Delete `gone` into `keep_id`: its url and every alt_url move over, so no
        posting URL is lost."""
        deletes.append(gone["id"])
        survivors.add(keep_id)
        own = rows[keep_id]["url"]
        moved = [{"url": gone["url"], "source": gone.get("source") or ""}]
        moved += [a for a in parse_alt_urls(cur(gone["id"], "alt_urls")) if a["url"] != own]
        updates.setdefault(keep_id, {})["alt_urls"] = merge_alt_urls(cur(keep_id, "alt_urls"), moved)

    for b in sorted(rows.values(), key=lambda r: r["id"]):
        if b["id"] in deletes or not is_board_source(b.get("source")) or not b.get("direct_url"):
            continue
        tb = tier_of(b, linked, today)
        if tb not in ("active", "kept"):
            continue
        for cid in by_key.get(_url_key(b["direct_url"]), []):
            if cid == b["id"] or cid in deletes or b["id"] in deletes:
                continue
            c = rows[cid]
            if any(a["url"] == c["url"] for a in parse_alt_urls(cur(b["id"], "alt_urls"))) or \
               any(a["url"] == b["url"] for a in parse_alt_urls(cur(cid, "alt_urls"))):
                continue    # already merged/linked
            tc = tier_of(c, linked, today)
            plan = {"board_id": b["id"], "company_id": cid, "company": b.get("company"),
                    "title": b.get("title"), "board_url": b["url"], "company_url": c["url"]}
            # Merge only the same posting: same company and a matching title as well
            # as the same URL. Otherwise (or when the row to delete already took
            # another row's merge) the two are only linked.
            same = (_companies_map(b.get("company") or "", c.get("company") or "")
                    and _title_matches(b.get("title") or "", c.get("title") or ""))
            if same and tb == "kept" and tc == "active" and cid not in survivors:
                absorb(b["id"], c)
                plan.update(action="merge", keep_id=b["id"], delete_id=cid)
            elif same and tc == "kept" and tb == "active" and b["id"] not in survivors:
                absorb(cid, b)
                if not cur(cid, "direct_url"):
                    updates[cid].update(direct_url=c["url"], direct_source=_platform_name(c))
                plan.update(action="merge", keep_id=cid, delete_id=b["id"])
            elif same and tb == "active" and tc == "active" and b["id"] not in survivors:
                # Both untouched: one merged profile on the company's row.
                absorb(cid, b)
                u = updates[cid]
                if not cur(cid, "direct_url"):
                    u.update(direct_url=c["url"], direct_source=_platform_name(c))
                for col, src in (("board_description", "description"), ("board_salary_raw", "salary_raw"),
                                 ("board_posted_date", "posted_date")):
                    if not cur(cid, col):
                        u[col] = b.get(col) or b.get(src) or ""
                for field in ("salary_min", "salary_max", "salary_raw", "description"):
                    if not cur(cid, field) and b.get(field):
                        u[field] = b[field]
                plan.update(action="merge", keep_id=cid, delete_id=b["id"])
            else:
                # Both touched, the company's row archived, not provably the same
                # posting, or the row to delete already took a merge: keep both, linked.
                add_alt(b["id"], c)
                add_alt(cid, b)
                plan.update(action="link", keep_id=None, delete_id=None)
            plans.append(plan)
    for jid in deletes:
        updates.pop(jid, None)
    return {"plans": plans, "updates": updates, "deletes": deletes}


def _backup(con: sqlite3.Connection, db_path: Path) -> Path:
    """Consistent copy with SQLite's online backup API (works while the server has it open)."""
    backup = db_path.with_name(f"jobs.backup_direct_{datetime.now():%Y%m%d_%H%M%S}.db")
    dst = sqlite3.connect(str(backup))
    con.backup(dst)
    dst.close()
    for f in sorted(db_path.parent.glob("jobs.backup_direct_*.db"))[:-KEEP_MERGE_BACKUPS]:
        try:
            f.unlink()
        except OSError:
            pass
    return backup


def merge_company_rows(db_path=None, apply: bool = False, verbose: bool = True,
                       pending: dict | None = None, today=None, con=None, backup=True) -> dict:
    """R4: merge or link board rows with the company posting's own row.
    Dry run by default. On apply, backs up jobs.db first (only when there is
    something to change; `backup` may name a backup the caller already took). Prints and returns counts:
    {"merged", "deleted", "linked", "updated", "dry_run", "backup"}."""
    db_path = Path(db_path or DB_PATH)
    own = con is None
    if own:
        if not db_path.exists():
            if verbose:
                print(f"  Resolve: no database at {db_path}")
            return {"merged": 0, "deleted": 0, "linked": 0, "updated": 0, "dry_run": not apply, "backup": ""}
        con = sqlite3.connect(str(db_path))
    try:
        plan = plan_merges(con, pending=pending, today=today)
        merged = sum(1 for p in plan["plans"] if p["action"] == "merge")
        linked = sum(1 for p in plan["plans"] if p["action"] == "link")
        out = {"merged": merged, "deleted": len(plan["deletes"]), "linked": linked,
               "updated": len(plan["updates"]), "dry_run": not apply, "backup": ""}
        if verbose:
            for p in plan["plans"][:20]:
                what = (f"keep #{p['keep_id']}, remove #{p['delete_id']}" if p["action"] == "merge"
                        else f"keep both #{p['board_id']} and #{p['company_id']}, linked")
                print(f"    {'merge' if p['action'] == 'merge' else 'link '}: {p['company']} - "
                      f"{(p['title'] or '')[:50]} ({what})")
        if apply and (plan["deletes"] or plan["updates"]):
            # backup: True takes one now; a str is the name of the backup
            # resolve_board_jobs already took this run (before its first write).
            out["backup"] = backup if isinstance(backup, str) and backup else _backup(con, db_path).name
            for jid, upd in plan["updates"].items():
                _update(con, jid, upd)
            for jid in plan["deletes"]:
                con.execute("DELETE FROM jobs WHERE id=?", (jid,))
            con.commit()
        if verbose:
            verb = "" if apply else "would be "
            print(f"  Resolve: R4 {merged} merged ({len(plan['deletes'])} rows {verb}removed), "
                  f"{linked} pairs {verb}linked, {len(plan['updates'])} rows {verb}updated"
                  + (f" (backup: {out['backup']})" if out["backup"] else "")
                  + ("" if apply else " (dry run; use --apply)"))
        return out
    finally:
        if own:
            con.close()


# ── The run ──────────────────────────────────────────────────────────────────

def _is_unknown_company(name) -> bool:
    return (name or "").strip().lower() in ("", "unknown", "n/a", "none")


def resolve_board_jobs(limit: int = 150, apply: bool = False, verbose: bool = True,
                       db_path=None, today: str | None = None, sources=None,
                       merge: bool = True) -> dict:
    """
    Spec R1-R4 over board jobs (all BOARD_MARKERS sources, or `sources`) in the
    Active and Kept tiers that have no company link yet (or were last checked
    DIRECT_RETRY_DAYS ago or more), plus rows whose direct_url has no
    direct_source (an older, unverified link: re-verified, or discarded).
    Dry run by default: prints what would be linked or merged and writes
    nothing. apply=True takes one jobs.db backup before the first write of the
    run (links and merges both), writes the links, saves new careers pages to
    custom_targets.json, then runs the R4 merge. A touched row's existing
    direct_url is never cleared (product decision 2026-11-28).
    Returns counts.
    """
    global _RUN
    from lifecycle import ensure_columns, linked_job_ids, tier_where
    db_path = Path(db_path or DB_PATH)
    today = today or date.today().isoformat()
    cutoff = (date.fromisoformat(today) - timedelta(days=DIRECT_RETRY_DAYS)).isoformat()
    if not db_path.exists():
        if verbose:
            print(f"  Resolve: no database at {db_path}")
        return {"checked": 0, "linked": 0, "reverified": 0, "discarded": 0, "no_match": 0, "retry": 0,
                "date_kept": 0, "targets_added": 0, "dry_run": not apply, "merge": None}
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    ensure_columns(con)
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    vis_sql, vis_params = tier_where(con, "visible", date.fromisoformat(today))
    board_sql, board_params = _board_sql(sources)
    rows = [dict(r) for r in con.execute(
        f"""SELECT * FROM jobs WHERE {board_sql} AND {vis_sql}
            AND ((COALESCE(direct_url,'') = '' AND (COALESCE(direct_checked,'') = '' OR direct_checked <= ?))
                 OR (COALESCE(direct_url,'') != '' AND COALESCE(direct_source,'') = ''
                     AND (COALESCE(direct_checked,'') = '' OR direct_checked <= ?)))
            ORDER BY found_date DESC, id DESC LIMIT ?""",
        (*board_params, *vis_params, cutoff, cutoff, limit)).fetchall()]
    linked_ids = linked_job_ids(con)
    stats = {"checked": 0, "linked": 0, "reverified": 0, "discarded": 0, "no_match": 0,
             "retry": 0, "date_kept": 0, "targets_added": 0, "dry_run": not apply,
             "merge": None, "backup": ""}
    if verbose:
        print(f"  Resolve: {len(rows)} board jobs to match to the company's own posting"
              + ("" if apply else " (dry run)"))
    _RUN = _RunState()
    pending = {}
    backup = ""
    from lifecycle import tier_of
    today_d = date.fromisoformat(today)

    def no_match(row):
        upd = {"direct_checked": today}
        had = row.get("direct_url") or ""
        if had and tier_of(row, linked_ids, today_d) == "kept":
            # Product decision: a touched row's link is never cleared.
            stats["no_match"] += 1
            if verbose:
                print(f"    kept unverified link on a touched job: {row['company']} - "
                      f"{row['title'][:50]} ({had})")
        elif had:
            upd["direct_url"] = None    # R2: an unverified link is discarded
            stats["discarded"] += 1
            if verbose:
                print(f"    {'discarded' if apply else 'would discard'} unverified link: "
                      f"{row['company']} - {row['title'][:50]} ({had})")
        else:
            stats["no_match"] += 1
        pending[row["id"]] = upd

    found = {}      # row id -> (row, verified company posting)
    for row in rows:
        if _is_unknown_company(row.get("company")):
            continue
        stats["checked"] += 1
        _RUN.board_url = row.get("url") or ""
        _RUN.incomplete = False
        result = resolve_company_ats(clean_company_name(row["company"]) or row["company"], row["title"])
        if result and result.get("url"):
            found[row["id"]] = (row, result)
        elif _RUN.incomplete:
            stats["retry"] += 1     # a site failed or is paused: not really checked
            continue
        else:
            no_match(row)
        time.sleep(0.3)

    # One company posting per board job (spec DA-18): when two different board
    # jobs resolve to the same posting, only the closest title keeps it. Rows
    # that are the same job by the dedup rules (same company and title) all
    # keep it, and the R4 merge / dedup folds them together. A posting already
    # held by a verified board row outside this run counts as a contender.
    from dedup import _normalize_title

    def job_key(r):
        return ((r.get("company") or "").lower().strip(), _normalize_title(r.get("title") or ""))

    held: dict[str, list[dict]] = {}
    for r in con.execute(f"""SELECT id, company, title, direct_url FROM jobs
                             WHERE {board_sql} AND {vis_sql} AND COALESCE(direct_url,'') != ''
                             AND COALESCE(direct_source,'') != ''""", (*board_params, *vis_params)):
        if r["id"] not in found:
            held.setdefault(_url_key(r["direct_url"]), []).append(dict(r))
    groups: dict[str, list[int]] = {}
    for jid, (row, res) in found.items():
        groups.setdefault(_url_key(res["url"]), []).append(jid)
    contested = set()
    for key, ids in groups.items():
        res_title = found[ids[0]][1].get("title") or ""
        contenders = [(found[j][0], True) for j in ids] + [(r, False) for r in held.get(key, [])]
        if len(contenders) < 2 or len({job_key(r) for r, _ in contenders}) < 2:
            continue
        best = max(contenders, key=lambda c: (_title_score(c[0].get("title") or "", res_title),
                                              c[0]["id"]))[0]
        for r, _ in contenders:
            if r["id"] in found and job_key(r) != job_key(best):
                contested.add(r["id"])
                if verbose:
                    print(f"    not linked (posting belongs to a closer title, #{best['id']} "
                          f"{best.get('title', '')[:40]}): {r['company']} - {r['title'][:50]} "
                          f"-> {found[r['id']][1]['url']}")
    stats["contested"] = len(contested)
    for jid, (row, result) in found.items():
        if jid in contested:
            no_match(row)
            continue
        had = row.get("direct_url") or ""
        upd, notes = plan_link(row, result, cols, linked_ids, today)
        if had and _url_key(had) == _url_key(result["url"]):
            stats["reverified"] += 1
        else:
            stats["linked"] += 1
        stats["date_kept"] += len(notes)
        pending[jid] = upd
        if verbose:
            sal = f" | {result['salary_raw']}" if result.get("salary_raw") else ""
            print(f"    {'linked' if apply else 'would link'}: {row['company']} - "
                  f"{row['title'][:50]} -> {result['url']} ({result['source']}){sal}")
            for n in notes:
                print(f"      note: {n}")
    if apply and pending:
        # One backup before the first write of the run (links and merges).
        backup = _backup(con, db_path).name
        stats["backup"] = backup
        if verbose:
            print(f"  Resolve: backed up jobs.db to {backup}")
        for jid, upd in pending.items():
            _update(con, jid, upd)
        con.commit()
    if apply:
        stats["targets_added"] = save_new_targets(_RUN.new_targets, verbose)
    elif verbose and _RUN.new_targets:
        print(f"  Resolve: would save {len(_RUN.new_targets)} careers page(s) to custom_targets.json: "
              + ", ".join(t["name"] for t in _RUN.new_targets.values()))
    if verbose:
        verb = "" if apply else "would be "
        print(f"  Resolve: {stats['linked']} {verb}linked, {stats['reverified']} re-verified, "
              f"{stats['discarded']} unverified links {verb}discarded, {stats['no_match']} no match "
              f"(retry in {DIRECT_RETRY_DAYS} days), {stats['retry']} left for the next run, "
              f"{stats['date_kept']} kept the board date (tier guard), "
              f"{stats.get('contested', 0)} not linked (posting went to a closer title)")
        if _RUN.paused:
            print(f"  Resolve: paused this run: {', '.join(sorted(_RUN.paused))}")
    if merge:
        stats["merge"] = merge_company_rows(db_path, apply=apply, verbose=verbose,
                                            pending=None if apply else pending,
                                            today=today_d, con=con, backup=backup or True)
    con.close()
    return stats


def verify_linkedin_jobs(limit: int = 100, verbose: bool = True) -> int:
    """Older entry point (LinkedIn rows only, applied). Returns the number linked."""
    stats = resolve_board_jobs(limit=limit, apply=True, verbose=verbose, sources=("linkedin",))
    return stats["linked"] + stats["reverified"]


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(
        description="Match board jobs (LinkedIn, BuiltIn, ...) to the company's own posting "
                    "(docs/specs/direct_apply.md). Dry run unless --apply.")
    parser.add_argument("--limit", type=int, default=150)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True,
                      help="Report what would be linked or merged (default)")
    mode.add_argument("--apply", action="store_true", help="Write links and merges (backs up jobs.db first)")
    parser.add_argument("--source", action="append",
                        help="Only these board sources (substring of jobs.source); repeatable")
    parser.add_argument("--merge-only", action="store_true", help="Only the R4 row merge")
    parser.add_argument("--no-merge", action="store_true", help="Skip the R4 row merge")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    if args.merge_only:
        merge_company_rows(apply=args.apply, verbose=not args.quiet)
    else:
        resolve_board_jobs(limit=args.limit, apply=args.apply, verbose=not args.quiet,
                           sources=args.source, merge=not args.no_merge)
