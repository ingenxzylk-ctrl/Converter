"""
FastAPI Server for Lab Report Transformation & Re-branding Application.
100% Free, Local, No External APIs or LLMs.
"""

import os
import sys
import asyncio

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

import re
import json
import uuid
import time
import shutil
import logging
from typing import Dict, Any, List, Optional

from pathlib import Path

from fastapi import FastAPI, File, UploadFile, Request, Form, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from parser import process_document

logger = logging.getLogger("uvicorn.error")

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB per file
SESSION_TTL_SECONDS = 3600  # 1 hour retention

# Directory setup
BASE_DIR = Path(__file__).resolve().parent

# On serverless (Vercel / Lambda), workspace is read-only; use /tmp for uploads
if os.environ.get("VERCEL"):
    UPLOADS_DIR = Path("/tmp/uploads")
else:
    UPLOADS_DIR = BASE_DIR / "uploads"

TEMPLATES_DIR = BASE_DIR / "templates"
SAMPLE_DATA_DIR = Path("/tmp/sample_data")
STATIC_DIR = BASE_DIR / "static"

UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
SAMPLE_DATA_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="LabReport Transformer")

# CORS configuration (AUD-23): restrict origins via ALLOWED_ORIGINS env var if set
_raw_origins = (os.environ.get("ALLOWED_ORIGINS") or "").strip()
_allowed_origins = [o.strip() for o in _raw_origins.split(",") if o.strip()] if _raw_origins else [
    "http://127.0.0.1:8000",
    "http://localhost:8000",
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-API-Key"],
)

_rate_limit_buckets: Dict[str, List[float]] = {}
RATE_LIMIT_PER_MIN = int(os.environ.get("RATE_LIMIT_PER_MIN", "60"))


@app.middleware("http")
async def security_and_auth_middleware(request: Request, call_next):
    # Optional API key protection when APP_API_KEY is configured in environment
    api_key = (os.environ.get("APP_API_KEY") or "").strip()
    if api_key and request.url.path.startswith("/api/"):
        provided = request.headers.get("X-API-Key") or request.query_params.get("api_key") or ""
        if provided != api_key:
            return JSONResponse(status_code=401, content={"detail": "Unauthorized"})

    # Sliding-window per-IP rate limiting on /api/* (AUD-23)
    if request.url.path.startswith("/api/") and RATE_LIMIT_PER_MIN > 0:
        client_ip = request.client.host if request.client else "unknown"
        now = time.time()
        hits = [ts for ts in _rate_limit_buckets.get(client_ip, []) if now - ts < 60.0]
        if len(hits) >= RATE_LIMIT_PER_MIN:
            return JSONResponse(status_code=429, content={"detail": "Too many requests. Please try again shortly."})
        hits.append(now)
        _rate_limit_buckets[client_ip] = hits

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


# Mount static assets only (NEVER mount patient uploads publicly)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Setup Jinja2 templates
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _cleanup_old_sessions(base_dir: Path, ttl_seconds: int = SESSION_TTL_SECONDS) -> None:
    """Delete expired per-upload session directories older than ttl_seconds."""
    now = time.time()
    try:
        for child in base_dir.iterdir():
            if child.is_dir() and re.fullmatch(r'[0-9a-f]{32}', child.name):
                if (now - child.stat().st_mtime) > ttl_seconds:
                    shutil.rmtree(child, ignore_errors=True)
    except Exception as e:
        logger.warning(f"Session cleanup warning: {e}")


def _has_valid_magic_bytes(header: bytes, suffix: str) -> bool:
    if suffix == ".pdf":
        return header.startswith(b"%PDF-")
    if suffix == ".png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix in (".jpg", ".jpeg"):
        return header.startswith(b"\xff\xd8\xff")
    if suffix == ".webp":
        return len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    return False


def _validate_report_payload(payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object.")
    metadata = payload.get("metadata")
    tests = payload.get("tests")
    clinic = payload.get("clinic")
    if metadata is None:
        metadata = {}
    if tests is None:
        tests = []
    if clinic is None:
        clinic = {}
    if not isinstance(metadata, dict):
        raise ValueError("'metadata' must be a JSON object.")
    if not isinstance(tests, list) or not all(isinstance(t, dict) for t in tests):
        raise ValueError("'tests' must be a list of objects.")
    if not isinstance(clinic, dict):
        raise ValueError("'clinic' must be a JSON object.")
    return {"clinic": clinic, "metadata": metadata, "tests": tests}


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    """Render the main split-screen application."""
    return templates.TemplateResponse(
        request=request,
        name="index.html"
    )


@app.get("/api/preview-image/{session_id}/{filename}")
async def serve_preview_image(session_id: str, filename: str):
    """Serve rendered preview images strictly confined to a valid upload session directory."""
    if not re.fullmatch(r'[0-9a-f]{32}', session_id):
        raise HTTPException(status_code=400, detail="Invalid session identifier")
    safe_name = Path(filename).name
    if safe_name != filename or Path(safe_name).suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Invalid image filename")
    base = (UPLOADS_DIR / session_id).resolve()
    target = (base / safe_name).resolve()
    if not str(target).startswith(str(base) + os.sep) or not target.is_file():
        raise HTTPException(status_code=404, detail="Preview image not found")
    return FileResponse(str(target), headers={"X-Content-Type-Options": "nosniff"})


@app.post("/api/upload")
@app.post("/api/process")
async def upload_documents(files: List[UploadFile] = File(...)):
    """
    Receive one or multiple uploaded 3rd-party lab reports (PDFs and/or Images),
    validate type/magic bytes/size, isolate in a UUID session dir, parse in a worker thread.
    """
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded")

    _cleanup_old_sessions(UPLOADS_DIR)
    session_id = uuid.uuid4().hex
    session_dir = UPLOADS_DIR / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    preview_prefix = f"/api/preview-image/{session_id}"

    saved_paths = []
    try:
        for upload in files:
            if not upload.filename:
                continue
            filename = Path(upload.filename).name
            safe_filename = re.sub(r'[^a-zA-Z0-9_\-\.]', '_', filename)
            suffix = Path(safe_filename).suffix.lower()
            if suffix not in ALLOWED_EXTENSIONS:
                raise HTTPException(
                    status_code=415,
                    detail=f"Unsupported file type '{suffix or 'unknown'}'. Allowed: PDF, PNG, JPG, JPEG, WEBP."
                )

            data = await upload.read(MAX_UPLOAD_BYTES + 1)
            if len(data) == 0:
                raise HTTPException(status_code=400, detail=f"File '{safe_filename}' is empty.")
            if len(data) > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail=f"File '{safe_filename}' exceeds the 25 MB limit.")
            if not _has_valid_magic_bytes(data[:16], suffix):
                raise HTTPException(status_code=400, detail=f"File '{safe_filename}' is corrupted or does not match its extension.")

            target_path = session_dir / f"{uuid.uuid4().hex[:8]}_{safe_filename}"
            target_path.write_bytes(data)
            saved_paths.append(str(target_path))

        if not saved_paths:
            raise HTTPException(status_code=400, detail="No valid files received")

        from parser import process_multiple_documents
        result = await asyncio.to_thread(process_multiple_documents, saved_paths, str(session_dir), preview_prefix)
        return JSONResponse(content=result)
    except HTTPException:
        shutil.rmtree(session_dir, ignore_errors=True)
        raise
    except ValueError as e:
        shutil.rmtree(session_dir, ignore_errors=True)
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        shutil.rmtree(session_dir, ignore_errors=True)
        logger.error(f"Upload processing error: {e}", exc_info=True)
        if "pdfium" in str(e).lower() or "data format" in str(e).lower() or "password" in str(e).lower():
            raise HTTPException(status_code=400, detail="Could not read PDF. Ensure the file is a valid, unencrypted PDF.")
        raise HTTPException(status_code=500, detail="An unexpected error occurred while processing the document.")


@app.get("/api/sample")
async def get_sample():
    """
    Return parsed data from the pre-generated sample third-party lab report.
    Uses an isolated session directory so preview images resolve via /api/preview-image/.
    """
    _cleanup_old_sessions(UPLOADS_DIR)
    session_id = uuid.uuid4().hex
    session_dir = UPLOADS_DIR / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    preview_prefix = f"/api/preview-image/{session_id}"

    thyrocare_pdf = SAMPLE_DATA_DIR / "thyrocare_third_party_report.pdf"
    if thyrocare_pdf.exists():
        target_path = thyrocare_pdf
    else:
        target_path = SAMPLE_DATA_DIR / "third_party_lab_report.pdf"
        if not target_path.exists():
            from sample_generator import generate_sample_pdf
            generate_sample_pdf(str(target_path))

    try:
        result = await asyncio.to_thread(process_document, str(target_path), str(session_dir), preview_prefix)
        return JSONResponse(content=result)
    except Exception as e:
        shutil.rmtree(session_dir, ignore_errors=True)
        logger.error(f"Sample error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to load sample report.")


@app.post("/preview", response_class=HTMLResponse)
async def preview_branded_report(request: Request, data: str = Form(...)):
    """
    Render the verified data inside your custom laboratory report template.
    Ready for printing or saving directly to PDF (A4 format).
    """
    try:
        raw_payload = json.loads(data)
        payload = _validate_report_payload(raw_payload)
        clinic = payload["clinic"]
        metadata = payload["metadata"]
        tests = payload["tests"]

        from blood_tests_db import ensure_test_flag
        gender = metadata.get("gender", "")
        coll_hour = metadata.get("collection_hour")
        for t in tests:
            ensure_test_flag(t, gender=gender, collection_hour=coll_hour)

        flagged_tests = [t for t in tests if str(t.get("flag", "")).upper() in ["HIGH", "LOW", "ABNORMAL"]]

        template_name = "zylk_template.html" if (TEMPLATES_DIR / "zylk_template.html").exists() else "branded_report.html"
        tmap = {}
        for t in tests:
            param = t.get("parameter") or t.get("name") or ""
            tmap[param] = t
            tmap[param.upper()] = t
            tmap[re.sub(r'[^a-zA-Z0-9]', '', param).upper()] = t

        return templates.TemplateResponse(
            request=request,
            name=template_name,
            context={
                "clinic": clinic,
                "metadata": metadata,
                "tests": tests,
                "flagged_tests": flagged_tests,
                "tmap": tmap,
                "autoprint": request.query_params.get("autoprint") == "1"
            }
        )
    except (json.JSONDecodeError, ValueError) as e:
        return HTMLResponse(content=f"<h3>Invalid report payload: {str(e)}</h3>", status_code=400)
    except Exception as e:
        logger.error(f"Preview render error: {e}", exc_info=True)
        return HTMLResponse(content="<h3>Error rendering report template.</h3>", status_code=500)


@app.post("/api/export-pdf")
async def export_branded_pdf(request: Request):
    """
    Generate an official print-perfect PDF using headless Playwright (Chromium) when available.
    If Playwright or Chromium is not installed in the environment (e.g. Vercel serverless),
    gracefully returns the self-contained HTML for seamless high-fidelity browser Print to PDF.
    """
    import io
    from fastapi.responses import StreamingResponse, JSONResponse
    from export_service import generate_zylk_report_bytes, render_zylk_report_html

    try:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            raw_payload = await request.json()
        elif "multipart/form-data" in content_type or "application/x-www-form-urlencoded" in content_type:
            form = await request.form()
            raw_data = form.get("data", "{}")
            raw_payload = json.loads(raw_data) if isinstance(raw_data, str) else raw_data
        else:
            body = await request.body()
            raw_payload = json.loads(body.decode("utf-8"))

        payload = _validate_report_payload(raw_payload)
        metadata = payload["metadata"]
        patient_name = str(metadata.get("patient_name") or "patient").strip()
        safe_name = re.sub(r'[^a-zA-Z0-9_\-]', '_', patient_name) or "report"

        pdf_bytes = await asyncio.to_thread(generate_zylk_report_bytes, payload)

        if pdf_bytes:
            return StreamingResponse(
                io.BytesIO(pdf_bytes),
                media_type="application/pdf",
                headers={
                    "Content-Disposition": f'attachment; filename="report_{safe_name}.pdf"'
                }
            )

        html_content = await asyncio.to_thread(render_zylk_report_html, payload)
        return JSONResponse(
            status_code=200,
            content={
                "fallback": "client_print",
                "html": html_content,
                "filename": f"Diagnostic_Report_{safe_name}.pdf",
                "patient_name": patient_name,
                "message": "Playwright is not installed in this environment. Seamlessly activating high-fidelity browser Print to PDF."
            }
        )
    except (json.JSONDecodeError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid request payload: {str(e)}")
    except Exception as e:
        logger.error(f"PDF Generation Error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="PDF generation failed.")


@app.post("/api/export-word")
async def export_branded_word(request: Request):
    """
    Generate a branded .docx Word report from the current patient data.
    Mirrors the 3-tier structure of the PDF export.
    """
    import io
    from fastapi.responses import StreamingResponse
    from word_export import generate_word_report_bytes

    try:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            raw_payload = await request.json()
        else:
            body = await request.body()
            raw_payload = json.loads(body.decode("utf-8"))

        payload = _validate_report_payload(raw_payload)
        metadata = payload["metadata"]
        word_bytes = await asyncio.to_thread(generate_word_report_bytes, payload)

        patient_name = str(metadata.get("patient_name") or "patient").strip()
        safe_name = re.sub(r'[^a-zA-Z0-9_\-]', '_', patient_name) or "report"

        return StreamingResponse(
            io.BytesIO(word_bytes),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={
                "Content-Disposition": f'attachment; filename="report_{safe_name}.docx"'
            }
        )
    except (json.JSONDecodeError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid request payload: {str(e)}")
    except Exception as e:
        logger.error(f"Word Generation Error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Word generation failed.")


@app.post("/api/save-to-database")
async def save_to_database(request: Request):
    """
    Saves current patient report and tests into Supabase.
    PostgreSQL automatically partitions the row into male or female storage.
    """
    from db_service import save_report_to_supabase
    try:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            raw_payload = await request.json()
        else:
            body = await request.body()
            raw_payload = json.loads(body.decode("utf-8"))

        payload = _validate_report_payload(raw_payload)
        res = save_report_to_supabase(payload)
        if res.get("status") == "error":
            return JSONResponse(status_code=400, content=res)
        return JSONResponse(status_code=200, content=res)
    except (json.JSONDecodeError, ValueError) as e:
        return JSONResponse(status_code=400, content={"status": "error", "message": f"Invalid JSON payload: {str(e)}"})
    except Exception as e:
        logger.error(f"Database save error: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"status": "error", "message": "Failed to save record."})


if __name__ == "__main__":
    import uvicorn
    print("\n" + "="*60)
    print("LabReport Transformer is running!")
    print("Open your browser at: http://127.0.0.1:8000")
    print("="*60 + "\n")
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
