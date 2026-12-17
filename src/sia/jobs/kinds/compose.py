"""Write a new email and save it as a draft in the user's mailbox."""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from typing import ClassVar

from sia.config import JobSettings
from sia.jobs.core import Job, JobBlocked, JobContext, JobFailed, JobResult
from sia.jobs.mail import Mailbox, Message

logger = logging.getLogger(__name__)


class PersonFinder:
    """Finds the address of a person the user names, among the people in their recent mail."""

    ADDRESS: ClassVar[re.Pattern[str]] = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")

    @classmethod
    def address_in(cls, text: str) -> str:
        """The first email address written in ``text`` (empty if none)."""
        found = cls.ADDRESS.search(text or "")
        return found.group(0).rstrip(".") if found else ""

    @staticmethod
    def _words(text: str) -> list[str]:
        return re.findall(r"[^\W\d_]{2,}", text.lower())

    @classmethod
    def find(cls, name: str, messages: list[Message]) -> str:
        """The address of the one person called ``name``, or empty when none or several fit.

        Every word of the name must be a word of the person's display name (or of
        their address before the ``@``). The person who wrote most often wins only when they are the
        only one who fits: two people called Anna give no guess.
        """
        wanted = cls._words(name)
        if not wanted:
            return ""
        people: Counter[str] = Counter()
        for message in messages:
            for address, display in ((message.address, message.name), (message.sender, "")):
                if not address:
                    continue
                shown = cls._words(display) + cls._words(address.split("@")[0])
                if all(word in shown for word in wanted):
                    people[address.lower()] += 1
        return next(iter(people)) if len(people) == 1 else ""


class ComposeJob(Job):
    """Writes a new email from what the user asked for and saves it as a draft. Nothing is sent.

    The request is the user's words ("email Anna that the demo moves to Friday"), or JSON with
    ``instruction`` and ``visible`` (what was on the screen, as background). The recipient is the
    address written in the request, or the one person in the recent mail who has that name; if that
    is not clear the draft is saved without a recipient and the summary says so. The user pressed a
    button for it, so no question is asked.
    """

    kind = "compose"
    title = "Write a new email"
    interactive = True

    def user_writes(self, settings: JobSettings) -> tuple[str, ...]:
        """The user asked for this email, so saving it as a draft is theirs to have."""
        return (settings.mail_draft_tool,)

    def preflight(self, ctx: JobContext, request: str) -> None:
        """A mailbox that can save drafts must be connected and signed in."""
        mailbox = Mailbox(ctx)
        if not mailbox.can_draft:
            raise JobBlocked(ctx.prompts.compose_no_tool)

    def run(self, ctx: JobContext, request: str) -> JobResult:
        """Write the email and save it."""
        prompts, settings = ctx.prompts, ctx.settings
        instruction, screen = self._parse(request)
        if not instruction:
            raise JobFailed(prompts.compose_empty)
        ctx.step(prompts.step_composing, 0.2)
        raw = ctx.ask(
            prompts.compose_system.format(about=ctx.about_the_user() or "-"),
            prompts.compose_source.format(instruction=instruction, screen=screen[:1500] or "-"),
        )
        data = ctx.parse_json(raw)
        if not isinstance(data, dict) or not str(data.get("body") or "").strip():
            raise JobFailed(prompts.no_drafts_written.format(errors=""))
        subject = " ".join(str(data.get("subject") or "").split())[:200] or instruction[:60]
        body = str(data["body"]).strip()

        mailbox = Mailbox(ctx)
        to = PersonFinder.address_in(instruction) or PersonFinder.address_in(
            str(data.get("to") or "")
        )
        named = str(data.get("to") or "").strip()
        if not to and named:
            ctx.step(prompts.step_finding_person.format(name=named), 0.5)
            to = PersonFinder.find(named, mailbox.recent(settings.reply_recent_messages * 4))
        ctx.step(prompts.step_saving_draft, 0.8)
        mailbox.draft(to, subject, body)
        logger.info("compose task: draft saved (recipient %s)", "found" if to else "none")
        shown = prompts.compose_to.format(to=to) if to else ""
        done = prompts.compose_done.format(subject=subject, to=shown)
        if not to:
            done = (
                f'Done: the draft "{subject}"{prompts.compose_to_unknown}. '
                "It is saved in Outlook, in Drafts. Nothing was sent."
            )
        summary = f"{done}\n\n{body}"
        if mailbox.last_link:
            summary += f"\n\n{prompts.reply_link_marker} {mailbox.last_link}"
        return JobResult(summary)

    @staticmethod
    def _parse(request: str) -> tuple[str, str]:
        """The instruction and the screen text out of the request."""
        try:
            data = json.loads(request)
        except ValueError:
            return request.strip(), ""
        if not isinstance(data, dict):
            return request.strip(), ""
        return str(data.get("instruction") or "").strip()[:2000], str(data.get("visible") or "")
