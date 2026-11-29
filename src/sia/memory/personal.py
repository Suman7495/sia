"""All of Sia's long-term memory, opened together."""

from __future__ import annotations

from pathlib import Path

from sia.config import MemorySettings
from sia.memory.activity import ActivityLog
from sia.memory.capture import FactCapture
from sia.memory.company import CompanyProfile
from sia.memory.database import MemoryDatabase
from sia.memory.episodes import ConversationLog
from sia.memory.facts import FactStore
from sia.memory.styles import WritingSamples
from sia.memory.tasks import TaskMemory


class PersonalMemory:
    """The facts Sia knows about the user and the conversations it has had, in one file."""

    FILE_NAME = "memory.db"

    def __init__(self, database: MemoryDatabase, settings: MemorySettings) -> None:
        """Create the memory on an open database.

        Args:
            database: Where everything is kept.
            settings: Limits.
        """
        self._database = database
        self.settings = settings
        self.facts = FactStore(database, settings)
        self.log = ConversationLog(database, settings)
        self.capture = FactCapture(self.facts, settings)
        self.activity = ActivityLog(database, settings)
        self.styles = WritingSamples(database, settings)
        self.tasks = TaskMemory(database)
        self.company = CompanyProfile(database, settings)

    @classmethod
    def open(cls, settings: MemorySettings, directory: Path | None) -> PersonalMemory | None:
        """Open the memory in ``directory``, or return ``None`` when memory is turned off.

        Args:
            settings: Memory settings.
            directory: Sia's data directory. ``None`` keeps the memory in RAM (tests).
        """
        if not settings.enabled:
            return None
        path = None if directory is None else directory / cls.FILE_NAME
        return cls(MemoryDatabase(path), settings)

    def erase(self) -> None:
        """Forget everything: facts, conversations, what was done, how the user writes."""
        self.facts.clear()
        self.log.clear()
        self.activity.clear()
        self.styles.clear()
        self.tasks.clear()

    def close(self) -> None:
        """Close the database."""
        self._database.close()
