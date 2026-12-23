"""Tests for the HTTP API."""

import asyncio
import os
import stat
from pathlib import Path

import pytest
from docx import Document
from httpx import ASGITransport, AsyncClient

from app.main import app

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
async def client() -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def sample_docx_bytes() -> bytes:
    """Build a small .docx in memory and return its bytes."""
    FIXTURES.mkdir(exist_ok=True)
    path = FIXTURES / "api-sample.docx"
    if not path.exists():
        doc = Document()
        doc.add_heading("API Test", level=1)
        doc.add_paragraph("This document was uploaded via HTTP.")
        doc.save(path)
    return path.read_bytes()


async def test_health(client: AsyncClient) -> None:
    res = await client.get("/api/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


async def test_convert_docx(client: AsyncClient, sample_docx_bytes: bytes) -> None:
    res = await client.post(
        "/api/convert",
        files={
            "file": (
                "sample.docx",
                sample_docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert res.status_code == 200
    assert res.headers["content-type"] == "application/pdf"
    assert "sample.pdf" in res.headers.get("content-disposition", "")
    assert res.content[:5] == b"%PDF-"


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits required")
async def test_uploaded_document_is_created_with_owner_only_permissions(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.main as main

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    observed_modes: list[int] = []

    async def inspect_upload(source: Path) -> Path:
        observed_modes.append(stat.S_IMODE(source.stat().st_mode))
        job_dir = tmp_path / "output"
        job_dir.mkdir()
        result = job_dir / "result.pdf"
        result.write_bytes(b"%PDF-test")
        return result

    monkeypatch.setattr(main, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(main, "convert_to_pdf", inspect_upload)
    response = await client.post(
        "/api/convert",
        files={"file": ("private.docx", b"synthetic private content")},
    )

    assert response.status_code == 200
    assert observed_modes
    assert observed_modes[0] & 0o077 == 0
    assert list(upload_dir.iterdir()) == []


async def test_convert_rejects_bad_extension(client: AsyncClient) -> None:
    res = await client.post(
        "/api/convert",
        files={"file": ("virus.exe", b"MZ\x90\x00", "application/octet-stream")},
    )
    assert res.status_code == 400
    assert "Unsupported file type" in res.json()["detail"]


async def test_convert_rejects_oversized_file(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.main.MAX_FILE_SIZE", 10)
    res = await client.post(
        "/api/convert",
        files={"file": ("large.docx", b"x" * 11, "application/octet-stream")},
    )
    assert res.status_code == 413
    assert "File too large" in res.json()["detail"]


async def test_convert_cleans_generated_pdf_after_response(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    job_dir = tmp_path / "conversion"
    job_dir.mkdir()
    pdf_path = job_dir / "result.pdf"
    pdf_path.write_bytes(b"%PDF-test")

    async def fake_convert(_input_path: Path) -> Path:
        return pdf_path

    monkeypatch.setattr("app.main.convert_to_pdf", fake_convert)
    res = await client.post(
        "/api/convert",
        files={"file": ("example.docx", b"document", "application/octet-stream")},
    )

    assert res.status_code == 200
    assert res.content == b"%PDF-test"
    assert not pdf_path.exists()
    assert not job_dir.exists()


async def test_convert_rejects_empty_file(client: AsyncClient) -> None:
    res = await client.post(
        "/api/convert",
        files={"file": ("empty.docx", b"", "application/octet-stream")},
    )
    assert res.status_code == 400
    assert "empty" in res.json()["detail"].lower()


async def test_convert_hides_converter_diagnostics_from_client(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.converter import ConversionError

    async def fail_conversion(_input_path: Path) -> Path:
        raise ConversionError("private path /tmp/job-123; document text leaked")

    monkeypatch.setattr("app.main.convert_to_pdf", fail_conversion)
    res = await client.post(
        "/api/convert",
        files={"file": ("example.docx", b"document", "application/octet-stream")},
    )

    assert res.status_code == 500
    assert res.json()["detail"] == "Conversion failed. Please try again."
    assert "/tmp/job-123" not in res.text
    assert "document text leaked" not in res.text


async def test_convert_rejects_requests_when_worker_capacity_is_full(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.main._conversion_slots", asyncio.Semaphore(0))
    res = await client.post(
        "/api/convert",
        files={"file": ("queued.docx", b"document", "application/octet-stream")},
    )
    assert res.status_code == 503
    assert res.headers["retry-after"] == "1"
    assert res.json()["detail"] == "Converter is busy. Please retry shortly."


async def test_cancelled_request_releases_capacity_and_removes_upload(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Cancellation at the HTTP boundary must release its slot and private upload."""
    import app.main as main

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    slots = asyncio.Semaphore(1)
    conversion_started = asyncio.Event()

    async def wait_for_cancellation(_input_path: Path) -> Path:
        conversion_started.set()
        await asyncio.Event().wait()
        raise AssertionError("Conversion should be cancelled")

    monkeypatch.setattr(main, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(main, "_conversion_slots", slots)
    monkeypatch.setattr(main, "convert_to_pdf", wait_for_cancellation)

    request = asyncio.create_task(
        client.post(
            "/api/convert",
            files={
                "file": (
                    "cancel-me.docx",
                    b"synthetic document",
                    "application/octet-stream",
                )
            },
        )
    )
    await asyncio.wait_for(conversion_started.wait(), timeout=1)
    assert len(list(upload_dir.iterdir())) == 1

    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request

    assert list(upload_dir.iterdir()) == []
    await asyncio.wait_for(slots.acquire(), timeout=0.1)
    slots.release()


async def test_simultaneous_conversions_never_exceed_worker_cap(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Concurrent uploads must queue behind the configured conversion semaphore."""
    import app.main as main

    monkeypatch.setattr(main, "_conversion_slots", asyncio.Semaphore(1))
    active = 0
    peak_active = 0
    completed: list[bytes] = []

    async def controlled_convert(input_path: Path) -> Path:
        nonlocal active, peak_active
        active += 1
        peak_active = max(peak_active, active)
        try:
            payload = input_path.read_bytes()
            await asyncio.sleep(0.03)
            job_dir = tmp_path / f"job-{len(completed)}"
            job_dir.mkdir()
            pdf_path = job_dir / "result.pdf"
            pdf_path.write_bytes(b"%PDF-" + payload + b"\n%%EOF")
            completed.append(payload)
            return pdf_path
        finally:
            active -= 1

    monkeypatch.setattr(main, "convert_to_pdf", controlled_convert)

    async def upload(name: str, payload: bytes):
        return await client.post(
            "/api/convert",
            files={"file": (name, payload, "application/octet-stream")},
        )

    first, second = await asyncio.gather(
        upload("first.docx", b"first"),
        upload("second.docx", b"second"),
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert {first.content, second.content} == {
        b"%PDF-first\n%%EOF",
        b"%PDF-second\n%%EOF",
    }
    assert peak_active == 1
    assert sorted(completed) == [b"first", b"second"]
    assert list(tmp_path.iterdir()) == []


async def test_cancelled_request_waiting_for_worker_slot_does_not_consume_capacity(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Cancelling while queued must not steal a later worker permit."""
    import app.main as main

    waiting = asyncio.Event()

    class ObservableSemaphore(asyncio.Semaphore):
        async def acquire(self) -> bool:
            waiting.set()
            return await super().acquire()

    slots = ObservableSemaphore(0)
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(main, "_conversion_slots", slots)
    monkeypatch.setattr(main, "UPLOAD_DIR", upload_dir)

    async def unexpected_conversion(_input_path: Path) -> Path:
        raise AssertionError("A cancelled queued request must not start conversion")

    monkeypatch.setattr(main, "convert_to_pdf", unexpected_conversion)
    request = asyncio.create_task(
        client.post(
            "/api/convert",
            files={"file": ("queued.docx", b"synthetic", "application/octet-stream")},
        )
    )
    await asyncio.wait_for(waiting.wait(), timeout=1)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request

    assert list(upload_dir.iterdir()) == []
    slots.release()
    await asyncio.wait_for(slots.acquire(), timeout=0.1)
    slots.release()
