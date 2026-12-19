from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from tidybox import tray
from tidybox.watcher import DebouncedFolderWatcher


def test_event_watcher_triggers_and_debounces_burst(tmp_path: Path) -> None:
    calls = 0
    fired = threading.Event()

    def on_change() -> None:
        nonlocal calls
        calls += 1
        fired.set()

    watcher = DebouncedFolderWatcher(on_change=on_change, debounce_seconds=0.2)
    assert watcher.start(tmp_path, recursive=False)
    try:
        # Allow macOS FSEvents stream a brief moment to attach
        time.sleep(0.15)
        for i in range(5):
            (tmp_path / f"burst_{i}.txt").write_text(f"data {i}", encoding="utf-8")
            time.sleep(0.02)

        assert fired.wait(timeout=3.0), "Expected debounced watcher callback to fire"
        time.sleep(0.35)
        assert calls == 1
    finally:
        watcher.stop()


def test_event_watcher_ignores_hidden_and_managed_folders(tmp_path: Path) -> None:
    fired = threading.Event()
    (tmp_path / "Documents").mkdir()
    (tmp_path / "_duplicates").mkdir()

    watcher = DebouncedFolderWatcher(on_change=fired.set, debounce_seconds=0.15)
    assert watcher.start(tmp_path, recursive=True, ignore_roots={"Documents", "_duplicates", "Other"})
    try:
        time.sleep(0.15)
        (tmp_path / ".hidden_temp").write_text("ignore", encoding="utf-8")
        (tmp_path / "Documents" / "sorted.pdf").write_text("ignore", encoding="utf-8")
        (tmp_path / "_duplicates" / "dup.pdf").write_text("ignore", encoding="utf-8")

        assert not fired.wait(timeout=0.6), "Hidden and managed-folder writes should be ignored"
    finally:
        watcher.stop()


def test_event_watcher_suppression_blocks_self_triggered_events(tmp_path: Path) -> None:
    fired = threading.Event()

    watcher = DebouncedFolderWatcher(on_change=fired.set, debounce_seconds=0.15)
    assert watcher.start(tmp_path, recursive=False)
    try:
        time.sleep(0.15)
        with watcher.suppressed(cooldown_seconds=0.5):
            (tmp_path / "internal_move.txt").write_text("self", encoding="utf-8")

        assert not fired.wait(timeout=0.7), "Suppressed self-triggered writes should not wake watcher"
    finally:
        watcher.stop()


def test_save_prefs_writes_valid_json_atomically(tmp_path: Path, monkeypatch) -> None:
    prefs_file = tmp_path / ".tidybox_prefs.json"
    monkeypatch.setattr(tray, "PREFS_PATH", prefs_file)

    state = {
        "source_dir": str(tmp_path),
        "dest_dir": None,
        "dated": True,
        "date_by": "modified",
        "file_from": None,
        "file_to": None,
        "watch_start": None,
        "watch_end": None,
        "recursive": False,
        "auto_watch": True,
    }
    tray._save_prefs(state)

    assert prefs_file.exists()
    loaded = json.loads(prefs_file.read_text(encoding="utf-8"))
    assert loaded == state
    leftovers = [p for p in tmp_path.iterdir() if p.suffix == ".tmp"]
    assert leftovers == []
