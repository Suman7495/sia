"""Answer the open email: found in the mailbox, written, saved as a reply draft."""

from __future__ import annotations

import html
import json
import logging
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, ClassVar

from sia.config import JobSettings
from sia.jobs.core import (
    Job,
    JobBlocked,
    JobContext,
    JobFailed,
    JobOutcomeUnknown,
    JobResult,
)
from sia.jobs.mail import Mailbox, Message

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Saved:
    """How the reply was left in the mailbox.

    Attributes:
        how: ``attached`` (a reply draft with the text above the quote), ``plain`` (a new
            message), ``text_missing`` (the reply draft exists but the text is not in it) or
            ``unknown`` (it is not known whether any draft exists).
        link: The draft's web address, if the mailbox said.
    """

    ATTACHED = "attached"
    PLAIN = "plain"
    TEXT_MISSING = "text_missing"
    UNKNOWN = "unknown"

    how: str
    link: str = ""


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
    """The email the user has open, as the mail app itself labels it.

    Attributes:
        instruction: What the user wants said, in their words (may be empty).
        subject: The subject shown above the open message.
        sender: Who it is from, as shown ("Name, address").
        when: The date shown.
        body: The message's own text, without the quoted thread.
        earlier: The older messages of the thread, quoted below it.
    """

    instruction: str = ""
    subject: str = ""
    sender: str = ""
    when: str = ""
    body: str = ""
    earlier: str = ""


class MailLocator:
    """Finds the mailbox message that is the open email.

    The mail app says exactly which email is open (subject and sender), so nothing is scored or
    guessed: the messages with that subject are taken, then the ones from that sender, then the one
    whose text starts like the open one. If that still leaves two, none is chosen: the user is told.
    """

    PREFIX: ClassVar[re.Pattern[str]] = re.compile(
        r"^\s*(?:(?:re|aw|wg|fw|fwd|antw)\s*:\s*)+", re.IGNORECASE
    )
    WORD: ClassVar[re.Pattern[str]] = re.compile(r"\w+", re.UNICODE)
    PREVIEW_WORDS: ClassVar[int] = 7

    @classmethod
    def key(cls, subject: str) -> str:
        """``subject`` without "Re:"/"Fwd:" prefixes, as lower-case words."""
        return " ".join(cls.WORD.findall(cls.PREFIX.sub("", subject).lower()))

    @classmethod
    def _from(cls, message: Message, sender: str) -> bool:
        """Whether ``sender`` (the text shown in the mail app) names this message's sender."""
        shown = sender.lower()
        if message.address and message.address.lower() in shown:
            return True
        name = " ".join(cls.WORD.findall(message.name.lower()))
        return bool(name) and f" {name} " in " " + " ".join(cls.WORD.findall(shown)) + " "

    @classmethod
    def _starts(cls, text: str) -> str:
        return " ".join(cls.WORD.findall(text.lower())[: cls.PREVIEW_WORDS])

    @classmethod
    def best(cls, messages: list[Message], mail: OpenMail) -> Message | None:
        """The message that is ``mail``; ``None`` if none has its subject or two fit equally."""
        wanted = cls.key(mail.subject)
        pool = [m for m in messages if wanted and cls.key(m.subject) == wanted]
        if len(pool) > 1 and mail.sender:
            pool = [m for m in pool if cls._from(m, mail.sender)] or pool
        if len(pool) > 1:
            begin = cls._starts(mail.body)
            if begin:
                pool = [m for m in pool if cls._starts(m.preview) == begin] or pool
        return pool[0] if len(pool) == 1 else None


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

    def user_writes(self, settings: JobSettings) -> tuple[str, ...]:
        """The user asked for this reply, so saving it (and a new message) as a draft is theirs."""
        return (
            settings.mail_reply_tool,
            settings.mail_reply_all_tool,
            settings.mail_update_tool,
            settings.mail_draft_tool,
        )

    def preflight(self, ctx: JobContext, request: str) -> None:
        """A mailbox that can list messages and answer one must be connected and signed in."""
        Mailbox(ctx)
        if ctx.app_with(ctx.settings.mail_reply_tool) is None:
            raise JobBlocked(ctx.prompts.reply_no_tool)

    def run(self, ctx: JobContext, request: str) -> JobResult:
        """Find the email on the screen, write the reply, and save it as a draft."""
        prompts, settings = ctx.prompts, ctx.settings
        shown = self._parse(request, settings.reply_screen_chars)
        if not shown.subject:
            raise JobFailed(prompts.reply_unclear)
        mailbox = Mailbox(ctx)
        ctx.step(prompts.step_finding_mail, 0.1)
        message = MailLocator.best(
            mailbox.find(MailLocator.PREFIX.sub("", shown.subject), settings.reply_recent_messages),
            shown,
        )
        if message is None:
            message = MailLocator.best(mailbox.recent(settings.reply_recent_messages), shown)
        if message is None:
            raise JobFailed(prompts.reply_unclear)
        logger.info("reply task: found the message with the open email's subject and sender")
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
                text=shown.body or own or message.preview,
                earlier=shown.earlier or earlier or "-",
            ),
        ).strip()
        if not reply:
            raise JobFailed(prompts.no_drafts_written.format(errors=""))

        ctx.step(prompts.step_saving_reply, 0.85)
        everyone = bool(
            re.search(settings.mail_reply_all_pattern, shown.instruction, re.IGNORECASE)
        ) and (ctx.app_with(settings.mail_reply_all_tool) is not None)
        tool = settings.mail_reply_all_tool if everyone else settings.mail_reply_tool
        saved = self._save(ctx, app, message, reply, tool)
        done = {
            Saved.ATTACHED: prompts.reply_done,
            Saved.PLAIN: prompts.reply_done_plain,
            Saved.TEXT_MISSING: prompts.reply_text_missing,
            Saved.UNKNOWN: prompts.reply_draft_unknown,
        }[saved.how]
        summary = done.format(name=message.name or message.address, subject=message.subject)
        summary += f"\n\n{reply}"
        if saved.link:
            summary += f"\n\n{prompts.reply_link_marker} {saved.link}"
        return JobResult(summary)

    # -- reading the request ------------------------------------------------------------------

    @staticmethod
    def _parse(request: str, limit: int) -> OpenMail:
        """What the bar read of the open email. Plain text (not JSON) is only an instruction."""
        try:
            data = json.loads(request)
        except ValueError:
            return OpenMail(request.strip())
        if not isinstance(data, dict):
            return OpenMail(request.strip())

        def text(key: str, size: int) -> str:
            return str(data.get(key) or "")[:size].strip()

        return OpenMail(
            instruction=text("instruction", 2000),
            subject=text("subject", 400),
            sender=text("from", 400),
            when=text("date", 100),
            body=text("body", limit),
            earlier=text("earlier", limit),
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

    def _save(self, ctx: JobContext, app: str, message: Message, reply: str, tool: str) -> Saved:
        """Save ``reply`` as a reply draft of ``message``, made with ``tool`` (reply or reply all).

        The mailbox makes the draft (thread, recipient and quoted email in place), then the reply
        is put above the quote. If the draft is known not to have been made, the reply is saved as
        a new message instead. **A second draft is never made when the first may exist**: once the
        mailbox has taken the request, a lost answer, an answer without an id or a failed edit
        leaves the draft in doubt, and the result says so instead of making another.
        """
        settings = ctx.settings
        try:
            made = ctx.call(app, tool, {"messageId": message.id, "body": {"Comment": ""}})
        except JobOutcomeUnknown as error:
            logger.warning("reply task: the reply draft may or may not exist: %s", error)
            return Saved(Saved.UNKNOWN)
        except JobFailed as error:  # known not made
            logger.warning("reply task: could not make the reply draft: %s", error)
            return self._plain(ctx, message, reply)
        try:
            draft = json.loads(made) if made.lstrip().startswith("{") else {}
            draft_id = str(draft.get("id") or "")
        except (ValueError, AttributeError):
            draft = {}
            draft_id = ""
        if not draft_id:
            logger.warning("reply task: the mailbox did not say which draft it made")
            return Saved(Saved.UNKNOWN)
        link = str(draft.get("webLink") or "")
        try:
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
        except (JobFailed, ValueError, AttributeError) as error:
            logger.warning("reply task: the draft exists but the text is not in it: %s", error)
            return Saved(Saved.TEXT_MISSING, link)
        return Saved(Saved.ATTACHED, link)

    @staticmethod
    def _plain(ctx: JobContext, message: Message, reply: str) -> Saved:
        """The reply as a new message (the reply draft was known not to exist)."""
        subject = f"{ctx.prompts.re_prefix} {message.subject}"
        try:
            Mailbox(ctx).draft(message.address, subject, reply)
        except JobOutcomeUnknown as error:
            logger.warning("reply task: the new draft may or may not exist: %s", error)
            return Saved(Saved.UNKNOWN)
        return Saved(Saved.PLAIN)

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
