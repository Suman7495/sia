"""Where the files a task makes are put, and a small Excel writer."""

from __future__ import annotations

import re
import zipfile
from collections.abc import Sequence
from pathlib import Path
from xml.sax.saxutils import escape

Cell = str | int | float | None


class XlsxWriter:
    """Writes one-sheet Excel files with only the standard library.

    A header row in bold, a frozen top row, a filter, and column widths that fit the text.
    Numbers stay numbers; everything else is text.
    """

    MAX_WIDTH = 60
    MIN_WIDTH = 8
    MAX_CELL_CHARS = 32_000
    HEADER_STYLE = 1
    WRAP_STYLE = 2
    CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

    CONTENT_TYPES = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )
    ROOT_RELS = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    WORKBOOK = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="{name}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    WORKBOOK_RELS = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )
    STYLES = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
        '<alignment vertical="top" wrapText="1"/></xf></cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        "</styleSheet>"
    )

    @classmethod
    def write(
        cls,
        path: Path,
        headers: Sequence[str],
        rows: Sequence[Sequence[Cell]],
        sheet: str = "Sheet1",
    ) -> None:
        """Write ``rows`` under ``headers`` to the Excel file ``path``."""
        table: list[list[Cell]] = [list(headers), *[list(row) for row in rows]]
        sheet_name = escape(re.sub(r"[\[\]:*?/\\]", " ", sheet)[:31] or "Sheet1", {'"': "&quot;"})
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", cls.CONTENT_TYPES)
            archive.writestr("_rels/.rels", cls.ROOT_RELS)
            archive.writestr("xl/workbook.xml", cls.WORKBOOK.format(name=sheet_name))
            archive.writestr("xl/_rels/workbook.xml.rels", cls.WORKBOOK_RELS)
            archive.writestr("xl/styles.xml", cls.STYLES)
            archive.writestr("xl/worksheets/sheet1.xml", cls._sheet(table))

    @classmethod
    def _sheet(cls, table: list[list[Cell]]) -> str:
        widths = [cls.MIN_WIDTH] * max(len(row) for row in table)
        body = []
        for number, row in enumerate(table, start=1):
            cells = []
            for column, value in enumerate(row):
                widths[column] = max(
                    widths[column], min(cls.MAX_WIDTH, len(str(value or "").split("\n")[0]) + 2)
                )
                cells.append(cls._cell(column, number, value))
            body.append(f'<row r="{number}">{"".join(cells)}</row>')
        columns = "".join(
            f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>'
            for i, w in enumerate(widths, start=1)
        )
        last = f"{cls._name(len(widths) - 1)}{len(table)}"
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
            'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
            f"<cols>{columns}</cols><sheetData>{''.join(body)}</sheetData>"
            f'<autoFilter ref="A1:{last}"/></worksheet>'
        )

    @classmethod
    def _cell(cls, column: int, row: int, value: Cell) -> str:
        ref = f"{cls._name(column)}{row}"
        if value is None or value == "":
            return ""
        if isinstance(value, bool) or not isinstance(value, int | float):
            style = cls.HEADER_STYLE if row == 1 else cls.WRAP_STYLE
            text = cls.CONTROL.sub("", str(value))[: cls.MAX_CELL_CHARS]
            return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>'
        return f'<c r="{ref}"><v>{value}</v></c>'

    @staticmethod
    def _name(index: int) -> str:
        """The column letters of the zero-based column ``index`` (0 is A, 26 is AA)."""
        name = ""
        index += 1
        while index:
            index, remainder = divmod(index - 1, 26)
            name = chr(65 + remainder) + name
        return name


class OutputFolder:
    """The folder a task's files go in. A file never replaces another: a number is added."""

    FORBIDDEN = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
    MAX_NAME = 90

    def __init__(self, root: Path) -> None:
        """Create it.

        Args:
            root: The folder. It is made when the first file is.
        """
        self._root = root

    @property
    def root(self) -> Path:
        """The folder."""
        return self._root

    def path(self, name: str, suffix: str) -> Path:
        """A path for a new file called ``name`` that does not exist yet."""
        self._root.mkdir(parents=True, exist_ok=True)
        stem = self.FORBIDDEN.sub(" ", name).strip(" .") or "Tzara"
        stem = " ".join(stem.split())[: self.MAX_NAME]
        candidate = self._root / f"{stem}{suffix}"
        number = 2
        while candidate.exists():
            candidate = self._root / f"{stem} ({number}){suffix}"
            number += 1
        return candidate

    def folder(self, name: str) -> Path:
        """A new sub-folder called ``name`` (numbered if it exists), created."""
        made = self.path(name, "")
        made.mkdir()
        return made

    def text(self, name: str, content: str, suffix: str = ".md") -> Path:
        """Write ``content`` to a new text file and return its path."""
        target = self.path(name, suffix)
        target.write_text(content, encoding="utf-8")
        return target

    def table(
        self,
        name: str,
        headers: Sequence[str],
        rows: Sequence[Sequence[Cell]],
        sheet: str = "Sheet1",
    ) -> Path:
        """Write an Excel file and return its path."""
        target = self.path(name, ".xlsx")
        XlsxWriter.write(target, headers, rows, sheet)
        return target
