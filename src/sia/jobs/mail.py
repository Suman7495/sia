"""A mailbox, reached through a connected app (Microsoft Graph tool names, set in the settings)."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sia.jobs.core import JobContext, JobFailed
from sia.jobs.schema import Schema

logger = logging.getLogger(__name__)


@dataclass
class Message:
    """One mail message, as the mailbox reports it.

    Attributes:
        subject: Its subject.
        address: The other person's address: the first recipient of a sent message, the sender
            of a received one.
        name: Their name, if known.
        when: When it was sent or received (ISO text).
        conversation: The thread's id.
        preview: The start of the text.
        sender: The address it came from (the user's own for a sent message).
        read: Whether the user has opened it (``True`` when the mailbox does not say).
        id: The mailbox's own id for it (empty when the mailbox did not give one).
    """

    subject: str
    address: str
    name: str
    when: str
    conversation: str
    preview: str
    sender: str = ""
    read: bool = True
    id: str = ""


class Mailbox:
    """Reads sent and received mail, and makes drafts. It never sends."""

    DATE = "%Y-%m-%dT%H:%M:%SZ"
    #: What is asked of the mailbox about each message.
    FIELDS = "id,subject,from,receivedDateTime,conversationId,bodyPreview,isRead"

    def __init__(self, ctx: JobContext) -> None:
        """Create it.

        Raises:
            JobBlocked: If no mail app is connected, or it must be signed in again.
        """
        self._ctx = ctx
        settings = ctx.settings
        self._app = ctx.require_app(settings.mail_sent_tool, ctx.prompts.no_mail_app)
        self._drafts = ctx.app_with(settings.mail_draft_tool)
        self._made: set[tuple[str, str]] = set()
        #: The web address of the draft made last, when the mailbox said (for "Open draft").
        self.last_link = ""
        self._automated = re.compile(settings.automated_senders, re.IGNORECASE)
        self._automatic_subject = re.compile(settings.automated_subjects, re.IGNORECASE)
        self._bulk = re.compile(settings.bulk_preview, re.IGNORECASE)

    @property
    def can_draft(self) -> bool:
        """Whether a connected app can create drafts."""
        return self._drafts is not None

    def automated(self, address: str) -> bool:
        """Whether ``address`` belongs to a machine (no-reply, notifications, bulk mailers)."""
        return bool(self._automated.search(address))

    def bulk(self, message: Message) -> bool:
        """Whether the start of the message reads like mass mail (a newsletter, an offer)."""
        return bool(self._bulk.search(message.preview or ""))

    def automatic_subject(self, subject: str) -> bool:
        """Whether ``subject`` is an automatic answer (a calendar reply, out of office)."""
        return bool(self._automatic_subject.search(subject))

    def sent(self, days: int) -> list[Message]:
        """What the user sent in the last ``days`` days, newest first."""
        settings = self._ctx.settings
        text = self._ctx.call(
            self._app,
            settings.mail_sent_tool,
            self._arguments(
                settings.mail_sent_tool,
                {
                    "mailFolder": "sentitems",
                    "$top": settings.mail_scan,
                    "$select": "subject,from,toRecipients,sentDateTime,conversationId,bodyPreview",
                    "$filter": f"sentDateTime ge {self._since(days)}",
                    "$orderby": "sentDateTime desc",
                },
            ),
        )
        found = []
        for item in self._items(text):
            to = (item.get("toRecipients") or [{}])[0].get("emailAddress", {})
            if to.get("address"):
                found.append(self._message(item, to, str(item.get("sentDateTime") or "")))
        return found

    def received(self, days: int, unread: bool = False) -> list[Message]:
        """What reached the user in the last ``days`` days (from anyone), newest first.

        Args:
            days: How far back to look.
            unread: Only what the user has not opened yet.
        """
        settings = self._ctx.settings
        since = f"receivedDateTime ge {self._since(days)}"
        text = self._ctx.call(
            self._app,
            settings.mail_inbox_tool,
            self._arguments(
                settings.mail_inbox_tool,
                {
                    "$top": settings.mail_scan * 3,
                    "$select": self.FIELDS,
                    # The ordering property comes first in the filter (a rule of Graph).
                    "$filter": f"{since} and isRead eq false" if unread else since,
                    "$orderby": "receivedDateTime desc",
                },
            ),
        )
        found = []
        for item in self._items(text):
            sender = (item.get("from") or {}).get("emailAddress", {})
            if sender.get("address"):
                message = self._message(item, sender, str(item.get("receivedDateTime") or ""))
                # The filter is asked of the app; checked here too, in case it left the filter out.
                if not (unread and message.read):
                    found.append(message)
        return found

    def recent(self, count: int) -> list[Message]:
        """The newest ``count`` messages of the inbox, newest first, with their ids."""
        settings = self._ctx.settings
        text = self._ctx.call(
            self._app,
            settings.mail_sent_tool,
            self._arguments(
                settings.mail_sent_tool,
                {
                    "mailFolder": settings.mail_inbox_folder,
                    "$top": count,
                    "$select": self.FIELDS,
                    "$orderby": "receivedDateTime desc",
                },
            ),
        )
        found = []
        for item in self._items(text):
            sender = (item.get("from") or {}).get("emailAddress", {})
            if sender.get("address") and item.get("id"):
                found.append(self._message(item, sender, str(item.get("receivedDateTime") or "")))
        return found

    def find(self, subject: str, count: int) -> list[Message]:
        """Messages anywhere in the mailbox whose subject contains ``subject``.

        The mailbox does the search, so an email older than the newest few is found too. Pass the
        subject without "Re:"/"Fwd:", which differ from message to message of a thread.
        """
        core = subject.strip()[:120].replace("'", "''")
        if not core:
            return []
        settings = self._ctx.settings
        try:
            text = self._ctx.call(
                self._app,
                settings.mail_inbox_tool,
                self._arguments(
                    settings.mail_inbox_tool,
                    {
                        "$top": count,
                        "$select": self.FIELDS,
                        "$filter": f"contains(subject,'{core}')",
                    },
                ),
            )
        except JobFailed:
            return []
        found = []
        for item in self._items(text):
            sender = (item.get("from") or {}).get("emailAddress", {})
            if sender.get("address") and item.get("id"):
                found.append(self._message(item, sender, str(item.get("receivedDateTime") or "")))
        found.sort(key=lambda message: message.when, reverse=True)
        return found

    def answered(self, days: int) -> tuple[set[str], set[str]]:
        """The addresses and thread ids that have written to the user in the last ``days`` days."""
        senders, threads = set(), set()
        for message in self.received(days):
            senders.add(message.address.lower())
            if message.conversation:
                threads.add(message.conversation)
        return senders, threads

    def draft(self, to: str, subject: str, body: str) -> bool:
        """Save a draft in the mailbox, without a recipient if ``to`` is empty. Nothing is sent.

        The same draft (recipient and subject) is made once in a run. Returns whether one was made.

        Raises:
            JobFailed: If no connected app can create drafts, or the app refused.
        """
        if self._drafts is None:
            raise JobFailed(self._ctx.prompts.no_draft_app)
        key = (to.lower(), subject.lower())
        if key in self._made:
            return False
        tool = self._ctx.settings.mail_draft_tool
        schema = self._ctx.schema(self._drafts, tool)
        made = self._ctx.call(self._drafts, tool, self._draft_arguments(schema, to, subject, body))
        self._made.add(key)
        try:
            data = json.loads(made) if made.lstrip().startswith("{") else {}
            self.last_link = str(data.get("webLink") or "") if isinstance(data, dict) else ""
        except ValueError:
            self.last_link = ""
        return True

    def _draft_arguments(
        self, schema: dict[str, Any], to: str, subject: str, body: str
    ) -> dict[str, Any]:
        """The arguments for a draft, shaped as this tool's schema says (spellings included)."""
        content_type = Schema.choose(Schema.find(schema, "contentType"), "text", "text")
        recipients = Schema.find(schema, "toRecipients")
        listed: list[Any] = []
        if to:
            listed = (
                [to] if Schema.takes_strings(recipients) else [{"emailAddress": {"address": to}}]
            )
        message = {
            "subject": subject,
            "body": {"contentType": content_type, "content": body},
            "toRecipients": listed,
        }
        properties = Schema.properties(schema)
        nested = properties.get("body")
        wrapped = not properties or (
            isinstance(nested, dict) and "subject" in Schema.properties(nested)
        )
        return {"body": message} if wrapped else message

    def _arguments(self, tool: str, wanted: dict[str, Any]) -> dict[str, Any]:
        """``wanted`` under the names this app's tool really uses, and only those it has.

        Apps spell the same argument differently (``mailFolderId`` or ``mailFolder-id``, with or
        without ``$``); the tool's own description is read and a name that matches is taken. An
        argument the tool does not have is left out rather than sent wrong.
        """
        known = self._ctx.arguments(self._app, tool)
        if not known:
            return {("mailFolderId" if k == "mailFolder" else k): v for k, v in wanted.items()}
        chosen: dict[str, Any] = {}
        for key, value in wanted.items():
            bare = key.lstrip("$")
            name = next((n for n in known if n == key or n.lstrip("$") == bare), None) or next(
                (n for n in known if n.lstrip("$").startswith(bare)), None
            )
            if name is not None:
                chosen[name] = value
        return chosen

    @classmethod
    def _since(cls, days: int) -> str:
        return (datetime.now(UTC) - timedelta(days=days)).strftime(cls.DATE)

    @staticmethod
    def _message(item: dict[str, Any], person: dict[str, Any], when: str) -> Message:
        sender = (item.get("from") or {}).get("emailAddress", {})
        return Message(
            str(item.get("subject") or ""),
            str(person.get("address") or ""),
            str(person.get("name") or ""),
            when,
            str(item.get("conversationId") or ""),
            str(item.get("bodyPreview") or ""),
            str(sender.get("address") or ""),
            item.get("isRead") is not False,
            str(item.get("id") or ""),
        )

    @staticmethod
    def _items(text: str) -> list[dict[str, Any]]:
        """The messages in an app's answer: the ``value`` list of a Graph reply, or a bare list."""
        try:
            data = json.loads(text)
        except ValueError:
            return []
        items = data.get("value") if isinstance(data, dict) else data
        return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
