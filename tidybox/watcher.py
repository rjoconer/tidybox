from __future__ import annotations

import inspect
import os
import platform
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator, Optional

from tidybox.core import (
    _is_month_year_folder,
    is_temporary_name,
    load_extension_map,
    organize_directory,
    parse_date_bound,
)

try:
    from watchdog.events import FileSystemEvent, FileSystemEventHandler
    from watchdog.observers import Observer
except ImportError:  # pragma: no cover - graceful polling fallback
    FileSystemEvent = object  # type: ignore[assignment,misc]
    FileSystemEventHandler = object  # type: ignore[assignment,misc]
    Observer = None  # type: ignore[assignment]

_EMPTY_SCAN_CACHE: dict[tuple[object, ...], int] = {}
_MTIME_SETTLE_NS = 2_000_000_000


def prompt_user_confirmation(
    target_dir: Path,
    file_count: int,
    dest_dir: Optional[Path] = None,
) -> bool:
    """Show a native OS confirmation dialog before organizing files."""
    title = "tidybox"
    dest_note = (
        f" into '{dest_dir.name}'"
        if dest_dir is not None and dest_dir.resolve() != target_dir.resolve()
        else ""
    )
    message = (
        f"tidybox found {file_count} unorganized file(s) in '{target_dir.name}'.\n\n"
        f"Would you like to organize them{dest_note} now?"
    )

    system = platform.system()

    if system == "Darwin":
        script = (
            "on run argv\n"
            "activate\n"
            "set msgText to item 1 of argv\n"
            "set titleText to item 2 of argv\n"
            'display dialog msgText with title titleText buttons {"Skip", "Organize"} default button "Organize"\n'
            "end run"
        )
        result = subprocess.run(
            ["osascript", "-e", script, "--", message, title],
            capture_output=True,
            text=True,
        )
        return result.returncode == 0 and "Organize" in result.stdout

    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        approved = messagebox.askyesno(title, message)
        root.destroy()
        return bool(approved)
    except Exception:
        answer = input(f"{message} [y/N]: ").strip().lower()
        return answer in {"y", "yes"}


def _call_prompt(
    prompt_fn: Callable[..., bool],
    target_dir: Path,
    file_count: int,
    dest_dir: Optional[Path],
) -> bool:
    """Support both 2-argument and 3-argument prompt functions cleanly."""
    sig = inspect.signature(prompt_fn)
    params = list(sig.parameters.values())
    accepts_three = len(params) >= 3 or any(
        p.kind == inspect.Parameter.VAR_POSITIONAL for p in params
    )
    if accepts_three:
        return prompt_fn(target_dir, file_count, dest_dir)
    return prompt_fn(target_dir, file_count)


def _compute_ignore_roots(config_path: Optional[Path] = None) -> set[str]:
    """Return top-level managed folder names so watcher ignores already-organized trees."""
    try:
        ext_map = load_extension_map(config_path)
        return {cat.split("/")[0] for cat in ext_map.values()} | {"Other", "_duplicates"}
    except Exception:
        return {"Other", "_duplicates"}


class _TidyboxEventHandler(FileSystemEventHandler):
    """Filters OS filesystem events and forwards relevant changes to DebouncedFolderWatcher."""

    def __init__(self, owner: "DebouncedFolderWatcher") -> None:
        super().__init__()
        self._owner = owner

    def on_created(self, event: FileSystemEvent) -> None:
        self._owner._handle_event(
            getattr(event, "src_path", None),
            bool(getattr(event, "is_directory", False)),
            is_modify=False,
        )

    def on_modified(self, event: FileSystemEvent) -> None:
        self._owner._handle_event(
            getattr(event, "src_path", None),
            bool(getattr(event, "is_directory", False)),
            is_modify=True,
        )

    def on_moved(self, event: FileSystemEvent) -> None:
        is_dir = bool(getattr(event, "is_directory", False))
        dest_path = getattr(event, "dest_path", None)
        src_path = getattr(event, "src_path", None)
        self._owner._handle_event(dest_path or src_path, is_dir, is_modify=False)


class DebouncedFolderWatcher:
    """Native OS filesystem watcher with burst debouncing and self-event suppression."""

    def __init__(
        self,
        on_change: Callable[[], None],
        debounce_seconds: float = 3.0,
    ) -> None:
        self._on_change = on_change
        self._debounce_seconds = max(0.05, debounce_seconds)
        self._lock = threading.Lock()
        self._observer = None
        self._timer: Optional[threading.Timer] = None
        self._watch_dir_str: Optional[str] = None
        self._recursive: bool = False
        self._ignore_roots: set[str] = {"Other", "_duplicates"}
        self._suppress_depth: int = 0
        self._suppress_until: float = 0.0

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._observer is not None and self._observer.is_alive()

    @contextmanager
    def suppressed(self, cooldown_seconds: float = 2.0) -> Iterator[None]:
        """Ignore filesystem events caused by tidybox's own moves/undos plus a short FSEvents settle window."""
        with self._lock:
            self._suppress_depth += 1
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        try:
            yield
        finally:
            with self._lock:
                self._suppress_depth = max(0, self._suppress_depth - 1)
                self._suppress_until = max(
                    self._suppress_until,
                    time.monotonic() + max(0.0, cooldown_seconds),
                )

    def start(
        self,
        watch_dir: Path,
        recursive: bool = False,
        ignore_roots: Optional[set[str]] = None,
    ) -> bool:
        """Start (or reconfigure) watching watch_dir. Returns False if OS watching is unavailable."""
        if Observer is None:
            return False

        resolved_str = os.path.realpath(str(watch_dir))
        if not os.path.isdir(resolved_str):
            self.stop()
            return False

        roots = set(ignore_roots) if ignore_roots is not None else {"Other", "_duplicates"}

        with self._lock:
            if (
                self._observer is not None
                and self._observer.is_alive()
                and self._watch_dir_str == resolved_str
                and self._recursive == recursive
            ):
                self._ignore_roots = roots
                return True

        self.stop()

        try:
            observer = Observer()
            handler = _TidyboxEventHandler(self)
            observer.schedule(handler, resolved_str, recursive=recursive)
            observer.daemon = True
            observer.start()
        except Exception:
            return False

        with self._lock:
            self._observer = observer
            self._watch_dir_str = resolved_str
            self._recursive = recursive
            self._ignore_roots = roots
        return True

    def stop(self) -> None:
        """Cancel any pending debounce timer and cleanly shut down the OS observer."""
        with self._lock:
            timer = self._timer
            self._timer = None
            observer = self._observer
            self._observer = None
            self._watch_dir_str = None

        if timer is not None:
            timer.cancel()
        if observer is not None:
            try:
                observer.stop()
                observer.join(timeout=2.0)
            except Exception:
                pass

    def _is_relevant_path(
        self,
        raw_path: object,
        is_directory: bool,
        is_modify: bool,
        watch_dir_str: str,
        recursive: bool,
        ignore_roots: set[str],
    ) -> bool:
        if not raw_path:
            return False
        if isinstance(raw_path, bytes):
            try:
                raw_path = os.fsdecode(raw_path)
            except Exception:
                return False
        if not isinstance(raw_path, str):
            return False

        # Ignore noisy directory-mtime modification events and all directory events in non-recursive mode
        if is_directory and (is_modify or not recursive):
            return False

        real_path = os.path.realpath(raw_path)
        try:
            rel = os.path.relpath(real_path, watch_dir_str)
        except ValueError:
            return False

        if rel in {".", ""}:
            return False
        parts = Path(rel).parts
        if not parts or parts[0] == "..":
            return False
        if any(part.startswith(".") or is_temporary_name(part) for part in parts):
            return False
        if not recursive and len(parts) > 1:
            return False
        if len(parts) > 1 or is_directory:
            top = parts[0]
            if top in ignore_roots or _is_month_year_folder(top):
                return False
        return True

    def _handle_event(self, raw_path: object, is_directory: bool, is_modify: bool) -> None:
        with self._lock:
            if self._suppress_depth > 0 or time.monotonic() < self._suppress_until:
                return
            watch_dir_str = self._watch_dir_str
            if watch_dir_str is None:
                return
            recursive = self._recursive
            ignore_roots = self._ignore_roots

        if not self._is_relevant_path(
            raw_path, is_directory, is_modify, watch_dir_str, recursive, ignore_roots
        ):
            return

        with self._lock:
            if self._suppress_depth > 0 or time.monotonic() < self._suppress_until:
                return
            if self._timer is not None:
                self._timer.cancel()
            timer = threading.Timer(self._debounce_seconds, self._fire_callback)
            timer.daemon = True
            self._timer = timer
            timer.start()

    def _fire_callback(self) -> None:
        with self._lock:
            self._timer = None
            if self._suppress_depth > 0 or time.monotonic() < self._suppress_until:
                return
        try:
            self._on_change()
        except Exception:
            pass


def run_watch_cycle(
    target_dir: Path,
    config_path: Optional[Path] = None,
    prompt_fn: Callable[..., bool] = prompt_user_confirmation,
    dest_dir: Optional[Path] = None,
    dated: bool = False,
    date_by: str = "modified",
    file_from: Optional[datetime | str] = None,
    file_to: Optional[datetime | str] = None,
    watch_start: Optional[datetime | str] = None,
    watch_end: Optional[datetime | str] = None,
    now: Optional[datetime] = None,
    recursive: bool = False,
) -> str:
    """Run a single check-and-prompt cycle within an optional active timetable.

    Returns: 'before_window', 'after_window', 'empty', 'skipped', or 'organized'.
    """
    current_dt = now or datetime.now()
    start_dt = (
        parse_date_bound(watch_start, is_end=False)
        if isinstance(watch_start, str)
        else watch_start
    )
    end_dt = (
        parse_date_bound(watch_end, is_end=True)
        if isinstance(watch_end, str)
        else watch_end
    )
    if start_dt is not None and end_dt is not None and start_dt > end_dt:
        raise ValueError("Watch start date (--start-on) cannot be after end date (--end-on).")

    if start_dt is not None and current_dt < start_dt:
        return "before_window"
    if end_dt is not None and current_dt > end_dt:
        return "after_window"

    resolved_target = target_dir.resolve()
    resolved_dest = dest_dir.resolve() if dest_dir is not None else None
    cache_key: Optional[tuple[object, ...]] = None
    target_mtime_ns: Optional[int] = None

    if not recursive and resolved_target.is_dir():
        try:
            target_mtime_ns = resolved_target.stat().st_mtime_ns
            resolved_cfg = config_path.resolve() if config_path is not None else None
            cfg_mtime_ns = (
                resolved_cfg.stat().st_mtime_ns
                if resolved_cfg is not None and resolved_cfg.exists()
                else None
            )
            cache_key = (
                str(resolved_target),
                str(resolved_dest) if resolved_dest is not None else None,
                str(resolved_cfg) if resolved_cfg is not None else None,
                cfg_mtime_ns,
                dated,
                date_by,
                str(file_from) if file_from is not None else None,
                str(file_to) if file_to is not None else None,
            )
            cached_mtime = _EMPTY_SCAN_CACHE.get(cache_key)
            if (
                cached_mtime is not None
                and cached_mtime == target_mtime_ns
                and (time.time_ns() - target_mtime_ns) > _MTIME_SETTLE_NS
            ):
                return "empty"
        except OSError:
            cache_key = None

    planned = organize_directory(
        resolved_target,
        config_path=config_path,
        dry_run=True,
        dest_dir=resolved_dest,
        dated=dated,
        date_by=date_by,
        file_from=file_from,
        file_to=file_to,
        recursive=recursive,
    )
    if not planned:
        if cache_key is not None and target_mtime_ns is not None:
            _EMPTY_SCAN_CACHE[cache_key] = target_mtime_ns
        return "empty"

    if cache_key is not None:
        _EMPTY_SCAN_CACHE.pop(cache_key, None)

    if _call_prompt(prompt_fn, resolved_target, len(planned), resolved_dest):
        organize_directory(
            resolved_target,
            config_path=config_path,
            dry_run=False,
            dest_dir=resolved_dest,
            dated=dated,
            date_by=date_by,
            file_from=file_from,
            file_to=file_to,
            recursive=recursive,
        )
        return "organized"

    return "skipped"


def watch_directory(
    target_dir: Path,
    interval_seconds: int = 1800,
    config_path: Optional[Path] = None,
    on_status: Optional[Callable[[str], None]] = None,
    dest_dir: Optional[Path] = None,
    dated: bool = False,
    date_by: str = "modified",
    file_from: Optional[datetime | str] = None,
    file_to: Optional[datetime | str] = None,
    watch_start: Optional[datetime | str] = None,
    watch_end: Optional[datetime | str] = None,
    recursive: bool = False,
    debounce_seconds: float = 3.0,
) -> None:
    """Watch target_dir using native OS events (with interval fallback) and prompt before organizing."""
    target_dir = target_dir.resolve()
    wake_event = threading.Event()
    folder_watcher = DebouncedFolderWatcher(
        on_change=wake_event.set,
        debounce_seconds=debounce_seconds,
    )
    folder_watcher.start(
        target_dir,
        recursive=recursive,
        ignore_roots=_compute_ignore_roots(config_path),
    )

    try:
        while True:
            wake_event.clear()
            with folder_watcher.suppressed():
                status = run_watch_cycle(
                    target_dir,
                    config_path=config_path,
                    dest_dir=dest_dir,
                    dated=dated,
                    date_by=date_by,
                    file_from=file_from,
                    file_to=file_to,
                    watch_start=watch_start,
                    watch_end=watch_end,
                    recursive=recursive,
                )
            if on_status:
                on_status(status)
            if status == "after_window":
                break
            wake_event.wait(interval_seconds)
    finally:
        folder_watcher.stop()
