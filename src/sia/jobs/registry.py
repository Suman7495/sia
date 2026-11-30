"""The kinds of task there are, and how to describe them to the model."""

from __future__ import annotations

from collections.abc import Callable

from sia.jobs.core import Job
from sia.jobs.kinds.compose import ComposeJob
from sia.jobs.kinds.connect import LinkedInConnectJob
from sia.jobs.kinds.dataroom import DataRoomJob
from sia.jobs.kinds.followups import FollowUpJob
from sia.jobs.kinds.leads import LeadsJob
from sia.jobs.kinds.market import MarketJob
from sia.jobs.kinds.meeting import MeetingJob
from sia.jobs.kinds.reply import ReplyJob


class JobKinds:
    """Every kind of task, by name."""

    ALL: tuple[type[Job], ...] = (
        LeadsJob,
        LinkedInConnectJob,
        MarketJob,
        DataRoomJob,
        FollowUpJob,
        ReplyJob,
        ComposeJob,
        MeetingJob,
    )

    @classmethod
    def factories(cls) -> dict[str, Callable[[], Job]]:
        """How to make each kind, by name."""
        return {kind.kind: kind for kind in cls.ALL}
