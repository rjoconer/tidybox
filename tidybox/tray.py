from __future__ import annotations

import platform
import subprocess
import threading
from pathlib import Path
from typing import Optional

import pystray
from PIL import Image, ImageDraw

from tidybox.core import (
    find_duplicates,
    organize_directory,
    quarantine_duplicates,
    undo_last_transaction,
)
from tidybox.watcher import run_watch_cycle


def _notify(title: str, message: str) -> None:
    """Display a lightweight native alert for manual tray actions."""
    if platform.system() == "Darwin":
        script = f'display dialog "{message}" with title "{title}" buttons {{"OK"}} default button "OK"'
        subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
        return

    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        messagebox.showinfo(title, message)
        root.destroy()
    except Exception:
        print(f"[{title}] {message}")


def _create_tray_icon() -> Image.Image:
    """Generate a clean 64x64 folder-box icon for the menu bar / system tray."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Rounded dark-slate badge with an emerald accent bar
    draw.rounded_rectangle([6, 10, 58, 54], radius=12, fill=(30, 41, 59, 255))
    draw.rounded_rectangle([14, 18, 34, 25], radius=4, fill=(16, 185, 129, 255))
    draw.rounded_rectangle([14, 30, 50, 46], radius=6, fill=(248, 250, 252, 255))
    return img


def launch_tray(
    target_dir: Path,
    interval_minutes: int = 30,
    auto_watch: bool = True,
    config_path: Optional[Path] = None,
) -> None:
    """Run tidybox in the OS menu bar / system tray with manual + scheduled checks."""
    target_dir = target_dir.resolve()
    interval_seconds = max(60, interval_minutes * 60)
    state = {"auto_watch": auto_watch}
    stop_event = threading.Event()

    def _on_check_now(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        status = run_watch_cycle(target_dir, config_path=config_path)
        if status == "empty":
            _notify("tidybox", f"'{target_dir.name}' is already clean—no unorganized files found.")
        elif status == "organized":
            _notify("tidybox", f"Organized new files in '{target_dir.name}'.")

    def _on_dedupe_now(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        dups = find_duplicates(target_dir)
        if not dups:
            _notify("tidybox", f"No exact duplicates found in '{target_dir.name}'.")
            return
        moves = quarantine_duplicates(target_dir, dups)
        _notify("tidybox", f"Moved {len(moves)} duplicate(s) into '_duplicates/'.")

    def _on_undo(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        action, restored = undo_last_transaction(target_dir)
        if not action:
            _notify("tidybox", "Nothing to undo in this folder.")
        else:
            _notify("tidybox", f"Reverted '{action}': restored {restored} file(s).")

    def _toggle_auto_watch(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        state["auto_watch"] = not state["auto_watch"]

    def _on_quit(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        stop_event.set()
        icon.stop()

    def _background_scheduler() -> None:
        while not stop_event.wait(interval_seconds):
            if state["auto_watch"]:
                run_watch_cycle(target_dir, config_path=config_path)

    menu = pystray.Menu(
        pystray.MenuItem(f"Folder: {target_dir.name}", None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Check & Organize Now", _on_check_now),
        pystray.MenuItem("Quarantine Duplicates", _on_dedupe_now),
        pystray.MenuItem("Undo Last Action", _on_undo),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(
            f"Auto-Watch (Every {interval_minutes}m)",
            _toggle_auto_watch,
            checked=lambda item: state["auto_watch"],
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit tidybox", _on_quit),
    )

    scheduler_thread = threading.Thread(target=_background_scheduler, daemon=True)
    scheduler_thread.start()

    icon = pystray.Icon("tidybox", _create_tray_icon(), f"tidybox ({target_dir.name})", menu)
    icon.run()
