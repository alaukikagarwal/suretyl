from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import uvicorn
import os
from typing import List
from io import BytesIO

# Try importing PyPDF2 for PDF text extraction
try:
    import PyPDF2
    HAS_PYPDF2 = True
except ImportError:
    HAS_PYPDF2 = False

app = FastAPI(title="Suretyl – Legal & Property Rating MVP")

# Serve the frontend from /static
app.mount("/static", StaticFiles(directory="static"), name="static")


class RiskFlag(BaseModel):
    label: str          # e.g. "Encumbrance clause not clear"
    present: bool       # True = risk flag, False = positive point
    description: str    # Human-readable explanation


class RatingResponse(BaseModel):
    score: int          # 0–100
    band: str           # "Low risk (Preliminary)" etc.
    summary: str        # Short paragraph summary
    flags: List[RiskFlag]
    file_name: str


@app.get("/", response_class=HTMLResponse)
async def home():
    """Serve the basic UI from static/index.html."""
    with open("static/index.html", "r", encoding="utf-8") as f:
        return f.read()


def extract_text_from_pdf(data: bytes) -> str:
    """Extracts text from a PDF using PyPDF2."""
    if not HAS_PYPDF2:
        raise RuntimeError("PyPDF2 is not installed on the server.")
    reader = PyPDF2.PdfReader(BytesIO(data))
    text_parts = []
    for page in reader.pages:
        text_parts.append(page.extract_text() or "")
    return "\n".join(text_parts)


def simple_heuristic_rating(text: str) -> RatingResponse:
    """
    Simple heuristic engine for legal/property docs.
    This is a placeholder for your future AI/LLM v3 logic.
    """
    base_score = 75

    # ---- Length-based adjustment ----
    length = len(text)
    if length < 3000:
        base_score -= 10
        size_comment = "Document seems short; might lack important clauses."
    elif length > 20000:
        size_comment = "Document is detailed; but complexity may hide issues."
    else:
        base_score += 5
        size_comment = "Document length looks reasonable for preliminary checks."

    # ---- Keyword checks for common protections ----
    keywords = {
        "title_clear": ["clear title", "marketable title", "good and marketable"],
        "encumbrance": ["encumbrance", "no encumbrance", "free from encumbrances"],
        "indemnity": ["indemnity", "indemnified", "hold harmless"],
        "possession": ["vacant possession", "peaceful possession"],
        "litigation": ["no litigation", "not subject to any litigation", "no pending litigation"],
        "authority": ["full authority", "duly authorised", "authorized signatory", "authorised signatory"],
    }

    flags: List[RiskFlag] = []

    def has_any(text: str, options: list[str]) -> bool:
        lower = text.lower()
        return any(k.lower() in lower for k in options)

    # Title clarity
    if not has_any(text, keywords["title_clear"]):
        base_score -= 10
        title_flag = RiskFlag(
            label="Title clarity not obvious",
            present=True,
            description="Could not detect typical 'clear/marketable title' language."
        )
    else:
        title_flag = RiskFlag(
            label="Title clarity language present",
            present=False,
            description="Typical clear/marketable title wording appears to be present."
        )
    flags.append(title_flag)

    # Encumbrance
    if not has_any(text, keywords["encumbrance"]):
        base_score -= 8
        enc_flag = RiskFlag(
            label="Encumbrance not clearly addressed",
            present=True,
            description="No strong statement found about the property being free from encumbrances."
        )
    else:
        enc_flag = RiskFlag(
            label="Encumbrance clause present",
            present=False,
            description="Language regarding encumbrances appears in the document."
        )
    flags.append(enc_flag)

    # Indemnity
    if not has_any(text, keywords["indemnity"]):
        base_score -= 5
        indemnity_flag = RiskFlag(
            label="Indemnity language not obvious",
            present=True,
            description="No clear indemnity/hold harmless clause detected."
        )
    else:
        indemnity_flag = RiskFlag(
            label="Indemnity clause present",
            present=False,
            description="Some indemnity / hold harmless wording is present."
        )
    flags.append(indemnity_flag)

    # Possession
    if not has_any(text, keywords["possession"]):
        possession_flag = RiskFlag(
            label="Possession language not obvious",
            present=True,
            description="Terms about vacant / peaceful possession were not clearly detected."
        )
    else:
        base_score += 3
        possession_flag = RiskFlag(
            label="Possession clause present",
            present=False,
            description="Vacant / peaceful possession wording seems to be present."
        )
    flags.append(possession_flag)

    # Litigation
    if has_any(text, keywords["litigation"]):
        base_score += 4
        litigation_flag = RiskFlag(
            label="No litigation statement detected",
            present=False,
            description="The document appears to mention absence of litigation."
        )
    else:
        litigation_flag = RiskFlag(
            label="No clear litigation statement",
            present=True,
            description="Could not detect a clear clause about absence of litigation."
        )
    flags.append(litigation_flag)

    # Authority
    if has_any(text, keywords["authority"]):
        base_score += 3
        auth_flag = RiskFlag(
            label="Authority statements present",
            present=False,
            description="There is language about parties being duly authorised."
        )
    else:
        auth_flag = RiskFlag(
            label="Authority language unclear",
            present=True,
            description="No strong indication that signatories are duly authorised."
        )
    flags.append(auth_flag)

    # Clamp score
    base_score = max(0, min(100, base_score))

    # Risk band + summary
    if base_score >= 80:
        band = "Low risk (Preliminary)"
        summary = (
            "On a preliminary, automated reading, the document looks relatively well-structured "
            "and covers several key protections. This is not a substitute for legal due diligence."
        )
    elif base_score >= 60:
        band = "Medium risk (Preliminary)"
        summary = (
            "The document covers some important areas but appears to be missing or weakening "
            "a few key protections. Further legal review is recommended."
        )
    else:
        band = "Higher risk (Preliminary)"
        summary = (
            "Several key protections or clarity markers appear missing or weak. Strongly recommend "
            "detailed legal review and title diligence."
        )

    summary = f"{summary}\n\nSize check: {size_comment}"

    return RatingResponse(
        score=base_score,
        band=band,
        summary=summary,
        flags=flags,
        file_name=""  # we'll fill this at endpoint
    )


@app.post("/api/rate-document", response_model=RatingResponse)
async def rate_document(file: UploadFile = File(...)):
    """
    Main API: upload a document -> get back rating.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file uploaded")

    raw = await file.read()

    # Decide how to read based on extension
    ext = (file.filename.rsplit(".", 1)[-1]).lower() if "." in file.filename else ""
    if ext == "pdf":
        text = extract_text_from_pdf(raw)
    else:
        # fallback: treat as text
        text = raw.decode("utf-8", errors="ignore")

    if not text.strip():
        raise HTTPException(status_code=400, detail="Could not extract readable text from document.")

    rating = simple_heuristic_rating(text)
    rating.file_name = file.filename
    return rating


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=True)
