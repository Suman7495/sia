"""Meeting administration: notes, decisions and next steps from a recording or a transcript."""

from __future__ import annotations

import re
import subprocess
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path

from sia.jobs.core import Job, JobBlocked, JobContext, JobFailed, JobResult
from sia.jobs.mail import Mailbox
from sia.jobs.notion import Notion
from sia.jobs.paths import RequestPaths


class MeetingJob(Job):
    """Meeting notes, decisions and a follow-up email, from a transcript or a recording.

    The text comes from the Mac app (``Meeting: <title>`` and then the transcript, lines like
    ``[12:31] Me: ...`` and ``Others: ...``), a transcript file, pasted text, or an audio file
    turned into text by the program set in ``transcribe_command``. A long text is read in pieces,
    each giving its decisions, actions, points by topic, questions and risks; the pieces are
    merged in code (repeats removed, nobody invented as owner, no date made up) and the summary
    and the follow-up email are written from the merge, so no request is bigger than the model
    can read. The transcript is saved before anything else: it is never lost.
    """

    kind = "meeting"
    title = "Meeting notes"
    HEADER = re.compile(r"^\s*Meeting:\s*(?P<title>[^\n]*)\n", re.IGNORECASE)
    MIN_TRANSCRIPT = 400
    #: A recording posted by the app (it has the ``Meeting:`` header) is taken at this length: the
    #: header shows it is a transcript, so a short call is not mistaken for a request for one.
    MIN_RECORDED = 60

    def preflight(self, ctx: JobContext, request: str) -> None:
        """A transcript, or a recording that can be turned into text, must be there."""
        self._locate(ctx, request)

    def run(self, ctx: JobContext, request: str) -> JobResult:
        """Make the notes for the meeting in ``request`` and offer the follow-up steps."""
        prompts, settings = ctx.prompts, ctx.settings
        transcript, title = self._transcript(ctx, request)
        transcript = self._with_my_name(ctx, transcript)
        saved = ctx.outputs.text(
            prompts.meeting_transcript_file.format(title=title), transcript, ".txt"
        )
        ctx.partial(saved)

        pieces = self._pieces(transcript, settings.chunk_chars)
        found: dict[str, list] = {
            k: [] for k in ("decisions", "actions", "points", "questions", "risks")
        }
        for number, piece in enumerate(pieces, start=1):
            ctx.step(
                prompts.step_reading_part.format(number=number, total=len(pieces)),
                0.1 + 0.6 * number / len(pieces),
            )
            part = ctx.isolated(
                f"part {number}",
                lambda piece=piece: ctx.ask_json(prompts.meeting_extract, piece, {}),
            )
            part = part if isinstance(part, dict) else {}
            for key, into in found.items():
                items = part.get(key)
                into += items if isinstance(items, list) else []
        if not any(found.values()):
            raise JobFailed(prompts.meeting_nothing_read + ctx.skipped_note())

        decisions = self._lines(found["decisions"])
        questions = self._lines(found["questions"])
        risks = self._lines(found["risks"])
        actions = self._actions(ctx, found["actions"])
        topics = self._topics(ctx, found["points"])

        ctx.step(prompts.step_summary, 0.75)
        digest = "\n".join(f"{t}: {p}" for t, points in topics.items() for p in points)
        summary = (
            ctx.isolated(
                "summary",
                lambda: ctx.ask(
                    prompts.meeting_summary, f"{digest}\n\nDecisions:\n" + "\n".join(decisions)
                ),
                "",
            )
            or prompts.meeting_no_summary
        )
        ctx.step(prompts.step_recap, 0.85)
        recap = ctx.isolated(
            "follow-up email",
            lambda: ctx.ask(
                prompts.meeting_recap.format(about=ctx.about_the_user() or "-"),
                prompts.meeting_recap_source.format(
                    summary=summary,
                    decisions="\n".join(decisions) or "-",
                    actions="\n".join(f"{o}: {t} ({d})" for o, t, d, _ in actions) or "-",
                ),
            ),
            "",
        )
        notes = self._notes(
            ctx, title, summary, topics, decisions, actions, questions, risks, recap
        )
        file = ctx.outputs.text(prompts.meeting_file.format(title=title), notes)
        ctx.partial(file)
        done = [prompts.meeting_notes_saved.format(file=file.name)]
        todo = self.todo_lines(ctx, actions)
        if todo:
            done.append("\n\n" + prompts.meeting_todo_summary.format(lines=todo) + "\n\n")

        notes_app = ctx.app_with(settings.notes_page_tool)
        if notes_app and ctx.approve(
            prompts.meeting_approve_page.format(app=notes_app),
            notes[: settings.chunk_chars],
            allows=(settings.notes_page_tool,),
        ):
            made = ctx.isolated(
                "notes page", lambda: Notion(ctx, notes_app).create_page(title, notes), None
            )
            done.append(prompts.meeting_page_made.format(app=notes_app) if made is not None else "")
        if (
            recap
            and ctx.app_with(settings.mail_draft_tool)
            and ctx.approve(
                prompts.meeting_approve_draft, recap, allows=(settings.mail_draft_tool,)
            )
        ):
            saved_draft = ctx.isolated(
                "follow-up draft",
                lambda: Mailbox(ctx).draft("", f"{prompts.recap_subject} {title}", recap),
                False,
            )
            done.append(prompts.meeting_draft_made if saved_draft else "")
        return JobResult(
            " ".join(part for part in done if part) + ctx.skipped_note(), [file, saved]
        )

    # -- the text -------------------------------------------------------------------------------

    def _locate(self, ctx: JobContext, request: str) -> tuple[str, Path | None]:
        """Where the text is: ``("text", None)`` in the request, or ``("file", path)``.

        Raises:
            JobBlocked: If there is none, or it cannot be turned into text.
        """
        settings, prompts = ctx.settings, ctx.prompts
        header = self.HEADER.match(request)
        if header and len(request) >= self.MIN_TRANSCRIPT:
            return "text", None
        if header and request[header.end() :].strip():
            if len(request) >= self.MIN_RECORDED + header.end():
                return "text", None
            raise JobBlocked(prompts.meeting_too_short)
        path = RequestPaths.find(request, folder=False)
        if path is not None:
            suffix = path.suffix.lower()
            if suffix in settings.text_suffixes:
                return "file", path
            if suffix in settings.audio_suffixes:
                if not settings.transcribe_command:
                    raise JobBlocked(prompts.meeting_no_transcriber)
                return "file", path
            raise JobBlocked(prompts.meeting_file_kind.format(suffix=suffix))
        if len(request) >= self.MIN_TRANSCRIPT:
            return "text", None
        raise JobBlocked(prompts.meeting_need_text)

    def _transcript(self, ctx: JobContext, request: str) -> tuple[str, str]:
        """The meeting's text and a title for it."""
        _, path = self._locate(ctx, request)
        if path is None:
            header = self.HEADER.match(request)
            if header:
                return request[header.end() :], header.group(
                    "title"
                ).strip() or ctx.prompts.meeting_untitled
            return request, ctx.prompts.meeting_untitled
        if path.suffix.lower() in ctx.settings.text_suffixes:
            return path.read_text(encoding="utf-8", errors="replace"), path.stem
        return self._transcribe(ctx, path), path.stem

    @staticmethod
    def _transcribe(ctx: JobContext, audio: Path) -> str:
        command = ctx.settings.transcribe_command
        ctx.step(ctx.prompts.step_transcribing.format(name=audio.name), 0.05)
        try:
            done = subprocess.run(
                [part.replace("{audio}", str(audio)) for part in command],
                capture_output=True,
                text=True,
                timeout=ctx.settings.approval_seconds,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise JobFailed(ctx.prompts.meeting_transcribe_failed.format(error=error)) from error
        if not done.stdout.strip():
            raise JobFailed(ctx.prompts.meeting_transcribe_failed.format(error="no text"))
        return done.stdout

    @staticmethod
    def _with_my_name(ctx: JobContext, text: str) -> str:
        """Lines said by "Me" carry the user's own name, if Sia knows it."""
        name = ctx.user_name()
        if not name:
            return text
        return re.sub(
            r"^((?:\[[\d:]+\]\s*)?)Me\s*:",
            lambda found: f"{found.group(1)}{name}:",
            text,
            flags=re.MULTILINE,
        )

    @staticmethod
    def _pieces(text: str, size: int) -> list[str]:
        """``text`` cut at line ends into pieces of about ``size`` characters."""
        pieces, current = [], ""
        for line in text.splitlines():
            if current and len(current) + len(line) > size:
                pieces.append(current)
                current = ""
            current += line + "\n"
        return [*pieces, current] if current.strip() else pieces

    # -- merging what the pieces found ------------------------------------------------------------

    @staticmethod
    def _line(item: object) -> str:
        if isinstance(item, dict):
            return " - ".join(str(v) for v in item.values() if v)
        return " ".join(str(item).split())

    @classmethod
    def _lines(cls, items: list) -> list[str]:
        """The distinct non-empty lines of ``items`` (the same thing said twice is kept once)."""
        seen: dict[str, str] = {}
        for item in items:
            line = cls._line(item)
            if line:
                seen.setdefault(re.sub(r"\W+", " ", line.lower()).strip(), line)
        return list(seen.values())

    def _actions(self, ctx: JobContext, items: list) -> list[tuple[str, str, str, str]]:
        """Actions as ``(owner, task, due, source)``: repeats merged, gaps stated, none invented."""
        prompts = ctx.prompts
        kept: list[tuple[str, str, str, str]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            task = " ".join(str(item.get("task") or "").split())
            if not task:
                continue
            owner = " ".join(str(item.get("owner") or "").split()) or prompts.unassigned
            due = " ".join(str(item.get("due") or "").split()) or prompts.no_date
            source = " ".join(str(item.get("source") or "").split())
            same = next(
                (
                    n
                    for n, (_, other, _, _) in enumerate(kept)
                    if SequenceMatcher(None, task.lower(), other.lower()).ratio()
                    >= ctx.settings.action_similarity
                ),
                None,
            )
            if same is None:
                kept.append((owner, task, due, source))
            else:  # the same task again: keep the version that says more
                old = kept[same]
                kept[same] = (
                    old[0] if old[0] != prompts.unassigned else owner,
                    old[1],
                    old[2] if old[2] != prompts.no_date else due,
                    old[3] or source,
                )
        return kept

    @staticmethod
    def _topics(ctx: JobContext, items: list) -> dict[str, list[str]]:
        """Points grouped by topic, in the order they came; a point said twice is kept once."""
        topics: dict[str, list[str]] = {}
        names: dict[str, str] = {}
        for item in items:
            topic = point = ""
            if isinstance(item, dict):
                topic = " ".join(str(item.get("topic") or "").split())
                point = " ".join(str(item.get("point") or "").split())
            else:
                point = " ".join(str(item).split())
            if not point:
                continue
            topic = topic or ctx.prompts.meeting_general
            key = topic.lower()
            names.setdefault(key, topic)
            group = topics.setdefault(names[key], [])
            if point.lower() not in (p.lower() for p in group):
                group.append(point)
        return topics

    @staticmethod
    def todo_lines(ctx: JobContext, actions: list[tuple[str, str, str, str]]) -> str:
        """The action items as a checklist: task, owner, due date."""
        p = ctx.prompts
        return "\n".join(
            p.meeting_todo_line.format(task=t, owner=o, due=d).replace("\n", " ")
            for o, t, d, _ in actions
        )

    def _notes(
        self,
        ctx: JobContext,
        title: str,
        summary: str,
        topics: dict[str, list[str]],
        decisions: list[str],
        actions: list[tuple[str, str, str, str]],
        questions: list[str],
        risks: list[str],
        recap: str,
    ) -> str:
        p = ctx.prompts

        def bullets(items: list[str]) -> str:
            return "\n".join(f"- {item}" for item in items) or "-"

        by_topic = (
            "\n\n".join(f"### {topic}\n{bullets(points)}" for topic, points in topics.items())
            or "-"
        )
        table = "\n".join(f"| {o} | {t} | {d} | {s} |".replace("\n", " ") for o, t, d, s in actions)
        action_text = f"{p.meeting_actions_header}\n{table}" if actions else "-"
        return p.meeting_notes.format(
            title=title,
            date=date.today().isoformat(),
            summary=summary,
            todo=self.todo_lines(ctx, actions) or p.meeting_no_todo,
            topics=by_topic,
            decisions=bullets(decisions),
            actions=action_text,
            questions=bullets(questions),
            risks=bullets(risks),
            recap=recap or p.meeting_no_recap,
        )
