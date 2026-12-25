"""Tests for bounded cleanup of abandoned conversion job artifacts."""

import os
import time
from pathlib import Path

from app.stale_jobs import cleanup_stale_jobs


def make_old(path: Path, age: int = 90_000) -> None:
    timestamp = time.time() - age
    os.utime(path, (timestamp, timestamp))


def test_removes_only_old_app_owned_uploads_and_output_jobs(tmp_path: Path) -> None:
    uploads = tmp_path / "uploads"
    outputs = tmp_path / "outputs"
    uploads.mkdir()
    outputs.mkdir()

    stale_upload = uploads / ("a" * 32 + ".docx")
    stale_upload.write_bytes(b"abandoned upload")
    make_old(stale_upload)
    recent_upload = uploads / ("b" * 32 + ".docx")
    recent_upload.write_bytes(b"active upload")
    unknown_upload = uploads / "notes.docx"
    unknown_upload.write_bytes(b"unrelated")
    make_old(unknown_upload)

    stale_output = outputs / ("c" * 32)
    stale_output.mkdir()
    (stale_output / "result.pdf").write_bytes(b"abandoned output")
    make_old(stale_output)
    recent_output = outputs / ("d" * 32)
    recent_output.mkdir()
    make_old(recent_output, age=10)
    unknown_output = outputs / "manual-folder"
    unknown_output.mkdir()
    make_old(unknown_output)

    removed = cleanup_stale_jobs(uploads, outputs)

    assert removed == 2
    assert not stale_upload.exists()
    assert not stale_output.exists()
    assert recent_upload.exists()
    assert recent_output.exists()
    assert unknown_upload.exists()
    assert unknown_output.exists()


def test_cleanup_skips_symlinks_and_respects_entry_budget(tmp_path: Path) -> None:
    uploads = tmp_path / "uploads"
    outputs = tmp_path / "outputs"
    uploads.mkdir()
    outputs.mkdir()
    external = tmp_path / "external.docx"
    external.write_bytes(b"must remain")
    link = uploads / ("e" * 32 + ".docx")
    try:
        link.symlink_to(external)
    except OSError:
        return
    make_old(link)

    first = outputs / ("f" * 32)
    first.mkdir()
    make_old(first)
    second = outputs / ("1" * 32)
    second.mkdir()
    make_old(second)

    removed = cleanup_stale_jobs(uploads, outputs, max_entries=2)

    assert removed == 1
    assert link.is_symlink()
    assert external.read_bytes() == b"must remain"
    assert not first.exists()
    assert second.exists()



def test_unknown_entries_consume_the_startup_scan_budget(tmp_path: Path) -> None:
    """Unrelated files cannot make startup cleanup scan an unbounded directory."""
    uploads = tmp_path / "uploads"
    outputs = tmp_path / "outputs"
    uploads.mkdir()
    outputs.mkdir()
    for index in range(5):
        (uploads / f"unrelated-{index}.txt").write_text("keep")
    stale = outputs / ("9" * 32)
    stale.mkdir()
    make_old(stale)

    removed = cleanup_stale_jobs(uploads, outputs, max_entries=3)

    assert removed == 0
    assert stale.exists()
    assert len(list(uploads.iterdir())) == 5


def test_cleanup_skips_symlinked_output_job_directories(tmp_path: Path) -> None:
    """A UUID-shaped output symlink must never redirect cleanup outside outputs."""
    uploads = tmp_path / "uploads"
    outputs = tmp_path / "outputs"
    uploads.mkdir()
    outputs.mkdir()
    external = tmp_path / "external-job"
    external.mkdir()
    sentinel = external / "keep.pdf"
    sentinel.write_bytes(b"private external output")
    link = outputs / ("2" * 32)

    try:
        link.symlink_to(external, target_is_directory=True)
    except OSError:
        return
    make_old(link)

    removed = cleanup_stale_jobs(uploads, outputs)

    assert removed == 0
    assert link.is_symlink()
    assert sentinel.read_bytes() == b"private external output"


def test_cleanup_rejects_negative_limits(tmp_path: Path) -> None:
    uploads = tmp_path / "uploads"
    outputs = tmp_path / "outputs"
    uploads.mkdir()
    outputs.mkdir()

    try:
        cleanup_stale_jobs(uploads, outputs, max_entries=-1)
    except ValueError as error:
        assert "non-negative" in str(error)
    else:
        raise AssertionError("Negative cleanup budget should be rejected")
