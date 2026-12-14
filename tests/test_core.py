from pathlib import Path

from tidybox.core import (
    compute_sha256,
    find_duplicates,
    organize_directory,
    quarantine_duplicates,
    undo_last_transaction,
)
from tidybox.watcher import run_watch_cycle


def test_organize_dry_run_does_not_move_files(tmp_path: Path) -> None:
    pdf = tmp_path / "notes.pdf"
    pdf.write_text("hello", encoding="utf-8")

    planned = organize_directory(tmp_path, dry_run=True)

    assert len(planned) == 1
    assert pdf.exists()
    assert not (tmp_path / "Documents").exists()


def test_organize_and_undo_roundtrip(tmp_path: Path) -> None:
    pdf = tmp_path / "report.pdf"
    img = tmp_path / "photo.png"
    unknown = tmp_path / "mystery.xyz"
    pdf.write_text("pdf-data", encoding="utf-8")
    img.write_text("img-data", encoding="utf-8")
    unknown.write_text("xyz-data", encoding="utf-8")

    organize_directory(tmp_path)

    assert (tmp_path / "Documents" / "report.pdf").exists()
    assert (tmp_path / "Images" / "photo.png").exists()
    assert (tmp_path / "Other" / "mystery.xyz").exists()

    action, restored = undo_last_transaction(tmp_path)
    assert action == "organize"
    assert restored == 3
    assert pdf.exists() and img.exists() and unknown.exists()


def test_collision_resolution_avoids_overwrite(tmp_path: Path) -> None:
    docs = tmp_path / "Documents"
    docs.mkdir()
    (docs / "resume.pdf").write_text("original", encoding="utf-8")
    (tmp_path / "resume.pdf").write_text("new-version", encoding="utf-8")

    organize_directory(tmp_path)

    assert (docs / "resume.pdf").read_text(encoding="utf-8") == "original"
    assert (docs / "resume (1).pdf").read_text(encoding="utf-8") == "new-version"


def test_find_and_quarantine_duplicates_with_undo(tmp_path: Path) -> None:
    f1 = tmp_path / "a.txt"
    f2 = tmp_path / "copy_of_a.txt"
    f3 = tmp_path / "unique.txt"

    f1.write_text("exact-same-content", encoding="utf-8")
    f2.write_text("exact-same-content", encoding="utf-8")
    f3.write_text("something-different", encoding="utf-8")

    assert compute_sha256(f1) == compute_sha256(f2)

    dups = find_duplicates(tmp_path)
    assert len(dups) == 1

    moves = quarantine_duplicates(tmp_path, dups)
    assert len(moves) == 1
    assert f1.exists()
    assert not f2.exists()
    assert (tmp_path / "_duplicates" / "copy_of_a.txt").exists()

    action, restored = undo_last_transaction(tmp_path)
    assert action == "dedupe"
    assert restored == 1
    assert f2.exists()


def test_watch_cycle_prompts_and_respects_user_choice(tmp_path: Path) -> None:
    assert run_watch_cycle(tmp_path, prompt_fn=lambda *_: True) == "empty"

    pdf = tmp_path / "lecture.pdf"
    pdf.write_text("notes", encoding="utf-8")

    assert run_watch_cycle(tmp_path, prompt_fn=lambda *_: False) == "skipped"
    assert pdf.exists()

    assert run_watch_cycle(tmp_path, prompt_fn=lambda *_: True) == "organized"
    assert not pdf.exists()
    assert (tmp_path / "Documents" / "lecture.pdf").exists()
