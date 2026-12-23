"""Document-to-PDF conversion via LibreOffice headless."""

import asyncio
import os
import signal
import shutil
import subprocess
import uuid
from pathlib import Path

from .config import MAX_OUTPUT_SIZE, OUTPUT_DIR


class ConversionError(Exception):
    """Raised when LibreOffice fails to produce a PDF."""


CONVERSION_TIMEOUT_SECONDS = 120


def _terminate_process(proc: asyncio.subprocess.Process, process_group: bool) -> None:
    """Stop a timed-out LibreOffice process, including its children on POSIX."""
    try:
        if process_group and proc.pid is not None:
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except ProcessLookupError:
        pass


def _find_soffice() -> str | None:
    """Locate the LibreOffice binary on the system PATH."""
    for name in ("soffice", "libreoffice"):
        path = shutil.which(name)
        if path:
            return path
    return None


async def convert_to_pdf(
    input_path: Path,
    output_dir: Path = OUTPUT_DIR,
) -> Path:
    """Convert a document to PDF using LibreOffice headless.

    Args:
        input_path: Path to the source document.
        output_dir: Directory where the PDF should be written.

    Returns:
        Path to the generated PDF.

    Raises:
        ConversionError: If LibreOffice is missing or conversion fails.
    """
    soffice = _find_soffice()
    if soffice is None:
        raise ConversionError(
            "LibreOffice not installed. Install 'soffice' or run via Docker."
        )

    if not input_path.exists():
        raise ConversionError(f"Input file not found: {input_path}")

    if not input_path.is_file():
        raise ConversionError("Input must be a regular file.")

    job_id = uuid.uuid4().hex
    job_dir = output_dir.resolve() / job_id
    job_dir.mkdir(parents=True, mode=0o700, exist_ok=False)
    home_dir = job_dir / "home"
    temp_dir = job_dir / "tmp"
    try:
        home_dir.mkdir(mode=0o700)
        temp_dir.mkdir(mode=0o700)
    except BaseException:
        # Directory setup can fail before the subprocess lifecycle begins.
        # Do not leave a half-created private job behind.
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
    process_group = os.name == "posix"

    # Keep LibreOffice's per-job user state and scratch files inside the
    # private job directory instead of sharing the container user's defaults.
    # LibreOffice processes untrusted document content. Do not pass the
    # web application's credentials, cloud tokens, Python paths, or loader
    # overrides into that process. Retain only platform/runtime essentials.
    process_env = {
        key: os.environ[key]
        for key in ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "SYSTEMROOT", "WINDIR")
        if key in os.environ
    }
    process_env.update(
        {
            "HOME": str(home_dir),
            "TMPDIR": str(temp_dir),
            "TMP": str(temp_dir),
            "TEMP": str(temp_dir),
        }
    )

    cmd = [
        soffice,
        "--headless",
        "--norestore",
        "--nodefault",
        "--nolockcheck",
        "--nologo",
        "--nofirststartwizard",
        f"-env:UserInstallation={(job_dir / 'profile').as_uri()}",
        "--convert-to",
        "pdf",
        "--outdir",
        str(job_dir),
        str(input_path.resolve()),
    ]

    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=process_env,
            start_new_session=process_group,
        )
        try:
            await asyncio.wait_for(
                proc.communicate(), timeout=CONVERSION_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError as exc:
            _terminate_process(proc, process_group)
            await proc.communicate()
            raise ConversionError("LibreOffice conversion timed out.") from exc
        except asyncio.CancelledError:
            _terminate_process(proc, process_group)
            await proc.communicate()
            raise

        if proc.returncode != 0:
            # Do not buffer or expose document-derived converter diagnostics.
            raise ConversionError("LibreOffice could not convert the document.")

        pdfs = list(job_dir.glob("*.pdf"))
        if not pdfs:
            raise ConversionError("Conversion produced no PDF output.")

        # A successful exit does not guarantee a usable output file.
        if len(pdfs) != 1 or pdfs[0].is_symlink() or not pdfs[0].is_file():
            raise ConversionError("Conversion produced invalid PDF output.")
        output_size = pdfs[0].stat().st_size
        if output_size > MAX_OUTPUT_SIZE:
            raise ConversionError(
                "Conversion produced PDF output exceeding the size limit."
            )
        with pdfs[0].open("rb") as result:
            if result.read(5) != b"%PDF-":
                raise ConversionError("Conversion produced invalid PDF output.")
            result.seek(max(0, output_size - 1024))
            if not result.read().rstrip(b"\x00\t\n\x0c\r ").endswith(b"%%EOF"):
                raise ConversionError("Conversion produced invalid PDF output.")

        # LibreOffice has exited; its private profile is no longer needed.
        # Keep only the PDF for the response's post-download cleanup.
        profile = job_dir / "profile"
        if profile.exists():
            shutil.rmtree(profile)
        shutil.rmtree(home_dir, ignore_errors=True)
        shutil.rmtree(temp_dir, ignore_errors=True)
        return pdfs[0]
    except BaseException:
        if proc is not None and proc.returncode is None:
            _terminate_process(proc, process_group)
            await proc.communicate()
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
