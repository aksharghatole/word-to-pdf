"""Concurrency regressions for isolated conversion jobs and the admission limit."""

import asyncio
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app import converter
from app.main import app


@pytest.mark.asyncio
async def test_parallel_converter_jobs_keep_profiles_and_outputs_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two overlapping synthetic LibreOffice jobs must never share output paths."""
    sources = [tmp_path / "alpha.docx", tmp_path / "beta.docx"]
    for source in sources:
        source.write_bytes(source.stem.encode())

    started = 0
    both_started = asyncio.Event()

    async def launch(*args, **kwargs):
        nonlocal started
        output_dir = Path(args[args.index("--outdir") + 1])
        source = Path(args[-1])
        profile_uri = next(
            arg
            for arg in args
            if arg.startswith("-env:UserInstallation=")
        )
        assert profile_uri.endswith((output_dir / "profile").as_uri())
        started += 1
        if started == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=1)
        (output_dir / f"{source.stem}.pdf").write_bytes(
            b"%PDF-1.4\n" + source.stem.encode() + b"\n%%EOF\n"
        )

        class Process:
            returncode = 0

            async def communicate(self):
                return None, None

        return Process()

    monkeypatch.setattr(converter, "_find_soffice", lambda: "soffice")
    monkeypatch.setattr(converter.asyncio, "create_subprocess_exec", launch)

    outputs = await asyncio.gather(
        *(
            converter.convert_to_pdf(source, output_dir=tmp_path / "outputs")
            for source in sources
        )
    )

    assert len({output.parent for output in outputs}) == 2
    assert {output.read_bytes() for output in outputs} == {
        b"%PDF-1.4\nalpha\n%%EOF\n",
        b"%PDF-1.4\nbeta\n%%EOF\n",
    }
    assert started == 2


@pytest.mark.asyncio
async def test_active_conversion_cap_rejects_overlapping_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second upload cannot start a converter while the only slot is occupied."""
    import app.main as main

    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0
    output = tmp_path / "first.pdf"
    output.write_bytes(b"%PDF-first")

    async def fake_convert(source: Path) -> Path:
        nonlocal calls
        calls += 1
        assert source.read_bytes() == b"first"
        started.set()
        await release.wait()
        return output

    monkeypatch.setattr(main, "_conversion_slots", asyncio.Semaphore(1))
    monkeypatch.setattr(main, "CONVERSION_QUEUE_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(main, "convert_to_pdf", fake_convert)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        first_request = asyncio.create_task(
            client.post("/api/convert", files={"file": ("first.docx", b"first")})
        )
        await asyncio.wait_for(started.wait(), timeout=1)
        second = await client.post(
            "/api/convert", files={"file": ("second.docx", b"second")}
        )
        release.set()
        first = await asyncio.wait_for(first_request, timeout=1)

    assert first.status_code == 200
    assert first.content == b"%PDF-first"
    assert second.status_code == 503
    assert second.headers["retry-after"] == "1"
    assert calls == 1
    assert main._conversion_slots._value == 1
