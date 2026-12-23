"""Tests for the LibreOffice conversion service."""

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from docx import Document

from app import converter
from app.converter import ConversionError, convert_to_pdf

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session", autouse=True)
def ensure_fixtures() -> None:
    """Generate a small .docx fixture once per test session."""
    FIXTURES.mkdir(exist_ok=True)
    docx_path = FIXTURES / "sample.docx"
    if not docx_path.exists():
        doc = Document()
        doc.add_heading("Word to PDF", level=1)
        doc.add_paragraph("This is a sample document for testing.")
        doc.add_paragraph("It should convert cleanly to PDF.")
        doc.save(docx_path)


@pytest.fixture
def sample_docx() -> Path:
    return FIXTURES / "sample.docx"


@pytest.mark.skipif(
    shutil.which("soffice") is None and shutil.which("libreoffice") is None,
    reason="LibreOffice not installed",
)
@pytest.mark.asyncio
async def test_convert_docx_to_pdf(sample_docx: Path, tmp_path: Path) -> None:
    """A .docx should convert to a valid PDF."""
    pdf = await convert_to_pdf(sample_docx, output_dir=tmp_path)

    assert pdf.exists()
    assert pdf.suffix == ".pdf"
    assert pdf.stat().st_size > 0

    # PDFs start with "%PDF-" magic bytes.
    with pdf.open("rb") as f:
        assert f.read(5) == b"%PDF-"


@pytest.mark.asyncio
async def test_convert_missing_file_raises(tmp_path: Path) -> None:
    """A missing input file should raise ConversionError."""
    with pytest.raises(ConversionError):
        await convert_to_pdf(tmp_path / "does-not-exist.docx", output_dir=tmp_path)


@pytest.mark.asyncio
async def test_partial_job_directory_setup_is_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure creating the second private directory must remove the first."""
    source = tmp_path / "input.docx"
    source.write_bytes(b"synthetic")
    output_dir = tmp_path / "outputs"
    real_mkdir = Path.mkdir

    def fail_tmp_directory(path: Path, *args, **kwargs):
        if path.name == "tmp" and path.parent.parent == output_dir:
            raise OSError("synthetic filesystem failure")
        return real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(converter, "_find_soffice", lambda: "soffice")
    monkeypatch.setattr(Path, "mkdir", fail_tmp_directory)

    with pytest.raises(OSError, match="synthetic filesystem failure"):
        await convert_to_pdf(source, output_dir=output_dir)

    assert list(output_dir.iterdir()) == []
    assert source.read_bytes() == b"synthetic"


@pytest.mark.asyncio
async def test_failed_conversion_discards_converter_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailedProcess:
        pid = 12345
        returncode = 1

        async def communicate(self) -> tuple[None, None]:
            return None, None

    process = FailedProcess()
    monkeypatch.setattr(converter, "_find_soffice", lambda: "soffice")
    create_process = AsyncMock(return_value=process)
    monkeypatch.setattr(converter.asyncio, "create_subprocess_exec", create_process)
    source = tmp_path / "private-name.docx"
    source.write_bytes(b"test")

    with pytest.raises(ConversionError, match="could not convert") as error:
        await convert_to_pdf(source, output_dir=tmp_path / "outputs")

    assert "private-name" not in str(error.value)
    kwargs = create_process.await_args.kwargs
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert list((tmp_path / "outputs").iterdir()) == []


@pytest.mark.asyncio
async def test_hung_conversion_is_terminated_and_job_files_are_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class HangingProcess:
        pid = 12345
        returncode = None
        killed = False

        async def communicate(self) -> tuple[bytes, bytes]:
            if self.killed:
                self.returncode = -9
                return b"", b""
            await asyncio.Event().wait()

    process = HangingProcess()
    monkeypatch.setattr(converter, "_find_soffice", lambda: "soffice")
    monkeypatch.setattr(converter, "CONVERSION_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(
        converter.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )

    def terminate(proc: HangingProcess, process_group: bool) -> None:
        proc.killed = True

    monkeypatch.setattr(converter, "_terminate_process", terminate)
    source = tmp_path / "input.docx"
    source.write_bytes(b"test")

    with pytest.raises(ConversionError, match="timed out"):
        await convert_to_pdf(source, output_dir=tmp_path / "outputs")

    assert list((tmp_path / "outputs").iterdir()) == []
    converter.asyncio.create_subprocess_exec.assert_awaited_once()


@pytest.mark.asyncio
async def test_success_removes_private_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "input.docx"
    source.write_bytes(b"synthetic")
    monkeypatch.setenv("APP_SECRET_TOKEN", "must-not-reach-converter")
    monkeypatch.setenv("PYTHONPATH", "/private/application/path")
    monkeypatch.setenv("LD_PRELOAD", "/private/loader/override")

    async def launch(*args, **kwargs):
        job_dir = Path(args[args.index("--outdir") + 1])
        env = kwargs["env"]
        assert env["HOME"] == str(job_dir / "home")
        assert env["TMPDIR"] == str(job_dir / "tmp")
        assert env["TMP"] == str(job_dir / "tmp")
        assert env["TEMP"] == str(job_dir / "tmp")
        assert "PATH" not in env or env["PATH"] == os.environ.get("PATH")
        assert "APP_SECRET_TOKEN" not in env
        assert "PYTHONPATH" not in env
        assert "LD_PRELOAD" not in env
        assert {
            "--nodefault",
            "--nolockcheck",
            "--nologo",
            "--nofirststartwizard",
        }.issubset(args)
        assert (job_dir / "home").is_dir()
        assert (job_dir / "tmp").is_dir()
        profile = job_dir / "profile"
        profile.mkdir()
        (profile / "settings.xml").write_text("synthetic profile")
        (job_dir / "input.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")

        class Process:
            returncode = 0

            async def communicate(self):
                return None, None

        return Process()

    monkeypatch.setattr(converter, "_find_soffice", lambda: "soffice")
    monkeypatch.setattr(converter.asyncio, "create_subprocess_exec", launch)
    pdf = await convert_to_pdf(source, output_dir=tmp_path / "outputs")

    assert list(pdf.parent.iterdir()) == [pdf]
    assert source.read_bytes() == b"synthetic"


@pytest.mark.parametrize(
    "payload",
    [b"", b"not a PDF", b"%PDF-1.4", b"%PDF-1.4\n%%EOF\ntruncated update", None],
)
@pytest.mark.asyncio
async def test_invalid_output_is_rejected_and_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload
) -> None:
    source = tmp_path / "input.docx"
    source.write_bytes(b"synthetic")

    async def launch(*args, **kwargs):
        job_dir = Path(args[args.index("--outdir") + 1])
        if payload is not None:
            (job_dir / "input.pdf").write_bytes(payload)

        class Process:
            returncode = 0

            async def communicate(self):
                return None, None

        return Process()

    monkeypatch.setattr(converter, "_find_soffice", lambda: "soffice")
    monkeypatch.setattr(converter.asyncio, "create_subprocess_exec", launch)
    with pytest.raises(ConversionError, match="PDF output"):
        await convert_to_pdf(source, output_dir=tmp_path / "outputs")
    assert list((tmp_path / "outputs").iterdir()) == []
    assert source.read_bytes() == b"synthetic"


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.asyncio
async def test_ambiguous_output_is_rejected_and_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, directory
) -> None:
    source = tmp_path / "input.docx"
    source.write_bytes(b"synthetic")

    async def launch(*args, **kwargs):
        job_dir = Path(args[args.index("--outdir") + 1])
        if directory:
            (job_dir / "input.pdf").mkdir()
        else:
            (job_dir / "input.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
            (job_dir / "extra.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")

        class Process:
            returncode = 0

            async def communicate(self):
                return None, None

        return Process()

    monkeypatch.setattr(converter, "_find_soffice", lambda: "soffice")
    monkeypatch.setattr(converter.asyncio, "create_subprocess_exec", launch)
    with pytest.raises(ConversionError, match="PDF output"):
        await convert_to_pdf(source, output_dir=tmp_path / "outputs")
    assert list((tmp_path / "outputs").iterdir()) == []
    assert source.read_bytes() == b"synthetic"


@pytest.mark.asyncio
async def test_symlink_output_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "input.docx"
    source.write_bytes(b"synthetic")
    external = tmp_path / "external.pdf"
    external.write_bytes(b"%PDF-1.4\n%%EOF\n")

    async def launch(*args, **kwargs):
        job_dir = Path(args[args.index("--outdir") + 1])
        try:
            (job_dir / "input.pdf").symlink_to(external)
        except OSError:
            pytest.skip("Symbolic links unavailable")

        class Process:
            returncode = 0

            async def communicate(self):
                return None, None

        return Process()

    monkeypatch.setattr(converter, "_find_soffice", lambda: "soffice")
    monkeypatch.setattr(converter.asyncio, "create_subprocess_exec", launch)
    with pytest.raises(ConversionError, match="invalid PDF output"):
        await convert_to_pdf(source, output_dir=tmp_path / "outputs")
    assert list((tmp_path / "outputs").iterdir()) == []
    assert external.read_bytes() == b"%PDF-1.4\n%%EOF\n"


@pytest.mark.asyncio
async def test_oversized_pdf_output_is_rejected_and_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "input.docx"
    source.write_bytes(b"synthetic")
    monkeypatch.setattr(converter, "MAX_OUTPUT_SIZE", 32)
    monkeypatch.setattr(converter, "_find_soffice", lambda: "soffice")

    async def launch(*args, **kwargs):
        job_dir = Path(args[args.index("--outdir") + 1])
        (job_dir / "input.pdf").write_bytes(b"%PDF-1.4\n" + b"x" * 32 + b"\n%%EOF\n")

        class Process:
            returncode = 0

            async def communicate(self):
                return None, None

        return Process()

    monkeypatch.setattr(converter.asyncio, "create_subprocess_exec", launch)
    with pytest.raises(ConversionError, match="exceeding the size limit"):
        await convert_to_pdf(source, output_dir=tmp_path / "outputs")
    assert list((tmp_path / "outputs").iterdir()) == []
    assert source.read_bytes() == b"synthetic"


@pytest.mark.asyncio
async def test_configured_timeout_terminates_process_and_cleans_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()

    class HangingProcess:
        pid = 12345
        returncode = None
        killed = False

        async def communicate(self):
            if self.killed:
                self.returncode = -9
                return b"", b""
            started.set()
            await asyncio.Event().wait()

    process = HangingProcess()

    def terminate(proc, process_group):
        proc.killed = True

    monkeypatch.setattr(converter, "_find_soffice", lambda: "soffice")
    monkeypatch.setattr(converter, "CONVERSION_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(
        converter.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )
    monkeypatch.setattr(converter, "_terminate_process", terminate)
    source = tmp_path / "timeout.docx"
    source.write_bytes(b"synthetic")

    with pytest.raises(ConversionError, match="timed out"):
        await convert_to_pdf(source, output_dir=tmp_path / "outputs")

    assert started.is_set()
    assert process.killed
    assert list((tmp_path / "outputs").iterdir()) == []
    assert source.read_bytes() == b"synthetic"


@pytest.mark.asyncio
async def test_cancelled_conversion_kills_process_and_removes_job_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Client/task cancellation must not leave LibreOffice or private job files behind."""
    started = asyncio.Event()

    class HangingProcess:
        pid = 12345
        returncode = None
        killed = False
        communicate_calls = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            self.communicate_calls += 1
            if self.killed:
                self.returncode = -9
                return b"", b""
            started.set()
            await asyncio.Event().wait()

    process = HangingProcess()
    monkeypatch.setattr(converter, "_find_soffice", lambda: "soffice")
    monkeypatch.setattr(
        converter.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )

    def terminate(proc: HangingProcess, process_group: bool) -> None:
        proc.killed = True

    monkeypatch.setattr(converter, "_terminate_process", terminate)
    source = tmp_path / "input.docx"
    source.write_bytes(b"synthetic")

    task = asyncio.create_task(convert_to_pdf(source, output_dir=tmp_path / "outputs"))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert process.killed
    assert process.communicate_calls == 2
    assert list((tmp_path / "outputs").iterdir()) == []
    assert source.read_bytes() == b"synthetic"


@pytest.mark.skipif(
    os.name != "posix" or not Path("/proc").is_dir(),
    reason="Process-group descendant verification requires POSIX /proc",
)
@pytest.mark.asyncio
async def test_termination_kills_converter_process_group_descendants() -> None:
    """A timed-out LibreOffice wrapper must not leave child processes running."""
    child_code = (
        "import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "time.sleep(30)"
    )
    child_launch = f"child = subprocess.Popen([sys.executable, '-c', {child_code!r}])"
    parent_code = "\n".join(
        [
            "import subprocess, sys, time",
            child_launch,
            "print(child.pid, flush=True)",
            "time.sleep(30)",
        ]
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        parent_code,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    assert process.stdout is not None
    child_line = await asyncio.wait_for(process.stdout.readline(), timeout=2)
    child_pid = int(child_line)

    converter._terminate_process(process, process_group=True)
    await asyncio.wait_for(process.wait(), timeout=2)

    # A killed orphan can briefly remain as a zombie until init reaps it.
    # Either state is no longer executing converter work.
    for _ in range(200):
        stat_path = Path(f"/proc/{child_pid}/stat")
        try:
            stat = stat_path.read_text()
        except OSError:
            # The child may exit between the existence check and opening /proc.
            break
        state = stat.rsplit(")", 1)[1].split()[0]
        if state == "Z":
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("Converter child process survived process-group kill")

    assert process.returncode is not None
    assert process.returncode < 0
