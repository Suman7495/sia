"""Checking a call's arguments against the tool's complete schema before anything is sent."""

from __future__ import annotations

import logging
from typing import Any, ClassVar

from jsonschema import exceptions as schema_errors
from jsonschema import validators

logger = logging.getLogger(__name__)


class ArgumentCheck:
    """Compares arguments with a tool's own input schema (the model is shown a compact copy)."""

    MAX_PROBLEMS: ClassVar[int] = 3
    MAX_PROBLEM_CHARS: ClassVar[int] = 160

    @classmethod
    def problems(cls, schema: dict[str, Any], arguments: dict[str, Any]) -> list[str]:
        """What is wrong with ``arguments``, in a sentence each; empty when they fit.

        A schema that cannot be used (malformed by the app) checks nothing: the app validates
        again, and a broken description must not stop every call of that tool.
        """
        if not schema:
            return []
        try:
            checker = validators.validator_for(schema)(schema)
            found = sorted(checker.iter_errors(arguments), key=lambda e: list(map(str, e.path)))
        except Exception as error:  # a third party's schema can break the checker in many ways
            logger.warning("a tool's schema could not be used for checking: %s", error)
            return []
        return [cls._sentence(error) for error in found[: cls.MAX_PROBLEMS]]

    @classmethod
    def _sentence(cls, error: schema_errors.ValidationError) -> str:
        where = ".".join(str(part) for part in error.path)
        text = f"{where}: {error.message}" if where else error.message
        return text[: cls.MAX_PROBLEM_CHARS]
