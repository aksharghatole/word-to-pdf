"""FastAPI application entry point."""

import asyncio
import os
import uuid
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from .config import (
    ALLOWED_EXTENSIONS,
    CONVERSION_QUEUE_WAIT_SECONDS,
    MAX_CONCURRENT_CONVERSIONS,
    MAX_FILE_SIZE,
    MAX_REQUEST_SIZE,
    OUTPUT_DIR,
    UPLOAD_DIR,
)
from .converter import ConversionError, convert_to_pdf
from .request_limits import ConversionBodyLimit
from .stale_jobs import cleanup_stale_jobs

_conversion_slots = asyncio.Semaphore(MAX_CONCURRENT_CONVERSIONS)


def _cleanup_conversion_output(pdf_path: Path) -> None:
    """Remove the generated PDF and its now-empty per-conversion directory."""
    pdf_path.unlink(missing_ok=True)
    try:
        pdf_path.parent.rmdir()
    except OSError:
        pass


app = FastAPI(
    title="Word to PDF",
    description="Convert Word documents to PDF. Self-hosted, privacy-first.",
    version="0.1.0",
)
app.add_middleware(ConversionBodyLimit, max_bytes=MAX_REQUEST_SIZE)


@app.on_event("startup")
async def remove_stale_conversion_jobs() -> None:
    """Remove only old, app-owned job artifacts left by a process interruption."""
    cleanup_stale_jobs(UPLOAD_DIR, OUTPUT_DIR)


@app.get("/api/health")
async def health() -> dict[str, str]:
    """Liveness check. Returns OK if the app is running."""
    return {"status": "ok"}


@app.post("/api/convert")
async def convert(file: UploadFile = File(...)) -> FileResponse:
    """Convert an uploaded document to PDF and return it."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file provided.")

    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unsupported file type '{ext}'. "
                f"Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
            ),
        )

    # Reject excess work before reading the parsed upload or starting LibreOffice.
    # The body-limit middleware bounds the preceding multipart parsing step.
    try:
        await asyncio.wait_for(
            _conversion_slots.acquire(), timeout=CONVERSION_QUEUE_WAIT_SECONDS
        )
    except asyncio.TimeoutError as exc:
        raise HTTPException(
            status_code=503,
            detail="Converter is busy. Please retry shortly.",
            headers={"Retry-After": "1"},
        ) from exc

    input_path: Path | None = None
    try:
        # Read only one byte beyond the limit so oversized uploads cannot fill memory.
        contents = await file.read(MAX_FILE_SIZE + 1)
        if len(contents) > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=413,
                detail=f"File too large. Max {MAX_FILE_SIZE // (1024 * 1024)} MB.",
            )
        if not contents:
            raise HTTPException(status_code=400, detail="File is empty.")

        upload_id = uuid.uuid4().hex
        input_path = UPLOAD_DIR / f"{upload_id}{ext}"
        # Uploaded documents can contain sensitive content. Create them with
        # owner-only permissions rather than the process-wide default mode.
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        descriptor = os.open(input_path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as upload:
            upload.write(contents)

        try:
            pdf_path = await convert_to_pdf(input_path)
        except ConversionError as exc:
            # Converter diagnostics can contain private paths or document-derived text.
            raise HTTPException(
                status_code=500, detail="Conversion failed. Please try again."
            ) from exc
        finally:
            input_path.unlink(missing_ok=True)

        download_name = Path(file.filename).with_suffix(".pdf").name
        return FileResponse(
            pdf_path,
            media_type="application/pdf",
            filename=download_name,
            background=BackgroundTask(_cleanup_conversion_output, pdf_path),
        )
    finally:
        if input_path is not None:
            input_path.unlink(missing_ok=True)
        _conversion_slots.release()


# ---- Frontend --------------------------------------------------------------

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"


@app.get("/")
async def root() -> RedirectResponse:
    """Send visitors to the app."""
    return RedirectResponse(url="/app/")


if FRONTEND_DIR.exists():
    app.mount(
        "/app",
        StaticFiles(directory=FRONTEND_DIR, html=True),
        name="frontend",
    )
