"""What an app answered, as text: made plain, cut to size."""

from __future__ import annotations

import json
import re
from typing import Any, ClassVar


class ErrorText:
    """Makes what an app answers short and plain for the model, and cuts long results cleanly."""

    #: Most characters of an error given to the model.
    MAX_ERROR: ClassVar[int] = 400
    SENTENCE: ClassVar[re.Pattern[str]] = re.compile(r"[^.!?]*[.!?]")

    @classmethod
    def plain(cls, text: str) -> str:
        """An error as one plain sentence.

        Apps often answer a refusal as JSON that holds more JSON as text (Notion's
        ``APIResponseError``, with a ``body`` that is itself JSON): the inner ``message`` is
        what the model and the user need.
        """
        message = cls._message(text.strip())
        message = " ".join(message.split())
        return message[: cls.MAX_ERROR] + ("…" if len(message) > cls.MAX_ERROR else "")

    @classmethod
    def _message(cls, text: str, depth: int = 0) -> str:
        if depth > 3 or not text.startswith(("{", "[", '"')):
            return text
        try:
            data = json.loads(text)
        except ValueError:
            return text
        found = cls._find(data)
        return cls._message(found, depth + 1) if found else text

    @classmethod
    def _find(cls, data: Any) -> str:
        """The human sentence in a decoded error: ``message``, else ``error``, else its ``body``."""
        if isinstance(data, str):
            return data
        if isinstance(data, list):
            return next((found for item in data if (found := cls._find(item))), "")
        if not isinstance(data, dict):
            return ""
        for key in ("message", "error_description", "detail", "error", "body", "msg"):
            value = data.get(key)
            if isinstance(value, dict | list):
                value = cls._find(value)
            if isinstance(value, str) and value.strip():
                return value
        return ""

    @staticmethod
    def cut(text: str, limit: int) -> str:
        """``text`` cut at a line end (else a space) within ``limit``, saying how much is left."""
        if len(text) <= limit:
            return text
        head = text[:limit]
        for mark in ("\n", " "):
            at = head.rfind(mark)
            if at >= limit // 2:
                head = head[:at]
                break
        left = len(text) - len(head)
        return (
            f"{head.rstrip()}\n[shortened: {left} more characters. Ask for a narrower result, "
            "or for one page, section or item, to see the rest.]"
        )


class ResultText:
    """The text of a tool result."""

    @staticmethod
    def of(result: Any) -> str:
        """The text of a result: its text parts, or its structured content as JSON."""
        parts = [part.text for part in result.content if getattr(part, "type", "") == "text"]
        if parts:
            return "\n".join(parts)
        structured = getattr(result, "structured_content", None)
        if structured:
            return json.dumps(structured, ensure_ascii=False)
        return "[the result has no text]"
