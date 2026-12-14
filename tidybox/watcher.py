from __future__ import annotations

import inspect
import platform
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from tidybox.core import organize_directory, parse_date_bound

_EMPTY_SCAN_CACHE: dict[tuple[object, ...], int] = {}
_MTIME_SETTLE_NS = 2_000_000_000


def _escape_applescript(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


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
        safe_msg = _escape_applescript(message)
        safe_title = _escape_applescript(title)
        script = (
            f'display dialog "{safe_msg}" '
            f'with title "{safe_title}" '
            'buttons {"Skip", "Organize"} default button "Organize"'
        )
        result = subprocess.run(
            ["osascript", "-e", script],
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
) -> None:
    """Continuously check target_dir on an interval and prompt before organizing."""
    target_dir = target_dir.resolve()
    while True:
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
        time.sleep(interval_seconds)
