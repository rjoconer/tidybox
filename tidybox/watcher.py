from __future__ import annotations

import platform
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

from tidybox.core import organize_directory


def prompt_user_confirmation(target_dir: Path, file_count: int) -> bool:
    """Show a native OS confirmation dialog before organizing files."""
    title = "tidybox"
    message = (
        f"tidybox found {file_count} unorganized file(s) in '{target_dir.name}'.\n\n"
        "Would you like to organize them now?"
    )

    system = platform.system()

    # macOS: native AppleScript dialog (reliable and matches macOS UI)
    if system == "Darwin":
        script = (
            f'display dialog "{message}" '
            f'with title "{title}" '
            'buttons {"Skip", "Organize"} default button "Organize"'
        )
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
        )
        return result.returncode == 0 and "Organize" in result.stdout

    # Windows / Linux: built-in tkinter dialog with terminal fallback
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


def run_watch_cycle(
    target_dir: Path,
    config_path: Optional[Path] = None,
    prompt_fn: Callable[[Path, int], bool] = prompt_user_confirmation,
) -> str:
    """Run a single check-and-prompt cycle. Returns: 'empty', 'skipped', or 'organized'."""
    planned = organize_directory(target_dir, config_path=config_path, dry_run=True)
    if not planned:
        return "empty"

    if prompt_fn(target_dir.resolve(), len(planned)):
        organize_directory(target_dir, config_path=config_path, dry_run=False)
        return "organized"

    return "skipped"


def watch_directory(
    target_dir: Path,
    interval_seconds: int = 1800,
    config_path: Optional[Path] = None,
    on_status: Optional[Callable[[str], None]] = None,
) -> None:
    """Continuously check target_dir on an interval and prompt before organizing."""
    target_dir = target_dir.resolve()
    while True:
        status = run_watch_cycle(target_dir, config_path=config_path)
        if on_status:
            on_status(status)
        time.sleep(interval_seconds)
