"""
llm.py — one place to choose which LLM does the work
=====================================================
Bulk job scoring (scorer.py) can run on either:
  - "ollama": the local model on this PC (free, needs the Ollama app running)
  - "claude": the Claude API (paid per token, needs ANTHROPIC_API_KEY)

Settings are picked in the dashboard (AI Model page), which saves them to
llm_settings.json. Lookup order: environment variable, then llm_settings.json,
then C:\\TPM\\.env, then the default:
  TPM_LLM_PROVIDER     ollama | claude          (default: ollama)
  TPM_LLM_FALLBACK     1 = if Claude fails, try Ollama for that batch (default: 1)
  TPM_OLLAMA_MODEL     Ollama model for scoring (default: llama3.1:8b)
  TPM_CLAUDE_MODEL     Claude model for scoring (default: claude-haiku-5-5)
  TPM_CLAUDE_DEEP_MODEL  Claude model for deep_eval.py (default: claude-sonnet-5-5)
  ANTHROPIC_API_KEY    Claude API key. Never commit it; .env is gitignored.

Every call returns an LLMResult with the raw text plus timing, token counts and
cost, so the comparison script (scripts/compare_llm_providers.py) can report
real numbers.
"""
import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

_ENV_FILE = Path(__file__).parent / ".env"
_SETTINGS_FILE = Path(__file__).parent / "llm_settings.json"
# One JSON line per Claude call (cost log). Local only, gitignored. Never holds
# prompt text or the API key.
_USAGE_FILE = Path(__file__).parent / "llm_usage.jsonl"
_usage_lock = threading.Lock()

DEFAULT_PROVIDER     = "ollama"
DEFAULT_OLLAMA_MODEL = "llama3.1:8b"
DEFAULT_CLAUDE_MODEL = "claude-haiku-5-5"     # cheap and fast, for bulk scoring
DEFAULT_DEEP_MODEL   = "claude-sonnet-5-5"    # stronger, for one-job deep evals

# USD per 1M tokens (input, output), Claude API list prices as of 2026-11.
# Claude Haiku 5.5 is $0.10/$0.50 for prompts up to 100K tokens; scoring prompts
# are ~3K tokens, so the higher long-prompt rate never applies here.
PRICES = {
    "claude-haiku-5-5":  (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5":   (4.00, 20.00),
    "claude-haiku-4-5":  (1.00, 5.00),
}


def _env_file_values() -> dict:
    vals = {}
    try:
        text = _ENV_FILE.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return vals
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


# What the dashboard offers. Keep in sync with PRICES.
CLAUDE_MODELS = [
    {"id": "claude-haiku-5-5",  "label": "Claude Haiku 5.5",  "note": "Recommended. Fast, about $0.20 per 1,000 jobs"},
    {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5", "note": "Best explanations, about $2 per 1,000 jobs"},
]

# Dashboard field -> setting name
_UI_KEYS = {
    "provider":     "TPM_LLM_PROVIDER",
    "claude_model": "TPM_CLAUDE_MODEL",
    "ollama_model": "TPM_OLLAMA_MODEL",
    "fallback":     "TPM_LLM_FALLBACK",
}


def _settings_file_values() -> dict:
    try:
        data = json.loads(_SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: str(v) for k, v in data.items() if isinstance(k, str)} if isinstance(data, dict) else {}


def setting(name: str, default: str = "") -> str:
    """Environment variable, then llm_settings.json, then .env, then default."""
    v = os.environ.get(name)
    if v:
        return v.strip()
    v = _settings_file_values().get(name)
    if v:
        return v.strip()
    return _env_file_values().get(name) or default


def load_api_key() -> str:
    return setting("ANTHROPIC_API_KEY", "")


def get_provider() -> str:
    p = setting("TPM_LLM_PROVIDER", DEFAULT_PROVIDER).lower()
    return p if p in ("ollama", "claude") else DEFAULT_PROVIDER


def default_model(provider: str) -> str:
    if provider == "claude":
        return setting("TPM_CLAUDE_MODEL", DEFAULT_CLAUDE_MODEL)
    return setting("TPM_OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL)


def fallback_enabled() -> bool:
    return setting("TPM_LLM_FALLBACK", "1") not in ("0", "false", "no", "off")


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    pin, pout = PRICES.get(model, (0.0, 0.0))
    return (input_tokens * pin + output_tokens * pout) / 1_000_000


@dataclass
class LLMResult:
    text: str = ""
    provider: str = ""
    model: str = ""
    ok: bool = False
    error: str = ""
    seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    stop_reason: str = ""
    extra: dict = field(default_factory=dict)


class LLMError(RuntimeError):
    pass


def _call_ollama(prompt: str, model: str, num_ctx: int) -> LLMResult:
    import ollama
    r = ollama.chat(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        stream=False,
        options={"num_ctx": num_ctx, "temperature": 0.2},
    )
    def _get(k, default=0):
        try:
            return r[k] or default
        except (KeyError, TypeError):
            return getattr(r, k, default) or default
    return LLMResult(
        text=r["message"]["content"].strip(),
        provider="ollama", model=model, ok=True,
        input_tokens=int(_get("prompt_eval_count")),
        output_tokens=int(_get("eval_count")),
        stop_reason=str(_get("done_reason", "")),
    )


_client = None


def _claude_client():
    global _client
    if _client is None:
        key = load_api_key()
        if not key:
            raise LLMError("ANTHROPIC_API_KEY is not set in C:\\TPM\\.env")
        import anthropic
        _client = anthropic.Anthropic(api_key=key, max_retries=3, timeout=120)
    return _client


def _call_claude(prompt: str, model: str, max_tokens: int, effort: str,
                 json_schema: dict = None) -> LLMResult:
    client = _claude_client()
    output_config = {"effort": effort}
    if json_schema:
        # Structured output: the reply is guaranteed to match the schema, so
        # no score or reason field can go missing.
        output_config["format"] = {"type": "json_schema", "schema": json_schema}
    resp = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        output_config=output_config,
        messages=[{"role": "user", "content": prompt}],
    )
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
    u = resp.usage
    in_tok = (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) \
        + (getattr(u, "cache_creation_input_tokens", 0) or 0)
    out_tok = u.output_tokens or 0
    res = LLMResult(
        text=text, provider="claude", model=model, ok=True,
        input_tokens=in_tok, output_tokens=out_tok,
        cost_usd=cost_usd(model, in_tok, out_tok),
        stop_reason=resp.stop_reason or "",
    )
    if resp.stop_reason == "refusal":
        res.ok = False
        res.error = "refusal"
    return res


def new_run_id() -> str:
    """Groups the Claude calls of one scoring run in the cost log."""
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def log_usage(res: LLMResult, purpose: str = "other", run_id: str = None) -> None:
    """Append one line for a Claude call to llm_usage.jsonl. Never raises."""
    rec = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "purpose": purpose or "other",
        "run_id": run_id,
        "model": res.model,
        "input_tokens": int(res.input_tokens or 0),
        "output_tokens": int(res.output_tokens or 0),
        "cost_usd": round(float(res.cost_usd or 0.0), 6),
        "ok": bool(res.ok),
        "seconds": round(float(res.seconds or 0.0), 2),
    }
    try:
        line = json.dumps(rec) + "\n"
        with _usage_lock:
            with open(_USAGE_FILE, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass


def _read_usage() -> list:
    out = []
    try:
        with open(_USAGE_FILE, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    r["_ts"] = datetime.fromisoformat(r["ts"])
                    r["cost_usd"] = float(r.get("cost_usd") or 0)
                    out.append(r)
                except (ValueError, KeyError, TypeError):
                    continue   # skip malformed lines
    except OSError:
        pass
    return out


def usage_summary(now: datetime = None) -> dict:
    """Claude spend for the dashboard: today, last 7 days, this month, all time,
    this month by purpose, and the last scoring run."""
    now = now or datetime.now()
    rows = _read_usage()
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week0 = day0 - timedelta(days=6)
    month0 = day0.replace(day=1)

    def bucket(since):
        sel = [r for r in rows if since is None or r["_ts"] >= since]
        return {"cost_usd": round(sum(r["cost_usd"] for r in sel), 6), "calls": len(sel)}

    by_purpose = {}
    for r in rows:
        if r["_ts"] >= month0:
            b = by_purpose.setdefault(r.get("purpose") or "other", {"cost_usd": 0.0, "calls": 0})
            b["cost_usd"] = round(b["cost_usd"] + r["cost_usd"], 6)
            b["calls"] += 1

    last_run = None
    runs = [r for r in rows if r.get("purpose") == "scoring" and r.get("run_id")]
    if runs:
        rid = max(runs, key=lambda r: r["_ts"])["run_id"]
        sel = [r for r in runs if r["run_id"] == rid]
        last_run = {
            "run_id": rid,
            "ts": min(r["_ts"] for r in sel).isoformat(timespec="seconds"),
            "calls": len(sel),
            "tokens": sum(int(r.get("input_tokens") or 0) + int(r.get("output_tokens") or 0) for r in sel),
            "cost_usd": round(sum(r["cost_usd"] for r in sel), 6),
        }
    return {
        "today": bucket(day0), "last_7_days": bucket(week0),
        "this_month": bucket(month0), "all_time": bucket(None),
        "by_purpose_this_month": by_purpose, "last_scoring_run": last_run,
    }


def complete(prompt: str, provider: str = None, model: str = None, *,
             num_ctx: int = 8192, max_tokens: int = 8000, effort: str = "low",
             allow_fallback: bool = None, json_schema: dict = None,
             purpose: str = "other", run_id: str = None) -> LLMResult:
    """
    One prompt in, one LLMResult out. Never raises: failures come back with
    ok=False and error set, so callers can count them.

    If provider is "claude" and the call fails (no key, network, rate limit
    after retries), and fallback is enabled, the same prompt is retried once on
    Ollama and the result says provider="ollama" with extra["fell_back"]=True.
    """
    provider = (provider or get_provider()).lower()
    model = model or default_model(provider)
    if allow_fallback is None:
        allow_fallback = fallback_enabled()

    t0 = time.perf_counter()
    try:
        if provider == "claude":
            res = _call_claude(prompt, model, max_tokens, effort, json_schema)
        else:
            res = _call_ollama(prompt, model, num_ctx)
    except Exception as e:  # network, auth, model missing, Ollama not running
        res = LLMResult(provider=provider, model=model, ok=False,
                        error=f"{type(e).__name__}: {e}")
    res.seconds = time.perf_counter() - t0
    if provider == "claude":
        log_usage(res, purpose, run_id)   # Ollama is free, so it isn't logged

    if not res.ok and provider == "claude" and allow_fallback:
        fb = complete(prompt, "ollama", None, num_ctx=num_ctx, allow_fallback=False)
        fb.extra["fell_back"] = True
        fb.extra["claude_error"] = res.error
        return fb
    return res


# ── Dashboard settings ────────────────────────────────────────────────────────
def get_settings() -> dict:
    """What the dashboard shows. Never includes the API key itself."""
    key = load_api_key()
    locked = sorted(f for f, n in _UI_KEYS.items() if os.environ.get(n))
    return {
        "provider": get_provider(),
        "claude_model": setting("TPM_CLAUDE_MODEL", DEFAULT_CLAUDE_MODEL),
        "ollama_model": setting("TPM_OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL),
        "fallback": fallback_enabled(),
        "api_key_set": bool(key),
        "api_key_hint": ("…" + key[-4:]) if len(key) >= 12 else "",
        "claude_models": CLAUDE_MODELS,
        "locked_by_env": locked,   # fields an environment variable overrides
    }


def save_settings(changes: dict) -> dict:
    """Validate and save dashboard choices to llm_settings.json."""
    cur = _settings_file_values()
    if "provider" in changes:
        p = str(changes["provider"]).lower()
        if p not in ("ollama", "claude"):
            raise ValueError("provider must be 'ollama' or 'claude'")
        cur["TPM_LLM_PROVIDER"] = p
    if "claude_model" in changes:
        m = str(changes["claude_model"])
        if m not in {x["id"] for x in CLAUDE_MODELS}:
            raise ValueError(f"unknown Claude model: {m}")
        cur["TPM_CLAUDE_MODEL"] = m
    if "ollama_model" in changes:
        m = str(changes["ollama_model"]).strip()
        if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", m):
            raise ValueError("invalid Ollama model name")
        cur["TPM_OLLAMA_MODEL"] = m
    if "fallback" in changes:
        cur["TPM_LLM_FALLBACK"] = "1" if changes["fallback"] in (True, 1, "1", "true", "on") else "0"
    tmp = _SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, indent=2), encoding="utf-8")
    os.replace(tmp, _SETTINGS_FILE)
    return get_settings()


def save_api_key(key: str) -> None:
    """Write ANTHROPIC_API_KEY into .env, replacing the old line or adding one.
    Every other line of .env is kept as it was."""
    global _client
    key = (key or "").strip()
    if not re.fullmatch(r"sk-ant-[A-Za-z0-9_\-]{20,300}", key):
        raise ValueError("That doesn't look like a Claude API key (it should start with sk-ant-).")
    try:
        lines = _ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        lines = []
    out, done = [], False
    for line in lines:
        if re.match(r"\s*ANTHROPIC_API_KEY\s*=", line):
            if not done:
                out.append(f"ANTHROPIC_API_KEY={key}")
                done = True
            continue
        out.append(line)
    if not done:
        out.append(f"ANTHROPIC_API_KEY={key}")
    tmp = _ENV_FILE.with_name(".env.tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, _ENV_FILE)
    _client = None   # next call picks up the new key


def test_connection(provider: str = None) -> dict:
    """One tiny call with the current settings. Returns ok, seconds, error."""
    provider = provider or get_provider()
    res = complete("Reply with the single word OK.", provider, max_tokens=300,
                   num_ctx=2048, allow_fallback=False, purpose="test")
    return {"ok": res.ok, "provider": res.provider, "model": res.model,
            "seconds": round(res.seconds, 2), "error": res.error,
            "reply": res.text[:40], "cost_usd": round(res.cost_usd, 6)}
