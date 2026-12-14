from __future__ import annotations

import hashlib
import json
import shutil
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

LOG_FILENAME = ".tidybox_log.json"
DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "rules.yaml"


def load_rules(config_path: Optional[Path] = None) -> Dict[str, str]:
    """Load YAML rules and return a lowercase extension -> category mapping."""
    path = config_path or DEFAULT_RULES_PATH
    if not path.exists():
        raise FileNotFoundError(f"Rules file not found: {path}")

    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    ext_map: Dict[str, str] = {}
    for category, extensions in data.get("categories", {}).items():
        for ext in extensions or []:
            normalized = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
            ext_map[normalized] = category
    return ext_map


def compute_sha256(file_path: Path, chunk_size: int = 65536) -> str:
    """Compute SHA-256 hash of a file in chunks to keep memory usage low."""
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        while chunk := f.read(chunk_size):
            hasher.update(chunk)
    return hasher.hexdigest()


def _resolve_collision(dest: Path) -> Path:
    """Avoid overwriting existing files by appending (1), (2), etc."""
    if not dest.exists():
        return dest
    stem, suffix = dest.stem, dest.suffix
    counter = 1
    while True:
        candidate = dest.with_name(f"{stem} ({counter}){suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def _append_transaction(target_dir: Path, action: str, moves: List[Dict[str, str]]) -> None:
    """Append a batch of file moves to the directory's rollback log."""
    if not moves:
        return
    log_path = target_dir / LOG_FILENAME
    history: List[Dict] = []
    if log_path.exists():
        try:
            history = json.loads(log_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            history = []

    history.append(
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "action": action,
            "moves": moves,
        }
    )
    log_path.write_text(json.dumps(history, indent=2), encoding="utf-8")


def organize_directory(
    target_dir: Path,
    config_path: Optional[Path] = None,
    dry_run: bool = False,
    fallback_category: str = "Other",
) -> List[Tuple[Path, Path, str]]:
    """Sort top-level files in target_dir into category subfolders."""
    target_dir = target_dir.resolve()
    if not target_dir.is_dir():
        raise NotADirectoryError(f"Not a directory: {target_dir}")

    ext_map = load_rules(config_path)
    planned: List[Tuple[Path, Path, str]] = []
    executed_moves: List[Dict[str, str]] = []

    for item in sorted(target_dir.iterdir()):
        if not item.is_file() or item.name.startswith("."):
            continue

        category = ext_map.get(item.suffix.lower(), fallback_category)
        dest_dir = target_dir / category
        dest_path = _resolve_collision(dest_dir / item.name)
        planned.append((item, dest_path, category))

        if not dry_run:
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(item), str(dest_path))
            executed_moves.append({"src": str(item), "dst": str(dest_path)})

    if not dry_run:
        _append_transaction(target_dir, "organize", executed_moves)

    return planned


def find_duplicates(
    target_dir: Path, recursive: bool = True
) -> Dict[str, List[Path]]:
    """Find exact duplicate files using size pre-filtering + SHA-256 hashing."""
    target_dir = target_dir.resolve()
    if not target_dir.is_dir():
        raise NotADirectoryError(f"Not a directory: {target_dir}")

    # Step 1: Group by file size first (fast pre-filter to avoid hashing unique sizes)
    size_groups: Dict[int, List[Path]] = defaultdict(list)
    iterator = target_dir.rglob("*") if recursive else target_dir.iterdir()

    for item in iterator:
        if not item.is_file() or item.name.startswith("."):
            continue
        if any(part.startswith(".") for part in item.relative_to(target_dir).parts):
            continue
        size_groups[item.stat().st_size].append(item)

    # Step 2: Hash only files that share the same byte size
    hash_groups: Dict[str, List[Path]] = defaultdict(list)
    for paths in size_groups.values():
        if len(paths) < 2:
            continue
        for p in sorted(paths):
            digest = compute_sha256(p)
            hash_groups[digest].append(p)

    return {digest: paths for digest, paths in hash_groups.items() if len(paths) > 1}


def quarantine_duplicates(
    target_dir: Path,
    duplicates: Dict[str, List[Path]],
    dry_run: bool = False,
) -> List[Tuple[Path, Path]]:
    """Move duplicate copies (keeping the first original) into _duplicates/."""
    target_dir = target_dir.resolve()
    quarantine_dir = target_dir / "_duplicates"
    planned: List[Tuple[Path, Path]] = []
    executed_moves: List[Dict[str, str]] = []

    for paths in duplicates.values():
        # Keep paths[0] as the original; quarantine the rest
        for dup in paths[1:]:
            dest = _resolve_collision(quarantine_dir / dup.name)
            planned.append((dup, dest))
            if not dry_run:
                quarantine_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dup), str(dest))
                executed_moves.append({"src": str(dup), "dst": str(dest)})

    if not dry_run:
        _append_transaction(target_dir, "dedupe", executed_moves)

    return planned


def undo_last_transaction(target_dir: Path) -> Tuple[Optional[str], int]:
    """Revert the most recent tidybox operation in target_dir."""
    target_dir = target_dir.resolve()
    log_path = target_dir / LOG_FILENAME
    if not log_path.exists():
        return None, 0

    history: List[Dict] = json.loads(log_path.read_text(encoding="utf-8"))
    if not history:
        return None, 0

    last_tx = history.pop()
    restored = 0

    for move in reversed(last_tx.get("moves", [])):
        src = Path(move["src"])
        dst = Path(move["dst"])
        if dst.exists():
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            restored += 1

        # Clean up empty category/_duplicates folder if we emptied it
        if dst.parent != target_dir and dst.parent.exists():
            try:
                dst.parent.rmdir()
            except OSError:
                pass

    if history:
        log_path.write_text(json.dumps(history, indent=2), encoding="utf-8")
    else:
        log_path.unlink(missing_ok=True)

    return last_tx.get("action"), restored
