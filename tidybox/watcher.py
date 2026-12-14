from __future__ import annotations

import inspect
import platform
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from tidybox.core import organize_directory, parse_date_bound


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

    planned = organize_directory(
        target_dir,
        config_path=config_path,
        dry_run=True,
        dest_dir=dest_dir,
        dated=dated,
        date_by=date_by,
        file_from=file_from,
        file_to=file_to,
        recursive=recursive,
    )
    if not planned:
        return "empty"

    if _call_prompt(prompt_fn, target_dir.resolve(), len(planned), dest_dir):
        organize_directory(
            target_dir,
            config_path=config_path,
            dry_run=False,
            dest_dir=dest_dir,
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
