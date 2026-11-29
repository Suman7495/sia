"""LinkedIn connection requests to the people of a lead sheet, sent slowly after one yes."""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sia.jobs.core import Job, JobBlocked, JobContext, JobFailed, JobResult
from sia.jobs.kinds.leads import LeadsJob
from sia.jobs.linkedin import LinkedInSender, LinkedInStopped, Outcome, SendResult
from sia.jobs.outputs import Cell, Link, XlsxReader, XlsxWriter
from sia.jobs.paths import RequestPaths


@dataclass
class Lead:
    """One person to ask.

    Attributes:
        name: Their name.
        role: Their headline.
        company: Their company.
        profile: Their LinkedIn address.
        note: The note to send with the request.
    """

    name: str
    role: str
    company: str
    profile: str
    note: str = ""


class LinkedInConnectJob(Job):
    """Sends connection requests to the people in a lead sheet, a few a day, in intervals.

    The sheet is the one the lead list made (the newest one, or a path in the request). Each
    person gets a short note written for them; the whole list and the pace are shown, and nothing
    is sent before the user says yes. Requests go one at a time, at a random interval, inside the
    sending hours and under the daily cap; people asked before are left out, so running it again
    carries on. It ends at once if LinkedIn asks for a sign-in or says the limit is reached.
    """

    kind = "connect"
    title = "LinkedIn requests"

    def preflight(self, ctx: JobContext, request: str) -> None:
        """Chrome must be usable, and a lead sheet with profiles must exist."""
        self._sender(ctx)
        self._sheet(ctx, request)

    def run(self, ctx: JobContext, request: str) -> JobResult:
        """Write the notes, ask, and send the requests at the pace in the settings."""
        prompts, settings = ctx.prompts, ctx.settings.linkedin
        sender, log = self._sender(ctx), ctx.services.linkedin_log
        dry_run = bool(re.search(settings.dry_run_pattern, request, re.IGNORECASE))
        ctx.step(prompts.step_connect_plan, 0.02)
        sheet = self._sheet(ctx, request)
        leads, weak = self._leads(ctx, sheet)
        fresh = [lead for lead in leads if log is None or not log.asked(lead.profile)]
        if not fresh:
            raise JobFailed(
                prompts.connect_no_profiles.format(sent=len(leads) - len(fresh), weak=weak)
            )
        today = datetime.now().strftime("%Y-%m-%d")
        room = settings.daily_cap - (log.sent_on(today) if log is not None else 0)
        if room <= 0:
            return JobResult(prompts.connect_cap_reached.format(cap=settings.daily_cap))
        batch = fresh[:room]
        why = re.sub(r"\S*/\S+\.xlsx", "", request).strip()
        # Only the connection request, with no message, unless the request asks for a note: LinkedIn
        # limits notes on free accounts, and most people want the plain request.
        with_notes = bool(re.search(settings.with_note_pattern, request, re.IGNORECASE))
        if with_notes:
            ctx.step(prompts.step_connect_notes, 0.05)
            for lead in batch:
                lead.note = self._note(ctx, lead, why)
        plan = self._plan(ctx, batch)
        ctx.partial(plan)
        minutes = round((settings.interval_min_seconds + settings.interval_max_seconds) / 120)
        detail = prompts.connect_detail.format(
            minutes=max(minutes, 1),
            cap=settings.daily_cap,
            start=settings.start_hour,
            end=settings.end_hour,
            hours=max(round(len(batch) * max(minutes, 1) / 60, 1), 0.1),
            notes=(
                "\n".join(f"- {lead.name}: {lead.note}" for lead in batch[:5])
                if with_notes
                else prompts.connect_no_note
            ),
            file=plan.name,
        )
        title = prompts.connect_title.format(count=len(batch))
        if dry_run:
            title = prompts.connect_dry + title
        if not ctx.approve(title, detail):
            return JobResult(
                prompts.connect_dry.replace("Dry run: nothing was clicked. ", "")
                + "Nothing was sent."
            )
        return self._send(ctx, sender, batch, len(fresh) - len(batch), dry_run, plan.parent)

    # -- the sending --------------------------------------------------------------------------

    def _send(
        self,
        ctx: JobContext,
        sender: LinkedInSender,
        batch: list[Lead],
        rest: int,
        dry_run: bool,
        folder: Path,
    ) -> JobResult:
        prompts, settings = ctx.prompts, ctx.settings.linkedin
        log, rows = ctx.services.linkedin_log, []
        counts = {"sent": 0, "already": 0, "failed": 0}
        outside = False
        path: Path | None = None
        failures = 0
        generator = random.Random()
        try:
            for number, lead in enumerate(batch, start=1):
                now = datetime.now()
                if not settings.start_hour <= now.hour < settings.end_hour:
                    outside = True
                    rest += len(batch) - number + 1
                    break
                ctx.step(
                    prompts.step_connect_one.format(
                        number=number, total=len(batch), name=lead.name
                    ),
                    0.1 + 0.88 * (number - 1) / len(batch),
                )
                result = self._one(ctx, sender, lead, dry_run)
                failures = failures + 1 if result.outcome is Outcome.FAILED else 0
                if log is not None and result.outcome is not Outcome.FAILED and not dry_run:
                    log.record(lead.profile, result.outcome, now)
                counts[self._bucket(result.outcome)] += 1
                rows.append(self._row(ctx, lead, result, now))
                path = self._save(ctx, path, folder, rows)
                if failures >= ctx.settings.max_failures_in_a_row:
                    raise JobBlocked(prompts.result_failed.format(why=result.detail))
                if number < len(batch):
                    pause = generator.uniform(
                        settings.interval_min_seconds, settings.interval_max_seconds
                    )
                    ctx.step(prompts.step_connect_wait.format(minutes=max(round(pause / 60), 1)))
                    ctx.sleep(pause)
        except LinkedInStopped as stopped:
            raise JobBlocked(self._reason(ctx, stopped.reason)) from stopped
        finally:
            sender.close()
        rest_text = ""
        if outside:
            rest_text = prompts.connect_outside_hours.format(
                start=settings.start_hour, end=settings.end_hour
            )
        if rest:
            rest_text += prompts.connect_rest.format(count=rest)
        summary = (prompts.connect_dry if dry_run else "") + prompts.connect_done.format(
            sent=counts["sent"],
            already=counts["already"],
            failed=counts["failed"],
            rest=rest_text,
            folder=folder,
        )
        return JobResult(summary + ctx.skipped_note(), [path] if path else [])

    def _one(
        self, ctx: JobContext, sender: LinkedInSender, lead: Lead, dry_run: bool
    ) -> SendResult:
        """One request; a failure of this person is a result, never the end of the task."""
        try:
            return sender.send(lead.profile, lead.note, dry_run, ctx.sleep)
        except LinkedInStopped:
            raise
        except JobBlocked:
            raise
        except Exception as error:
            if ctx.cancelled():
                raise
            ctx.skip(lead.name, str(error))
            return SendResult(Outcome.FAILED, str(error)[:120])

    @staticmethod
    def _bucket(outcome: Outcome) -> str:
        if outcome in {Outcome.SENT, Outcome.SENT_NO_NOTE}:
            return "sent"
        if outcome in {Outcome.ALREADY, Outcome.DRY}:
            return "already"
        return "failed"

    @staticmethod
    def _reason(ctx: JobContext, reason: str) -> str:
        prompts = ctx.prompts
        return {
            "not_mac": prompts.connect_not_mac,
            "chrome_closed": prompts.connect_chrome_closed,
            "js_off": prompts.connect_js_off,
            "logged_out": prompts.connect_logged_out,
            "limit": prompts.connect_limit,
        }.get(reason, reason)

    # -- the sheet and the notes --------------------------------------------------------------

    @staticmethod
    def _sender(ctx: JobContext) -> LinkedInSender:
        sender = ctx.services.linkedin
        if sender is None:
            raise JobBlocked(ctx.prompts.connect_not_mac)
        try:
            sender.check()
        except LinkedInStopped as stopped:
            raise JobBlocked(LinkedInConnectJob._reason(ctx, stopped.reason)) from stopped
        return sender

    @staticmethod
    def _sheet(ctx: JobContext, request: str) -> Path:
        """The lead sheet named in the request, else the newest one the lead list made."""
        named = RequestPaths.find(request, folder=False)
        if named is not None and named.suffix.lower() == ".xlsx":
            return named
        folder = ctx.services.outputs.root
        prefix = ctx.prompts.leads_file.split("{")[0]
        sheets = sorted(
            (p for p in folder.glob(f"{prefix}*.xlsx") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not sheets:
            raise JobBlocked(ctx.prompts.connect_no_sheet)
        return sheets[0]

    def _leads(self, ctx: JobContext, sheet: Path) -> tuple[list[Lead], int]:
        """The people with a profile in the sheet, and how many were left out as weak matches."""
        prompts = ctx.prompts
        person, role, linkedin, match, company = (
            LeadsJob.header(prompts, key)
            for key in ("person", "role", "linkedin", "match", "company")
        )
        try:
            rows = XlsxReader.read(sheet)
        except ValueError as error:
            raise JobBlocked(str(error)) from error
        leads: list[Lead] = []
        weak = 0
        seen: set[str] = set()
        strong = ctx.prompts.match_strong.split(":")[0]
        for row in rows:
            address = self._profile(row.get(linkedin, ""))
            if not address or not row.get(person) or address in seen:
                continue
            if ctx.settings.linkedin.only_strong and not row.get(match, "").startswith(strong):
                weak += 1
                continue
            seen.add(address)
            leads.append(Lead(row[person], row.get(role, ""), row.get(company, ""), address))
        return leads, weak

    @staticmethod
    def _profile(cell: str) -> str:
        found = re.search(r"(?:https?://)?(?:www\.)?linkedin\.com/in/([^/?#\s]+)", cell)
        return f"https://www.linkedin.com/in/{found.group(1)}" if found else ""

    def _note(self, ctx: JobContext, lead: Lead, why: str) -> str:
        """A short note for one person: the model writes it, code makes sure it is usable."""
        prompts, limit = ctx.prompts, ctx.settings.linkedin.note_chars
        first = lead.name.split()[0] if lead.name.split() else lead.name
        default = prompts.connect_note_default.format(first=first, company=lead.company)[:limit]
        written = ctx.isolated(
            f"note for {lead.name}",
            lambda: ctx.ask(
                prompts.connect_note.format(
                    name=lead.name,
                    role=lead.role,
                    company=lead.company,
                    chars=limit,
                    why=why or "-",
                    me=ctx.about_the_user() or "-",
                ),
                f"{lead.name}, {lead.role}",
            ),
            "",
        )
        note = " ".join(str(written or "").replace('"', "").split())
        if not note or len(note) > limit or re.search(r"https?://|www\.|\[|\{|@", note):
            return default  # too long, a link, a placeholder: the plain note, never a cut sentence
        return note

    def _plan(self, ctx: JobContext, batch: list[Lead]) -> Path:
        rows: list[list[Cell]] = [
            [
                lead.name,
                lead.role,
                lead.company,
                Link(lead.profile, lead.profile),
                lead.note,
                "",
                "",
            ]
            for lead in batch
        ]
        return ctx.outputs.table(
            ctx.prompts.connect_plan_file, list(ctx.prompts.connect_columns), rows
        )

    @staticmethod
    def _row(ctx: JobContext, lead: Lead, result: SendResult, at: datetime) -> list[Cell]:
        prompts = ctx.prompts
        text = {
            Outcome.SENT: prompts.result_sent,
            Outcome.SENT_NO_NOTE: prompts.result_sent_no_note,
            Outcome.ALREADY: prompts.result_already,
            Outcome.NO_BUTTON: prompts.result_no_button,
            Outcome.DRY: prompts.result_ready,
        }.get(result.outcome) or prompts.result_failed.format(why=result.detail)
        return [
            lead.name, lead.role, lead.company, Link(lead.profile, lead.profile), lead.note, text,
            at.strftime("%Y-%m-%d %H:%M"),
        ]  # fmt: skip

    @staticmethod
    def _save(ctx: JobContext, path: Path | None, folder: Path, rows: list[list[Cell]]) -> Path:
        headers = list(ctx.prompts.connect_columns)
        if path is None:
            path = ctx.outputs.table(ctx.prompts.connect_file, headers, rows)
            ctx.partial(path)
        else:
            XlsxWriter.write(path, headers, rows)
        return path
