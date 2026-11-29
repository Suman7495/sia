"""Answer the open email: found in the mailbox, written, saved as a reply draft."""

from __future__ import annotations

import html
import json
import logging
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, ClassVar

from sia.jobs.core import Job, JobBlocked, JobContext, JobFailed, JobResult
from sia.jobs.mail import Mailbox, Message

logger = logging.getLogger(__name__)


class HtmlText(HTMLParser):
    """The readable text of an HTML email: no tags, scripts or styles, line breaks kept."""

    BREAKS: ClassVar[frozenset[str]] = frozenset({"br", "p", "div", "tr", "li", "h1", "h2", "h3"})
    SKIP: ClassVar[frozenset[str]] = frozenset({"script", "style", "head"})

    def __init__(self) -> None:
        """Create an empty reader."""
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Note a line break, or the start of text that is not shown."""
        if tag in self.SKIP:
            self._skipping += 1
        elif tag in self.BREAKS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        """Note the end of text that is not shown, or a block."""
        if tag in self.SKIP:
            self._skipping = max(0, self._skipping - 1)
        elif tag in self.BREAKS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        """Keep text that is shown."""
        if not self._skipping:
            self._parts.append(data)

    @classmethod
    def read(cls, markup: str) -> str:
        """``markup`` as plain text, with runs of blank lines folded."""
        parser = cls()
        parser.feed(markup)
        text = "".join(parser._parts).replace("\xa0", " ")
        return re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()


@dataclass
class OpenMail:
    """What the bar saw of the mail app.

    Attributes:
        instruction: What the user wants said, in their words (may be empty).
        window: The window's title.
        row: The selected row of the message list (sender, subject, time, first words).
        pane: The text of the reading pane: the open message.
        screen: The rest of the window's text.
    """

    instruction: str = ""
    window: str = ""
    row: str = ""
    pane: str = ""
    screen: str = ""


class MailLocator:
    """Tells which message of the mailbox the user has open, from what the mail app shows.

    Several messages of a thread have the same subject, so the subject only narrows it down. What
    tells them apart is the **selected row** of the list (sender, subject, time and the first words
    of the text, as the list shows them) and the **reading pane** (the open message's own text).
    Code decides, and a tie is not guessed: the user is told to try again.
    """

    PREFIX: ClassVar[re.Pattern[str]] = re.compile(
        r"^\s*(?:(?:re|aw|wg|fw|fwd|antw)\s*:\s*)+", re.IGNORECASE
    )
    WORD: ClassVar[re.Pattern[str]] = re.compile(r"\w+", re.UNICODE)
    PREVIEW_WORDS: ClassVar[int] = 7

    @classmethod
    def _norm(cls, text: str) -> str:
        return " " + " ".join(cls.WORD.findall(text.lower())) + " "

    @classmethod
    def _starts(cls, message: Message) -> str:
        """The first words of the message's text, normalised (the list and the pane show them)."""
        return " ".join(cls.WORD.findall(message.preview.lower())[: cls.PREVIEW_WORDS])

    @classmethod
    def score(cls, message: Message, row: str, pane: str, window: str, screen: str) -> int:
        """How well ``message`` fits what is shown: 0 if its subject is nowhere on screen."""
        subject = " ".join(cls.WORD.findall(cls.PREFIX.sub("", message.subject).lower()))
        shown = cls._norm(f"{window} {row} {pane} {screen}")
        if not subject or f" {subject} " not in shown:
            return 0
        points = 4
        name = " ".join(cls.WORD.findall(message.name.lower()))
        starts = cls._starts(message)
        # The selected row is the strongest evidence: its sender and the start of its text.
        if row:
            row_text = cls._norm(row)
            if name and f" {name} " in row_text:
                points += 6
            if len(starts) > 12 and f" {starts} " in row_text:
                points += 10
            if message.address.lower() in row.lower():
                points += 2
        # The reading pane starts with the open message's own text.
        if pane:
            head = cls._norm(pane[:900])
            if len(starts) > 12 and f" {starts} " in head:
                points += 8
            if name and f" {name} " in cls._norm(pane[:1500]):
                points += 2
        # Only a flat dump of the window: the weakest evidence.
        if not row and not pane and name and f" {name} " in shown:
            points += 1
        return points

    @classmethod
    def best(
        cls,
        messages: list[Message],
        row: str = "",
        pane: str = "",
        window: str = "",
        screen: str = "",
    ) -> Message | None:
        """The message the screen shows; ``None`` if none fits or two fit equally well.

        When only one message of the mailbox has this subject there is nothing to tell apart.
        """
        scored = [(cls.score(m, row, pane, window, screen), m) for m in messages]
        scored = [(points, m) for points, m in scored if points > 0]
        if not scored:
            return None
        scored.sort(key=lambda pair: -pair[0])
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            return None
        return scored[0][1]


class ReplyJob(Job):
    """Answers the email the user has open, as a reply draft in their mailbox. Nothing is sent.

    The mail app's window is not driven: it hides its reply box from other programs and shows it
    in several ways. The mailbox is asked instead, as the assistants that work well with Outlook do:
    the open message is found in it, read in full, and the reply is saved with the mailbox's own
    "reply" call, which keeps the thread, the recipient and the quoted email. The user asked for it
    by pressing a button, so no further question is asked.

    The request is JSON: ``instruction`` (what the user wants said, may be empty), ``window`` (the
    window's title), ``row`` (the selected row of the message list), ``pane`` (the reading pane's
    text) and ``visible`` (the rest of the window's text).
    """

    kind = "reply"
    title = "Reply to the open email"
    interactive = True

    def preflight(self, ctx: JobContext, request: str) -> None:
        """A mailbox that can list messages and answer one must be connected and signed in."""
        Mailbox(ctx)
        if ctx.app_with(ctx.settings.mail_reply_tool) is None:
            raise JobBlocked(ctx.prompts.reply_no_tool)

    def run(self, ctx: JobContext, request: str) -> JobResult:
        """Find the email on the screen, write the reply, and save it as a draft."""
        prompts, settings = ctx.prompts, ctx.settings
        shown = self._parse(request, settings.reply_screen_chars)
        mailbox = Mailbox(ctx)
        ctx.step(prompts.step_finding_mail, 0.1)
        message = MailLocator.best(
            mailbox.recent(settings.reply_recent_messages),
            shown.row,
            shown.pane,
            shown.window,
            shown.screen,
        )
        if message is None:
            raise JobFailed(prompts.reply_unclear)
        logger.info(
            "reply task: found the message (row %d chars, pane %d chars)",
            len(shown.row),
            len(shown.pane),
        )
        app = ctx.require_app(settings.mail_reply_tool, prompts.reply_no_tool)

        ctx.step(prompts.step_reading_mail, 0.3)
        own, earlier, people = self._read(ctx, app, message)
        ctx.step(prompts.step_writing_reply, 0.5)
        reply = ctx.ask(
            prompts.reply_system.format(about=ctx.about_the_user() or "-") + self._style(ctx),
            prompts.reply_open_source.format(
                instruction=shown.instruction or "-",
                sender=message.name or message.address,
                people=people or "-",
                subject=message.subject,
                when=message.when[:10],
                text=own or message.preview,
                earlier=earlier or "-",
            ),
        ).strip()
        if not reply:
            raise JobFailed(prompts.no_drafts_written.format(errors=""))

        ctx.step(prompts.step_saving_reply, 0.85)
        everyone = bool(
            re.search(settings.mail_reply_all_pattern, shown.instruction, re.IGNORECASE)
        ) and (ctx.app_with(settings.mail_reply_all_tool) is not None)
        tool = settings.mail_reply_all_tool if everyone else settings.mail_reply_tool
        attached, link = self._save(ctx, app, message, reply, tool)
        done = prompts.reply_done if attached else prompts.reply_done_plain
        summary = done.format(name=message.name or message.address, subject=message.subject)
        summary += f"\n\n{reply}"
        if link:
            summary += f"\n\n{prompts.reply_link_marker} {link}"
        return JobResult(summary)

    # -- reading the request ------------------------------------------------------------------

    @staticmethod
    def _parse(request: str, limit: int) -> OpenMail:
        """What the bar saw: the instruction, the selected row, the pane and the window's text.

        Plain text (not JSON) is only an instruction.
        """
        try:
            data = json.loads(request)
        except ValueError:
            return OpenMail(request.strip())
        if not isinstance(data, dict):
            return OpenMail(request.strip())

        def text(key: str, size: int) -> str:
            return str(data.get(key) or "")[:size]

        return OpenMail(
            instruction=text("instruction", 2000).strip(),
            window=text("window", 400),
            row=text("row", 1200),
            pane=text("pane", limit),
            screen=text("visible", limit),
        )

    # -- the mailbox --------------------------------------------------------------------------

    @staticmethod
    def _read(ctx: JobContext, app: str, message: Message) -> tuple[str, str, str]:
        """The email's own text, the thread before it, and who it went to (each may be empty).

        Mail apps put the whole earlier thread below a new message; it is cut off and given
        apart, so the model answers this message and only knows the rest as background.
        """
        settings = ctx.settings
        try:
            answer = ctx.call(
                app,
                settings.mail_get_tool,
                {"messageId": message.id, "select": "body,subject,toRecipients,ccRecipients"},
            )
            data = json.loads(answer) if answer.lstrip().startswith("{") else {}
        except (JobFailed, ValueError, AttributeError):
            return "", "", ""
        body = data.get("body") or {}
        content = str(body.get("content") or "")
        if str(body.get("contentType") or "").lower() == "html":
            content = HtmlText.read(content)
        quote = re.search(settings.mail_quote_pattern, content, re.IGNORECASE | re.MULTILINE)
        own, earlier = (
            (content[: quote.start()], content[quote.start() :]) if quote else (content, "")
        )

        def names(key: str) -> list[str]:
            found = []
            for item in data.get(key) or []:
                person = (item or {}).get("emailAddress") or {}
                found.append(str(person.get("name") or person.get("address") or ""))
            return [name for name in found if name]

        people = "; ".join(
            part
            for part in (
                f"to {', '.join(names('toRecipients')[:8])}" if names("toRecipients") else "",
                f"cc {', '.join(names('ccRecipients')[:8])}" if names("ccRecipients") else "",
            )
            if part
        )
        return (
            own.strip()[: settings.reply_body_chars],
            " ".join(earlier.split())[: settings.reply_thread_chars],
            people,
        )

    @staticmethod
    def _style(ctx: JobContext) -> str:
        """Some of the user's own emails, as examples of how they write (empty if none are kept)."""
        personal = ctx.services.personal
        if personal is None:
            return ""
        examples = personal.styles.recent("email", ctx.settings.reply_style_samples)
        if not examples:
            return ""
        lines = "\n".join(f"- {' '.join(example.split())[:400]}" for example in examples)
        return ctx.prompts.reply_style.format(lines=lines)

    def _save(
        self, ctx: JobContext, app: str, message: Message, reply: str, tool: str
    ) -> tuple[bool, str]:
        """Save ``reply`` as a reply draft of ``message``, made with ``tool`` (reply or reply all).

        Returns:
            Whether it is attached to the email, and the draft's web address (empty if unknown).

        The mailbox makes the draft (thread, recipient and quoted email in place), then the reply
        is put above the quote. If that cannot be done the reply is saved as a new message.
        """
        settings = ctx.settings
        try:
            made = ctx.call(app, tool, {"messageId": message.id, "body": {"Comment": ""}})
            draft = json.loads(made) if made.lstrip().startswith("{") else {}
            draft_id = str(draft.get("id") or "")
            if not draft_id:
                raise ValueError("the mailbox did not say which draft it made")
            existing = draft.get("body") or {}
            if not existing.get("content"):
                existing = self._draft_body(ctx, app, draft_id)
            kind = str(existing.get("contentType") or "").lower()
            quoted = str(existing.get("content") or "")
            if kind == "html":
                changed = {"contentType": "html", "content": self._html(reply, quoted)}
            else:  # the email was plain text, and so is the draft made from it
                changed = {"contentType": "text", "content": f"{reply.strip()}\n\n{quoted}"}
            ctx.call(
                app,
                settings.mail_update_tool,
                {"messageId": draft_id, "body": {"body": changed}},
            )
            return True, str(draft.get("webLink") or "")
        except (JobFailed, ValueError, AttributeError) as error:
            logger.warning("reply task: could not attach the draft to the email: %s", error)
            Mailbox(ctx).draft(message.address, f"{ctx.prompts.re_prefix} {message.subject}", reply)
            return False, ""

    @staticmethod
    def _draft_body(ctx: JobContext, app: str, draft_id: str) -> dict[str, Any]:
        """The body of a draft (its text and whether that is ``text`` or ``html``)."""
        answer = ctx.call(
            ctx.app_with(ctx.settings.mail_get_tool) or app,
            ctx.settings.mail_get_tool,
            {"messageId": draft_id, "select": "body"},
        )
        body = json.loads(answer).get("body")
        return body if isinstance(body, dict) else {}

    @staticmethod
    def _html(reply: str, existing: str) -> str:
        """The reply as paragraphs, put at the top of the draft's own HTML (its quoted email)."""
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", reply.strip()) if p.strip()]
        own = "".join(
            "<p>" + "<br>".join(html.escape(line) for line in p.splitlines()) + "</p>"
            for p in paragraphs
        )
        opening = re.search(r"<body[^>]*>", existing, re.IGNORECASE)
        if opening is None:
            return own + existing
        return existing[: opening.end()] + own + existing[opening.end() :]
