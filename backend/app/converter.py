"""Document-to-PDF conversion via LibreOffice headless."""

import asyncio
import os
import signal
import shutil
import subprocess
import uuid
from pathlib import Path

from .config import OUTPUT_DIR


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

    job_id = uuid.uuid4().hex
    job_dir = output_dir / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    process_group = os.name == "posix"

    cmd = [
        soffice,
        "--headless",
        "--norestore",
        f"-env:UserInstallation={(job_dir / 'profile').as_uri()}",
        "--convert-to",
        "pdf",
        "--outdir",
        str(job_dir),
        str(input_path),
    ]

    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=process_group,
        )
        try:
            _, stderr = await asyncio.wait_for(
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
            raise ConversionError(
                f"LibreOffice exited with status {proc.returncode}: "
                f"{stderr.decode(errors='ignore').strip()[:1000]}"
            )

        pdfs = list(job_dir.glob("*.pdf"))
        if not pdfs:
            raise ConversionError("Conversion produced no PDF output.")

        return pdfs[0]
    except BaseException:
        if proc is not None and proc.returncode is None:
            _terminate_process(proc, process_group)
            await proc.communicate()
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
