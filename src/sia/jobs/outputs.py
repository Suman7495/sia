"""Where the files a task makes are put, and a small Excel writer."""

from __future__ import annotations

import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar
from xml.sax.saxutils import escape


@dataclass(frozen=True)
class Link:
    """A cell that opens an address when clicked: a web page (``https://...``) or ``mailto:...``.

    Attributes:
        url: Where it goes.
        label: What the cell shows; the address itself if empty.
    """

    url: str
    label: str = ""


Cell = str | int | float | Link | None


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
    LINK_STYLE = 3
    LINK_SCHEMES = ("http://", "https://", "mailto:")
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
        '<fonts count="3"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font>'
        '<font><u/><sz val="11"/><color rgb="FF0563C1"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
        '<alignment vertical="top" wrapText="1"/></xf>'
        '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">'
        '<alignment vertical="top"/></xf></cellXfs>'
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
            links: list[tuple[str, str]] = []
            archive.writestr("xl/worksheets/sheet1.xml", cls._sheet(table, links))
            if links:
                archive.writestr("xl/worksheets/_rels/sheet1.xml.rels", cls._sheet_rels(links))

    @classmethod
    def _sheet(cls, table: list[list[Cell]], links: list[tuple[str, str]]) -> str:
        """The sheet's XML; the address of each link cell is added to ``links`` as (cell, url)."""
        widths = [cls.MIN_WIDTH] * max(len(row) for row in table)
        body = []
        for number, row in enumerate(table, start=1):
            cells = []
            for column, value in enumerate(row):
                shown = value.label or value.url if isinstance(value, Link) else value
                widths[column] = max(
                    widths[column], min(cls.MAX_WIDTH, len(str(shown or "").split("\n")[0]) + 2)
                )
                cells.append(cls._cell(column, number, value, links))
            body.append(f'<row r="{number}">{"".join(cells)}</row>')
        columns = "".join(
            f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>'
            for i, w in enumerate(widths, start=1)
        )
        last = f"{cls._name(len(widths) - 1)}{len(table)}"
        hyperlinks = (
            "<hyperlinks>"
            + "".join(
                f'<hyperlink ref="{ref}" r:id="rId{n}"/>' for n, (ref, _) in enumerate(links, 1)
            )
            + "</hyperlinks>"
            if links
            else ""
        )
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
            'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
            f"<cols>{columns}</cols><sheetData>{''.join(body)}</sheetData>"
            f'<autoFilter ref="A1:{last}"/>{hyperlinks}</worksheet>'
        )

    @classmethod
    def _sheet_rels(cls, links: list[tuple[str, str]]) -> str:
        relationships = "".join(
            f'<Relationship Id="rId{n}" Type="http://schemas.openxmlformats.org/officeDocument/'
            f'2006/relationships/hyperlink" Target="{escape(url, {chr(34): "&quot;"})}" '
            'TargetMode="External"/>'
            for n, (_, url) in enumerate(links, 1)
        )
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{relationships}</Relationships>"
        )

    @classmethod
    def _cell(cls, column: int, row: int, value: Cell, links: list[tuple[str, str]]) -> str:
        ref = f"{cls._name(column)}{row}"
        if value is None or value == "":
            return ""
        if row > 1 and isinstance(value, str) and value.startswith(cls.LINK_SCHEMES):
            value = Link(value)  # an address written out is a link too
        if isinstance(value, Link):
            if not value.url.startswith(cls.LINK_SCHEMES):
                value = value.label or value.url  # never a link that is not a web or mail address
            else:
                links.append((ref, cls.CONTROL.sub("", value.url)))
                text = cls.CONTROL.sub("", value.label or value.url.removeprefix("mailto:"))
                return (
                    f'<c r="{ref}" s="{cls.LINK_STYLE}" t="inlineStr"><is>'
                    f'<t xml:space="preserve">{escape(text)}</t></is></c>'
                )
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


class XlsxReader:
    """Reads the first sheet of an Excel file (ours, or one saved again by Excel) as rows.

    A cell with a web link gives the link's address, not its label, so a "LinkedIn" cell that
    shows ``linkedin.com/in/anna`` gives the full address. Standard library only.
    """

    NS: ClassVar[dict[str, str]] = {
        "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "p": "http://schemas.openxmlformats.org/package/2006/relationships",
    }
    MAX_BYTES = 20_000_000

    @classmethod
    def read(cls, path: Path) -> list[dict[str, str]]:
        """The rows under the header row, each as ``{header: text}``; empty cells are ``""``.

        Raises:
            ValueError: If the file is not a readable Excel file.
        """
        from xml.etree import ElementTree

        try:
            with zipfile.ZipFile(path) as archive:
                if any(info.file_size > cls.MAX_BYTES for info in archive.infolist()):
                    raise ValueError("the spreadsheet is too large")
                names = set(archive.namelist())
                sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
                shared = (
                    cls._shared(archive, ElementTree) if "xl/sharedStrings.xml" in names else []
                )
                rels = "xl/worksheets/_rels/sheet1.xml.rels"
                targets = cls._targets(archive.read(rels), ElementTree) if rels in names else {}
        except (OSError, KeyError, zipfile.BadZipFile, ElementTree.ParseError) as error:
            raise ValueError(f"not a readable spreadsheet: {error}") from error
        links = {
            link.get("ref", ""): targets.get(link.get(f"{{{cls.NS['r']}}}id", ""), "")
            for link in sheet.iter(f"{{{cls.NS['m']}}}hyperlink")
        }
        table: list[dict[int, str]] = []
        for row in sheet.iter(f"{{{cls.NS['m']}}}row"):
            cells: dict[int, str] = {}
            for cell in row:
                ref = cell.get("r", "")
                column = 0
                for letter in "".join(c for c in ref if c.isalpha()):
                    column = column * 26 + ord(letter) - 64
                link = links.get(ref, "")
                text = link if link.startswith(("http://", "https://")) else cls._text(cell, shared)
                cells[column - 1] = text
            table.append(cells)
        if not table:
            return []
        headers = table[0]
        return [{headers[i]: row.get(i, "") for i in headers if headers[i]} for row in table[1:]]

    @classmethod
    def _text(cls, cell: Any, shared: list[str]) -> str:
        kind = cell.get("t")
        if kind == "inlineStr":
            return "".join(t.text or "" for t in cell.iter(f"{{{cls.NS['m']}}}t"))
        value = cell.find("m:v", cls.NS)
        text = value.text or "" if value is not None else ""
        if kind == "s" and text.isdigit() and int(text) < len(shared):
            return shared[int(text)]
        return text

    @classmethod
    def _shared(cls, archive: zipfile.ZipFile, tree: Any) -> list[str]:
        root = tree.fromstring(archive.read("xl/sharedStrings.xml"))
        return [
            "".join(t.text or "" for t in item.iter(f"{{{cls.NS['m']}}}t"))
            for item in root.iter(f"{{{cls.NS['m']}}}si")
        ]

    @classmethod
    def _targets(cls, data: bytes, tree: Any) -> dict[str, str]:
        root = tree.fromstring(data)
        return {
            rel.get("Id", ""): rel.get("Target", "")
            for rel in root.iter(f"{{{cls.NS['p']}}}Relationship")
        }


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
        stem = self.FORBIDDEN.sub(" ", name).strip(" .") or "Sia"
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
