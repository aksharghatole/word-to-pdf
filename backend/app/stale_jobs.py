"""Bounded cleanup of abandoned upload and conversion job artifacts."""

import os
import re
import shutil
import time
from pathlib import Path

from .config import ALLOWED_EXTENSIONS

_JOB_ID = re.compile(r"[0-9a-f]{32}")
_DEFAULT_MAX_AGE_SECONDS = 24 * 60 * 60
_DEFAULT_MAX_ENTRIES = 1000


def cleanup_stale_jobs(
    upload_dir: Path,
    output_dir: Path,
    *,
    max_age_seconds: int = _DEFAULT_MAX_AGE_SECONDS,
    max_entries: int = _DEFAULT_MAX_ENTRIES,
    now: float | None = None,
) -> int:
    """Delete a bounded number of old artifacts matching this app's UUID names.

    Conversion subprocesses have a 120-second timeout, so a 24-hour age floor
    cannot select a live job. Symlinks and unknown names are never followed or
    removed. The entry cap bounds work performed during application startup.
    """
    if max_age_seconds < 0 or max_entries < 0:
        raise ValueError("Cleanup limits must be non-negative")
    cutoff = (time.time() if now is None else now) - max_age_seconds
    removed = 0
    scanned = 0

    for directory, is_output in ((upload_dir, False), (output_dir, True)):
        if scanned >= max_entries:
            break
        try:
            entries = os.scandir(directory)
        except OSError:
            continue
        with entries:
            for entry in entries:
                if scanned >= max_entries:
                    break
                scanned += 1
                name = entry.name
                if is_output:
                    if not _JOB_ID.fullmatch(name):
                        continue
                else:
                    stem, suffix = os.path.splitext(name)
                    if (
                        not _JOB_ID.fullmatch(stem)
                        or suffix.lower() not in ALLOWED_EXTENSIONS
                    ):
                        continue
                try:
                    if entry.is_symlink():
                        continue
                    metadata = entry.stat(follow_symlinks=False)
                    if metadata.st_mtime >= cutoff:
                        continue
                    if is_output:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        shutil.rmtree(entry.path)
                    else:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        os.unlink(entry.path)
                    removed += 1
                except OSError:
                    # A concurrent worker may have already cleaned this artifact.
                    continue
    return removed
