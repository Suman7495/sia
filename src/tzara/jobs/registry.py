"""The kinds of task there are, and how to describe them to the model."""

from __future__ import annotations

from collections.abc import Callable

from tzara.jobs.core import Job
from tzara.jobs.kinds.dataroom import DataRoomJob
from tzara.jobs.kinds.followups import FollowUpJob
from tzara.jobs.kinds.leads import LeadsJob
from tzara.jobs.kinds.market import MarketJob
from tzara.jobs.kinds.meeting import MeetingJob


class JobKinds:
    """Every kind of task, by name."""

    ALL: tuple[type[Job], ...] = (LeadsJob, MarketJob, DataRoomJob, FollowUpJob, MeetingJob)

    @classmethod
    def factories(cls) -> dict[str, Callable[[], Job]]:
        """How to make each kind, by name."""
        return {kind.kind: kind for kind in cls.ALL}
