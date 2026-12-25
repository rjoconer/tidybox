from __future__ import annotations

import platform
import subprocess
from pathlib import Path
from typing import Optional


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

    if platform.system() == "Darwin":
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


def notify(title: str, message: str) -> None:
    """Display a lightweight native alert for manual tray actions."""
    if platform.system() == "Darwin":
        script = (
            "on run argv\n"
            "activate\n"
            "set msgText to item 1 of argv\n"
            "set titleText to item 2 of argv\n"
            'display dialog msgText with title titleText buttons {"OK"} default button "OK"\n'
            "end run"
        )
        subprocess.run(
            ["osascript", "-e", script, "--", message, title],
            capture_output=True,
            text=True,
        )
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


def prompt_text(title: str, prompt_message: str, default_text: str = "") -> Optional[str]:
    """Prompt the user for a short text input using a native dialog. Returns None if cancelled."""
    if platform.system() == "Darwin":
        script = (
            "on run argv\n"
            "activate\n"
            "set msgText to item 1 of argv\n"
            "set defaultVal to item 2 of argv\n"
            "set titleText to item 3 of argv\n"
            'display dialog msgText default answer defaultVal with title titleText buttons {"Cancel", "Save"} default button "Save"\n'
            "end run"
        )
        result = subprocess.run(
            ["osascript", "-e", script, "--", prompt_message, default_text, title],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            return None
        marker = "text returned:"
        if marker in result.stdout:
            return result.stdout.split(marker, 1)[1].strip()
        return ""

    try:
        import tkinter as tk
        from tkinter import simpledialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        answer = simpledialog.askstring(title, prompt_message, initialvalue=default_text)
        root.destroy()
        return answer
    except Exception:
        return None


def pick_folder(prompt_message: str, initial_dir: Optional[Path] = None) -> Optional[Path]:
    """Open a native OS directory picker dialog and return the chosen Path (or None if cancelled)."""
    if platform.system() == "Darwin":
        script = (
            "on run argv\n"
            "activate\n"
            "set promptText to item 1 of argv\n"
            "if (count of argv) > 1 then\n"
            "    set defaultLoc to (POSIX file (item 2 of argv)) as alias\n"
            "    return POSIX path of (choose folder with prompt promptText default location defaultLoc)\n"
            "else\n"
            "    return POSIX path of (choose folder with prompt promptText)\n"
            "end if\n"
            "end run"
        )
        cmd = ["osascript", "-e", script, "--", prompt_message]
        if initial_dir and initial_dir.is_dir():
            cmd.append(str(initial_dir))
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode == 0 and result.stdout.strip():
            return Path(result.stdout.strip()).resolve()
        return None

    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askdirectory(
            title=prompt_message,
            initialdir=str(initial_dir) if initial_dir else str(Path.home()),
        )
        root.destroy()
        return Path(chosen).resolve() if chosen else None
    except Exception:
        return None
