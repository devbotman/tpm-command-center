"""
common.py — Shared helpers used across every scraper
=======================================================
Single source of truth for salary parsing and TPM/PM role classification.
Previously duplicated (with drift) across scraper.py, job_boards.py,
ma_scraper.py, and custom_targets.py — consolidated here so a fix in one
place fixes it everywhere.

No imports from other TPM modules — pure functions only, safe for every
file to import without circular-import risk.
"""
import re

# ── Salary parsing ────────────────────────────────────────────────────────────

def parse_salary(text: str) -> tuple:
    """
    Handles all salary formats seen across sources:
      148,700.00 - 201,200.00 USD   Amazon decimal
      $130k - $180k
      $130,000 - $180,000
      130000 - 175000
    Returns (min, max, raw_display_string) or (None, None, "") if not found.
    """
    if not text:
        return None, None, ""
    # Strip thousand commas and decimal cents
    t = re.sub(r'(\d),(\d)', r'\1\2', str(text))
    t = re.sub(r'(\d+)\.(\d{2})(?!\d)', r'\1', t)

    patterns = [
        # bare 148700 - 201200  (Amazon after stripping)
        (r'(?<![\d.])(\d{5,6})\s*[-–—]+\s*(\d{5,6})(?![\d.])', 'full'),
        # $130k - $180k
        (r'\$?(\d+)[kK]\s*[-–—to]+\s*\$?(\d+)[kK]', 'k'),
        # $130000 - $180000
        (r'\$(\d{5,6})\s*[-–—to]+\s*\$(\d{5,6})', 'full'),
    ]
    for pat, mode in patterns:
        m = re.search(pat, t, re.IGNORECASE)
        if m:
            try:
                lo = int(m.group(1)) * (1000 if mode == 'k' else 1)
                hi = int(m.group(2)) * (1000 if mode == 'k' else 1)
            except ValueError:
                continue
            if 30000 <= lo <= 800000 and 30000 <= hi <= 800000 and lo <= hi:
                return lo, hi, f"${lo//1000}k–${hi//1000}k"

    m = re.search(r'\$(\d+)[kK]', t, re.IGNORECASE)
    if m:
        val = int(m.group(1)) * 1000
        if 30000 <= val <= 800000:
            return val, val, f"~${val//1000}k"
    return None, None, ""


# ── Role classification (TPM vs Product Manager) ─────────────────────────────

# Title keywords — Staff TPM level and above
TPM_KEYWORDS = [
    # Core TPM
    "technical program manager", "technical project manager",
    "tpm", "sr tpm", "senior tpm", "staff tpm", "principal tpm",
    "distinguished tpm",
    # Staff+ PM variants
    "staff program manager", "principal program manager",
    "distinguished program manager", "senior program manager",
    "staff technical program", "principal technical program",
    "senior technical program",
    # Engineering program management
    "engineering program manager", "senior engineering program",
    "staff engineering program", "principal engineering program",
    # Delivery / platform / release
    "technical delivery manager", "delivery manager",
    "platform program manager", "release program manager",
    "senior release manager",
    # Senior operations / portfolio
    "senior operations manager", "technical operations manager",
    "engineering operations manager",
    "program operations", "portfolio manager",
    # Director-tier leadership
    "director of program", "director of technical program",
    "associate director of program", "associate director of technical",
    "associate director, technical", "associate director technical",
    "associate director",
    "head of program",
]

# Title keywords — Senior Product Manager level and above
PM_KEYWORDS = [
    "senior product manager", "staff product manager",
    "principal product manager", "group product manager",
    "technical product manager", "product lead",
    "director of product", "head of product",
    "vp product", "vp of product",
]

# Signals that indicate a role is too junior, regardless of TPM/PM.
# Note: "associate" is intentionally excluded here — "Associate Director" is senior.
# Junior associate roles are caught by "associate program manager", "associate pm", etc.
_JUNIOR_SIGNALS = [
    "junior", "jr.", "jr ", "entry level", "entry-level",
    "intern", "internship", "co-op", "coordinator",
    "early career", "new grad", "graduate program",
    "associate program manager", "associate pm", "associate project manager",
    "associate product manager",
]

# Companies that use non-standard TPM title nomenclature.
# Keys are lowercase substrings matched against company_name.lower().
# Entries here BYPASS the standard TPM_KEYWORDS list for that company's TPM check.
# Keep these Senior+ only — junior filter still applies.
TITLE_OVERRIDE_MAP = {
    "fidelity": [
        "vp technical program manager", "principal program manager",
        "senior program manager", "senior technical program",
        "senior product manager", "program director", "portfolio manager",
        "senior it program manager",
    ],
    "boston scientific": [
        "sr. program manager", "senior program manager", "principal program manager",
        "senior project manager", "program director", "r&d program manager",
        "senior product manager",
    ],
    "thermo fisher": [
        "it program manager", "digital program manager", "global program manager",
        "senior program manager", "principal program manager",
        "technology program manager",
    ],
    "state street": [
        "senior program manager", "vp program manager", "principal program manager",
        "senior product manager", "senior project manager",
    ],
    "waters": [
        "program manager", "senior program manager", "principal program manager",
        "strategic operations", "enterprise program",
    ],
    "liberty mutual": [
        "senior technical lead", "senior it program manager",
        "senior program manager", "principal program manager",
    ],
    "john hancock": [
        "senior program manager", "it program manager",
        "technology program manager", "principal program manager",
    ],
    "wellington": [
        "technology program manager", "senior program manager",
        "principal program manager",
    ],
    "travelers": [
        "senior technology project manager", "it program manager",
        "senior program manager", "technology program manager",
    ],
    "manulife": [
        "senior program manager", "it program manager",
        "technology program manager",
    ],
}


def classify_role_type(title: str, company_name: str = "") -> str | None:
    """
    Returns "TPM", "PM", or None (too junior / no match).
    Junior roles are rejected regardless of company override.
    Company overrides apply to the TPM check only (existing behavior);
    PM_KEYWORDS is always checked as a fallback for companies without an override.
    TPM wins on ambiguous overlap (app's original focus).
    """
    t = title.lower()

    if any(sig in t for sig in _JUNIOR_SIGNALS):
        return None

    company_lower = company_name.lower()
    for key, override in TITLE_OVERRIDE_MAP.items():
        if key in company_lower:
            if any(kw in t for kw in override):
                return "TPM"
            if any(kw in t for kw in PM_KEYWORDS):
                return "PM"
            return None

    if any(kw in t for kw in TPM_KEYWORDS):
        return "TPM"
    if any(kw in t for kw in PM_KEYWORDS):
        return "PM"
    return None


def is_tpm_title(title: str, company_name: str = "") -> bool:
    """Backward-compatible boolean wrapper — True for TPM or PM match."""
    return classify_role_type(title, company_name) is not None
