from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path

import pytest

from tidybox import core
from tidybox.watcher import DebouncedFolderWatcher


def test_organize_and_dedupe_ignore_active_downloads_and_office_locks(tmp_path: Path) -> None:
    (tmp_path / "video.mp4.crdownload").write_bytes(b"partial-1")
    (tmp_path / "archive.zip.part").write_bytes(b"partial-1")
    (tmp_path / "installer.dmg.opdownload").write_bytes(b"partial-2")
    (tmp_path / "scratch.tmp").write_bytes(b"partial-2")
    (tmp_path / "~$report.docx").write_bytes(b"lock-file")

    # Safari creates a .download directory bundle while downloading
    safari_bundle = tmp_path / "movie.mp4.download"
    safari_bundle.mkdir()
    (safari_bundle / "movie.mp4").write_bytes(b"in-progress")

    real_file = tmp_path / "finished.pdf"
    real_file.write_bytes(b"real-pdf")

    moved = core.organize_directory(tmp_path, dry_run=False, recursive=True)
    assert len(moved) == 1
    assert moved[0][0] == real_file
    assert (tmp_path / "video.mp4.crdownload").exists()
    assert (tmp_path / "~$report.docx").exists()
    assert (safari_bundle / "movie.mp4").exists()

    # Duplicate scan should also ignore identical partial downloads
    (tmp_path / "copy.crdownload").write_bytes(b"partial-1")
    dups = core.find_duplicates(tmp_path, recursive=True)
    assert dups == {}


def test_watcher_ignores_temp_download_until_renamed(tmp_path: Path) -> None:
    fired = threading.Event()
    watcher = DebouncedFolderWatcher(on_change=fired.set, debounce_seconds=0.15)
    assert watcher.start(tmp_path, recursive=False)
    try:
        time.sleep(0.15)
        partial = tmp_path / "notes.pdf.crdownload"
        partial.write_text("downloading...", encoding="utf-8")
        assert not fired.wait(timeout=0.5), "Active .crdownload file should not wake watcher"

        # Browser finishes download and renames to final filename
        partial.rename(tmp_path / "notes.pdf")
        assert fired.wait(timeout=3.0), "Final renamed file should wake watcher"
    finally:
        watcher.stop()


def test_organize_skips_locked_file_and_logs_only_succeeded_moves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = tmp_path / "a_locked.pdf"
    unlocked = tmp_path / "b_ok.pdf"
    locked.write_text("busy", encoding="utf-8")
    unlocked.write_text("free", encoding="utf-8")

    real_move = shutil.move

    def flaky_move(src: str, dst: str):
        if Path(src).name == "a_locked.pdf":
            raise PermissionError("File is open in another program")
        return real_move(src, dst)

    monkeypatch.setattr(core.shutil, "move", flaky_move)

    moved = core.organize_directory(tmp_path, dry_run=False)
    assert len(moved) == 1
    assert moved[0][0] == unlocked
    assert locked.exists()
    assert not unlocked.exists()

    action, restored = core.undo_last_transaction(tmp_path)
    assert action == "organize"
    assert restored == 1
    assert unlocked.exists()


def test_protected_system_directories_are_rejected(tmp_path: Path) -> None:
    # Safe temporary folder should pass
    assert core.validate_safe_directory(tmp_path) == tmp_path.resolve()

    # Raw home directory and filesystem root must be blocked
    with pytest.raises(ValueError):
        core.organize_directory(Path.home(), dry_run=True)

    root_dir = Path(tmp_path.anchor)
    with pytest.raises(ValueError):
        core.find_duplicates(root_dir)
