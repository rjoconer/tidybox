from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Optional

LOG_FILENAME = ".tidybox_log.json"
_CASE_INSENSITIVE_FS = sys.platform in {"darwin", "win32"}

IGNORED_TEMP_SUFFIXES = frozenset(
    {".crdownload", ".part", ".download", ".opdownload", ".tmp", ".temp"}
)


def is_temporary_name(name: str) -> bool:
    """Return True for active browser downloads, temp files, and Office ~$ lock files."""
    lowered = name.lower()
    if lowered.startswith("~$"):
        return True
    return Path(lowered).suffix in IGNORED_TEMP_SUFFIXES


def _protected_exact_paths() -> set[Path]:
    paths: set[Path] = {Path.home().resolve()}
    if sys.platform == "win32":
        system_drive = os.environ.get("SystemDrive", "C:")
        for raw in (
            f"{system_drive}\\",
            f"{system_drive}\\Users",
            f"{system_drive}\\Program Files",
            f"{system_drive}\\Program Files (x86)",
            f"{system_drive}\\ProgramData",
        ):
            paths.add(Path(raw).resolve())
    else:
        for raw in ("/", "/Applications", "/Library", "/Users", "/var", "/private", "/tmp"):
            paths.add(Path(raw).resolve())
    return paths


def _protected_tree_roots() -> tuple[Path, ...]:
    if sys.platform == "win32":
        win_dir = os.environ.get("SystemRoot", "C:\\Windows")
        return (Path(win_dir).resolve(),)
    return tuple(Path(raw).resolve() for raw in ("/System", "/bin", "/sbin", "/usr", "/etc"))


def validate_safe_directory(target_dir: Path) -> Path:
    """Resolve target_dir and reject filesystem roots, raw home, and OS system directories."""
    resolved = target_dir.resolve()
    if resolved == resolved.parent or resolved in _protected_exact_paths():
        raise ValueError(
            f"Refusing to run on protected directory '{resolved}'. Choose a subfolder instead."
        )
    for sys_root in _protected_tree_roots():
        if resolved == sys_root or resolved.is_relative_to(sys_root):
            raise ValueError(
                f"Refusing to run inside protected system directory '{resolved}'."
            )
    return resolved


def _norm_name(name: str) -> str:
    return name.lower() if _CASE_INSENSITIVE_FS else name


def _get_existing_names(folder: Path, dir_cache: dict[Path, set[str]]) -> set[str]:
    names = dir_cache.get(folder)
    if names is None:
        names = set()
        if folder.is_dir():
            try:
                with os.scandir(folder) as it:
                    for entry in it:
                        names.add(_norm_name(entry.name))
            except OSError:
                pass
        dir_cache[folder] = names
    return names


def resolve_collision(
    target_path: Path,
    claimed: set[Path],
    dir_cache: Optional[dict[Path, set[str]]] = None,
) -> Path:
    """Append ' (1)', ' (2)', etc. if target_path already exists or is claimed."""
    if dir_cache is None:
        candidate = target_path
        counter = 1
        while candidate.exists() or candidate in claimed:
            candidate = target_path.with_name(
                f"{target_path.stem} ({counter}){target_path.suffix}"
            )
            counter += 1
        return candidate

    existing = _get_existing_names(target_path.parent, dir_cache)
    candidate = target_path
    counter = 1
    while _norm_name(candidate.name) in existing or candidate in claimed:
        candidate = target_path.with_name(
            f"{target_path.stem} ({counter}){target_path.suffix}"
        )
        counter += 1
    existing.add(_norm_name(candidate.name))
    return candidate


def atomic_write_text(path: Path, content: str) -> None:
    """Write text atomically via a temp file + os.replace() to prevent partial/corrupted files."""
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            handle.write(content)
            handle.flush()
            tmp_path = Path(handle.name)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def read_transactions(log_path: Path) -> list[dict]:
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


def write_transactions(log_path: Path, transactions: list[dict]) -> None:
    """Persist or remove .tidybox_log.json atomically."""
    if not transactions:
        if log_path.exists():
            log_path.unlink()
        return
    atomic_write_text(log_path, json.dumps(transactions, indent=2))


def cleanup_empty_parents(start_dir: Path, stop_roots: set[Path]) -> None:
    """Remove empty directories upward until reaching a protected root folder."""
    current = start_dir
    while current not in stop_roots and current != current.parent:
        try:
            current.rmdir()
            current = current.parent
        except OSError:
            break
