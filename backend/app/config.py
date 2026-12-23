"""Application configuration and constants."""

import math
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"

UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

# 20 MB — plenty for documents, small enough to keep the server safe.
MAX_FILE_SIZE = 20 * 1024 * 1024
# Bound the complete multipart body, including form framing and metadata.
MAX_REQUEST_SIZE = MAX_FILE_SIZE + 64 * 1024
# Bound the generated PDF response independently of the upload size.
MAX_OUTPUT_SIZE = 64 * 1024 * 1024

# Formats LibreOffice can convert to PDF.
ALLOWED_EXTENSIONS = {".docx", ".doc", ".odt", ".rtf", ".txt"}

# Keep memory-heavy LibreOffice workers bounded. The ingress proxy should also
# enforce request-body limits before forwarding uploads to this application.
MAX_CONCURRENT_CONVERSIONS = int(os.getenv("MAX_CONCURRENT_CONVERSIONS", "2"))
CONVERSION_QUEUE_WAIT_SECONDS = float(os.getenv("CONVERSION_QUEUE_WAIT_SECONDS", "0.1"))
CONVERSION_TIMEOUT_SECONDS = float(os.getenv("CONVERSION_TIMEOUT_SECONDS", "120"))
if not math.isfinite(CONVERSION_TIMEOUT_SECONDS) or CONVERSION_TIMEOUT_SECONDS <= 0:
    raise ValueError("CONVERSION_TIMEOUT_SECONDS must be a finite positive number")
if MAX_CONCURRENT_CONVERSIONS < 1:
    raise ValueError("MAX_CONCURRENT_CONVERSIONS must be at least 1")
if (
    not math.isfinite(CONVERSION_QUEUE_WAIT_SECONDS)
    or CONVERSION_QUEUE_WAIT_SECONDS < 0
):
    raise ValueError(
        "CONVERSION_QUEUE_WAIT_SECONDS must be a finite non-negative number"
    )
