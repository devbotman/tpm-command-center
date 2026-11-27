"""JD-xx cases (qa/test_cases.md): readable job-description summaries. No network, no Ollama."""
import json

import jd_summary as jd

LINKEDIN_STYLE = (
    "Senior TPM Skip to main content Sign in Join now "
    "As a Senior TPM you will lead the cloud migration program across four teams. "
    "You will run planning, track risks and report to directors. "
    "Acme is a great place to work. Acme is a great place to work. "
    "By clicking Continue to join or sign in, you agree to LinkedIn's User Agreement, Privacy Policy, and Cookie Policy. "
    "<br/>• 8+ years of technical program management experience<br/>• Experience with AWS"
)

GOOD = json.dumps({
    "summary": "Lead the cloud migration program across four teams.",
    "responsibilities": ["Run planning", "Track risks", "Report to directors", "a", "b", "c", "d"],
    "must_haves": ["8+ years TPM", "AWS"],
    "nice_to_haves": "Kubernetes",
    "experience": "8+ years",
    "pay": "",
})


def test_JD_01_clean_removes_page_chrome_and_duplicates():
    out = jd.clean_description(LINKEDIN_STYLE)
    low = out.lower()
    for junk in ("skip to main content", "join now", "user agreement", "cookie policy", "<br"):
        assert junk not in low
    assert "lead the cloud migration program" in low
    assert "8+ years of technical program management experience" in out
    assert out.count("Acme is a great place to work") == 1


def test_JD_02_parse_validates_and_caps():
    s = jd.parse_summary("Here you go:\n" + GOOD + "\nThanks")
    assert s["summary"].startswith("Lead the cloud")
    assert len(s["responsibilities"]) == 5
    assert s["nice_to_haves"] == ["Kubernetes"]
    assert s["experience"] == "8+ years" and s["pay"] == ""


def test_JD_03_parse_rejects_garbage():
    assert jd.parse_summary("") is None
    assert jd.parse_summary("no json here") is None
    assert jd.parse_summary("{not valid json}") is None
    assert jd.parse_summary(json.dumps({"summary": "", "responsibilities": [], "must_haves": []})) is None
    assert jd.parse_summary("[1, 2]") is None


def test_JD_04_summarize_sends_cleaned_text_only():
    seen = {}

    def chat(prompt):
        seen["prompt"] = prompt
        return GOOD

    out = jd.summarize_job({"title": "Senior TPM", "company": "Acme", "description": LINKEDIN_STYLE}, chat)
    assert out and out["must_haves"] == ["8+ years TPM", "AWS"]
    assert "Senior TPM at Acme" in seen["prompt"]
    posting = seen["prompt"].split("POSTING:", 1)[1].lower()
    assert "user agreement" not in posting and "join now" not in posting


def test_JD_05_too_little_text_skips_the_llm():
    calls = []
    out = jd.summarize_job({"title": "T", "company": "C", "description": "Sign in Join now"},
                           lambda p: calls.append(p) or GOOD)
    assert out is None and not calls
