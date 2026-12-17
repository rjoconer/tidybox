# tidybox — Project & Architecture Guide

* **Current Version:** `v0.4.2` (Public Beta — Performance-Hardened)
* **Platforms:** macOS (menu-bar app), Windows (system-tray app), and Command-Line Interface (CLI)
* **Language:** Python 3.12+
* **Repository:** `https://github.com/rjoconer/tidybox`

---

## 1. What `tidybox` Is & Why It Exists

Folders like `Downloads` and `Desktop` quickly fill up with mixed PDFs, screenshots, installers, and accidental duplicate downloads. Existing tools usually fall into two extremes: terminal scripts that only developers use, or heavy desktop apps (like Electron apps) that use hundreds of megabytes of RAM just to sit idle.

**`tidybox`** is built to be a lightweight, everyday desktop utility anyone can run—even on older computers. It is designed around four core ideas:

1. **Easy to Install & Use:** Ships as a double-clickable `.app` (macOS) and `.exe` (Windows) that runs quietly in the top menu bar or system tray—no Python or terminal required.
2. **Safe & Reversible:** Never overwrites files (renames conflicts like `file (1).pdf`), never permanently deletes duplicates (moves extras into `_duplicates/`), and saves a history log so you can undo your last action in one click.
3. **Fast & Low-Resource:** Minimizes disk reads and OS calls, streams large files in tiny 64 KB chunks so memory stays flat, and does almost zero work when a folder hasn't changed.
4. **Clean Separation of Code:** All file-handling logic lives in one independent engine (`core.py`). Both the desktop menu-bar app and the terminal CLI call that exact same engine, which keeps the app reliable and easy to test.

---

## 2. Project Scope & Roadmap

| Version | Focus | Status | What It Includes |
| :--- | :--- | :--- | :--- |
| **`v0.1 – v0.3`** | Core Engine & CLI | Done | Nested folder sorting (`rules.yaml`), Month-Year grouping, date filters, SHA-256 duplicate finder, undo log, automated tests. |
| **`v0.4.0`** | Desktop App & Auto-Builds | Done | Menu-bar/system-tray UI, native OS folder pickers and popups, saved preferences, automated macOS & Windows GitHub Releases. |
| **`v0.4.1 – v0.4.2`** | Speed & Efficiency | Done | Faster `os.scandir()` scanning with folder skipping, cached rules, cached collision checks, 3-stage duplicate hashing with hash cache, idle watcher fast-path, smaller macOS app bundle (removed unused Tcl/Tk). |
| **`v0.5.0`** | Everyday Customization | Next | User-editable `~/.tidybox/rules.yaml` outside the packaged app, ignore patterns for active browser downloads (`.crdownload`, `.part`, `.tmp`), filename keyword/regex rules. |
| **`v0.6.0+`** | Polish & Power Features | Planned | Dry-run preview window in the tray, watching multiple folders with separate rules, non-blocking OS toast notifications, macOS `.dmg` installer. |

---

## 3. Project Layout (Files & Folders)

```text
tidybox/
├── .github/workflows/release.yml   # Runs tests & builds Mac/Windows apps automatically on every v* tag
├── scripts/make_icons.py           # Generates the .icns (Mac) and .ico (Windows) app icons
├── tests/                          # Automated pytest tests using safe temporary folders
├── rules.yaml                      # Default mapping of file extensions -> category folders
└── tidybox/
    ├── app_entry.py                # Starting point for the packaged desktop app (calls launch_tray)
    ├── cli.py                      # Terminal commands (organize, dedupe, undo, watch, tray)
    ├── tray.py                     # Menu-bar / system-tray UI, settings, and background timer
    ├── watcher.py                  # Timetable checks, idle-folder shortcut, and confirmation popups
    └── core.py                     # The engine: scanning, sorting, hashing, quarantine, and undo
```

### Files Created on the User's Computer at Runtime
* **`~/.tidybox_prefs.json`** — Remembers the user's chosen folders, date filters, and menu toggles between restarts.
* **`~/.tidybox_hashcache.json`** — Stores SHA-256 fingerprints of large unchanged files so repeat duplicate scans are near-instant.
* **`<target_folder>/.tidybox_log.json`** — Stores the history of file moves for that folder so **Undo Last Action** can put everything back.

---

## 4. How the Pieces Connect (Big Picture)

`tidybox` is organized into **three layers**. Each layer has one job, and work always flows downward:

```text
[1. USER INTERFACE]       tray.py (Menu bar / Tray)   OR   cli.py (Terminal)
                                       │
                                       ▼
[2. SCHEDULER / GUARD]    watcher.py
                          • Checks if we are inside the active timetable
                          • Checks if the folder changed at all (idle shortcut)
                          • Runs a dry-run count -> asks user "Skip or Organize?"
                                       │
                                       ▼
[3. FILE ENGINE]          core.py
                          • Reads rules.yaml (cached in memory)
                          • Scans files with os.scandir() & skips organized folders
                          • Resolves filename collisions & moves files safely
                          • Finds duplicates (size -> partial hash -> SHA-256)
                          • Logs every move to .tidybox_log.json for undo
```

### Example: What Happens When You Click "Check & Organize Now"
1. **`tray.py`** catches the click and runs `_on_check_now()` on a background thread (via `_run_async`) so the macOS menu bar stays responsive. It locks `dialog_lock` so no other popup can overlap.
2. **`tray.py`** calls `run_watch_cycle()` in **`watcher.py`**, passing the user's current folder, date filters, and toggles from `state`.
3. **`watcher.py`** first checks the timetable and (if non-recursive) checks whether the folder's last-modified timestamp changed since the last empty scan.
4. **`watcher.py`** calls `organize_directory(..., dry_run=True)` in **`core.py`** just to preview and count how many files need sorting—without moving anything yet.
5. If files are found, **`watcher.py`** shows a native OS confirmation dialog (**Skip** / **Organize**).
6. If the user clicks **Organize**, **`watcher.py`** calls `organize_directory(..., dry_run=False)` in **`core.py`**, which moves the files, handles any duplicate names, and saves the move list to `.tidybox_log.json`.
7. **`tray.py`** shows a short completion alert and releases `dialog_lock`.

---

## 5. How Every Function Works

### A. `tidybox/core.py` (The File-System Engine)

#### Reading Rules & Dates
* **`_default_rules_path()`** — Figures out where `rules.yaml` lives. When running as a packaged app (`sys.frozen`), it looks inside PyInstaller's bundle folder (`sys._MEIPASS`); when running from source code, it looks in the project folder.
* **`load_extension_map(config_path)`** — Reads `rules.yaml` and builds a fast dictionary like `{".pdf": "Documents/PDFs"}`. It caches the result in `_RULES_CACHE` along with the file's modified timestamp (`st_mtime_ns`), so it skips re-reading the file unless it was edited.
* **`parse_date_bound(value, is_end)`** — Turns text dates like `"2026-12-01"` into exact `datetime` objects (`00:00:00` for start dates, `23:59:59` for end dates) so date filters include the entire chosen day.

#### Fast Scanning & Skipping Organized Folders
* **`_is_month_year_folder(name)`** — Returns `True` if a folder is named like `"December 2026"`. Uses `@lru_cache` to remember past answers instead of re-parsing folder names repeatedly.
* **`_iter_candidate_files(source, top_roots, recursive)`** — Walks the target folder using an iterative loop and `os.scandir()`. At the top level, it skips hidden files/folders (starting with `.`), existing category folders (`top_roots`), `_duplicates/`, and `Month Year` folders *before* looking inside them. Also uses `follow_symlinks=False` so shortcut loops can never freeze the app.
* **`_is_managed_or_hidden(path, source, ext_map, top_roots)`** — A standalone helper that checks if a single file path belongs to a hidden or already-organized folder (kept for safety and unit tests).

#### Safe File Moving & Collision Handling
* **`_norm_name(name)`** & **`_get_existing_names(folder, dir_cache)`** — Scans a destination folder's existing filenames once into memory instead of checking the disk for every single file. On macOS and Windows, it lowercases names because those filesystems treat `Report.pdf` and `report.pdf` as the same file.
* **`_resolve_collision(target_path, claimed, dir_cache)`** — Checks if the destination filename already exists or is already planned for another file in the same run. If taken, it safely renames it to `name (1).ext`, `name (2).ext`, and so on.
* **`organize_directory(...)`** — Ties everything together: loads the rules, collects candidate files, applies date filters and optional `Month Year` folders, resolves name collisions, moves files with `shutil.move()`, and records the moves in `.tidybox_log.json`.

#### 3-Stage Duplicate Detection & Quarantine
Hashing every file on disk is slow, so `find_duplicates()` filters files in three increasingly thorough steps:
1. **Size Check:** Files with a unique byte size cannot be exact duplicates and are ignored immediately without opening them.
2. **`_partial_sha256(file_path, file_size)`:** For same-size files larger than 128 KB, hashes only the file size + the first 64 KB + the last 64 KB. Non-matching large files (like two videos of the same size) are rejected in milliseconds without reading the whole file.
3. **`compute_sha256(file_path)`:** Only files that match in both size and partial hash get a full SHA-256 check using Python's fast C-level `hashlib.file_digest()`, reading in small chunks so memory usage stays tiny.
* **`_load_hash_cache()`** & **`_save_hash_cache(cache)`** — Reads/writes `~/.tidybox_hashcache.json` (capped at 2,000 entries). If a large file's path, size, and modified time match the cache, `find_duplicates()` reuses the saved hash instead of reading the file from disk again.
* **`find_duplicates(target_dir, recursive)`** — Runs the `os.scandir()` scan (skipping hidden folders and `_duplicates`) and the 3-stage funnel above, returning `{hash: [file1, file2, ...]}`.
* **`quarantine_duplicates(target_dir, duplicates, dry_run)`** — Keeps the first copy (`paths[0]`) untouched and moves the extra copies (`paths[1:]`) into `_duplicates/` with collision protection and undo logging.

#### Undo System
* **`_read_transactions(log_path)`** & **`_write_transactions(log_path, transactions)`** — Reads and saves the list of past organize/dedupe batches in `.tidybox_log.json` (and deletes the log file automatically when the stack is empty).
* **`_cleanup_empty_parents(start_dir, stop_roots)`** — After moving files back during an undo, deletes any category folders that became empty—stopping safely at the source or destination root.
* **`undo_last_transaction(target_dir)`** — Pops the most recent batch (Last-In, First-Out), moves every file back to its original path in reverse order, cleans up empty folders, and updates the log.

---

### B. `tidybox/watcher.py` (Scheduling, Idle Fast-Path & Confirmation)

* **`_escape_applescript(text)`** — Escapes quotes and backslashes so weird filenames can't break macOS popups.
* **`prompt_user_confirmation(target_dir, file_count, dest_dir)`** — Shows the **"Skip / Organize"** dialog using native `osascript` on macOS, `tkinter` on Windows, or a terminal prompt as a fallback.
* **`_call_prompt(prompt_fn, ...)`** — Uses `inspect.signature` to check whether a custom prompt function (such as in tests) expects 2 or 3 arguments and calls it cleanly.
* **`run_watch_cycle(...)`** — Runs one full check:
  1. Checks if the current time is before `watch_start` or after `watch_end`.
  2. For non-recursive checks, compares the folder's `st_mtime_ns` against `_EMPTY_SCAN_CACHE` (with a 2-second settle guard so fast edits aren't missed). If unchanged, it immediately returns `"empty"` without scanning the folder.
  3. Runs a dry-run scan via `organize_directory(..., dry_run=True)`.
  4. If files exist, prompts the user and runs the real `organize_directory(..., dry_run=False)` if approved.
* **`watch_directory(...)`** — A simple loop used by the CLI (`tidybox watch`) that calls `run_watch_cycle()` and sleeps for `interval_seconds` until the timetable ends.

---

### C. `tidybox/tray.py` (Desktop Menu-Bar / System-Tray App)

* **`_format_dir_path(...)`** & **`_format_range(...)`** — Shortens long paths (e.g., `~/Downloads`) and date ranges so menu labels stay neat.
* **`_load_prefs()`** & **`_save_prefs(state)`** — Loads and saves the `state` dictionary to `~/.tidybox_prefs.json`.
* **`_notify(...)`**, **`_prompt_text(...)`**, **`_pick_folder(...)`** — Native OS dialog helpers. On macOS they run AppleScript (`osascript`) so we don't need `tkinter`; on Windows they import `tkinter` lazily only when clicked.
* **`_create_tray_icon()`** — Draws the 44×44 folder icon in memory using Pillow so the app doesn't need to load external image files at startup.
* **`launch_tray(...)`** — Builds the menu, loads saved settings, and manages two key concurrency helpers:
  * **`_run_async(fn)`:** Runs every dialog-opening button on a separate background thread protected by `dialog_lock`. On macOS, the menu bar owns the main thread; opening a dialog directly on that thread would freeze the buttons.
  * **`_background_scheduler()`:** A daemon thread that sleeps on `stop_event.wait(interval_seconds)` (so clicking **Quit** exits instantly). When `auto_watch` is on and no dialog is open, it calls `run_watch_cycle()`.
  * **Menu callbacks (`_on_select_source`, `_on_check_now`, `_on_dedupe_now`, `_on_undo`, `_toggle_*`, etc.):** Update `state`, save preferences, refresh the menu labels, and delegate work to `watcher.py` or `core.py`.

---

## 6. Libraries & Tools Used (And Why)

### Third-Party Libraries (Kept Minimal on Purpose)

| Library | What It Does | Why We Chose It |
| :--- | :--- | :--- |
| **`PyYAML`** (`yaml`) | Reads `rules.yaml` safely (`yaml.safe_load`). | YAML is much easier for regular users to read and edit than JSON, and `safe_load` prevents unsafe code execution. |
| **`pystray`** | Creates the macOS menu-bar icon, Windows system-tray icon, and dropdown menus. | Connects to each OS's native tray API (`_darwin` on Mac, `_win32` on Windows) with a tiny memory footprint—no heavy browser engine like Electron. |
| **`Pillow`** (`PIL`) | Draws the 44×44 tray icon in code and generates `.icns`/`.ico` app icons at build time. | `pystray` requires a Pillow `Image` object, so Pillow handles both runtime icon drawing and build-time icon packaging. |
| **`PyInstaller`** *(build tool)* | Bundles Python, our code, libraries, and `rules.yaml` into standalone `.app` and `.exe` files. | Lets anyone double-click and run `tidybox` without installing Python, and lets us strip unused modules to shrink file size. |
| **`pytest`** *(testing)* | Runs automated unit tests locally and on GitHub Actions. | Provides clean temporary directories (`tmp_path`) so tests verify real file moves and undos without touching personal files. |

### Python Built-In Modules (Zero Extra Downloads)

| Module | What It Does | Why It Matters |
| :--- | :--- | :--- |
| **`os` (`os.scandir`)** | Reads folder contents and file types directly from the OS. | Cuts OS filesystem checks roughly in half compared to `rglob()`, making scans much faster on older drives and CPUs. |
| **`pathlib`** | Handles file paths cleanly (`Path`). | Works identically on macOS (`/`) and Windows (`\`) without manual string path bugs. |
| **`shutil`** | Moves files (`shutil.move`). | Uses instant OS renames on the same drive and automatically copies-and-deletes if moving across different drives. |
| **`hashlib`** | Computes SHA-256 file hashes (`file_digest`). | Runs in C under the hood, uses constant memory even on huge video files, and guarantees exact content matching. |
| **`threading`** | Runs background timers and async menu actions (`Thread`, `Lock`, `Event`). | Keeps the menu responsive, prevents overlapping dialogs, and lets **Quit** shut down cleanly. |
| **`subprocess` & `platform`** | Detects macOS vs. Windows and runs `osascript` on macOS. | Gives Mac users real native dialogs without bundling `tkinter` into the Mac app. |
| **`tkinter`** *(Windows only)* | Opens folder pickers and message boxes on Windows. | Already built into Python on Windows and imported lazily only when needed. |
| **`json`** | Saves preferences, undo logs, and the large-file hash cache. | Simple, fast, human-readable, and requires no external database setup. |
| **`datetime` & `time`** | Date filtering, `Month Year` folder names, and nanosecond timestamps (`st_mtime_ns`). | Handles both human-readable calendar labels and precise filesystem change checks. |
| **`functools` & `collections`** | `@lru_cache` for caching date checks; `defaultdict` for grouping files. | Removes repetitive work and keeps grouping code clean and short. |
| **`sys` & `inspect`** | Finds bundled assets (`sys._MEIPASS`) and inspects callback arguments. | Makes code work the same whether run from source or inside a compiled app. |

---

## 7. Packaging & Automated Releases (How Code Becomes an App)

Whenever a version tag like `v0.4.2` is pushed to GitHub, **`.github/workflows/release.yml`** runs automatically across three jobs:

1. **Test First on Both OSes:** Both `macos-latest` and `windows-latest` runners install the package and run `pytest -v`. If any test fails, the release stops immediately.
2. **Compile & Trim Unused Code:**
   * **macOS:** PyInstaller builds `tidybox.app`, excluding Windows/Linux tray backends, test modules, and the entire `tkinter` / Tcl/Tk library (since macOS uses `osascript`).
   * **Windows:** PyInstaller builds a single `tidybox-windows.exe` with `tkinter` included and Mac/Linux tray backends excluded.
3. **macOS-Specific App Setup:**
   * **`PlistBuddy`** sets `LSUIElement = true` in `Info.plist` so `tidybox` lives in the top menu bar with no Dock icon.
   * **`codesign --force --deep --sign -`** re-signs `tidybox.app` after the `Info.plist` edit so macOS doesn't report it as "damaged." *(Users only approve it once via System Settings → Privacy & Security → Open Anyway, because silent approval requires a paid Apple Developer account.)*
   * **`ditto`** zips the `.app` bundle while preserving macOS permissions and internal symlinks.
4. **Publish Release:** Once both OS builds pass, `publish-release` creates the GitHub Release and attaches `tidybox-macos.zip` and `tidybox-windows.exe` automatically.

---

## 8. Living Changelog *(Update on Each Release)*

* **`v0.4.0` (Dec 2026):** First standalone macOS & Windows desktop release via GitHub Actions; fixed macOS ad-hoc code re-signing.
* **`v0.4.1` (Dec 2026):** Added pruned recursive scanning, `mtime`-cached rules, partial SHA-256 pre-hashing, `hashlib.file_digest()`, idle watcher `mtime` fast-path, and trimmed cross-OS tray backends.
* **`v0.4.2` (Dec 2026):** Switched both scanners to iterative `os.scandir()`, pruned hidden folders during duplicate scans, added in-memory destination collision cache (`dir_cache`), added `~/.tidybox_hashcache.json` for large files, and excluded unused `tkinter` from the macOS build.
* **`v0.5.0` (Upcoming):** User-editable `~/.tidybox/rules.yaml`, active-download `ignore_patterns`, and filename keyword/regex sorting rules.
