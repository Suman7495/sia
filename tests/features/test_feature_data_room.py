"""Data room creation: files sorted against an investor checklist, gaps listed, nothing moved."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobs_helpers import ScriptedModel, sheet_rows
from sia.config import JobSettings
from sia.prompts import JobPrompts

pytestmark = pytest.mark.feature("Data room creation")

PROMPTS = JobPrompts()


@pytest.fixture(name="folder")
def folder_fixture(tmp_path: Path) -> Path:
    source = tmp_path / "docs"
    (source / "sub").mkdir(parents=True)
    (source / "Cap table 2025.csv").write_text("holder,shares")
    (source / "sub" / "Pitch deck v3.pdf").write_bytes(b"%PDF")
    (source / "sub" / "scan0042.txt").write_text("Annual accounts 2024 balance sheet")
    (source / ".hidden").write_text("secret")
    return source


def checklist_model() -> ScriptedModel:
    options = [(s, i) for s, items in JobSettings().dataroom_checklist.items() for i in items]
    index = options.index(("Financials", "Annual accounts"))
    return ScriptedModel(("Which document of an investor", json.dumps({"result": index})))


def test_files_are_filed_by_name_then_by_reading_and_gaps_are_listed(product, folder):
    sia = product(task_model=checklist_model())
    record = sia.task("dataroom", f"Make a data room from {folder}", answers=(False,))
    assert record["status"] == "done", record["error"]
    index = sheet_rows(next(Path(f) for f in record["files"] if f.endswith(".xlsx")))
    by_file = {row[0]: row for row in index[1:]}
    assert ".hidden" not in by_file, "hidden files are never part of a data room"
    assert by_file["Cap table 2025.csv"][1:3] == ["Cap table and funding", "Cap table"]
    assert by_file["sub/Pitch deck v3.pdf"][2] == "Pitch deck"
    assert by_file["sub/scan0042.txt"][2] == "Annual accounts"
    gaps = next(Path(f) for f in record["files"] if f.endswith(".md")).read_text()
    assert "[x] Cap table" in gaps and "[ ] MISSING: Patents and trademarks" in gaps


def test_nothing_is_copied_unless_the_user_says_yes(product, folder):
    sia = product(task_model=checklist_model())
    sia.task("dataroom", str(folder), answers=(False,))
    assert not (sia.outputs / PROMPTS.dataroom_folder).exists()


def test_after_a_yes_the_files_are_copied_and_the_originals_stay(product, folder):
    sia = product(task_model=checklist_model())
    record = sia.task("dataroom", str(folder), answers=(True,))
    copied = sia.outputs / PROMPTS.dataroom_folder
    assert (copied / "Cap table and funding" / "Cap table 2025.csv").read_text() == "holder,shares"
    assert (folder / "Cap table 2025.csv").exists(), "files are copied, never moved"
    assert str(copied) in record["files"]


def test_without_a_folder_or_notion_it_fails_at_once_and_says_what_to_give(product):
    sia = product(task_model=checklist_model())
    record = sia.task("dataroom", "make me a data room", seconds=5)
    assert record["status"] == "failed" and record["error"] == PROMPTS.need_folder


def test_an_empty_folder_is_said(product, tmp_path):
    (tmp_path / "empty").mkdir()
    sia = product(task_model=checklist_model())
    record = sia.task("dataroom", str(tmp_path / "empty"), seconds=5)
    assert record["status"] == "failed" and "empty" in record["error"]
