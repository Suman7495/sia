"""A mailbox over MCP, for the feature tests: Microsoft Graph tool names, drafts written to a file.

It runs as a program (stdio), like the real Outlook app does, so tasks reach it through the real
connection code. ``MAIL_STORE`` is the JSON file every call is recorded in; nothing is ever sent.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

PERSON = {
    "type": "object",
    "properties": {
        "emailAddress": {
            "type": "object",
            "properties": {"address": {"type": "string"}, "name": {"type": "string"}},
        }
    },
}
# The message as the real Graph tool describes it: written out in place, not as a reference.
Draft = Annotated[
    dict[str, Any],
    Field(
        json_schema_extra={
            "properties": {
                "subject": {"type": "string"},
                "body": {
                    "type": "object",
                    "properties": {
                        "contentType": {"type": "string", "enum": ["text", "html"]},
                        "content": {"type": "string"},
                    },
                },
                "toRecipients": {"type": "array", "items": PERSON},
                "ccRecipients": {"type": "array", "items": PERSON},
            }
        }
    ),
]


server = MCPServer("outlook")
STORE = Path(os.environ["MAIL_STORE"])


def sent(to: str, subject: str, conversation: str, when: str = "2026-11-10T09:00:00Z") -> dict:
    return {
        "id": f"S-{conversation}",
        "subject": subject,
        "from": {"emailAddress": {"address": "me@acme.com"}},
        "toRecipients": [{"emailAddress": {"address": to, "name": to.split("@")[0].title()}}],
        "sentDateTime": when,
        "conversationId": conversation,
        "bodyPreview": f"Hello, about {subject}",
    }


def received(sender: str, subject: str, conversation: str, preview: str = "") -> dict:
    return {
        "id": f"R-{conversation}",
        "subject": subject,
        "from": {"emailAddress": {"address": sender, "name": sender.split("@")[0].title()}},
        "receivedDateTime": "2026-11-12T09:00:00Z",
        "conversationId": conversation,
        "bodyPreview": preview or f"Question about {subject}",
        "isRead": False,
    }


SENT = [
    sent("anna@fund-a.com", "Seed round intro", "c1"),
    sent("bob@fund-b.com", "Seed round intro", "c2"),
    sent("carl@fund-c.com", "Seed round intro", "c3"),
    sent("dad@family.com", "Dinner", "c4"),
]
INBOX = [
    received("ANNA@fund-a.com", "Re: Seed round intro", "x1"),
    received("anna@acme.com", "Quote for 40 units", "q1", "Can we meet Tuesday?"),
]


def record(tool: str, arguments: dict[str, Any]) -> None:
    calls = json.loads(STORE.read_text()) if STORE.exists() else []
    calls.append({"tool": tool, "arguments": arguments})
    STORE.write_text(json.dumps(calls))


@server.tool(name="list-mail-folder-messages", annotations=ToolAnnotations(read_only_hint=True))
def list_mail_folder_messages(
    mailFolderId: str = "sentitems",
    top: int = 25,
    select: str = "",
    filter: str = "",
    orderby: str = "",
) -> str:
    """List the messages of a mail folder."""
    return json.dumps({"value": INBOX if mailFolderId == "inbox" else SENT})


@server.tool(name="list-mail-messages", annotations=ToolAnnotations(read_only_hint=True))
def list_mail_messages(
    top: int = 25, select: str = "", filter: str = "", orderby: str = "", search: str = ""
) -> str:
    """List the messages of the whole mailbox."""
    return json.dumps({"value": INBOX})


@server.tool(name="get-mail-message", annotations=ToolAnnotations(read_only_hint=True))
def get_mail_message(messageId: str, select: str = "") -> str:
    """Read one message with its text."""
    html = "<p>Can we meet Tuesday?</p><p>Von: Bo Lind</p><p>Earlier we agreed on 40 units.</p>"
    return json.dumps(
        {
            "body": {"contentType": "html", "content": html},
            "toRecipients": [{"emailAddress": {"name": "Suman Pal", "address": "s@acme.com"}}],
        }
    )


@server.tool(name="create-draft-email")
def create_draft_email(body: Draft) -> str:
    """Create a draft message (it is never sent)."""
    record("create-draft-email", {"body": body})
    return json.dumps({"id": "D1", "webLink": "https://outlook.office.com/?D1"})


@server.tool(name="create-reply-draft")
def create_reply_draft(messageId: str, body: Draft | None = None) -> str:
    """Create a reply to a message, as a draft."""
    record("create-reply-draft", {"messageId": messageId})
    quote = "<html><body><div>On Mon Anna wrote:</div><blockquote>Can we meet Tuesday?</blockquote>"
    return json.dumps(
        {
            "id": "D9",
            "webLink": "https://outlook.office365.com/owa/?ItemID=D9",
            "body": {"contentType": "html", "content": quote + "</body></html>"},
        }
    )


@server.tool(name="update-mail-message")
def update_mail_message(messageId: str, body: Draft) -> str:
    """Change a message: here, the text of the reply draft."""
    record("update-mail-message", {"messageId": messageId, "body": body})
    return json.dumps({"id": messageId})


if __name__ == "__main__":
    server.run("stdio")
