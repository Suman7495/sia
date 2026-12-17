"""Puts a tool under the execution policy without changing the tool."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langchain_core.tools import BaseTool

from sia.execution.executor import Executor
from sia.execution.types import ActionRequest, Kind, Origin
from sia.prompts import Prompts


class Governed(BaseTool):
    """A tool whose every run goes through the executor.

    The model gets the same name, description and arguments. What changes is that the policy is
    checked when the tool runs (a page that talked the model into remembering something is refused
    here, not by a rule inside the tool), and that what came of the run is a typed result.
    """

    inner: Any = None
    kind: Kind = Kind.SYSTEM
    executor: Any = None
    turn: Any = None
    prompts: Any = None

    def __init__(
        self,
        tool: BaseTool,
        kind: Kind,
        executor: Executor,
        turn: Callable[[], tuple[str, bool]],
        prompts: Prompts,
    ) -> None:
        """Wrap ``tool``.

        Args:
            tool: The tool to run, as it is.
            kind: What it does to the world.
            executor: Runs it under the policy.
            turn: Says whose turn it is and whether untrusted text was read: ``(scope, untrusted)``.
            prompts: The wording for what is not done.
        """
        super().__init__(
            name=tool.name,
            description=tool.description,
            args_schema=tool.args_schema,
            inner=tool,
            kind=kind,
            executor=executor,
            turn=turn,
            prompts=prompts,
        )

    def _run(self, **arguments: Any) -> str:
        """Run the tool if allowed; say what happened."""
        scope, untrusted = self.turn()
        request = ActionRequest(Origin.CHAT, self.kind, self.name, arguments, scope, untrusted)
        result = self.executor.run(request, lambda: str(self.inner._run(**arguments)))
        return self.executor.tell(result)
