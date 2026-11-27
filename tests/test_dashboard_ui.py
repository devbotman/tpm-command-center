"""Dashboard UI checks (UI-xx cases in qa/test_cases.md).

Static checks on dashboard.html: no browser or server needed, runs in well under a second.
Run: python -m pytest tests/test_dashboard_ui.py -q
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML_PATH = Path(__file__).resolve().parents[1] / "dashboard.html"
HTML = HTML_PATH.read_text(encoding="utf-8")
SCRIPTS = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", HTML, re.S)
JS = "\n".join(SCRIPTS)


def test_UI_01_every_getElementById_target_exists():
    """A missing id throws on click (e.g. the scraper auto-fix buttons had no heal-* elements)."""
    wanted = set(re.findall(r"getElementById\(\s*'([A-Za-z0-9_-]+)'\s*\)", JS))
    wanted |= set(re.findall(r'getElementById\(\s*"([A-Za-z0-9_-]+)"\s*\)', JS))
    defined = set(re.findall(r'\bid="([A-Za-z0-9_-]+)"', HTML))
    missing = sorted(wanted - defined)
    assert not missing, f"JS looks up ids that are not in the page: {missing}"


def test_UI_02_api_base_follows_page_origin():
    assert re.search(r"const API\s*=\s*location\.protocol\.startsWith\('http'\)\s*\?\s*location\.origin", JS), \
        "API base must come from location.origin so the phone (LAN) URL works"
    # localhost:5050 may appear only as the file:// fallback on the API line.
    bad = [l.strip() for l in JS.splitlines() if "localhost:5050" in l and "const API" not in l]
    assert not bad, f"hardcoded localhost API URL: {bad}"


def test_UI_03_phone_layout_and_menu():
    assert 'name="viewport"' in HTML
    assert "@media (max-width:820px)" in HTML
    assert re.search(r'class="mob-bar".*?classList\.toggle\(\'nav-open\'\)', HTML, re.S), "hamburger must toggle nav-open"
    assert 'class="sb-scrim"' in HTML
    go_body = re.search(r"function go\(page\) \{(.*?)\n\}", JS, re.S).group(1)
    assert "classList.remove('nav-open')" in go_body, "navigating must close the phone menu"


def test_UI_04_no_unexpected_external_resources():
    assert "/cdn-cgi/" not in HTML, "Cloudflare page-save leftovers"
    assert not re.search(r"<script[^>]+src=", HTML), "no external scripts; keep it LAN-only"
    # Only URLs the page actually loads or links to (src/href/fetch), not input placeholders.
    hosts = set(re.findall(r"""(?:src|href)=["'`]https?://([A-Za-z0-9.-]+)""", HTML))
    hosts |= set(re.findall(r"""fetch\(\s*["'`]https?://([A-Za-z0-9.-]+)""", JS))
    allowed = {"fonts.googleapis.com", "fonts.gstatic.com", "www.google.com", "localhost"}
    assert hosts <= allowed, f"unexpected hosts: {sorted(hosts - allowed)}"


def _profile_name_parts():
    """Name parts from the local profile.yml (gitignored), so the test never spells them out."""
    p = HTML_PATH.parent / "profile.yml"
    if not p.exists():
        return []
    import yaml
    name = ((yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("identity") or {}).get("name") or ""
    return [w for w in re.split(r"\s+", name.strip()) if len(w) > 2 and w.lower() != "your"]


def test_UI_05_no_personal_data():
    emails = [e for e in re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", HTML) if not e.endswith("example.com")]
    assert not emails, f"email addresses in page: {emails}"
    parts = _profile_name_parts()
    if not parts:
        pytest.skip("profile.yml missing: no name to check for")
    found = [w for w in parts if w in HTML or w.replace("'", "\\'") in HTML]
    assert not found, "the profile name appears in dashboard.html"


def test_UI_06_jobs_tabs_have_counts():
    for status in ["new", "applied", "interview", "offer", "rejected", "all"]:
        assert f'data-f="{status}"' in HTML, f"missing Jobs tab for {status}"
        assert f'id="cnt-{status}"' in HTML, f"missing count for {status} tab"


def test_UI_07_inline_handlers_call_defined_functions():
    called = set(re.findall(r'on(?:click|change|input|keydown)="(?:event\.stopPropagation\(\);)?\s*([A-Za-z_]\w*)\(', HTML))
    defined = set(re.findall(r"(?:async\s+)?function\s+([A-Za-z_]\w*)\s*\(", JS))
    defined |= set(re.findall(r"\b(?:let|const|var)\s+([A-Za-z_]\w*)\s*=", JS))
    builtins = {"confirm", "alert", "setTimeout", "go", "if", "document", "window", "this", "event", "navigator", "location"}
    missing = sorted(called - defined - builtins)
    assert not missing, f"handlers call undefined functions: {missing}"


def test_UI_08_scores_show_fit_and_want_separately():
    """Job rows show Fit and Want as two values (not one merged %); 0/blank = not scored."""
    assert re.search(r"function matchVal\(j\)\{.*?Number\(j\.score \|\| j\.fit_score \|\| 0\).*?return v > 0 \? v : null;", JS, re.S)
    assert "one('Fit', j.fit_score)" in JS and "one('Want', j.want_score)" in JS
    assert "Math.round(v * 10)" not in JS, "no percentage match badge"


# Wording and patterns from the third-party site the user shared as a style reference
# (Nov 2026). The design must stay original; see .claude/agents/design-originality-reviewer.md.
REFERENCE_PHRASES = [
    "Why this match", "Strong match", "Good match", "Fair match", "Pay not disclosed",
    "Search job title or company", "Apply on company site", "Apply on site", "Spotted ",
    "AI Auto-Apply", "Autofill Apply", "Company watchlist", "Invite friends", "+ Watch",
    "Sponsorship not stated", "Recommended", "All filters", "Employment type", "years experience",
    "(inferred)", "sponsor likely", "Sponsorship Not Required", "Invite & earn", "Refer & earn",
    "Join our community", "owl is on watch", "Agent Apply", "SuperAgent",
]


def test_UI_10_no_wording_copied_from_reference_site():
    page = re.sub(r"<script.*?</script>", "", HTML, flags=re.S) + JS
    hits = [p for p in REFERENCE_PHRASES if p.lower() in page.lower()]
    assert not hits, f"wording copied from the reference site: {hits}"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_UI_09_inline_script_parses(tmp_path):
    f = tmp_path / "dash.js"
    f.write_text(JS, encoding="utf-8")
    r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
