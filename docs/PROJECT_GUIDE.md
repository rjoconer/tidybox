# tidybox — Project & Architecture Guide

* **Current Version:** `v0.4.3` (Public Beta — Event-Driven & Performance-Hardened)
* **Platforms:** macOS (menu-bar app), Windows (system-tray app), and Command-Line Interface (CLI)
* **Language:** Python 3.11+ (built with Python 3.12 in CI)
* **Repository:** `https://github.com/rjoconer/tidybox`

---

## 1. What `tidybox` Is & Why It Exists

Folders like `Downloads` and `Desktop` quickly fill up with mixed PDFs, screenshots, installers, and accidental duplicate downloads. Existing tools usually fall into two extremes: terminal scripts that only developers use, or heavy desktop apps (like Electron apps) that use hundreds of megabytes of RAM just to sit idle.

**`tidybox`** is built to be a lightweight, everyday desktop utility anyone can run—even on older computers. It is designed around four core ideas:

1. **Easy to Install & Use:** Ships as a double-clickable `.app` (macOS) and `.exe` (Windows) that runs quietly in the top menu bar or system tray—no Python or terminal required.
2. **Safe & Reversible:** Never overwrites files (renames conflicts like `file (1).pdf`), never permanently deletes duplicates (moves extras into `_duplicates/`), writes logs and settings atomically so crashes cannot corrupt them, and lets you undo your last action in one click.
3. **Fast & Low-Resource:** Minimizes disk reads and OS calls, streams large files in tiny 64 KB chunks so memory stays flat, caches hashes in SQLite, and sleeps at near-zero CPU until the OS signals that a file actually changed.
4. **Clean Separation of Code:** All file-handling logic lives in one independent engine (`core.py`). Both the desktop menu-bar app and the terminal CLI call that exact same engine, which keeps the app reliable and easy to test.

---

## 2. Project Scope & Roadmap

| Version | Focus | Status | What It Includes |
| :--- | :--- | :--- | :--- |
| **`v0.1 – v0.3`** | Core Engine & CLI | Done | Nested folder sorting (`rules.yaml`), Month-Year grouping, date filters, SHA-256 duplicate finder, undo log, automated tests. |
| **`v0.4.0`** | Desktop App & Auto-Builds | Done | Menu-bar/system-tray UI, native OS folder pickers and popups, saved preferences, automated macOS & Windows GitHub Releases. |
| **`v0.4.1 – v0.4.2`** | Scanning & Bundle Speedups | Done | Iterative `os.scandir()` scanning with folder pruning, cached rules, in-memory collision checks, 3-stage duplicate hashing, smaller macOS app bundle (removed unused Tcl/Tk). |
| **`v0.4.3`** | Live OS Events, SQLite & Hardening | Done | Indexed SQLite WAL hash cache (`~/.tidybox_hashcache.db`), multi-threaded hashing, native OS filesystem watching (`watchdog`) with 3-second debouncing and self-event suppression, atomic file writes (`os.replace`), argument-safe macOS `osascript` dialogs, and `scripts/benchmark.py`. |
| **`v0.5.0`** | Everyday Customization & Safety | Next | User-editable `~/.tidybox/rules.yaml` outside the packaged app, ignore patterns for active browser downloads (`.crdownload`, `.part`, `.tmp`), filename keyword/regex rules, locked-file skip handling on Windows, system-folder blocklist, CI `SHA256SUMS.txt` + GitHub Attestations. |
| **`v0.6.0+`** | Stress-Free Updates & Polish | Planned | Opt-in Launch at Login, in-app **Check for Updates...**, macOS `.dmg` & Windows `--onedir` installer / auto-updater, dry-run preview dialog, multi-folder watch profiles. |

---

## 3. Project Layout (Files & Folders)

```text
tidybox/
├── .github/workflows/release.yml   # Runs tests & builds Mac/Windows apps automatically on every v* tag
├── docs/PROJECT_GUIDE.md           # This living project and architecture specification
├── scripts/
│   ├── make_icons.py               # Generates the .icns (Mac) and .ico (Windows) app icons
│   └── benchmark.py                # Measures scan speed, move throughput, dedupe MB/s, and peak RAM
├── tests/
│   ├── test_core.py                # Automated tests for sorting, dates, recursion, dedupe, and undo
│   └── test_watcher.py             # Automated tests for event debouncing, filtering, suppression, and prefs
├── pyproject.toml                  # Package metadata, dependencies, and CLI entry point
├── rules.yaml                      # Default mapping of file extensions -> category folders
└── tidybox/
    ├── app_entry.py                # Starting point for the packaged desktop app (calls launch_tray)
    ├── cli.py                      # Terminal commands (organize, dedupe, undo, watch, tray)
    ├── tray.py                     # Menu-bar / system-tray UI, settings, live watcher sync, and dialogs
    ├── watcher.py                  # Native OS event watcher, debouncer, timetables, and confirmation popups
    └── core.py                     # The engine: scanning, sorting, SQLite/parallel hashing, and undo
```

### Files Created on the User's Computer at Runtime
* **`~/.tidybox_prefs.json`** — Remembers the user's chosen folders, date filters, and menu toggles between restarts (saved atomically).
* **`~/.tidybox_hashcache.db`** — SQLite WAL database caching both partial and full SHA-256 hashes of large files (up to 50,000 entries) so repeat duplicate scans skip re-reading unchanged files.
* **`<target_folder>/.tidybox_log.json`** — Stores the history of file moves for that folder so **Undo Last Action** can put everything back (saved atomically).

---

## 4. How the Pieces Connect (Big Picture)

`tidybox` is organized into **three layers**. Each layer has one job, and work always flows downward:

```text
[1. USER INTERFACE]       tray.py (Menu bar / Tray)   OR   cli.py (Terminal)
                                       │
                                       ▼
[2. WATCHER & GUARD]      watcher.py
                          • Listens to OS kernel events via watchdog (FSEvents / Win32)
                          • Coalesces file bursts with a 3-second debounce timer
                          • Ignores hidden/managed folders and suppresses its own moves
                          • Checks timetable & idle cache -> dry-run count -> asks user
                                       │
                                       ▼
[3. FILE ENGINE]          core.py
                          • Reads rules.yaml (cached in memory by mtime)
                          • Scans files with os.scandir() & prunes organized folders
                          • Resolves filename collisions & moves files safely
                          • Finds duplicates (size -> SQLite cache -> parallel partial/full SHA-256)
                          • Atomically logs every move to .tidybox_log.json for undo
```

### Example: What Happens When a New File Lands in Your Watched Folder
1. The OS notifies **`DebouncedFolderWatcher`** in **`watcher.py`** (`FSEvents` on macOS or `ReadDirectoryChangesW` on Windows).
2. **`_is_relevant_path()`** immediately discards noise—hidden files (`.DS_Store`, `.tidybox_log.json`), `_duplicates/`, already-organized category folders, and `Month Year` folders—before starting any timer.
3. For real unorganized files, **`_handle_event()`** starts (or resets) a **3-second debounce timer** so multi-file downloads or unzip bursts trigger only one check instead of spamming popups.
4. When the timer fires, it signals `wake_event` in **`tray.py`**. The `_background_scheduler` thread acquires `dialog_lock` (non-blocking, so it never overlaps a menu dialog the user already has open) and wraps the cycle in `folder_watcher.suppressed()` so `tidybox`'s own moves don't re-trigger the watcher.
5. **`watcher.py`** checks the timetable and runs a dry-run scan via `organize_directory(..., dry_run=True)` in **`core.py`** just to count files without moving anything.
6. If files are found, **`watcher.py`** displays a native OS confirmation dialog (**Skip** / **Organize**).
7. If the user clicks **Organize**, **`core.py`** moves the files, resolves any filename collisions, and atomically writes the undo record to `.tidybox_log.json`.

---

## 5. How Every Function Works

### A. `tidybox/core.py` (The File-System Engine)

#### Reading Rules & Dates
* **`_default_rules_path()`** — Figures out where `rules.yaml` lives. Inside a packaged PyInstaller app (`sys.frozen`), it looks in `sys._MEIPASS`; when running from source code, it looks in the project folder.
* **`load_extension_map(config_path)`** — Reads `rules.yaml` and builds a fast dictionary like `{".pdf": "Documents/PDFs"}`. Caches the result in `_RULES_CACHE` keyed by the file's modified timestamp (`st_mtime_ns`) so it skips re-reading the file unless it was edited.
* **`parse_date_bound(value, is_end)`** — Turns text dates like `"2026-12-01"` into exact `datetime` bounds (`00:00:00` for start dates, `23:59:59` for end dates) so date filters include the entire chosen day.

#### Fast Scanning & Skipping Organized Folders
* **`_is_month_year_folder(name)`** — Returns `True` if a folder is named like `"December 2026"`. Uses `@lru_cache` to remember past answers instead of re-parsing folder names repeatedly.
* **`_iter_candidate_files(source, top_roots, recursive)`** — Walks the target folder using an iterative stack and `os.scandir()`. At the top level, it skips hidden entries (`.`), existing category folders (`top_roots`), `_duplicates/`, and `Month Year` folders *before* looking inside them. Uses `follow_symlinks=False` so symlink loops can never freeze the app.
* **`_is_managed_or_hidden(path, source, ext_map, top_roots)`** — Standalone helper checking whether a single path sits inside a hidden or already-organized folder (kept for safety and unit tests).

#### Safe File Moving, Collision Handling & Atomic Writes
* **`_norm_name(name)`** & **`_get_existing_names(folder, dir_cache)`** — Scans a destination folder's existing filenames once into memory instead of checking the disk for every file. Lowercases names on macOS and Windows because APFS and NTFS treat `Report.pdf` and `report.pdf` as the same file.
* **`_resolve_collision(target_path, claimed, dir_cache)`** — Checks whether the target name exists or is already claimed in the current batch. If taken, safely renames it to `name (1).ext`, `name (2).ext`, and so on.
* **`_atomic_write_text(path, content)`** — Writes content to a temporary file in the same directory, flushes it, and swaps it into place with `os.replace()`. Prevents half-written or corrupted JSON files if the app crashes or loses power mid-write.
* **`organize_directory(...)`** — Ties everything together: loads rules, collects candidate files, applies date filters and optional `Month Year` grouping, resolves collisions, moves files with `shutil.move()`, and atomically appends the batch to `.tidybox_log.json`.

#### 3-Stage Duplicate Detection, SQLite WAL Cache & Parallel Hashing
Hashing every file on disk is slow, so `find_duplicates()` filters files in stages and caches large-file fingerprints in SQLite:
1. **Size Bucketing:** Files with a unique byte size cannot be exact duplicates and are discarded immediately without opening them.
2. **SQLite-First Lookup (`_open_hash_cache_db`, `_fetch_cached_hashes`, `_store_cached_hashes`):** Opens `~/.tidybox_hashcache.db` in WAL mode (`PRAGMA journal_mode=WAL`, schema versioned with `PRAGMA user_version = 2`) and fetches cached `(size, mtime_ns, partial_sha256, sha256)` rows in 500-path batches. If a large file's size and `mtime_ns` match the database, `tidybox` skips opening it completely.
3. **Parallel Partial Pre-Hash (`_partial_sha256`, `_safe_partial_sha256`):** For uncached files larger than 128 KB (`LARGE_FILE_THRESHOLD`), hashes only the file size + first 64 KB + last 64 KB across a `ThreadPoolExecutor` (`HASH_WORKERS` = up to 4 threads). Same-size files with different contents are rejected in milliseconds without reading the middle of the file.
4. **Parallel Full SHA-256 (`compute_sha256`, `_safe_full_sha256`):** Only files matching in both size and partial hash get a full streaming SHA-256 via C-level `hashlib.file_digest()` (which releases Python's GIL so threads run in parallel while keeping RAM flat). New hashes are saved in one SQLite transaction, capped at 50,000 entries by oldest `updated_at`.
* **`find_duplicates(target_dir, recursive)`** — Runs the `os.scandir()` scan (skipping hidden folders and `_duplicates`) and the pipeline above, returning `{sha256: [file1, file2, ...]}`.
* **`quarantine_duplicates(target_dir, duplicates, dry_run)`** — Keeps the first copy (`paths[0]`) untouched and moves extras (`paths[1:]`) into `_duplicates/` with collision protection and undo logging.

#### Undo System
* **`_read_transactions(log_path)`** & **`_write_transactions(log_path, transactions)`** — Reads and atomically saves the list of past organize/dedupe batches in `.tidybox_log.json` (deleting the file automatically once the stack is empty).
* **`_cleanup_empty_parents(start_dir, stop_roots)`** — After moving files back during an undo, deletes any category folders that became empty—stopping safely at the source or destination root.
* **`undo_last_transaction(target_dir)`** — Pops the most recent batch (Last-In, First-Out), moves every file back to its original path in reverse order, cleans up empty folders, and updates the log.

---

### B. `tidybox/watcher.py` (Native OS Events, Debouncing & Confirmation)

* **`prompt_user_confirmation(target_dir, file_count, dest_dir)`** — Shows the **"Skip / Organize"** dialog. On macOS, passes text as command-line arguments to `osascript` (`on run argv`) so special characters in folder names can never break AppleScript; on Windows, lazy-imports `tkinter.messagebox`; falls back to terminal `input()` if headless.
* **`_call_prompt(prompt_fn, ...)`** — Uses `inspect.signature` so custom prompt callbacks (like in tests) expecting either 2 or 3 arguments work cleanly.
* **`_compute_ignore_roots(config_path)`** — Reads top-level category names from `rules.yaml` plus `Other` and `_duplicates` so the live watcher knows which folders to ignore.
* **`_TidyboxEventHandler`** — `watchdog` event subclass listening for file creation, modification, and moves, forwarding them to `DebouncedFolderWatcher`.
* **`DebouncedFolderWatcher`** — Wraps the native OS observer (`start`, `stop`, `is_running`):
  * **`suppressed(cooldown_seconds=2.0)`:** Context manager that ignores events while `tidybox` is actively moving/undoing files plus a 2-second cooldown (so delayed macOS `FSEvents` notifications never re-trigger `tidybox`).
  * **`_is_relevant_path(...)`:** Filters out directory mtime noise, hidden files, subfolders when non-recursive, and already-organized trees.
  * **`_handle_event(...)` & `_fire_callback()`:** Resets a 3-second `threading.Timer` on bursts and fires `on_change` once the folder settles.
* **`run_watch_cycle(...)`** — Enforces the optional timetable (`watch_start` / `watch_end`), checks the non-recursive `_EMPTY_SCAN_CACHE` (skipping unchanged folders in one `stat()` call after a 2-second settle guard), runs a dry-run count, prompts the user, and runs the real organize pass if approved.
* **`watch_directory(...)`** — Used by the CLI (`tidybox watch`). Attaches `DebouncedFolderWatcher` with `wake_event.wait(interval_seconds)` so it reacts to live OS events while keeping an interval fallback.

---

### C. `tidybox/tray.py` (Desktop Menu-Bar / System-Tray App)

* **`_format_dir_path(...)`** & **`_format_range(...)`** — Shortens long paths (`~/Downloads`) and date ranges so menu labels stay neat.
* **`_load_prefs()`** & **`_save_prefs(state)`** — Loads and atomically saves user settings to `~/.tidybox_prefs.json`.
* **`_notify(...)`**, **`_prompt_text(...)`**, **`_pick_folder(...)`** — Native OS dialog helpers using argument-safe `osascript` (`on run argv`) on macOS and lazy-imported `tkinter` on Windows.
* **`_create_tray_icon()`** — Draws the 44×44 folder icon in memory with Pillow so the app doesn't rely on external PNG files at startup.
* **`launch_tray(...)`** — Builds the menu, restores saved settings, and coordinates background threads:
  * **`_sync_watcher()`:** Starts, reconfigures, or stops `DebouncedFolderWatcher` whenever the user changes the source directory, toggles recursive mode, or flips Auto-Watch on/off. Updates the menu label dynamically between **`Auto-Watch (Live Events)`** and **`Auto-Watch (Every 30m)`** (fallback).
  * **`_run_async(fn)`:** Runs every dialog-opening button on a background thread protected by `dialog_lock` so macOS Cocoa buttons never freeze and dialogs never overlap.
  * **`_background_scheduler()`:** Waits on `wake_event.wait(interval_seconds)` (woken instantly by `watchdog` events or on Quit), acquires `dialog_lock` non-blockingly, runs `run_watch_cycle()` inside `folder_watcher.suppressed()`, and auto-disables watching if the timetable ends (`"after_window"`).
  * **Menu callbacks (`_on_select_source`, `_on_check_now`, `_on_dedupe_now`, `_on_undo`, `_toggle_*`, etc.):** Update `state`, save preferences, wrap file-modifying actions in `folder_watcher.suppressed()`, refresh dynamic menu labels, and delegate work to `watcher.py` or `core.py`.

---

## 6. Libraries & Tools Used (And Why)

### Third-Party Libraries

| Library | What It Does | Why We Chose It |
| :--- | :--- | :--- |
| **`PyYAML`** (`yaml`) | Reads `rules.yaml` safely (`yaml.safe_load`). | YAML is far easier for everyday users to read and edit than JSON, and `safe_load` prevents unsafe code execution. |
| **`pystray`** | Creates the macOS menu-bar icon, Windows system-tray icon, and dropdown menus. | Connects directly to each OS's native tray API (`_darwin` on Mac, `_win32` on Windows) with a tiny memory footprint—no heavy Electron browser engine. |
| **`Pillow`** (`PIL`) | Draws the 44×44 tray icon in code and generates `.icns`/`.ico` app icons at build time. | `pystray` requires a Pillow `Image` object, so Pillow handles both runtime tray drawing and build-time icon packaging. |
| **`watchdog`** | Listens to native OS filesystem events (`FSEvents` on macOS, `ReadDirectoryChangesW` on Windows). | Eliminates repetitive folder polling—even recursive Auto-Watch uses near-zero CPU when idle and reacts within seconds when new files arrive. |
| **`typer` & `rich`** | Powers the optional command-line interface (`tidybox/cli.py`) with clean subcommands and formatted tables. | Gives developers and power users a polished terminal experience sharing the exact same `core.py` engine. |
| **`PyInstaller`** *(build tool)* | Bundles Python, our code, libraries, and `rules.yaml` into standalone `.app` and `.exe` files. | Lets anyone double-click and run `tidybox` without installing Python, while letting us strip unused OS backends to shrink file size. |
| **`pytest`** *(testing)* | Runs automated unit tests locally and on GitHub Actions. | Provides isolated temporary directories (`tmp_path`) so tests verify real file moves, event watching, and undos without touching personal files. |

### Python Built-In Modules (Zero Extra Downloads)

| Module | What It Does | Why It Matters |
| :--- | :--- | :--- |
| **`os` (`os.scandir`, `os.replace`)** | Reads folder entries/file types directly from the OS and performs atomic file replacements. | Cuts filesystem syscalls roughly in half compared to `rglob()` and guarantees crash-safe file writes. |
| **`sqlite3`** | Stores `~/.tidybox_hashcache.db` in WAL mode. | Gives indexed lookups and single-batch updates for up to 50,000 cached file hashes without rewriting the entire file on every change. |
| **`concurrent.futures`** | Runs parallel partial and full SHA-256 hashing (`ThreadPoolExecutor`). | `hashlib.file_digest()` releases Python's GIL in C, letting multiple cores hash large duplicate candidates simultaneously. |
| **`hashlib`** | Computes SHA-256 file hashes (`file_digest`). | Runs in C under the hood, uses constant memory even on multi-gigabyte videos, and guarantees exact content matching. |
| **`pathlib` & `shutil`** | Cross-platform file paths (`Path`) and safe moves (`shutil.move`). | Works identically on macOS (`/`) and Windows (`\`), using instant OS renames on the same drive and copy-then-delete across drives. |
| **`threading` & `contextlib`** | Background scheduler, debounce timers, `Lock`/`Event` synchronization, and `suppressed()` context manager. | Keeps the UI responsive, prevents overlapping dialogs, and lets **Quit** shut down cleanly. |
| **`subprocess` & `platform`** | Detects macOS vs. Windows and runs argument-safe `osascript` on macOS. | Gives Mac users native Cocoa dialogs without bundling `tkinter` into `tidybox.app`. |
| **`tkinter`** *(Windows only)* | Opens folder pickers and message boxes on Windows. | Already built into Python on Windows and imported lazily only when a dialog is clicked. |
| **`json` & `tempfile`** | Reads/writes `.tidybox_log.json` and `~/.tidybox_prefs.json` via temporary staging files. | Human-readable structured state paired with atomic temp-file replacement. |
| **`datetime`, `time`, `functools`, `collections`, `sys`, `inspect`** | Date filtering, `Month Year` labels, nanosecond `st_mtime_ns` checks, `@lru_cache`, `defaultdict`, `sys._MEIPASS`, and callback inspection. | Handles caching, grouping, PyInstaller resource paths, and clean backward-compatible helper signatures. |

---

## 7. Measured Performance Benchmarks (`v0.4.3`)

Measured locally on Apple Silicon (MacBook Air) via `python scripts/benchmark.py` using 1,000 unsorted small files plus 40 × 2 MB large files (80 MB mixed duplicates and same-size non-duplicates):

| Benchmark Operation | Measured Result | Notes |
| :--- | :--- | :--- |
| **Dry-run scan (1,000 files)** | **80.1 ms** (12,481 files/s) | Peak Python RAM: **2.4 MB** (`2,492 KB`) |
| **Organize moves (1,000 files)** | **105.7 ms** (9,463 files/s) | Near raw macOS APFS rename speed |
| **Undo restore (1,000 files)** | **133.8 ms** | Includes empty-folder cleanup and atomic log write |
| **Dedupe COLD (80 MB, 10 groups)** | **82.7 ms** (967.9 MB/s) | Peak Python RAM: **2.8 MB** (`2,813 KB`) |
| **Dedupe WARM (80 MB, 10 groups)** | **27.4 ms** (3.0× faster) | Zero disk reads on cached large files via SQLite WAL |

---

## 8. Packaging & Automated Releases (How Code Becomes an App)

Whenever a version tag like `v0.4.3` is pushed to GitHub, **`.github/workflows/release.yml`** runs automatically across three jobs:

1. **Test First on Both OSes:** Both `macos-15` and `windows-latest` runners install the package and run `pytest -v`. If any test fails, the release stops immediately.
2. **Compile & Trim Unused Code:**
   * **macOS (`macos-15`):** PyInstaller builds `tidybox.app`, explicitly bundling `watchdog.observers.fsevents` / `_watchdog_fsevents` while excluding Windows/Linux `watchdog` & `pystray` backends, test modules, and the entire `tkinter` / Tcl/Tk library.
   * **Windows (`windows-latest`):** PyInstaller builds `tidybox-windows.exe`, bundling `watchdog.observers.read_directory_changes` / `winapi` and `tkinter` while excluding macOS/Linux backends.
3. **macOS-Specific App Setup:**
   * **`PlistBuddy`** sets `LSUIElement = true` in `Info.plist` so `tidybox` lives in the top menu bar with no Dock icon.
   * **`codesign --force --deep --sign -`** re-signs `tidybox.app` after the `Info.plist` edit so macOS doesn't report it as "damaged." *(Users approve it once via System Settings → Privacy & Security → Open Anyway; silent approval requires a paid Apple Developer account.)*
   * **`ditto`** zips the `.app` bundle while preserving macOS permissions and internal symlinks.
4. **Publish Release:** Once both OS builds pass, `publish-release` creates the GitHub Release and attaches `tidybox-macos.zip` and `tidybox-windows.exe` automatically.

---

## 9. Living Changelog *(Update on Each Release)*

* **`v0.4.0` (Dec 2026):** First standalone macOS & Windows desktop release via GitHub Actions; fixed macOS ad-hoc code re-signing.
* **`v0.4.1` (Dec 2026):** Added pruned recursive scanning, `mtime`-cached rules, partial SHA-256 pre-hashing, `hashlib.file_digest()`, idle watcher `mtime` fast-path, and trimmed cross-OS tray backends.
* **`v0.4.2` (Dec 2026):** Switched both scanners to iterative `os.scandir()`, pruned hidden folders during duplicate scans, added in-memory destination collision cache (`dir_cache`), added large-file hash caching, pinned macOS CI runner to `macos-15`, and excluded unused `tkinter` from the macOS build.
* **`v0.4.3` (Dec 2026):** Replaced the JSON hash cache with an indexed SQLite WAL database (`~/.tidybox_hashcache.db`) caching both partial and full SHA-256 hashes, added multi-threaded `ThreadPoolExecutor` hashing, switched Auto-Watch to native OS filesystem events via `watchdog` (`FSEvents` / `ReadDirectoryChangesW`) with 3-second burst debouncing and self-event suppression, added atomic writes (`os.replace`) for undo logs and preferences, switched macOS dialogs to argument-safe `osascript`, and added `scripts/benchmark.py` and `tests/test_watcher.py`.
* **`v0.5.0` (Upcoming):** User-editable `~/.tidybox/rules.yaml`, active-download `ignore_patterns`, filename keyword/regex routing, Windows locked-file skip handling, system-folder blocklist, and CI release checksums/attestations.
