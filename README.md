# tidybox

**tidybox** is a cross-platform desktop utility that cleans up cluttered directories (like `Downloads` or `Desktop`), archives files into Month-Year folders (`November 2026/`), splits documents by type (`PDFs`, `Word Documents`, `Spreadsheets`, `Presentations`, `Text & Notes`), catches exact duplicate files via SHA-256 hashing, and includes full **Undo** rollback support.

> **Compatibility:** Works on **macOS, Windows, and Linux** laptops and desktops (does not run on phones).

---

## Features

- **Smart Nested Categories:** Sorts files into `Images`, `Videos`, `Audio`, `Archives`, `Installers`, `Code`, and splits `Documents` into `PDFs`, `Word Documents`, `Spreadsheets`, `Presentations`, and `Text & Notes`.
- **Custom Check & Save Directories:** Choose any source directory to scan (top-level only or recursively across subdirectories) and save organized output into a separate archive directory grouped by month and year (e.g., `November 2026/Documents/PDFs/`).
- **Date-Range Filtering & Scan Timetables:** Filter which files get organized by date (`--from` / `--to`), or set an active start and end date timetable (`--start-on` / `--end-on`) for background watching.
- **Menu Bar / System Tray App:** Lives as a clickable icon in your top macOS Menu Bar or bottom-right Windows System Tray with native directory pickers, one-click manual checks, and a toggleable background timer.
- **SHA-256 Duplicate Quarantine & Undo:** Detects exact duplicate files using byte-size pre-filtering + SHA-256 hashing, isolates extra copies into `_duplicates/`, and records every move in `.tidybox_log.json` for instant rollback.

---

## Quick Download (No Terminal Required)

Want to use **tidybox** without installing Python or touching Terminal? Download the latest desktop app from the **[Releases page](https://github.com/rjoconer/tidybox/releases)**:

- **Mac (`tidybox-macos.zip`):** Unzip it, drag `tidybox.app` into your `Applications` folder, and double-click it to add the `tidybox` icon to your top menu bar.
  *(First-time macOS note: Because the app is indie/unsigned, if macOS blocks it on first launch, right-click `tidybox.app` → **Open** → **Open**, or go to **System Settings → Privacy & Security → Open Anyway**.)*
- **Windows (`tidybox-windows.exe`):** Double-click `tidybox-windows.exe` to add the `tidybox` icon to your bottom-right system tray.
  *(First-time Windows note: If SmartScreen says "Windows protected your PC," click **More info** → **Run anyway**.)*

## Beginner Setup Guide (No Coding Experience Needed)

### Before You Start
Make sure your computer has **Python (version 3.9 or newer)** and **Git** installed:
- **Mac:** Open **Terminal** and run `git --version` and `python3 --version`. If either is missing, macOS will prompt you to install them.
- **Windows:** Download Python from [python.org](https://www.python.org/downloads/) and Git from [git-scm.com](https://git-scm.com/downloads). **Important:** Check **"Add python.exe to PATH"** on the first screen of the Python installer.

---

### Step 1: Download & Install `tidybox`

#### On Mac / Linux
Open **Terminal** and run:

```bash
git clone [https://github.com/rjoconer/tidybox.git](https://github.com/rjoconer/tidybox.git)
cd tidybox
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

#### On Windows
Open **Command Prompt** (`cmd`) and run:

```bat
git clone [https://github.com/rjoconer/tidybox.git](https://github.com/rjoconer/tidybox.git)
cd tidybox
python -m venv .venv
.venv\Scripts\activate
pip install -e .
```

*(Windows PowerShell note: If `.venv\Scripts\activate` gives a red security error, run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` first.)*

---

### Step 2: Using `tidybox`

#### Option A: Menu Bar / System Tray App (Easiest)
```bash
tidybox tray
```
Click the `tidybox` icon in your top menu bar (Mac) or bottom-right system tray (Windows) to:
- **Select Directory to Check...** and **Select Save Directory...** using native directory pickers
- Toggle **Include Subdirectories (Scan Whole Directory)** to scan nested folders as well as top-level files
- Click **Check & Organize Now**, **Quarantine Duplicates**, or **Undo Last Action** anytime
- Set a **File Date Filter (From / To)** or **Scan Timetable (Start / End)**
- Toggle **Group by Month & Year** and **Auto-Watch (Every 30m)** on or off

*(Mac background tip: To keep the menu-bar icon open after closing Terminal, run `nohup tidybox tray >/dev/null 2>&1 &`, then run `disown && exit`.)*

#### Option B: Terminal Commands
```bash
# Preview what will move without touching any files
tidybox organize ~/Downloads --dry-run

# Organize Downloads (including subdirectories) into a dated archive directory
tidybox organize ~/Downloads --dest ~/Documents/TidyArchive --recursive --dated

# Organize only files modified in November 2026
tidybox organize ~/Downloads --dest ~/Documents/TidyArchive --dated --from 2026-11-01 --to 2026-11-30

# Watch Downloads every 30 mins within a specific date timetable (prompts before moving files)
tidybox watch ~/Downloads --dest ~/Documents/TidyArchive --dated --start-on 2026-11-01 --end-on 2026-12-18

# Find and isolate exact duplicate files into _duplicates/
tidybox dedupe ~/Downloads --quarantine

# Revert the most recent organize or dedupe run
tidybox undo ~/Downloads
```

---

## Running Automated Tests (Developers)

```bash
pytest -v
```
