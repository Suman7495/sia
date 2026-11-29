"""The tool that hands a long job to the background task runner."""

from __future__ import annotations

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field, PrivateAttr

from sia.jobs import JobRunner
from sia.prompts import JobPrompts


class StartTaskInput(BaseModel):
    """Arguments of the ``start_task`` tool."""

    kind: str = Field(description="leads, connect, market, dataroom, followups or meeting.")
    request: str = Field(description="Everything the user asked for, in their words, with paths.")


class StartTask(BaseTool):
    """Starts a job that runs for minutes or hours, and returns at once."""

    name: str = "start_task"
    description: str = ""
    args_schema: type[BaseModel] = StartTaskInput
    _runner: JobRunner = PrivateAttr()
    _prompts: JobPrompts = PrivateAttr()

    def __init__(self, runner: JobRunner, prompts: JobPrompts) -> None:
        """Create the tool.

        Args:
            runner: Starts the tasks.
            prompts: The tool's description and what it answers.
        """
        super().__init__(description=prompts.start_task_tool)
        self._runner = runner
        self._prompts = prompts

    def _run(self, kind: str, request: str) -> str:  # pylint: disable=arguments-differ
        """Start the task; say so, or say which kinds there are."""
        try:
            record = self._runner.start(kind.strip().lower(), request)
        except LookupError:
            return self._prompts.unknown_task.format(kinds=", ".join(self._runner.kinds))
        if record.status == "failed":  # it could not start: say what to do about it
            return record.error
        return self._prompts.started.format(id=record.id, title=record.kind)
