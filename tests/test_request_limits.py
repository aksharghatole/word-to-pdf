"""Regression tests for the ASGI conversion body limit."""

import asyncio
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.request_limits import ConversionBodyLimit


async def test_declared_size_is_rejected_before_reading_body() -> None:
    async def never_called(scope, receive, send):
        pytest.fail("Oversized request reached the application")

    limited = ConversionBodyLimit(never_called, max_bytes=128)

    async def never_read():
        pytest.fail("Oversized body was read")

    messages = []

    async def collect(message):
        messages.append(message)

    await limited(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/convert",
            "headers": [(b"content-length", b"129")],
        },
        never_read,
        collect,
    )

    assert messages[0]["status"] == 413


async def test_streamed_multipart_overflow_returns_413(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def never_convert(_source):
        pytest.fail("Oversized request reached the converter")

    monkeypatch.setattr("app.main.convert_to_pdf", never_convert)
    limited = ConversionBodyLimit(app, max_bytes=256)

    async def chunks():
        yield (
            b"--test\r\n"
            b'Content-Disposition: form-data; name="file"; filename="test.txt"\r\n'
            b"Content-Type: text/plain\r\n\r\n"
        )
        yield b"a" * 256
        pytest.fail("The parser consumed additional chunks after overflow")

    async with AsyncClient(
        transport=ASGITransport(app=limited), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/convert",
            headers={"Content-Type": "multipart/form-data; boundary=test"},
            content=chunks(),
        )

    assert response.status_code == 413
    assert response.json() == {"detail": "Request body too large."}


async def test_valid_multipart_and_health_still_work(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    result = job_dir / "output.pdf"
    result.write_bytes(b"%PDF-test")

    async def fake_convert(source):
        assert source.read_bytes() == b"document"
        return result

    monkeypatch.setattr("app.main.convert_to_pdf", fake_convert)
    limited = ConversionBodyLimit(app, max_bytes=1024)
    async with AsyncClient(
        transport=ASGITransport(app=limited), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/convert", files={"file": ("test.txt", b"document", "text/plain")}
        )
        health = await client.get("/api/health")

    assert response.status_code == 200
    assert response.content == b"%PDF-test"
    assert not job_dir.exists()
    assert health.json() == {"status": "ok"}


async def test_full_conversion_queue_returns_retryable_overload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A saturated converter rejects queued work without starting a job."""

    async def never_convert(_source):
        pytest.fail("A request rejected by the queue reached the converter")

    monkeypatch.setattr("app.main.convert_to_pdf", never_convert)
    monkeypatch.setattr("app.main._conversion_slots", asyncio.Semaphore(0))
    monkeypatch.setattr("app.main.CONVERSION_QUEUE_WAIT_SECONDS", 0.01)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/convert", files={"file": ("queued.docx", b"document")}
        )

    assert response.status_code == 503
    assert response.headers["retry-after"] == "1"
    assert response.json() == {"detail": "Converter is busy. Please retry shortly."}
