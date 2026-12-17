"""Assemble a deliverable: an investor data room from the documents that exist."""

from __future__ import annotations

import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from sia.config import Checklist
from sia.jobs.core import Job, JobBlocked, JobContext, JobFailed, JobResult
from sia.jobs.notion import Notion, NotionPage
from sia.jobs.outputs import Cell
from sia.jobs.paths import RequestPaths

logger = logging.getLogger(__name__)


class FileText:
    """The first words of a file, to tell what it is. An unreadable file gives nothing."""

    @staticmethod
    def start(path: Path, chars: int) -> str:
        """About ``chars`` characters from the start of ``path``."""
        try:
            if path.suffix.lower() == ".pdf":
                from pypdf import PdfReader

                reader = PdfReader(str(path))
                text = " ".join((page.extract_text() or "") for page in reader.pages[:2])
            else:
                with path.open(encoding="utf-8", errors="replace") as handle:
                    text = handle.read(chars * 4)
        except Exception:
            logger.info("could not read %s", path.name, exc_info=True)
            return ""
        return " ".join(text.split())[:chars]


@dataclass
class Doc:
    """One document of the data room: a file, or a page in the notes app.

    Attributes:
        name: The file's path inside its folder, or the page's title.
        where: The file, or the page's address.
        path: The file on this Mac; ``None`` for a page.
        label: Its place in the checklist: (section, document), or ``None`` if unplaced.
        size: Size in KB; 0 for a page.
    """

    name: str
    where: str
    path: Path | None = None
    label: tuple[str, str] | None = None
    size: int = 0


class DataRoomJob(Job):
    """Investor data rooms: file what exists by section and show what is missing.

    The documents are files in a folder, or pages in the connected notes app (Notion). A document
    is filed under a section by what its name says; only the unclear ones are read and decided by
    the model. What the room should hold is a checklist in the settings. The index and the list
    of gaps are written first; the organised folder (copies, never moves) and the Data Room page
    in the notes app are made only after the user says yes.
    """

    kind = "dataroom"
    title = "Data room"
    NOTION_WORD = re.compile(r"\bnotion\b", re.IGNORECASE)

    def preflight(self, ctx: JobContext, request: str) -> None:
        """A folder that exists, or a connected notes app, must be there to take documents from."""
        self._source(ctx, request)

    def run(self, ctx: JobContext, request: str) -> JobResult:
        """Index the documents, report the gaps, and offer to organise them."""
        prompts, settings = ctx.prompts, ctx.settings
        folder, notes = self._source(ctx, request)
        checklist = settings.dataroom_checklist
        if folder is not None:
            ctx.step(prompts.step_scanning.format(folder=folder.name), 0.05)
            docs = self._files(folder, settings.dataroom_files)
            if not docs:
                raise JobFailed(prompts.folder_empty.format(folder=folder))
        else:
            assert notes is not None
            docs = self._pages(ctx, notes, checklist)
            if not docs:
                raise JobFailed(prompts.notes_empty.format(app=notes))
        self._place(ctx, docs, checklist, folder)

        index_rows: list[list[Cell]] = [
            [d.name, *(d.label or ("", "")), d.where, d.size] for d in docs
        ]
        index = ctx.outputs.table(
            prompts.dataroom_index_file, list(prompts.dataroom_index_columns), index_rows
        )
        ctx.partial(index)
        ctx.step(prompts.step_gaps, 0.7)
        have = {d.label for d in docs if d.label}
        missing = [(s, i) for s, items in checklist.items() for i in items if (s, i) not in have]
        gaps = ctx.outputs.text(
            prompts.dataroom_gaps_file, self._gap_report(ctx, checklist, docs, len(docs))
        )
        ctx.partial(gaps)
        made = [index, gaps]
        done = []

        placed = [d for d in docs if d.label]
        if (
            folder is not None
            and placed
            and ctx.approve(
                prompts.dataroom_approve.format(count=len(placed)),
                prompts.dataroom_approve_detail.format(
                    folder=ctx.outputs.root / prompts.dataroom_folder
                ),
            )
        ):
            target = self._copy(ctx, placed)
            made.append(target)
            done.append(prompts.dataroom_organised.format(folder=target.name))

        notes_app = notes or ctx.app_with(settings.notes_page_tool)
        wants_notion = notes is not None or bool(self.NOTION_WORD.search(request))
        if wants_notion and notes_app:
            page = self._notion_page(ctx, checklist, docs, missing)
            go, parent = self._where(ctx, notes_app, request, page)
            if go:
                ctx.isolated(
                    "Notion page",
                    lambda: Notion(ctx, notes_app).create_page(settings.notes_title, page, parent),
                )
                where = f" (inside {parent.title})" if parent else ""
                done.append(prompts.dataroom_notion_made.format(app=notes_app, where=where))
        elif wants_notion:
            done.append(prompts.dataroom_no_notes_app)
        return JobResult(
            prompts.dataroom_done.format(
                files=len(docs), filed=len(placed), missing=len(missing), organised=" ".join(done)
            )
            + ctx.skipped_note(),
            made,
        )

    # -- where the page is built ---------------------------------------------------------------

    def _where(
        self, ctx: JobContext, app: str, request: str, preview: str
    ) -> tuple[bool, NotionPage | None]:
        """Ask in which page of the notes app to build the data room.

        The pages offered are those that match the name in the request (else the title of the
        data room itself), the top of the workspace is always one of them, and a name can be typed.

        Returns:
            Whether to build it, and inside which page (``None``: at the top of the workspace).
        """
        prompts, settings = ctx.prompts, ctx.settings
        notion = Notion(ctx, app)
        found = re.search(settings.notes_where_pattern, request)
        query = next((g for g in (found.groups() if found else ()) if g), "").strip()
        for _ in range(settings.notes_where_tries):
            found_pages: dict[str, NotionPage] = {}
            for search in [query] if query else settings.notes_where_queries:
                for page in ctx.isolated(search, lambda q=search: notion.search(q), []) or []:
                    found_pages.setdefault(page.url, page)
            pages = [p for p in found_pages.values() if p.title != settings.notes_title][
                : settings.notes_where_options
            ]
            note = (
                prompts.dataroom_where_unknown.format(name=query, app=app) + "\n\n"
                if query and not pages
                else ""
            )
            answer = ctx.choose(
                prompts.dataroom_where_title.format(app=app),
                note + prompts.dataroom_where_detail.format(preview=preview[:1500]),
                [prompts.dataroom_where_top, *(page.title for page in pages)],
                allow_text=True,
                allows=(ctx.settings.notes_page_tool,),
            )
            if answer is None:
                return False, None
            index, typed = answer
            if index is not None:
                return True, (pages[index - 1] if index > 0 else None)
            query = typed
        return False, None

    # -- where the documents are ---------------------------------------------------------------

    def _source(self, ctx: JobContext, request: str) -> tuple[Path | None, str | None]:
        """The folder named in the request, or else the notes app; one of them must be there.

        Raises:
            JobBlocked: If there is neither (the message says how to give one).
        """
        found = RequestPaths.find(request, folder=True)
        if (
            found is not None
        ):  # a folder that is named is the source; Notion may still be the target
            return found, None
        mentions = bool(self.NOTION_WORD.search(request))
        if ctx.app_with(ctx.settings.notion_search_tool) is not None:
            return None, ctx.require_app(ctx.settings.notion_search_tool, ctx.prompts.need_folder)
        raise JobBlocked(ctx.prompts.need_folder_or_notes if mentions else ctx.prompts.need_folder)

    @staticmethod
    def _files(folder: Path, limit: int) -> list[Doc]:
        docs = []
        for path in sorted(folder.rglob("*")):
            relative = path.relative_to(folder).parts
            if path.is_file() and not any(part.startswith(".") for part in relative):
                docs.append(
                    Doc(
                        str(path.relative_to(folder)),
                        str(path),
                        path,
                        size=path.stat().st_size // 1024,
                    )
                )
            if len(docs) >= limit:
                break
        return docs

    def _pages(self, ctx: JobContext, app: str, checklist: Checklist) -> list[Doc]:
        """The notes app's pages that look like data room documents: one search per document."""
        notion = Notion(ctx, app)
        items = [item for section in checklist.values() for item in section]
        pages: dict[str, NotionPage] = {}
        for number, item in enumerate(items, start=1):
            ctx.step(
                ctx.prompts.step_searching.format(query=item), 0.05 + 0.5 * number / len(items)
            )
            for page in ctx.isolated(item, lambda q=item: notion.search(q), []) or []:
                if page.title != ctx.settings.notes_title:  # not our own earlier page
                    pages.setdefault(page.url, page)
            if len(pages) >= ctx.settings.notion_pages:
                break
        return [Doc(p.title, p.url) for p in list(pages.values())[: ctx.settings.notion_pages]]

    # -- filing ----------------------------------------------------------------------------------

    def _place(
        self, ctx: JobContext, docs: list[Doc], checklist: Checklist, folder: Path | None
    ) -> None:
        """Give each document its place: by its name, then by its first lines, then by the model."""
        undecided: list[Doc] = []
        for doc in docs:
            doc.label = self._by_name(doc.name.lower(), checklist)
            if doc.label is None:
                undecided.append(doc)
        for number, doc in enumerate(undecided[: ctx.settings.dataroom_model_files], start=1):
            ctx.step(
                ctx.prompts.step_reading_file.format(name=doc.name),
                0.1 + 0.5 * number / max(1, len(undecided)),
            )
            doc.label = ctx.isolated(doc.name, lambda d=doc: self._by_reading(ctx, d, checklist))

    @staticmethod
    def _by_name(name: str, checklist: Checklist) -> tuple[str, str] | None:
        for section, items in checklist.items():
            for item, words in items.items():
                if any(word in name for word in words):
                    return section, item
        return None

    def _by_reading(
        self, ctx: JobContext, doc: Doc, checklist: Checklist
    ) -> tuple[str, str] | None:
        text = FileText.start(doc.path, ctx.settings.dataroom_read_chars) if doc.path else ""
        if doc.path and not text:
            return None
        by_text = self._by_name(text.lower(), checklist)  # the same words, in the file's own start
        if by_text:
            return by_text
        options = [(s, i) for s, items in checklist.items() for i in items]
        listing = "\n".join(f"[{n}] {section}: {item}" for n, (section, item) in enumerate(options))
        answer = ctx.ask_json(
            ctx.prompts.classify_document.format(options=listing), f"{doc.name}\n{text}", {}
        )
        index = answer.get("result") if isinstance(answer, dict) else None
        return options[index] if isinstance(index, int) and 0 <= index < len(options) else None

    # -- what is made ----------------------------------------------------------------------------

    @staticmethod
    def _copy(ctx: JobContext, placed: list[Doc]) -> Path:
        """Copy the placed files into one folder per section (a copy: nothing is moved)."""
        target = ctx.outputs.folder(ctx.prompts.dataroom_folder)
        ctx.partial(target)
        for number, doc in enumerate(placed, start=1):
            ctx.step(ctx.prompts.step_copying, 0.75 + 0.2 * number / len(placed))
            if doc.path is None or doc.label is None:
                continue
            source, section = doc.path, doc.label[0]

            def copy(source: Path = source, section: str = section) -> bool:
                destination = target / section
                destination.mkdir(exist_ok=True)
                shutil.copy2(source, DataRoomJob._free(destination / source.name))
                return True

            ctx.isolated(doc.name, copy)
        return target

    def _gap_report(
        self, ctx: JobContext, checklist: Checklist, docs: list[Doc], total: int
    ) -> str:
        prompts = ctx.prompts
        lines = [prompts.dataroom_gaps_title.format(files=total), ""]
        for section, items in checklist.items():
            lines.append(f"## {section}")
            for item in items:
                found = [d for d in docs if d.label == (section, item)]
                if found:
                    lines.append(
                        f"- {prompts.mark_have} {item}: " + ", ".join(d.name for d in found)
                    )
                else:
                    lines.append(f"- {prompts.mark_missing} {item}")
            lines.append("")
        lines.append(prompts.dataroom_gaps_note)
        return "\n".join(lines)

    @staticmethod
    def _notion_page(
        ctx: JobContext, checklist: Checklist, docs: list[Doc], missing: list[tuple[str, str]]
    ) -> str:
        """The Data Room page: a summary, each section with its documents, what is missing."""
        prompts = ctx.prompts
        total = sum(len(items) for items in checklist.values())
        lines = [prompts.notion_status.format(found=total - len(missing), total=total), ""]
        for section, items in checklist.items():
            lines.append(f"## {section}")
            for item in items:
                found = [d for d in docs if d.label == (section, item)]
                if not found:
                    lines.append(f"- [ ] {item}: {prompts.notion_missing}")
                for d in found:
                    link = f"[{d.name}]({d.where})" if d.where.startswith("http") else d.name
                    lines.append(f"- [x] {item}: {link}")
            lines.append("")
        if missing:
            lines.append(f"## {prompts.notion_missing_heading}")
            lines += [f"- [ ] {section}: {item}" for section, item in missing]
        return "\n".join(lines)

    @staticmethod
    def _free(path: Path) -> Path:
        candidate, number = path, 2
        while candidate.exists():
            candidate = path.with_name(f"{path.stem} ({number}){path.suffix}")
            number += 1
        return candidate
