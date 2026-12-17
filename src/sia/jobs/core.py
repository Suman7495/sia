"""Tasks that run in the background: the job, what it may use, and the runner that runs it."""

from __future__ import annotations

import itertools
import json
import logging
import re
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from sia.config import ExecutionSettings, JobSettings
from sia.execution.approvals import Approvals
from sia.execution.executor import Executor
from sia.execution.types import ActionResult, Origin, Status
from sia.jobs.history import LeadHistory, PatternBook
from sia.jobs.linkedin import LinkedInLog, LinkedInSender
from sia.jobs.mailcheck import MailboxChecker, MailDomains
from sia.jobs.outputs import OutputFolder
from sia.jobs.schema import Schema
from sia.mcp import McpHub
from sia.memory import PersonalMemory
from sia.prompts import JobPrompts
from sia.tools.research import PageFetcher, Researcher
from sia.tools.web import SearchBackend

logger = logging.getLogger(__name__)


class JobCancelled(Exception):
    """The user stopped the task."""


class JobFailed(Exception):
    """The task, or one item of it, cannot go on; the message says why, for the user."""


class JobOutcomeUnknown(JobFailed):
    """A change was sent and the answer was lost: it may or may not have been done.

    Whoever catches it must not make the change again, and must say that it is not known.
    """


class JobBlocked(JobFailed):
    """Nothing in the task can go on (an app is signed out, the model is gone): it stops at once.

    A plain :class:`JobFailed` inside one item only skips that item; this ends the whole task.
    """


@dataclass
class JobResult:
    """What a finished task hands back.

    Attributes:
        summary: A few lines for the user: what was done, what was skipped, and what to check.
        files: The files made.
    """

    summary: str
    files: list[Path] = field(default_factory=list)


@dataclass
class JobRecord:
    """What the app shows of a task.

    Attributes:
        id: The task's number.
        kind: The kind of task.
        request: What the user asked, in their words.
        status: ``queued``, ``running``, ``done``, ``failed``, ``stopped`` or ``interrupted``
            (the server stopped while it ran; its partial files are listed).
        step: What it is doing now.
        steps: What it has done so far.
        progress: How far it is, from 0 to 1, or ``None`` when that is not known.
        summary: The result, once done.
        files: Paths of the files made, also the partial ones of a task still running.
        error: Why it failed.
        started: When it began (seconds since the epoch).
        finished: When it ended, or ``None``.
    """

    id: int
    kind: str
    request: str
    status: str = "queued"
    step: str = ""
    steps: list[str] = field(default_factory=list)
    progress: float | None = None
    summary: str = ""
    files: list[str] = field(default_factory=list)
    error: str = ""
    started: float = field(default_factory=time.time)
    finished: float | None = None

    def public(self) -> dict[str, Any]:
        """The record as the server sends it."""
        return {
            "id": self.id,
            "kind": self.kind,
            "request": self.request,
            "status": self.status,
            "step": self.step,
            "steps": self.steps[-30:],
            "progress": self.progress,
            "summary": self.summary,
            "files": list(self.files),
            "error": self.error,
            "started": self.started,
            "finished": self.finished,
        }

    @property
    def open(self) -> bool:
        """Whether the task has not ended (it waits for a place, or runs)."""
        return self.status in ("queued", "running")


@dataclass
class JobServices:
    """What every task may use. Each is a thing the server already has.

    Attributes:
        model: Gives a chat model for the task's own requests (never the chat's).
        backend: Web search.
        reader: Reads a web page.
        researcher: Searches and reads pages for a question; ``None`` when the web is off.
        hub: The connected apps; ``None`` when there are none.
        personal: What is known about the user; ``None`` when nothing is kept.
        settings: Limits and lists.
        prompts: The task's wording for the model.
        outputs: Where files go.
        approvals: Where questions to the user go.
        executor: Runs every call to a connected app, under the policy.
        execution: How long and how far an approval reaches.
        skip_hosts: Sites never worth reading (login walls, video).
        leads: What earlier lead lists delivered, so a new one is new; ``None`` keeps nothing.
        mail_domains: Tells whether a company's domain receives mail; ``None`` does not check.
        linkedin: Sends connection requests; ``None`` when that is not possible here.
        linkedin_log: Which profiles were asked already.
        mailbox: Asks a company's mail server whether a mailbox exists; ``None`` does not ask.
        patterns: How companies build their addresses, as learned; ``None`` keeps nothing.
        company: Gives the text about the user's company (what they wrote in the dashboard), put
            after the system text of every request a task makes, so drafts and notes are written
            for that company; ``None`` adds nothing.
    """

    model: Callable[[], BaseChatModel]
    backend: SearchBackend | None
    reader: PageFetcher | None
    researcher: Researcher | None
    hub: McpHub | None
    personal: PersonalMemory | None
    settings: JobSettings
    prompts: JobPrompts
    outputs: OutputFolder
    approvals: Approvals
    executor: Executor
    execution: ExecutionSettings
    skip_hosts: frozenset[str] = frozenset()
    leads: LeadHistory | None = None
    mail_domains: MailDomains | None = None
    linkedin: LinkedInSender | None = None
    linkedin_log: LinkedInLog | None = None
    mailbox: MailboxChecker | None = None
    patterns: PatternBook | None = None
    company: Callable[[], str] | None = None
    chat_busy: Callable[[], bool] | None = None


class JobContext:
    """What one running task sees: the services, its own progress, and the stop signal."""

    THINK: ClassVar[re.Pattern[str]] = re.compile(r"<think>.*?</think>", re.DOTALL)
    FENCE: ClassVar[re.Pattern[str]] = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
    SIGNED_OUT: ClassVar[re.Pattern[str]] = re.compile(
        r"failed to acquire token|re-?login|--login|token (?:may have )?expired|sign in needed|"
        r"unauthori[sz]ed|invalid[_ ]grant|interaction[_ ]required|\b401\b|not signed in",
        re.IGNORECASE,
    )
    POLL_SECONDS: ClassVar[float] = 0.1

    def __init__(
        self,
        record: JobRecord,
        services: JobServices,
        stopped: threading.Event,
        changed: Callable[[], None] | None = None,
    ) -> None:
        """Create it.

        Args:
            record: The task's record, which this updates.
            services: What the task may use.
            stopped: Set when the user stops the task.
            changed: Called when the record changed, so it can be saved.
        """
        self.record = record
        self.services = services
        self.settings = services.settings
        self.prompts = services.prompts
        self.outputs = services.outputs
        self.skipped: list[str] = []
        self._stopped = stopped
        self._changed = changed or (lambda: None)
        self._failures_in_a_row = 0

    # -- stopping, progress, partial results -------------------------------------------------

    def check(self) -> None:
        """Raise :class:`JobCancelled` if the user stopped the task."""
        if self._stopped.is_set():
            raise JobCancelled

    def cancelled(self) -> bool:
        """Whether the user stopped the task."""
        return self._stopped.is_set()

    def sleep(self, seconds: float) -> None:
        """Wait, and raise :class:`JobCancelled` as soon as the task is stopped."""
        if self._stopped.wait(seconds):
            raise JobCancelled

    def step(self, text: str, progress: float | None = None) -> None:
        """Say what is happening now, and how far along it is (0 to 1)."""
        self.check()
        self.record.step = text
        if not self.record.steps or self.record.steps[-1] != text:
            self.record.steps.append(text)
        if progress is not None:
            self.record.progress = max(0.0, min(1.0, progress))
        logger.info("task %d (%s): %s", self.record.id, self.record.kind, text)
        self._changed()

    def partial(self, path: Path) -> None:
        """Note a file that is already worth keeping, so a stop or a crash leaves it listed."""
        if str(path) not in self.record.files:
            self.record.files.append(str(path))
        self._changed()

    def skip(self, what: str, why: str) -> None:
        """Note an item that was left out, and why. The summary says how many."""
        self.skipped.append(f"{what}: {why}")
        logger.warning("task %d (%s) skipped %s: %s", self.record.id, self.record.kind, what, why)

    def skipped_note(self) -> str:
        """A sentence for the summary about what was skipped, or empty if nothing was."""
        if not self.skipped:
            return ""
        shown = "; ".join(self.skipped[:3])
        return " " + self.prompts.skipped_note.format(count=len(self.skipped), examples=shown)

    def isolated(self, what: str, work: Callable[..., Any], default: Any = None) -> Any:
        """Run one item of a task so that its failure leaves the others alone.

        A failure is noted (:meth:`skip`) and ``default`` returned. Stopping and blocking
        failures pass through; so do too many failures one after another, which mean that
        something is wrong with the task as a whole.

        Raises:
            JobCancelled: If the task was stopped.
            JobBlocked: If nothing can go on.
        """
        self.check()
        try:
            value = work()
        except (JobCancelled, JobBlocked):
            raise
        except Exception as error:
            self.skip(what, str(error) or type(error).__name__)
            self._failures_in_a_row += 1
            if self._failures_in_a_row >= self.settings.max_failures_in_a_row:
                raise JobBlocked(self.prompts.too_many_failures.format(error=error)) from error
            return default
        self._failures_in_a_row = 0
        return value

    # -- the model ---------------------------------------------------------------------------

    def _within(self, work: Callable[[], Any], seconds: float) -> Any:
        """Run ``work`` on a thread, and give up on it when the task is stopped or time runs out.

        A request to the model can hang; the task must not hang with it.
        """
        box: dict[str, Any] = {}
        done = threading.Event()

        def run() -> None:
            try:
                box["value"] = work()
            except BaseException as error:  # handed to the waiting thread
                box["error"] = error
            finally:
                done.set()

        threading.Thread(target=run, daemon=True, name="task-model").start()
        deadline = time.monotonic() + seconds
        while not done.wait(self.POLL_SECONDS):
            self.check()
            if time.monotonic() > deadline:
                raise TimeoutError(self.prompts.model_slow.format(seconds=int(seconds)))
        if "error" in box:
            raise box["error"]
        return box["value"]

    def ask(self, system: str, prompt: str) -> str:
        """One request to the model; its answer without the thinking.

        A failed request (the connection closed, the model did not answer in time) is tried again
        after a short wait.

        Raises:
            JobFailed: If every try failed.
        """
        self.check()
        settings = self.settings
        self._let_the_user_go_first()
        failure: Exception | None = None
        for attempt in range(settings.model_tries):
            try:
                reply = self._within(
                    lambda: self.services.model().invoke(
                        [SystemMessage(system + self._company()), HumanMessage(prompt)]
                    ),
                    settings.model_seconds,
                )
                return self.THINK.sub("", reply.text).strip()
            except JobCancelled:
                raise
            except Exception as error:
                failure = error
                logger.warning("task %d: model request failed (%s)", self.record.id, error)
                if attempt + 1 < settings.model_tries:
                    self.sleep(settings.model_backoff_seconds)
        raise JobFailed(self.prompts.model_failed.format(error=failure)) from failure

    def _let_the_user_go_first(self) -> None:
        """Wait while the user's own reply is being made: one model serves both.

        A task the user is waiting for (``interactive_kinds``) never waits, and no wait lasts longer
        than
        ``chat_first_seconds``.
        """
        busy = self.services.chat_busy
        if busy is None or self.record.kind in self.settings.interactive_kinds:
            return
        waited = 0.0
        while waited < self.settings.chat_first_seconds and busy():
            self.sleep(0.5)
            waited += 0.5

    def _company(self) -> str:
        """What the user wrote about their company, or empty."""
        provider = self.services.company
        return provider() if provider else ""

    def ask_json(self, system: str, prompt: str, default: Any = None) -> Any:
        """One request to the model whose answer is JSON; ``default`` if it never is.

        The model is asked once more, with a reminder, when the first answer cannot be read.
        """
        for attempt in range(2):
            text = self.ask(system, prompt if attempt == 0 else prompt + self.prompts.json_only)
            found = self.parse_json(text)
            if found is not None:
                return found
        return default

    @classmethod
    def parse_json(cls, text: str) -> Any:
        """The first JSON object or list in ``text``, or ``None``."""
        text = cls.FENCE.sub("", text.strip())
        pairs = sorted(
            (
                (text.find(opening), opening, closing)
                for opening, closing in (("{", "}"), ("[", "]"))
            ),
            key=lambda pair: (pair[0] == -1, pair[0]),
        )
        for start, _, closing in pairs:
            end = text.rfind(closing)
            if start != -1 and end > start:
                try:
                    return json.loads(text[start : end + 1])
                except ValueError:
                    continue
        return None

    # -- the user ----------------------------------------------------------------------------

    def approve(self, title: str, detail: str, allows: tuple[str, ...] = ()) -> bool:
        """Ask the user; return whether they said yes. Nothing that changes anything without it.

        Args:
            title: The question.
            detail: What would be done.
            allows: The tools (of any app) that a yes lets this task use to change things. A yes
                allows nothing else: a call to any other changing tool is refused.
        """
        self.check()
        self.record.step = f"Waiting for your answer: {title}"
        self._changed()
        answer = self.services.approvals.ask(self.record.id, title, detail, self.cancelled)
        self.check()  # a stop while waiting ends the task: it is not a "no" to carry on after
        if answer:
            self.allow(allows)
        return answer

    def choose(
        self,
        title: str,
        detail: str,
        options: list[str],
        allow_text: bool = False,
        allows: tuple[str, ...] = (),
    ) -> tuple[int | None, str] | None:
        """Ask the user where or which; ``None`` if they said no. Like :meth:`approve`."""
        self.check()
        self.record.step = f"Waiting for your answer: {title}"
        self._changed()
        answer = self.services.approvals.choose(
            self.record.id, title, detail, options, self.cancelled, allow_text
        )
        self.check()
        if answer is not None:
            self.allow(allows)
        return answer

    def about_the_user(self) -> str:
        """What is known about the user, as short lines, or empty."""
        personal = self.services.personal
        if personal is None:
            return ""
        return "\n".join(
            fact.text for fact in personal.facts.recent(personal.settings.inject_facts)
        )

    def user_name(self) -> str:
        """The user's own name if they have told Sia, or empty."""
        personal = self.services.personal
        fact = personal.facts.by_slot("name") if personal else None
        found = re.search(r"name is (.+?)\.?$", fact.text) if fact else None
        return found.group(1).strip() if found else ""

    # -- the connected apps ------------------------------------------------------------------

    def app_with(self, tool: str) -> str | None:
        """The one connected app that offers ``tool``, or ``None`` if no app does.

        An app that needs signing in again is set aside when another app offers the tool.

        Raises:
            JobBlocked: If two or more apps offer it. Which of them holds the user's mail or
                pages is theirs to say, so nothing picks the one that happened to connect first.
        """
        hub = self.services.hub
        if hub is None:
            return None
        offering = [
            status
            for status in hub.status()
            if status.connected and any(t.name == tool for t in hub.tools(status.name))
        ]
        usable = [status for status in offering if not JobContext._signed_out(status)]
        chosen = usable or offering
        if len(chosen) > 1:
            names = ", ".join(sorted(status.name for status in chosen))
            raise JobBlocked(self.prompts.app_ambiguous.format(tool=tool, apps=names))
        return chosen[0].name if chosen else None

    @classmethod
    def _signed_out(cls, status: Any) -> bool:
        return bool(
            getattr(status, "needs_sign_in", False) or cls.SIGNED_OUT.search(status.error or "")
        )

    def require_app(self, tool: str, missing: str) -> str:
        """The connected app that offers ``tool``, signed in; or an end to the task with advice.

        Raises:
            JobBlocked: If there is none (``missing`` says what to add), or it needs signing in.
        """
        app = self.app_with(tool)
        if app is None:
            raise JobBlocked(missing)
        hub = self.services.hub
        for status in hub.status() if hub else []:
            if status.name == app and (
                getattr(status, "needs_sign_in", False)
                or self.SIGNED_OUT.search(status.error or "")
            ):
                raise JobBlocked(self.prompts.sign_in_again.format(app=app))
        return app

    def schema(self, app: str, tool: str) -> dict[str, Any]:
        """The input schema a tool has, as the app describes it (empty if unknown)."""
        hub = self.services.hub
        for remote in hub.tools(app) if hub else []:
            if remote.name == tool:
                found = getattr(remote, "input_schema", None)
                return found if isinstance(found, dict) else {}
        return {}

    def arguments(self, app: str, tool: str) -> dict[str, Any]:
        """The arguments a tool takes, by name, as the app describes them (empty if unknown)."""
        return Schema.properties(self.schema(app, tool))

    def act(self, app: str, tool: str, arguments: dict[str, Any]) -> ActionResult:
        """Call a tool of a connected app under the policy; the typed result, whatever it was.

        A change is made only if the user allowed it for this task (:meth:`approve`, or their own
        command that started it). Nothing is retried here.
        """
        self.check()
        executor = self.services.executor
        request = executor.request(Origin.TASK, app, tool, arguments, self.scope)
        return executor.call(request, self.cancelled)

    @property
    def scope(self) -> str:
        """Whose authorisation counts for this task's actions."""
        return f"task:{self.record.id}"

    def allow(self, tools: tuple[str, ...]) -> None:
        """Let this task use ``tools`` (of any app) to change things, within a task's limits."""
        execution = self.services.execution
        for tool in tools:
            self.services.executor.policy.grants.allow_target(
                self.scope, f"*/{tool}", execution.task_seconds, execution.task_uses
            )

    def call(self, app: str, tool: str, arguments: dict[str, Any]) -> str:
        """Call a tool of a connected app and return its text.

        Raises:
            JobBlocked: If the app is signed out or gone: nothing that needs it can go on.
            JobOutcomeUnknown: If a change was sent and the answer was lost.
            JobFailed: If the call failed or was not allowed; the message says why.
        """
        result = self.act(app, tool, arguments)
        if result.done:
            return result.evidence
        prompts = self.prompts
        if result.status is Status.UNKNOWN:
            raise JobOutcomeUnknown(prompts.outcome_unknown.format(app=app, detail=result.detail))
        if result.status is Status.BLOCKED and not result.signed_out:
            raise JobFailed(prompts.not_authorised.format(app=app, tool=tool))
        if result.status is Status.CANCELLED:
            self.check()
        text = result.detail
        if result.signed_out or self.SIGNED_OUT.search(text):
            raise JobBlocked(prompts.sign_in_again.format(app=app))
        failure = prompts.app_failed.format(app=app, tool=tool, error=text[:300])
        if "not connected" in text:
            raise JobBlocked(failure)
        raise JobFailed(failure)


class Job(ABC):
    """One kind of task. It does its steps in code and asks the model only for language."""

    kind: ClassVar[str]
    title: ClassVar[str]
    # A task the user is waiting for (a reply asked from the bar) does not wait behind long ones.
    interactive: ClassVar[bool] = False

    def user_writes(self, settings: JobSettings) -> tuple[str, ...]:
        """The tools a task of this kind may change things with because the user started it.

        Only for a task whose start is itself the user's instruction to make that change (a reply
        asked for with a button saves a draft, and says so). Every other kind returns nothing and
        asks first (:meth:`JobContext.approve`).
        """
        return ()

    def preflight(self, ctx: JobContext, request: str) -> None:  # noqa: B027
        """Check at once what the task cannot do without (a folder, an app, the web).

        Raises:
            JobFailed: With what to do about it, before minutes are spent.
        """

    @abstractmethod
    def run(self, ctx: JobContext, request: str) -> JobResult:
        """Do the task for ``request``.

        Raises:
            JobFailed: If it cannot go on; the message is for the user.
            JobCancelled: If the user stopped it.
        """


class JobRunner:
    """Starts tasks on threads of their own, keeps their records, and stops them.

    Only ``max_parallel_tasks`` run at once (one model serves them all); the rest wait their turn
    as ``queued``. Records are saved as they change, so a restart shows what had been done.
    """

    SAVE_EVERY_SECONDS = 1.0

    def __init__(
        self,
        kinds: dict[str, Callable[[], Job]],
        services: JobServices,
        history_file: Path | None = None,
    ) -> None:
        """Create it.

        Args:
            kinds: How to make each kind of task.
            services: What the tasks may use.
            history_file: Where tasks are written, so the list survives a restart.
        """
        self._kinds = kinds
        self._services = services
        self._file = history_file
        self._records: dict[int, JobRecord] = {}
        self._stops: dict[int, threading.Event] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        self._last_save = 0.0
        self._slots = threading.BoundedSemaphore(services.settings.max_parallel_tasks)
        self._load()

    def use_hub(self, hub: McpHub | None) -> None:
        """Give tasks the connected apps as they are now.

        The runner is made once, when the server starts. Apps added or removed later live in a
        newer hub, so without this a task never saw an app connected after the start.
        """
        self._services.hub = hub

    @property
    def kinds(self) -> list[str]:
        """The kinds of task that can be started."""
        return sorted(self._kinds)

    def start(self, kind: str, request: str) -> JobRecord:
        """Start a task and return its record at once.

        What the task cannot do without is checked first; if that fails the record is already
        ``failed`` and says what to do.

        Raises:
            LookupError: If there is no such kind of task.
        """
        if kind not in self._kinds:
            raise LookupError(f"unknown task: {kind}")
        job = self._kinds[kind]()
        with self._lock:
            record = JobRecord(next(self._ids), kind, request.strip())
            stopped = threading.Event()
            self._records[record.id] = record
            self._stops[record.id] = stopped
        context = JobContext(record, self._services, stopped, self._changed)
        try:
            job.preflight(context, record.request)
        except JobFailed as failure:
            self._end(record, "failed", error=str(failure))
            return record
        except Exception as error:
            logger.exception("task %d: the check before starting crashed", record.id)
            self._end(record, "failed", error=self._services.prompts.crashed.format(error=error))
            return record
        threading.Thread(
            target=self._run, args=(job, context), name=f"task-{record.id}", daemon=True
        ).start()
        self._save()
        return record

    def list(self) -> list[JobRecord]:
        """Every task, newest first."""
        with self._lock:
            return sorted(self._records.values(), key=lambda r: r.id, reverse=True)

    def get(self, job: int) -> JobRecord | None:
        """The record of one task."""
        return self._records.get(job)

    def stop(self, job: int) -> bool:
        """Stop a task that waits or runs. Returns False if there is none with that number."""
        record = self._records.get(job)
        stopped = self._stops.get(job)
        if record is None or stopped is None or not record.open:
            return False
        stopped.set()
        self._services.approvals.decline_all(job)
        return True

    def running(self) -> bool:
        """Whether any task waits or runs."""
        return any(record.open for record in self._records.values())

    def stop_all(self) -> None:
        """Stop every task (the server is closing); what they made so far stays listed."""
        for record in self.list():
            self.stop(record.id)

    def _run(self, job: Job, context: JobContext) -> None:
        record = context.record
        stopped = self._stops[record.id]
        slot = not job.interactive
        while slot and not self._slots.acquire(timeout=0.2):  # waits its turn; can be stopped there
            if stopped.is_set():
                self._end(record, "stopped", summary=self._services.prompts.stopped)
                return
        try:
            if stopped.is_set():
                self._end(record, "stopped", summary=self._services.prompts.stopped)
                return
            record.status = "running"
            self._save()
            context.allow(job.user_writes(context.settings))
            try:
                result = job.run(context, record.request)
            except JobCancelled:
                self._end(record, "stopped", summary=self._with_partial(context, record))
            except JobFailed as failure:
                logger.info("task %d failed: %s", record.id, failure)
                self._end(
                    record,
                    "failed",
                    error=str(failure),
                    summary=self._with_partial(context, record, False),
                )
            except Exception as error:
                logger.exception("task %d crashed", record.id)
                crashed = self._services.prompts.crashed.format(error=error)
                self._end(
                    record,
                    "failed",
                    error=crashed,
                    summary=self._with_partial(context, record, False),
                )
            else:
                for path in result.files:
                    if str(path) not in record.files:
                        record.files.append(str(path))
                self._end(record, "done", summary=result.summary, progress=1.0)
        finally:
            self._services.executor.policy.grants.clear(context.scope)
            if slot:
                self._slots.release()

    def _with_partial(self, context: JobContext, record: JobRecord, stopped: bool = True) -> str:
        """What a task that ended early says: what was kept, and what was skipped."""
        prompts = self._services.prompts
        parts = [prompts.stopped] if stopped else []
        if record.files:
            parts.append(prompts.partial_kept.format(count=len(record.files)))
        note = context.skipped_note().strip()
        if note:
            parts.append(note)
        return " ".join(parts)

    def _end(
        self,
        record: JobRecord,
        status: str,
        summary: str = "",
        error: str = "",
        progress: float | None = None,
    ) -> None:
        record.status, record.summary, record.error = status, summary, error
        if progress is not None:
            record.progress = progress
        record.step = ""
        record.finished = time.time()
        self._save()

    def _changed(self) -> None:
        """Save the records, at most once a second, so a restart finds what was done."""
        if time.monotonic() - self._last_save >= self.SAVE_EVERY_SECONDS:
            self._save()

    def _save(self) -> None:
        if self._file is None:
            return
        with self._save_lock:
            self._last_save = time.monotonic()
            records = self.list()
            open_ones = [r for r in records if r.open]
            ended = [r for r in records if not r.open][: self._services.settings.history]
            try:
                temporary = self._file.with_suffix(".tmp")
                temporary.write_text(
                    json.dumps([r.public() for r in [*open_ones, *ended]]), encoding="utf-8"
                )
                temporary.chmod(0o600)
                temporary.replace(self._file)
            except OSError:
                logger.warning("could not save the task list", exc_info=True)

    def _load(self) -> None:
        if self._file is None or not self._file.exists():
            return
        try:
            saved = json.loads(self._file.read_text(encoding="utf-8"))
            for item in saved:
                known = {k: v for k, v in item.items() if k in JobRecord.__dataclass_fields__}
                record = JobRecord(**known)
                if record.open:  # the server stopped while it ran
                    record.status = "interrupted"
                    record.error = self._services.prompts.interrupted
                    record.step = ""
                    record.finished = record.finished or time.time()
                self._records[record.id] = record
        except (OSError, ValueError, TypeError):
            logger.warning("could not read the saved task list", exc_info=True)
            return
        self._ids = itertools.count(max(self._records, default=0) + 1)
