# tidybox

A cross-platform CLI utility that organizes cluttered directories using customizable YAML rules, watches folders on a schedule with native confirmation prompts, detects exact duplicate files via SHA-256 hashing, and supports full transaction rollbacks.

## Features

- **Rule-Based Organization:** Sorts top-level files into category folders (`Documents`, `Images`, `Code`, `Archives`, etc.) via `rules.yaml` or a custom `--config` file.
- **Interval Watcher with Confirmation Dialog:** Periodically checks a target folder and displays a native OS confirmation prompt before organizing newly added files.
- **Content-Verified Deduplication:** Uses a two-stage pipeline (byte-size pre-filtering followed by chunked SHA-256 hashing) to identify exact duplicates without loading large files into memory.
- **Safe by Default:** Supports `--dry-run` previews, automatic filename collision resolution (`file (1).pdf`), and non-destructive `_duplicates/` quarantine.
- **Full Rollback (`undo`):** Logs every batch operation to a local `.tidybox_log.json` file so you can revert moves cleanly.

## Installation

Requires Python 3.9+.

```bash
git clone [https://github.com/rjoconer/tidybox.git](https://github.com/rjoconer/tidybox.git)
cd tidybox
python3 -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e .
```

## Usage

```bash
# Preview how a folder will be organized without moving files
tidybox organize ~/Downloads --dry-run

# Organize files using the default rules.yaml (or pass --config custom.yaml)
tidybox organize ~/Downloads

# Watch a folder every 30 minutes and prompt before organizing new files
tidybox watch ~/Downloads --interval 30

# Scan recursively for exact duplicates
tidybox dedupe ~/Downloads

# Safely isolate duplicate copies into a _duplicates/ folder
tidybox dedupe ~/Downloads --quarantine

# Revert the most recent organize or dedupe operation
tidybox undo ~/Downloads
```

## Running Tests

```bash
pytest -v
```
