import os
from datetime import datetime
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


def test_nested_categories_and_undo_roundtrip(tmp_path: Path) -> None:
    pdf = tmp_path / "report.pdf"
    docx = tmp_path / "essay.docx"
    img = tmp_path / "photo.png"
    unknown = tmp_path / "mystery.xyz"
    pdf.write_text("pdf-data", encoding="utf-8")
    docx.write_text("docx-data", encoding="utf-8")
    img.write_text("img-data", encoding="utf-8")
    unknown.write_text("xyz-data", encoding="utf-8")

    organize_directory(tmp_path)

    assert (tmp_path / "Documents" / "PDFs" / "report.pdf").exists()
    assert (tmp_path / "Documents" / "Word Documents" / "essay.docx").exists()
    assert (tmp_path / "Images" / "photo.png").exists()
    assert (tmp_path / "Other" / "mystery.xyz").exists()

    action, restored = undo_last_transaction(tmp_path)
    assert action == "organize"
    assert restored == 4
    assert pdf.exists() and docx.exists() and img.exists() and unknown.exists()
    assert not (tmp_path / "Documents").exists()


def test_custom_destination_and_month_year_folders(tmp_path: Path) -> None:
    source = tmp_path / "Downloads"
    archive = tmp_path / "TidyArchive"
    source.mkdir()

    pdf = source / "lecture.pdf"
    code = source / "main.py"
    pdf.write_text("pdf-notes", encoding="utf-8")
    code.write_text("print('hi')", encoding="utf-8")

    nov_ts = datetime(2026, 11, 15, 12, 0).timestamp()
    os.utime(pdf, (nov_ts, nov_ts))
    os.utime(code, (nov_ts, nov_ts))

    organize_directory(source, dest_dir=archive, dated=True, date_by="modified")

    assert not pdf.exists()
    assert not code.exists()
    assert (archive / "November 2026" / "Documents" / "PDFs" / "lecture.pdf").exists()
    assert (archive / "November 2026" / "Code" / "main.py").exists()

    action, restored = undo_last_transaction(source)
    assert action == "organize"
    assert restored == 2
    assert pdf.exists() and code.exists()
    assert not (archive / "November 2026").exists()


def test_file_date_range_filter(tmp_path: Path) -> None:
    oct_pdf = tmp_path / "october.pdf"
    nov_pdf = tmp_path / "november.pdf"
    dec_pdf = tmp_path / "december.pdf"

    for f, month in [(oct_pdf, 10), (nov_pdf, 11), (dec_pdf, 12)]:
        f.write_text(f"month-{month}", encoding="utf-8")
        ts = datetime(2026, month, 10, 14, 0).timestamp()
        os.utime(f, (ts, ts))

    organize_directory(
        tmp_path,
        dated=True,
        file_from="2026-11-01",
        file_to="2026-11-30",
    )

    assert oct_pdf.exists()
    assert dec_pdf.exists()
    assert not nov_pdf.exists()
    assert (tmp_path / "November 2026" / "Documents" / "PDFs" / "november.pdf").exists()


def test_recursive_directory_scan_skips_already_organized_folders(tmp_path: Path) -> None:
    nested_dir = tmp_path / "ProjectFiles" / "Subfolder"
    nested_dir.mkdir(parents=True)
    nested_pdf = nested_dir / "syllabus.pdf"
    nested_img = nested_dir / "diagram.png"
    nested_pdf.write_text("syllabus", encoding="utf-8")
    nested_img.write_text("diagram", encoding="utf-8")

    # Already-organized folder that should be ignored during recursive scans
    existing_pdfs = tmp_path / "Documents" / "PDFs"
    existing_pdfs.mkdir(parents=True)
    already_sorted = existing_pdfs / "keep_here.pdf"
    already_sorted.write_text("sorted", encoding="utf-8")

    organize_directory(tmp_path, recursive=True)

    assert not nested_pdf.exists()
    assert not nested_img.exists()
    assert (tmp_path / "Documents" / "PDFs" / "syllabus.pdf").exists()
    assert (tmp_path / "Images" / "diagram.png").exists()
    assert already_sorted.exists()

    action, restored = undo_last_transaction(tmp_path)
    assert action == "organize"
    assert restored == 2
    assert nested_pdf.exists()
    assert nested_img.exists()


def test_collision_resolution_avoids_overwrite(tmp_path: Path) -> None:
    pdfs = tmp_path / "Documents" / "PDFs"
    pdfs.mkdir(parents=True)
    (pdfs / "resume.pdf").write_text("original", encoding="utf-8")
    (tmp_path / "resume.pdf").write_text("new-version", encoding="utf-8")

    organize_directory(tmp_path)

    assert (pdfs / "resume.pdf").read_text(encoding="utf-8") == "original"
    assert (pdfs / "resume (1).pdf").read_text(encoding="utf-8") == "new-version"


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


def test_watch_cycle_prompts_and_timetable_bounds(tmp_path: Path) -> None:
    assert run_watch_cycle(tmp_path, prompt_fn=lambda *_: True) == "empty"

    pdf = tmp_path / "lecture.pdf"
    pdf.write_text("notes", encoding="utf-8")

    assert (
        run_watch_cycle(
            tmp_path,
            prompt_fn=lambda *_: True,
            watch_start="2026-11-01",
            watch_end="2026-11-30",
            now=datetime(2026, 10, 25, 9, 0),
        )
        == "before_window"
    )
    assert pdf.exists()

    assert (
        run_watch_cycle(
            tmp_path,
            prompt_fn=lambda *_: True,
            watch_start="2026-11-01",
            watch_end="2026-11-30",
            now=datetime(2026, 12, 1, 9, 0),
        )
        == "after_window"
    )
    assert pdf.exists()

    assert (
        run_watch_cycle(
            tmp_path,
            prompt_fn=lambda *_: False,
            watch_start="2026-11-01",
            watch_end="2026-11-30",
            now=datetime(2026, 11, 15, 9, 0),
        )
        == "skipped"
    )
    assert pdf.exists()

    assert (
        run_watch_cycle(
            tmp_path,
            prompt_fn=lambda *_: True,
            watch_start="2026-11-01",
            watch_end="2026-11-30",
            now=datetime(2026, 11, 15, 9, 0),
        )
        == "organized"
    )
    assert not pdf.exists()
    assert (tmp_path / "Documents" / "PDFs" / "lecture.pdf").exists()
