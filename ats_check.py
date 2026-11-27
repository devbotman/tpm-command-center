"""
ats_check.py — Resume ATS compatibility check
================================================
Two independent checks against a resume file:
  1. Parseability — will an ATS's document parser even read this file
     correctly? Flags the specific constructs (tables, headers/footers,
     image-only PDFs, missing standard section headers) that commonly get
     dropped or garbled on import by real ATS parsers.
  2. Keyword coverage — given a specific job's description, does the
     resume's actual extracted text contain the keywords that posting
     emphasizes? Literal substring matching, same mechanics an ATS keyword
     matcher uses (not semantic/synonym-aware).

This is a heuristic approximation, not a guarantee — Workday, Greenhouse,
iCIMS, and Taleo all parse differently from each other and from what's
checked here. Surface findings as "risk flags," not certainties.

No Flask dependency — pure functions, importable standalone or from server.py.
"""
import re
from pathlib import Path

from docx import Document

STANDARD_SECTIONS = ["experience", "education", "skills"]


def extract_text(path) -> str:
    """Extract plain text from a .docx or .pdf resume file."""
    path = Path(path)
    if path.suffix.lower() == ".docx":
        return _extract_docx_text(path)
    elif path.suffix.lower() == ".pdf":
        return _extract_pdf_text(path)
    raise ValueError(f"Unsupported resume format: {path.suffix}")


def _extract_docx_text(path: Path) -> str:
    doc = Document(str(path))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell.text.strip():
                    parts.append(cell.text)
    for section in doc.sections:
        for p in section.header.paragraphs:
            if p.text.strip():
                parts.append(p.text)
        for p in section.footer.paragraphs:
            if p.text.strip():
                parts.append(p.text)
    return "\n".join(parts)


def _extract_pdf_text(path: Path) -> str:
    import pdfplumber
    parts = []
    with pdfplumber.open(str(path)) as pdf:
        for page in pdf.pages:
            text = page.extract_text()
            if text:
                parts.append(text)
    return "\n".join(parts)


def check_parseability(path) -> list[dict]:
    """
    Static, per-file check — independent of any specific job.
    Returns a list of {severity: 'high'|'medium', message: str} findings.
    """
    path = Path(path)
    findings = []

    if path.suffix.lower() == ".docx":
        doc = Document(str(path))
        body_text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())

        if doc.tables:
            findings.append({
                "severity": "medium",
                "message": f"Contains {len(doc.tables)} table(s) — many ATS parsers drop or "
                           "scramble table content on import. Consider converting to plain "
                           "bullet lists if this section covers skills or experience.",
            })

        header_footer_text = []
        for section in doc.sections:
            header_footer_text += [p.text for p in section.header.paragraphs if p.text.strip()]
            header_footer_text += [p.text for p in section.footer.paragraphs if p.text.strip()]
        if header_footer_text:
            findings.append({
                "severity": "high",
                "message": "Contact info or content found in a header/footer — most ATS "
                            "parsers never read these at all. Move anything important "
                            "(name, phone, email) into the main document body.",
            })

        full_text = extract_text(path)
        if len(body_text.strip()) < 50 and len(full_text.strip()) > len(body_text.strip()):
            findings.append({
                "severity": "high",
                "message": "Body paragraph text is nearly empty even though the file has "
                            "content — likely text boxes or embedded objects, which most "
                            "ATS parsers cannot read at all.",
            })

    elif path.suffix.lower() == ".pdf":
        import pdfplumber
        with pdfplumber.open(str(path)) as pdf:
            page_count = len(pdf.pages)
            text = extract_text(path)
        if page_count > 0 and len(text.strip()) < 40 * page_count:
            findings.append({
                "severity": "high",
                "message": "Almost no extractable text relative to page count — this looks "
                            "like an image-only/scanned PDF. An ATS will see a blank resume. "
                            "Export from a real document instead of a scanned image.",
            })

    text_lower = extract_text(path).lower()
    missing_sections = [s for s in STANDARD_SECTIONS if s not in text_lower]
    if missing_sections:
        findings.append({
            "severity": "medium",
            "message": f"No section header found for: {', '.join(missing_sections)}. "
                       "ATS section-detection typically keys off these exact words "
                       "(e.g. 'Experience', 'Education', 'Skills').",
        })

    return findings


_KEYWORD_PROMPT = """Extract 10-15 SHORT keyword phrases from this job posting that an ATS keyword \
scanner would search for. Each phrase must be 1-4 words — a skill, tool, technology, or \
competency name, NOT a full sentence or responsibility description.

Good examples: "stakeholder management", "cross-functional leadership", "AWS", "Agile", \
"roadmap planning", "risk mitigation", "program management"
Bad examples (too long, do not do this): "Partner with engineering to drive features to \
completion", "Own communications about the team's work"

JOB POSTING:
{job_text}

Output ONLY a comma-separated list of short keyword phrases, nothing else."""


def extract_keywords(job_description: str, model: str = "llama3.1:8b") -> list[str]:
    """
    Pull short (1-4 word) ATS-style keyword phrases out of a job description.
    Deliberately NOT reusing server.py's original MUST_HAVE-extraction prompt
    verbatim — that prompt is fine when the output feeds another generative
    LLM call (Tailor's bullet rewriter) but fails here: postings written as
    full responsibility sentences ("Partner with engineering to drive
    features to completion...") get echoed back whole, and literal
    substring-matching a 15-word sentence against resume text always scores
    zero. This prompt explicitly demands short skill/tool phrases instead.
    """
    import ollama
    prompt = _KEYWORD_PROMPT.format(job_text=job_description[:2200])
    resp = ollama.chat(
        model=model, messages=[{"role": "user", "content": prompt}],
        options={"temperature": 0.1, "num_predict": 200}, stream=False,
    )
    raw = resp["message"]["content"].strip()
    return [k.strip() for k in raw.split(",") if k.strip() and len(k.strip().split()) <= 5]


def check_keyword_coverage(resume_text: str, job_description: str) -> dict:
    """
    Literal (lowercased, word-boundary) keyword matching — the same mechanics
    a real ATS keyword matcher uses, not semantic/synonym-aware matching.
    Extracts keywords from job_description internally via extract_keywords().

    Word-boundary, not plain substring: a short keyword like "AI" (the LLM
    does occasionally return bare 2-letter acronyms) would otherwise match
    inside unrelated words like "maintain" or "detail" — confirmed as a real
    false-positive source when the same substring approach was tested against
    the live job corpus in market_agent.py (inflated "AI" from a real rate to
    a bogus 82%).
    """
    keywords = extract_keywords(job_description)
    resume_lower = resume_text.lower()
    kw_list = [k.strip().lower() for k in keywords if k.strip()]
    matched = [k for k in kw_list if re.search(r"\b" + re.escape(k) + r"\b", resume_lower)]
    missing = [k for k in kw_list if k not in matched]
    score = int((len(matched) / max(len(kw_list), 1)) * 100) if kw_list else 0
    return {"score": score, "matched": matched, "missing": missing}
