from __future__ import annotations

import hashlib
import json
import shutil
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml


def _default_rules_path() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "rules.yaml"
    repo_rules = Path(__file__).resolve().parent.parent / "rules.yaml"
    if repo_rules.exists():
        return repo_rules
    cwd_rules = Path.cwd() / "rules.yaml"
    if cwd_rules.exists():
        return cwd_rules
    return repo_rules



DEFAULT_RULES_PATH = _default_rules_path()
LOG_FILENAME = ".tidybox_log.json"
CHUNK_SIZE = 65536


def parse_date_bound(value: str, is_end: bool = False) -> datetime:
    """Parse 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM' into a datetime bound."""
    cleaned = value.strip()
    if len(cleaned) == 10:
        try:
            parsed = datetime.strptime(cleaned, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(
                f"Invalid date '{value}'. Use YYYY-MM-DD (e.g., 2026-11-01)."
            ) from exc
        if is_end:
            return parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
        return parsed.replace(hour=0, minute=0, second=0, microsecond=0)

    try:
        return datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(
            f"Invalid date/time '{value}'. Use YYYY-MM-DD or YYYY-MM-DD HH:MM."
        ) from exc


def load_extension_map(config_path: Optional[Path] = None) -> dict[str, str]:
    """Load rules.yaml and return a mapping of '.ext' -> 'Category/Subcategory'."""
    path = config_path.resolve() if config_path else DEFAULT_RULES_PATH
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}

    ext_map: dict[str, str] = {}
    for category, extensions in (data.get("categories") or {}).items():
        for ext in extensions or []:
            normalized = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
            ext_map[normalized] = category
    return ext_map


def _is_month_year_folder(name: str) -> bool:
    try:
        datetime.strptime(name, "%B %Y")
        return True
    except ValueError:
        return False


def _is_managed_or_hidden(path: Path, source: Path, ext_map: dict[str, str]) -> bool:
    """Skip hidden files/folders, _duplicates, and already-organized category or Month-Year trees."""
    rel_parts = path.relative_to(source).parts
    if any(part.startswith(".") for part in rel_parts):
        return True
    if len(rel_parts) > 1:
        top_folder = rel_parts[0]
        top_roots = {cat.split("/")[0] for cat in ext_map.values()} | {"Other", "_duplicates"}
        if top_folder in top_roots or _is_month_year_folder(top_folder):
            return True
    return False


def _resolve_collision(target_path: Path, claimed: set[Path]) -> Path:
    """Append ' (1)', ' (2)', etc. if target_path already exists or is claimed."""
    candidate = target_path
    counter = 1
    while candidate.exists() or candidate in claimed:
        candidate = target_path.with_name(f"{target_path.stem} ({counter}){target_path.suffix}")
        counter += 1
    return candidate


def _read_transactions(log_path: Path) -> list[dict]:
    """Read the transaction stack from .tidybox_log.json."""
    if not log_path.exists():
        return []
    try:
        data = json.loads(log_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and "action" in data:
            return [data]
    except Exception:
        return []
    return []


def _write_transactions(log_path: Path, transactions: list[dict]) -> None:
    """Persist or remove .tidybox_log.json."""
    if not transactions:
        if log_path.exists():
            log_path.unlink()
        return
    log_path.write_text(json.dumps(transactions, indent=2), encoding="utf-8")


def _cleanup_empty_parents(start_dir: Path, stop_roots: set[Path]) -> None:
    """Remove empty directories upward until reaching a protected root folder."""
    current = start_dir
    while current not in stop_roots and current != current.parent:
        try:
            current.rmdir()
            current = current.parent
        except OSError:
            break


def organize_directory(
    target_dir: Path,
    config_path: Optional[Path] = None,
    dry_run: bool = False,
    dest_dir: Optional[Path] = None,
    dated: bool = False,
    date_by: str = "modified",
    file_from: Optional[datetime | str] = None,
    file_to: Optional[datetime | str] = None,
    recursive: bool = False,
) -> list[tuple[Path, Path, str]]:
    """Sort files into nested category folders, with optional recursion, date filters, and Month-Year grouping."""
    source = target_dir.resolve()
    dest_root = dest_dir.resolve() if dest_dir is not None else source
    ext_map = load_extension_map(config_path)

    start_dt = parse_date_bound(file_from, is_end=False) if isinstance(file_from, str) else file_from
    end_dt = parse_date_bound(file_to, is_end=True) if isinstance(file_to, str) else file_to
    if start_dt is not None and end_dt is not None and start_dt > end_dt:
        raise ValueError("Start date (--from) cannot be after end date (--to).")

    planned: list[tuple[Path, Path, str]] = []
    claimed: set[Path] = set()
    now_dt = datetime.now()

    entries = source.rglob("*") if recursive else source.iterdir()
    for item in sorted(entries, key=lambda p: str(p).lower()):
        if not item.is_file() or _is_managed_or_hidden(item, source, ext_map):
            continue

        mtime_dt = datetime.fromtimestamp(item.stat().st_mtime)
        if start_dt is not None and mtime_dt < start_dt:
            continue
        if end_dt is not None and mtime_dt > end_dt:
            continue

        category = ext_map.get(item.suffix.lower(), "Other")
        if dated:
            dt = now_dt if date_by == "now" else mtime_dt
            folder_label = dt.strftime("%B %Y")
            target_folder = dest_root / folder_label / Path(category)
        else:
            target_folder = dest_root / Path(category)

        if item.parent == target_folder:
            continue

        destination = _resolve_collision(target_folder / item.name, claimed)
        claimed.add(destination)
        planned.append((item, destination, category))

    if dry_run or not planned:
        return planned

    moves: list[dict[str, str]] = []
    for src, dst, _ in planned:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        moves.append({"src": str(src), "dst": str(dst)})

    log_path = source / LOG_FILENAME
    transactions = _read_transactions(log_path)
    transactions.append(
        {
            "action": "organize",
            "dest_root": str(dest_root),
            "moves": moves,
        }
    )
    _write_transactions(log_path, transactions)
    return planned


def compute_sha256(file_path: Path) -> str:
    """Compute a chunked SHA-256 hex digest without loading the file into memory."""
    hasher = hashlib.sha256()
    with file_path.open("rb") as handle:
        while chunk := handle.read(CHUNK_SIZE):
            hasher.update(chunk)
    return hasher.hexdigest()


def find_duplicates(target_dir: Path, recursive: bool = True) -> dict[str, list[Path]]:
    """Identify exact duplicate files using byte-size pre-filtering + SHA-256 hashing."""
    root = target_dir.resolve()
    iterator = root.rglob("*") if recursive else root.iterdir()

    by_size: dict[int, list[Path]] = defaultdict(list)
    for path in iterator:
        if not path.is_file() or path.name.startswith("."):
            continue
        if "_duplicates" in path.relative_to(root).parts:
            continue
        by_size[path.stat().st_size].append(path)

    duplicates: dict[str, list[Path]] = {}
    for paths in by_size.values():
        if len(paths) < 2:
            continue
        by_hash: dict[str, list[Path]] = defaultdict(list)
        for path in sorted(paths, key=lambda p: str(p)):
            by_hash[compute_sha256(path)].append(path)
        for digest, matching in by_hash.items():
            if len(matching) > 1:
                duplicates[digest] = matching

    return duplicates


def quarantine_duplicates(
    target_dir: Path,
    duplicates: dict[str, list[Path]],
    dry_run: bool = False,
) -> list[tuple[Path, Path]]:
    """Move duplicate copies (keeping the first path per hash) into _duplicates/."""
    root = target_dir.resolve()
    quarantine_dir = root / "_duplicates"
    planned: list[tuple[Path, Path]] = []
    claimed: set[Path] = set()

    for paths in duplicates.values():
        for copy_path in paths[1:]:
            destination = _resolve_collision(quarantine_dir / copy_path.name, claimed)
            claimed.add(destination)
            planned.append((copy_path, destination))

    if dry_run or not planned:
        return planned

    quarantine_dir.mkdir(parents=True, exist_ok=True)
    moves: list[dict[str, str]] = []
    for src, dst in planned:
        shutil.move(str(src), str(dst))
        moves.append({"src": str(src), "dst": str(dst)})

    log_path = root / LOG_FILENAME
    transactions = _read_transactions(log_path)
    transactions.append(
        {
            "action": "dedupe",
            "dest_root": str(root),
            "moves": moves,
        }
    )
    _write_transactions(log_path, transactions)
    return planned


def undo_last_transaction(target_dir: Path) -> tuple[Optional[str], int]:
    """Revert the most recent organize or dedupe transaction in target_dir."""
    source = target_dir.resolve()
    log_path = source / LOG_FILENAME
    transactions = _read_transactions(log_path)
    if not transactions:
        return None, 0

    last = transactions.pop()
    action = last.get("action", "organize")
    dest_root = Path(last.get("dest_root", str(source))).resolve()
    stop_roots = {source, dest_root}

    restored = 0
    for move in reversed(last.get("moves", [])):
        src = Path(move["src"])
        dst = Path(move["dst"])
        if dst.exists():
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            _cleanup_empty_parents(dst.parent, stop_roots)
            restored += 1

    _write_transactions(log_path, transactions)
    return action, restored
