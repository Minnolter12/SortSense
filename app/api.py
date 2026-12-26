"""
SortSense REST API, for this computer only.

Start it with ``python -m app.main --serve``; interactive documentation is at /docs.

    GET  /health   — liveness probe
    POST /analyze  — upload a document and receive structured analysis; moves nothing
    everything else — see app/service_api.py

/analyze orchestrates the existing pipeline:
    uploaded file
    → temporary storage
    → ingestion (NormalizedDocument)
    → offline analysis (DocumentAnalysis)
    → deterministic validation (ValidationResult)
    → organization decision (OrganizationDecision)
    → JSON response

No business logic lives here — all processing is delegated to existing modules.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import __version__
from app.analysis_models import DocumentAnalysis
from app.analyzer import safe_analyze_document
from app.ingestion import ingest_file
from app.ocr import IMAGE_EXTENSIONS
from app.organizer import decide
from app.pipeline import SUPPORTED_EXTS
from app.service_api import LocalOnly, router
from app.validation import validate_analysis

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Allowed upload extensions and size cap
# ---------------------------------------------------------------------------

_ALLOWED_EXTENSIONS = SUPPORTED_EXTS | {f".{e}" for e in IMAGE_EXTENSIONS}
_MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(
    title="SortSense",
    description="Privacy-first local file intelligence API.",
    version=__version__,
)
app.add_middleware(LocalOnly)
# A frontend served from another port of this computer (a development server, for example)
app.add_middleware(CORSMiddleware, allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
                   allow_methods=["*"], allow_headers=["Content-Type"])
app.include_router(router)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _check_extension(filename: str) -> str:
    """Return the lower-cased extension or raise 415 if unsupported."""
    ext = Path(filename).suffix.lower()
    if ext not in _ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=(
                f"Unsupported file type '{ext}'. "
                f"Accepted: {', '.join(sorted(_ALLOWED_EXTENSIONS))}."
            ),
        )
    return ext.lstrip(".")


def _build_response(
    upload_name: str,
    ext: str,
    analysis: DocumentAnalysis,
    validation_valid: bool,
    validation_issues: list[str],
    org_category: str,
    org_filename: str,
    org_folder: str,
    org_action: str,
    org_confidence: float,
    org_reason: str,
    org_requires_review: bool,
) -> dict:
    return {
        "file": {
            "name": upload_name,
            "extension": ext,
        },
        "analysis": {
            "document_type":    analysis.document_type,
            "category":         analysis.category,
            "new_filename":     analysis.new_filename,
            "summary":          analysis.summary,
            "confidence":       analysis.confidence,
            "suggested_action": analysis.suggested_action,
        },
        "validation": {
            "valid":  validation_valid,
            "errors": validation_issues,
        },
        "organization": {
            "category":           org_category,
            "suggested_filename":  org_filename,
            "destination_folder":  org_folder,
            "action":             org_action,
            "confidence":         org_confidence,
            "reason":             org_reason,
            "requires_review":    org_requires_review,
        },
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/health", summary="Liveness probe")
def health() -> dict:
    """Return service health status."""
    return {"status": "ok"}


@app.post("/analyze", summary="Analyze an uploaded document")
def analyze(file: UploadFile = File(...)) -> JSONResponse:
    """
    Upload a document or a photo of one and receive a structured analysis.

    The full pipeline runs synchronously:
    ingestion → analysis → validation → organization decision.

    Files are written to a temporary directory and cleaned up on completion.
    No files are moved or deleted outside of the temp directory.
    """
    filename = file.filename or "upload"
    ext = _check_extension(filename)

    # --- read and size-check the upload ---
    content = file.file.read(_MAX_UPLOAD_BYTES + 1)
    if len(content) > _MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds the {_MAX_UPLOAD_BYTES // (1024*1024)} MB limit.",
        )
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )

    # --- write to a secure temporary directory ---
    tmp_dir = tempfile.mkdtemp(prefix="sortsense_")
    tmp_path = Path(tmp_dir) / Path(filename).name
    try:
        tmp_path.write_bytes(content)

        # 1. Ingest
        document = ingest_file(tmp_path)
        if document.extraction_status not in ("ok", "empty") and ext not in IMAGE_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Document ingestion failed: {document.extraction_status}.",
            )

        # 2. Analyse (deterministic; optional AI never makes this fail)
        analysis = safe_analyze_document(document)

        # 3. Validate
        validation = validate_analysis(document, analysis)

        # 4. Organize
        decision = decide(analysis, validation, original_extension=ext, original_name=Path(filename).name)

    finally:
        # Always clean up the temp directory
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return JSONResponse(
        content=_build_response(
            upload_name=filename,
            ext=ext,
            analysis=analysis,
            validation_valid=validation.valid,
            validation_issues=validation.issues,
            org_category=decision.category,
            org_filename=decision.suggested_filename,
            org_folder=decision.destination_folder,
            org_action=decision.action,
            org_confidence=decision.confidence,
            org_reason=decision.reason,
            org_requires_review=decision.requires_review,
        )
    )
