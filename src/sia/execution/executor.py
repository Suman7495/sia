"""The one way an agent-initiated action runs: authorise, run, and say what happened.

Chat tools, background tasks and routed calls all come through :class:`Executor`. It checks the
policy at the moment of running, runs the action with a limit on its time, and returns an
:class:`ActionResult` that says what is known: done, not done, blocked, or sent with the answer
lost. A change is never tried twice: an answer that did not arrive leaves its outcome ``UNKNOWN``.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from sia.config import ExecutionSettings
from sia.execution.approvals import Approval, Approvals
from sia.execution.grants import Grants
from sia.execution.policy import Decision, Policy, Verdict
from sia.execution.types import ActionRequest, ActionResult, Kind, Origin, Status
from sia.mcp.hub import McpAuthExpired, McpHub, McpOutcomeUnknown
from sia.mcp.text import ErrorText, ResultText
from sia.mcp.validate import ArgumentCheck
from sia.prompts import Prompts

logger = logging.getLogger(__name__)


class Executor:
    """Runs actions under the policy and keeps what came of them."""

    def __init__(
        self,
        policy: Policy,
        settings: ExecutionSettings,
        prompts: Prompts,
        approvals: Approvals | None = None,
        hub: Callable[[], McpHub | None] = lambda: None,
        max_result_chars: int = 12000,
    ) -> None:
        """Create it.

        Args:
            policy: Decides what may run.
            settings: Times and limits.
            prompts: The wording of the question put to the user.
            approvals: Where a question for the user is put (none: the answer is simply "blocked").
            hub: The connected apps, as they are now.
            max_result_chars: Most text of a result kept as evidence.
        """
        self.policy = policy
        self._settings = settings
        self._prompts = prompts
        self._approvals = approvals
        self._hub = hub
        self._max = max_result_chars
        self._turn: list[ActionResult] = []
        self._lock = threading.Lock()
        self._asked: dict[tuple[str, str], int] = {}
        self._approved: dict[str, list[tuple[float, ActionRequest]]] = {}

    @classmethod
    def standalone(
        cls,
        hub: McpHub | None,
        settings: ExecutionSettings,
        prompts: Prompts,
        max_result_chars: int = 12000,
    ) -> Executor:
        """An executor of its own: reads run, changes are blocked (no grants, no one to ask)."""
        from sia.mcp.catalog import McpCatalog

        return cls(
            Policy(Grants(), McpCatalog(lambda: hub)),
            settings,
            prompts,
            hub=lambda: hub,
            max_result_chars=max_result_chars,
        )

    # -- the turn's receipts -------------------------------------------------------------------

    def begin_turn(self) -> None:
        """A new reply starts: forget the last one's receipts."""
        with self._lock:
            self._turn = []

    @property
    def receipts(self) -> list[ActionResult]:
        """What came of every action of this reply, in order."""
        with self._lock:
            return list(self._turn)

    def _note(self, result: ActionResult) -> ActionResult:
        if result.request.origin in (Origin.CHAT, Origin.ROUTED):
            with self._lock:
                self._turn.append(result)
        logger.info(
            "action %s %s: %s%s",
            result.request.kind.value,
            result.request.target,
            result.status.value,
            f" ({result.detail[:120]})" if result.detail else "",
        )
        return result

    # -- running ---------------------------------------------------------------------------------

    def request(
        self,
        origin: Origin,
        server: str,
        tool: str,
        arguments: dict[str, Any],
        scope: str,
        untrusted: bool = False,
    ) -> ActionRequest:
        """A request to call ``tool`` of the app ``server``, classified by the policy."""
        kind = self.policy.kind_of(server, tool)
        return ActionRequest(
            origin, kind, f"{server}{Policy.SEPARATOR}{tool}", arguments, scope, untrusted
        )

    def call(
        self,
        request: ActionRequest,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> ActionResult:
        """Call a connected app's tool, if the policy allows it."""
        server, _, tool = request.target.partition(Policy.SEPARATOR)

        def invoke() -> tuple[str, Any]:
            hub = self._hub()
            if hub is None:
                raise RuntimeError(f"{server} is not connected")
            result = hub.call(server, tool, request.arguments)
            return ResultText.of(result), result

        def check() -> str:
            hub = self._hub()
            schema = hub.tool_schema(server, tool) if hub else {}
            return " ".join(ArgumentCheck.problems(schema, request.arguments))

        return self._run(request, invoke, cancelled, mcp=True, check=check)

    def run(
        self,
        request: ActionRequest,
        invoke: Callable[[], str],
        cancelled: Callable[[], bool] = lambda: False,
    ) -> ActionResult:
        """Run any other action (opening something, remembering, starting a task), if allowed."""
        return self._run(request, lambda: (invoke(), None), cancelled, mcp=False)

    def _run(
        self,
        request: ActionRequest,
        invoke: Callable[[], tuple[str, Any]],
        cancelled: Callable[[], bool],
        mcp: bool,
        check: Callable[[], str] | None = None,
    ) -> ActionResult:
        decision = self.policy.decide(request)
        if check is not None and decision.verdict is not Verdict.DENY:
            # Wrong arguments are a known failure that sent nothing: do not ask the user to
            # approve them, and do not run them.
            problems = check()
            if problems:
                detail = self._prompts.arguments_invalid.format(
                    name=request.target, problems=problems
                )
                return self._note(ActionResult(request, Status.FAILED, detail=detail))
        if decision.verdict is not Verdict.ALLOW:
            return self._note(self._not_allowed(request, decision))
        if cancelled():
            return self._note(
                ActionResult(request, Status.CANCELLED, detail="stopped before it ran")
            )
        started = time.monotonic()
        try:
            text, raw = invoke()
        except McpAuthExpired as error:
            return self._note(
                ActionResult(request, Status.BLOCKED, detail=str(error), signed_out=True)
            )
        except McpOutcomeUnknown as error:
            return self._note(ActionResult(request, Status.UNKNOWN, detail=str(error)))
        except TimeoutError as error:
            status = Status.FAILED if request.kind is Kind.READ else Status.UNKNOWN
            wait = "did not answer in time" + (
                "" if status is Status.FAILED else ": it may or may not have been done"
            )
            return self._note(
                ActionResult(
                    request, status, detail=f"{error} {wait}".strip(), seconds=self._since(started)
                )
            )
        except Exception as error:
            logger.debug("%s failed in full: %r", request.target, error)
            signed_out = bool(getattr(error, "needs_sign_in", False))
            return self._note(
                ActionResult(
                    request,
                    Status.BLOCKED if signed_out else Status.FAILED,
                    detail=ErrorText.plain(str(error)),
                    signed_out=signed_out,
                    seconds=self._since(started),
                )
            )
        seconds = self._since(started)
        if mcp and bool(getattr(raw, "is_error", False)):
            return self._note(
                ActionResult(
                    request, Status.FAILED, detail=ErrorText.plain(text), seconds=seconds, raw=raw
                )
            )
        return self._note(
            ActionResult(
                request, Status.SUCCEEDED, ErrorText.cut(text, self._max), seconds=seconds, raw=raw
            )
        )

    @staticmethod
    def _since(started: float) -> float:
        return time.monotonic() - started

    # -- what is not allowed ---------------------------------------------------------------------

    def _not_allowed(self, request: ActionRequest, decision: Decision) -> ActionResult:
        if decision.verdict is Verdict.DENY:
            return ActionResult(request, Status.BLOCKED, detail=decision.reason)
        approval = self._ask(request, decision.reason)
        return ActionResult(
            request, Status.BLOCKED, detail=decision.reason, approval=approval, waiting=True
        )

    def tell(self, result: ActionResult) -> str:
        """What the model is told of a result: the evidence, or plainly that it was not done."""
        if result.status is Status.SUCCEEDED:
            return result.evidence
        if result.status is Status.UNKNOWN:
            return self._prompts.outcome_unknown.format(detail=result.detail)
        if result.status is Status.BLOCKED and result.waiting:
            return self._prompts.needs_approval.format(why=result.detail)
        if result.status is Status.BLOCKED and not result.signed_out:
            return self._prompts.not_allowed.format(why=result.detail)
        return f"Error: {result.detail}"

    def _ask(self, request: ActionRequest, why: str) -> int | None:
        """Put the question to the user (once for the same action) and say which one it is."""
        if self._approvals is None or request.origin is Origin.TASK:
            return None  # a task asks through its own steps, with its own words
        key = (request.scope, request.digest)
        with self._lock:
            known = self._asked.get(key)
            if known is not None and self._approvals.is_pending(known):
                return known
        options = [
            self._prompts.approve_once,
            self._prompts.approve_scoped.format(minutes=int(self._settings.scoped_seconds // 60)),
        ]
        item = self._approvals.request(
            title=self._prompts.approve_title.format(target=request.target),
            detail=request.summary or self._describe(request),
            options=options,
            on_approve=lambda answered: self._grant(request, answered),
        )
        with self._lock:
            self._asked[key] = item.id
        return item.id

    def run_approved(self, scope: str) -> list[ActionResult]:
        """Run, now, what the user said yes to in ``scope`` and has not been done yet.

        A small model does not reliably call a tool again after "yes": it says it did it. The
        question held the exact tool and arguments, so Sia makes that one call itself, through
        the same policy as any other, and the receipt tells what came of it. What waited longer
        than the approval lasts is dropped.
        """
        with self._lock:
            waiting = self._approved.pop(scope, [])
        fresh = [
            request
            for at, request in waiting
            if time.monotonic() - at <= self._settings.once_seconds
        ]
        return [self.call(request) for request in fresh]

    def _grant(self, request: ActionRequest, answered: Approval) -> None:
        """The user said yes: allow exactly this once, or this tool for a while."""
        if request.kind in (Kind.CHANGE, Kind.SEND) and Policy.SEPARATOR in request.target:
            with self._lock:  # an app's tool: it can be run here, from what was asked
                self._approved.setdefault(request.scope, []).append((time.monotonic(), request))
        if answered.choice == 1:
            self.policy.grants.allow_target(
                request.scope,
                request.target,
                self._settings.scoped_seconds,
                self._settings.scoped_uses,
            )
        else:
            self.policy.grants.allow_exactly([request], self._settings.once_seconds)

    def _describe(self, request: ActionRequest) -> str:
        """What would be done, for the user to read: the target and its arguments, cut short."""
        shown = ", ".join(
            f"{name}={str(value)[:80]!r}" for name, value in request.arguments.items()
        )
        return f"{request.target}({shown})"[: self._settings.describe_chars]
