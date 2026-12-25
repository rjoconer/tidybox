from __future__ import annotations

import json
import platform
import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional

import pystray
from PIL import Image, ImageDraw

from tidybox.core import (
    _atomic_write_text,
    parse_date_bound,
    undo_last_transaction,
    validate_safe_directory,
)
from tidybox.watcher import (
    DebouncedFolderWatcher,
    _compute_ignore_roots,
    run_watch_cycle,
)

PREFS_PATH = Path.home() / ".tidybox_prefs.json"


def _format_dir_path(path_str: Optional[str], empty_label: str) -> str:
    """Format a directory path relative to ~/ for clear display in the tray menu."""
    if not path_str:
        return empty_label
    path = Path(path_str)
    home = Path.home()
    try:
        display = f"~/{path.relative_to(home)}" if path != home else "~"
    except ValueError:
        display = str(path)
    if len(display) > 38:
        return f".../{path.parent.name}/{path.name}"
    return display


def _load_prefs() -> dict:
    if not PREFS_PATH.exists():
        return {}
    try:
        return json.loads(PREFS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_prefs(state: dict) -> None:
    payload = {
        "source_dir": state["source_dir"],
        "dest_dir": state["dest_dir"],
        "dated": state["dated"],
        "date_by": state["date_by"],
        "file_from": state["file_from"],
        "file_to": state["file_to"],
        "watch_start": state["watch_start"],
        "watch_end": state["watch_end"],
        "recursive": state["recursive"],
        "auto_watch": state["auto_watch"],
    }
    PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(PREFS_PATH, json.dumps(payload, indent=2))


def _notify(title: str, message: str) -> None:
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


def _prompt_text(title: str, prompt_text: str, default_text: str = "") -> Optional[str]:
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
            ["osascript", "-e", script, "--", prompt_text, default_text, title],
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
        answer = simpledialog.askstring(title, prompt_text, initialvalue=default_text)
        root.destroy()
        return answer
    except Exception:
        return None


def _pick_folder(prompt_text: str, initial_dir: Optional[Path] = None) -> Optional[Path]:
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
        cmd = ["osascript", "-e", script, "--", prompt_text]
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
            title=prompt_text,
            initialdir=str(initial_dir) if initial_dir else str(Path.home()),
        )
        root.destroy()
        return Path(chosen).resolve() if chosen else None
    except Exception:
        return None


def _create_tray_icon() -> Image.Image:
    """Generate a compact 44x44 Retina-ready folder-box icon for the menu bar / tray."""
    img = Image.new("RGBA", (44, 44), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 7, 40, 37], radius=8, fill=(30, 41, 59, 255))
    draw.rounded_rectangle([10, 12, 23, 17], radius=3, fill=(16, 185, 129, 255))
    draw.rounded_rectangle([10, 21, 34, 32], radius=4, fill=(248, 250, 252, 255))
    return img


def _format_range(start_val: Optional[str], end_val: Optional[str], empty_label: str) -> str:
    if not start_val and not end_val:
        return empty_label
    return f"{start_val or 'Any'} -> {end_val or 'Any'}"


def launch_tray(
    target_dir: Optional[Path] = None,
    interval_minutes: int = 30,
    auto_watch: bool = True,
    config_path: Optional[Path] = None,
    dest_dir: Optional[Path] = None,
    dated: Optional[bool] = None,
    date_by: Optional[str] = None,
    file_from: Optional[str] = None,
    file_to: Optional[str] = None,
    watch_start: Optional[str] = None,
    watch_end: Optional[str] = None,
    recursive: Optional[bool] = None,
) -> None:
    """Run tidybox in the OS menu bar / system tray with live event watching, pickers, and timetables."""
    saved = _load_prefs()

    resolved_source = (
        target_dir.resolve()
        if target_dir is not None
        else Path(saved.get("source_dir", str(Path.home() / "Downloads"))).resolve()
    )
    resolved_dest = (
        str(dest_dir.resolve())
        if dest_dir is not None
        else saved.get("dest_dir")
    )

    state = {
        "source_dir": str(resolved_source),
        "dest_dir": resolved_dest,
        "dated": dated if dated is not None else saved.get("dated", True),
        "date_by": date_by if date_by is not None else saved.get("date_by", "modified"),
        "file_from": file_from if file_from is not None else saved.get("file_from"),
        "file_to": file_to if file_to is not None else saved.get("file_to"),
        "watch_start": watch_start if watch_start is not None else saved.get("watch_start"),
        "watch_end": watch_end if watch_end is not None else saved.get("watch_end"),
        "recursive": recursive if recursive is not None else saved.get("recursive", False),
        "auto_watch": auto_watch,
    }
    _save_prefs(state)

    interval_seconds = max(60, interval_minutes * 60)
    stop_event = threading.Event()
    wake_event = threading.Event()
    dialog_lock = threading.Lock()
    watcher_state = {"live": False}

    folder_watcher = DebouncedFolderWatcher(
        on_change=wake_event.set,
        debounce_seconds=3.0,
    )

    def _current_source() -> Path:
        return Path(state["source_dir"])

    def _current_dest() -> Optional[Path]:
        return Path(state["dest_dir"]) if state["dest_dir"] else None

    def _sync_watcher() -> None:
        """Start, reconfigure, or stop the native OS event watcher to match current state."""
        if state["auto_watch"]:
            watcher_state["live"] = folder_watcher.start(
                _current_source(),
                recursive=state["recursive"],
                ignore_roots=_compute_ignore_roots(config_path),
            )
        else:
            folder_watcher.stop()
            watcher_state["live"] = False

    def _run_async(
        fn: Callable[[pystray.Icon], None],
    ) -> Callable[[pystray.Icon, pystray.MenuItem], None]:
        """Run dialog-opening actions off the main UI thread so native buttons stay clickable."""
        def _handler(icon: pystray.Icon, item: pystray.MenuItem) -> None:
            def _worker() -> None:
                if not dialog_lock.acquire(blocking=False):
                    return
                try:
                    fn(icon)
                finally:
                    dialog_lock.release()

            threading.Thread(target=_worker, daemon=True).start()

        return _handler

    def _on_select_source(icon: pystray.Icon) -> None:
        chosen = _pick_folder(
            "Select the source directory for tidybox to check:",
            _current_source(),
        )
        if chosen and chosen.is_dir():
            try:
                chosen = validate_safe_directory(chosen)
            except ValueError as exc:
                _notify("tidybox - Protected Directory", str(exc))
                return
            state["source_dir"] = str(chosen)
            _save_prefs(state)
            _sync_watcher()
            icon.title = f"tidybox ({_format_dir_path(str(chosen), '')})"
            icon.update_menu()
            _notify("tidybox", f"Check directory set to:\n{chosen}")

    def _on_select_dest(icon: pystray.Icon) -> None:
        start = _current_dest() or _current_source()
        chosen = _pick_folder(
            "Select the save directory for organized files:",
            start,
        )
        if chosen and chosen.is_dir():
            try:
                chosen = validate_safe_directory(chosen)
            except ValueError as exc:
                _notify("tidybox - Protected Directory", str(exc))
                return
            state["dest_dir"] = str(chosen)
            _save_prefs(state)
            icon.update_menu()
            _notify("tidybox", f"Save directory set to:\n{chosen}")

    def _on_reset_dest(icon: pystray.Icon) -> None:
        state["dest_dir"] = None
        _save_prefs(state)
        icon.update_menu()
        _notify("tidybox", "Save directory reset: files will be organized inside the source directory.")

    def _on_set_file_dates(icon: pystray.Icon) -> None:
        start_in = _prompt_text(
            "tidybox - File Date Filter",
            "Enter START file date (YYYY-MM-DD), or leave blank for no lower limit:",
            state["file_from"] or "",
        )
        if start_in is None:
            return
        end_in = _prompt_text(
            "tidybox - File Date Filter",
            "Enter END file date (YYYY-MM-DD), or leave blank for no upper limit:",
            state["file_to"] or "",
        )
        if end_in is None:
            return

        new_from = start_in.strip() or None
        new_to = end_in.strip() or None
        try:
            start_dt = parse_date_bound(new_from, is_end=False) if new_from else None
            end_dt = parse_date_bound(new_to, is_end=True) if new_to else None
            if start_dt and end_dt and start_dt > end_dt:
                raise ValueError("Start date cannot be after end date.")
        except ValueError as exc:
            _notify("tidybox - Invalid Date", str(exc))
            return

        state["file_from"] = new_from
        state["file_to"] = new_to
        _save_prefs(state)
        icon.update_menu()
        _notify(
            "tidybox",
            f"File date filter set to: {_format_range(new_from, new_to, 'All Dates')}",
        )

    def _on_clear_file_dates(icon: pystray.Icon) -> None:
        state["file_from"] = None
        state["file_to"] = None
        _save_prefs(state)
        icon.update_menu()
        _notify("tidybox", "File date filter cleared (all file dates will be included).")

    def _on_set_timetable(icon: pystray.Icon) -> None:
        start_in = _prompt_text(
            "tidybox - Scan Timetable",
            "Enter scan START date (YYYY-MM-DD or YYYY-MM-DD HH:MM), or leave blank to start immediately:",
            state["watch_start"] or "",
        )
        if start_in is None:
            return
        end_in = _prompt_text(
            "tidybox - Scan Timetable",
            "Enter scan END date (YYYY-MM-DD or YYYY-MM-DD HH:MM), or leave blank for no end date:",
            state["watch_end"] or "",
        )
        if end_in is None:
            return

        new_start = start_in.strip() or None
        new_end = end_in.strip() or None
        try:
            start_dt = parse_date_bound(new_start, is_end=False) if new_start else None
            end_dt = parse_date_bound(new_end, is_end=True) if new_end else None
            if start_dt and end_dt and start_dt > end_dt:
                raise ValueError("Scan start date cannot be after scan end date.")
        except ValueError as exc:
            _notify("tidybox - Invalid Date", str(exc))
            return

        state["watch_start"] = new_start
        state["watch_end"] = new_end
        state["auto_watch"] = True
        _save_prefs(state)
        _sync_watcher()
        icon.update_menu()
        _notify(
            "tidybox",
            f"Scan timetable set to: {_format_range(new_start, new_end, 'Always Active')}",
        )

    def _on_clear_timetable(icon: pystray.Icon) -> None:
        state["watch_start"] = None
        state["watch_end"] = None
        _save_prefs(state)
        icon.update_menu()
        _notify("tidybox", "Scan timetable cleared (auto-watch runs whenever enabled).")

    def _on_check_now(icon: pystray.Icon) -> None:
        src = _current_source()
        dst = _current_dest()
        try:
            with folder_watcher.suppressed():
                status = run_watch_cycle(
                    src,
                    config_path=config_path,
                    dest_dir=dst,
                    dated=state["dated"],
                    date_by=state["date_by"],
                    file_from=state["file_from"],
                    file_to=state["file_to"],
                    recursive=state["recursive"],
                )
        except ValueError as exc:
            _notify("tidybox - Protected Directory", str(exc))
            return
        if status == "empty":
            _notify("tidybox", f"No matching unorganized files found in '{_format_dir_path(str(src), src.name)}'.")
        elif status == "organized":
            where = _format_dir_path(str(dst), dst.name) if dst else _format_dir_path(str(src), src.name)
            _notify("tidybox", f"Organized matching files into '{where}'.")

    def _on_dedupe_now(icon: pystray.Icon) -> None:
        from tidybox.core import find_duplicates, quarantine_duplicates

        src = _current_source()
        try:
            with folder_watcher.suppressed():
                dups = find_duplicates(src)
                if not dups:
                    _notify("tidybox", f"No exact duplicates found in '{_format_dir_path(str(src), src.name)}'.")
                    return
                moves = quarantine_duplicates(src, dups)
        except ValueError as exc:
            _notify("tidybox - Protected Directory", str(exc))
            return
        _notify("tidybox", f"Moved {len(moves)} duplicate(s) into '{src.name}/_duplicates/'.")

    def _on_undo(icon: pystray.Icon) -> None:
        src = _current_source()
        with folder_watcher.suppressed():
            action, restored = undo_last_transaction(src)
        if not action:
            _notify("tidybox", f"Nothing to undo for '{_format_dir_path(str(src), src.name)}'.")
        else:
            _notify("tidybox", f"Reverted '{action}': restored {restored} file(s).")

    def _toggle_recursive(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        state["recursive"] = not state["recursive"]
        _save_prefs(state)
        _sync_watcher()
        icon.update_menu()

    def _toggle_dated(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        state["dated"] = not state["dated"]
        _save_prefs(state)

    def _toggle_date_by(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        state["date_by"] = "now" if state["date_by"] == "modified" else "modified"
        _save_prefs(state)

    def _toggle_auto_watch(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        state["auto_watch"] = not state["auto_watch"]
        _save_prefs(state)
        _sync_watcher()
        icon.update_menu()

    def _on_quit(icon: pystray.Icon, item: pystray.MenuItem) -> None:
        stop_event.set()
        wake_event.set()
        folder_watcher.stop()
        icon.stop()

    _sync_watcher()

    menu = pystray.Menu(
        pystray.MenuItem(
            lambda item: f"Check Directory: {_format_dir_path(state['source_dir'], 'Downloads')}",
            None,
            enabled=False,
        ),
        pystray.MenuItem(
            lambda item: f"Save Directory: {_format_dir_path(state['dest_dir'], 'Same Directory (In-Place)')}",
            None,
            enabled=False,
        ),
        pystray.MenuItem(
            lambda item: f"File Dates: {_format_range(state['file_from'], state['file_to'], 'All Dates')}",
            None,
            enabled=False,
        ),
        pystray.MenuItem(
            lambda item: f"Scan Timetable: {_format_range(state['watch_start'], state['watch_end'], 'Always Active')}",
            None,
            enabled=False,
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Select Directory to Check...", _run_async(_on_select_source)),
        pystray.MenuItem("Select Save Directory...", _run_async(_on_select_dest)),
        pystray.MenuItem("Reset Save Directory (Sort In-Place)", _run_async(_on_reset_dest)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Check & Organize Now", _run_async(_on_check_now)),
        pystray.MenuItem("Quarantine Duplicates", _run_async(_on_dedupe_now)),
        pystray.MenuItem("Undo Last Action", _run_async(_on_undo)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Set File Date Filter (From / To)...", _run_async(_on_set_file_dates)),
        pystray.MenuItem("Clear File Date Filter", _run_async(_on_clear_file_dates)),
        pystray.MenuItem("Set Scan Timetable (Start / End)...", _run_async(_on_set_timetable)),
        pystray.MenuItem("Clear Scan Timetable", _run_async(_on_clear_timetable)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(
            "Include Subdirectories (Scan Whole Directory)",
            _toggle_recursive,
            checked=lambda item: state["recursive"],
        ),
        pystray.MenuItem(
            "Group by Month & Year (e.g. November 2026)",
            _toggle_dated,
            checked=lambda item: state["dated"],
        ),
        pystray.MenuItem(
            "Use File Modified Date (Off = Check Date)",
            _toggle_date_by,
            checked=lambda item: state["date_by"] == "modified",
        ),
        pystray.MenuItem(
            lambda item: (
                "Auto-Watch (Live Events)"
                if watcher_state["live"]
                else f"Auto-Watch (Every {interval_minutes}m)"
            ),
            _toggle_auto_watch,
            checked=lambda item: state["auto_watch"],
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit tidybox", _on_quit),
    )

    icon = pystray.Icon(
        "tidybox",
        _create_tray_icon(),
        f"tidybox ({_format_dir_path(str(resolved_source), '')})",
        menu,
    )

    def _background_scheduler() -> None:
        while not stop_event.is_set():
            wake_event.wait(interval_seconds)
            wake_event.clear()
            if stop_event.is_set():
                break
            if not state["auto_watch"]:
                continue
            if not dialog_lock.acquire(blocking=False):
                continue
            try:
                with folder_watcher.suppressed():
                    status = run_watch_cycle(
                        _current_source(),
                        config_path=config_path,
                        dest_dir=_current_dest(),
                        dated=state["dated"],
                        date_by=state["date_by"],
                        file_from=state["file_from"],
                        file_to=state["file_to"],
                        watch_start=state["watch_start"],
                        watch_end=state["watch_end"],
                        recursive=state["recursive"],
                    )
                if status == "after_window":
                    state["auto_watch"] = False
                    _save_prefs(state)
                    _sync_watcher()
                    icon.update_menu()
            except ValueError:
                state["auto_watch"] = False
                _save_prefs(state)
                _sync_watcher()
                icon.update_menu()
            finally:
                dialog_lock.release()

    threading.Thread(target=_background_scheduler, daemon=True).start()
    try:
        icon.run()
    finally:
        stop_event.set()
        wake_event.set()
        folder_watcher.stop()
