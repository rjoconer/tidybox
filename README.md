# tidybox

**tidybox** is a lightweight desktop tool that cleans up messy folders (like `Downloads` or `Desktop`) in seconds, catches exact duplicate files wasting storage, and includes a built-in **Undo** command if you change your mind.

> **Compatibility:** Works on **macOS, Windows, and Linux** laptops and desktops (does not run on phones).

---

## What It Does (In Plain English)

- **Auto-Sorts Messy Folders:** Groups loose files into neat subfolders (`Documents`, `Images`, `Videos`, `Audio`, `Archives`, `Installers`, and `Code`) automatically.
- **Catches Sneaky Duplicates:** Looks inside the actual contents of your files (using SHA-256 verification)—not just their filenames—so it catches exact copies even if one is named `resume.pdf` and the other is `resume_final (1).pdf`.
- **Never Deletes Without Asking:** Duplicate copies are safely moved into a `_duplicates/` folder rather than permanently deleted, and existing files are never overwritten.
- **Interval Watcher with Confirmation Popups:** Can check a folder every 30 minutes and pop up a native dialog box asking *"Would you like to organize them now?"* before touching anything.
- **Instant Undo:** Every move is recorded locally so you can revert everything back to where it started with one command.

---

## Beginner Setup Guide (No Coding Experience Needed)

### Before You Start
Make sure your computer has **Python (version 3.9 or newer)** and **Git** installed:
- **Mac:** Open the **Terminal** app (search "Terminal" in Spotlight) and run `git --version` and `python3 --version`. If either is missing, macOS will prompt you to install them automatically.
- **Windows:** Download Python from [python.org](https://www.python.org/downloads/) and Git from [git-scm.com](https://git-scm.com/downloads). **Important:** On the first screen of the Python installer, check the box that says **"Add python.exe to PATH"** before clicking Install.

---

### Step 1: Download & Install `tidybox`

#### On Mac / Linux
Open **Terminal**, paste these commands one by one (or all together), and press **Enter**:

```bash
git clone [https://github.com/rjoconer/tidybox.git](https://github.com/rjoconer/tidybox.git)
cd tidybox
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

#### On Windows
Open **Command Prompt** (search `cmd` in the Start menu), paste these commands, and press **Enter**:

```bat
git clone [https://github.com/rjoconer/tidybox.git](https://github.com/rjoconer/tidybox.git)
cd tidybox
python -m venv .venv
.venv\Scripts\activate
pip install -e .
```

*(Note for Windows PowerShell users: If `.venv\Scripts\activate` gives a red security error, run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` first, then run `.venv\Scripts\activate` again.)*

---

### Step 2: Try It Safely

Want to test it without touching your real files first? Create an empty folder on your Desktop called `tidybox-test`, drop a few random copies of files into it, and run the commands below.

#### 1. Preview what it will do (moves nothing)
```bash
tidybox organize ~/Desktop/tidybox-test --dry-run
```

#### 2. Organize the folder for real
```bash
tidybox organize ~/Desktop/tidybox-test
```

#### 3. Undo everything (puts all files right back)
```bash
tidybox undo ~/Desktop/tidybox-test
```

#### 4. Find & isolate duplicate files
```bash
# Scan a folder and list any exact duplicates
tidybox dedupe ~/Downloads

# Move extra copies into a safe _duplicates/ folder
tidybox dedupe ~/Downloads --quarantine
```

#### 5. Watch a folder automatically (with a popup prompt)
```bash
# Checks Downloads every 30 minutes and asks before moving new files
tidybox watch ~/Downloads --interval 30
```
*(Keep the terminal window open while `watch` is running. Press `Ctrl + C` anytime to stop it.)*

#### 6. Run as a Menu Bar / System Tray App (Mac & Windows)
```bash
# Adds a tidybox icon to your top menu bar (Mac) or bottom-right system tray (Windows)
# Includes one-click Organize, Dedupe, Undo, and a toggleable 30-minute Auto-Watch
tidybox tray ~/Downloads
```
*(Tip: Pass `--no-auto` if you want it to only check when you click the icon, or `--interval 60` to change the check timer.)*


---

## Good to Know

- **If you close your terminal and come back later:** Type `cd tidybox` and reactivate the environment before running commands again:
  - **Mac/Linux:** `source .venv/bin/activate`
  - **Windows:** `.venv\Scripts\activate`
- **Customizing folder categories:** You can edit `rules.yaml` inside the `tidybox` folder with any text editor to add new file extensions or rename categories.

---

## Running Automated Tests (Developers)

```bash
pytest -v
```
