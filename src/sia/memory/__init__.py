"""Sia's long-term memory: what it knows about you and what you talked about before.

Three kinds, as for any assistant:

* *Working memory*: the conversation in progress. It is the LangGraph checkpoint
  (:class:`sia.agent.memory.ConversationMemory`), and it is restored from the log below when
  Sia restarts.
* *Episodic memory*: past conversations, kept as text in :class:`ConversationLog` and found again
  by searching.
* *Semantic memory*: lasting facts and preferences, kept in :class:`FactStore`.

Everything lives in one SQLite file in Sia's data directory, readable only by you.
"""

from sia.memory.activity import Activity, ActivityLog
from sia.memory.capture import FactCapture
from sia.memory.company import CompanyProfile
from sia.memory.database import MemoryDatabase
from sia.memory.episodes import ConversationLog, Snippet, StoredMessage
from sia.memory.facts import Fact, FactStore, MemoryRefused
from sia.memory.personal import PersonalMemory
from sia.memory.styles import WritingSamples
from sia.memory.tasks import Task, TaskMemory

__all__ = [
    "Activity",
    "ActivityLog",
    "CompanyProfile",
    "ConversationLog",
    "Fact",
    "FactCapture",
    "FactStore",
    "MemoryDatabase",
    "MemoryRefused",
    "PersonalMemory",
    "Snippet",
    "StoredMessage",
    "Task",
    "TaskMemory",
    "WritingSamples",
]
