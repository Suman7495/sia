"""Communication campaigns: follow-ups and replies to people, as drafts the user reviews."""

from __future__ import annotations

import re
from pathlib import Path

from sia.jobs.core import Job, JobContext, JobFailed, JobResult
from sia.jobs.mail import Mailbox, Message


class FollowUpJob(Job):
    """Drafts for people who are waiting, in one of two directions.

    ``sent_unanswered``: mail the user sent that got no answer ("investors I wrote to in the
    last six weeks"): a follow-up. ``received_unanswered``: mail the user got and has not
    answered: a reply. Who is waiting is decided in code, from the threads; the model only
    judges what the code cannot (which messages were to the kind of people asked for, which need
    a personal reply) and writes each draft. Drafts are saved after the user's yes: nothing is
    ever sent.
    """

    kind = "followups"
    title = "Follow-ups"
    SENT = "sent_unanswered"
    RECEIVED = "received_unanswered"

    def preflight(self, ctx: JobContext, request: str) -> None:
        """A mailbox must be connected, and signed in."""
        Mailbox(ctx)

    def run(self, ctx: JobContext, request: str) -> JobResult:
        """Draft the follow-ups or replies for ``request``."""
        prompts, settings = ctx.prompts, ctx.settings
        ctx.step(prompts.step_understanding, 0.02)
        plan = ctx.ask_json(prompts.plan_followups, request, {})
        plan = plan if isinstance(plan, dict) else {}
        who = str(plan.get("who") or "").strip()
        days = plan.get("days")
        named = re.search(settings.followup_period_pattern, request, re.IGNORECASE)
        days = days if named and isinstance(days, int) and days > 0 else settings.followup_days
        direction = self._direction(ctx, request, plan)

        mailbox = Mailbox(ctx)
        if direction == self.RECEIVED:
            ctx.step(prompts.step_received_mail.format(days=days), 0.1)
            unread = bool(re.search(settings.mail_unread_pattern, request, re.IGNORECASE))
            waiting = self._waiting_for_a_reply(ctx, mailbox, who, days, unread)
            what, writer, source = (
                prompts.waiting_received,
                prompts.write_reply,
                prompts.reply_source,
            )
        else:
            ctx.step(prompts.step_sent_mail.format(days=days), 0.1)
            waiting = self._waiting_for_an_answer(ctx, mailbox, who or request, days)
            what, writer, source = (
                prompts.waiting_sent,
                prompts.write_followup,
                prompts.followup_source,
            )
        waiting = waiting[: settings.max_followups]
        if not waiting:
            return JobResult(prompts.followups_none.format(what=what) + ctx.skipped_note())

        drafts: list[tuple[Message, str]] = []
        report: Path | None = None
        for number, message in enumerate(waiting, start=1):
            ctx.step(
                prompts.step_drafting.format(
                    name=message.name or message.address, number=number, total=len(waiting)
                ),
                0.45 + 0.4 * number / len(waiting),
            )
            body = ctx.isolated(
                message.address,
                lambda m=message: ctx.ask(
                    writer.format(about=ctx.about_the_user() or "-", days=days),
                    source.format(
                        to=m.name or m.address, subject=m.subject, sent=m.when[:10], text=m.preview
                    ),
                ),
            )
            if body:
                drafts.append((message, body))
                report = self._report(ctx, report, who, drafts)
        if not drafts:
            raise JobFailed(prompts.no_drafts_written.format(errors=ctx.skipped_note().strip()))

        made = 0
        if not mailbox.can_draft:
            made = -1
        elif ctx.approve(
            prompts.followups_approve.format(count=len(drafts)),
            self._detail(drafts),
            allows=(ctx.settings.mail_draft_tool,),
        ):
            for number, (message, body) in enumerate(drafts, start=1):
                ctx.step(
                    prompts.step_saving_drafts.format(number=number, total=len(drafts)),
                    0.85 + 0.14 * number / len(drafts),
                )
                subject = self._reply_subject(prompts.re_prefix, message.subject)
                saved = ctx.isolated(
                    message.address,
                    lambda m=message, s=subject, b=body: mailbox.draft(m.address, s, b),
                )
                made += 1 if saved else 0
        done = prompts.followups_done if made >= 0 else prompts.followups_no_drafts
        summary = done.format(
            waiting=len(drafts), what=what, made=made, file=report.name if report else ""
        )
        return JobResult(summary + ctx.skipped_note(), [report] if report else [])

    # -- who is waiting ----------------------------------------------------------------------

    def _direction(self, ctx: JobContext, request: str, plan: dict) -> str:
        """Which way round: the wording decides when it is clear, else the model's reading."""
        if re.search(ctx.settings.followup_sent_words, request, re.IGNORECASE):
            return self.SENT
        asked = plan.get("direction")
        return asked if asked in (self.SENT, self.RECEIVED) else self.RECEIVED

    def _waiting_for_an_answer(
        self, ctx: JobContext, mailbox: Mailbox, who: str, days: int
    ) -> list[Message]:
        """People the user wrote to who have not written back, one message each (the newest)."""
        sent = mailbox.sent(days)
        if not sent:
            raise JobFailed(ctx.prompts.no_sent_mail.format(days=days))
        relevant = self._judge(ctx, sent, ctx.prompts.judge_recipients, who)
        ctx.step(ctx.prompts.step_replies, 0.4)
        senders, threads = mailbox.answered(days)
        silent = [
            m
            for m in relevant
            if m.address.lower() not in senders
            and m.conversation not in threads
            and not mailbox.automated(m.address)
        ]
        return self._one_per_person(silent)

    def _waiting_for_a_reply(
        self, ctx: JobContext, mailbox: Mailbox, who: str, days: int, unread: bool = False
    ) -> list[Message]:
        """People who wrote to the user, in threads the user has not answered since.

        With ``unread``, only mail the user has not opened yet.
        """
        received = mailbox.received(days, unread)
        if not received:
            raise JobFailed(ctx.prompts.no_received_mail.format(days=days))
        sent = mailbox.sent(days)
        mine = {m.sender.lower() for m in sent if m.sender}
        last_answer: dict[str, str] = {}
        for message in sent:
            last_answer[message.conversation] = max(
                last_answer.get(message.conversation, ""), message.when
            )
        seen: set[str] = set()
        waiting = []
        for message in received:  # newest first: the first of a thread is its latest
            if message.conversation and message.conversation in seen:
                continue
            seen.add(message.conversation)
            if (
                message.address.lower() in mine
                or mailbox.automated(message.address)
                or mailbox.automatic_subject(message.subject)
                or mailbox.bulk(message)
            ):
                continue
            if message.conversation and last_answer.get(message.conversation, "") > message.when:
                continue  # the user wrote back after it
            waiting.append(message)
        ctx.step(ctx.prompts.step_replies, 0.4)
        return self._one_per_person(
            self._judge(ctx, self._one_per_person(waiting), ctx.prompts.judge_needs_reply, who)
        )

    @staticmethod
    def _one_per_person(messages: list[Message]) -> list[Message]:
        """One message per person: the newest (the list is newest first)."""
        seen: set[str] = set()
        kept = []
        for message in messages:
            if message.address.lower() not in seen:
                seen.add(message.address.lower())
                kept.append(message)
        return kept

    @staticmethod
    def _judge(ctx: JobContext, messages: list[Message], prompt: str, who: str) -> list[Message]:
        """The messages the model says fit ``prompt`` (judged in batches; a bad one is skipped)."""
        kept: list[Message] = []
        size = ctx.settings.followup_batch
        for start in range(0, len(messages), size):
            batch = messages[start : start + size]
            ctx.step(
                ctx.prompts.step_judging.format(number=start + len(batch), total=len(messages)),
                0.1 + 0.3 * start / max(1, len(messages)),
            )
            listing = "\n".join(
                f"[{i}] {m.name} <{m.address}>: {m.subject} - {m.preview[:150]}"
                for i, m in enumerate(batch)
            )
            chosen = ctx.isolated(
                f"messages {start + 1}-{start + len(batch)}",
                lambda listing=listing: ctx.ask_json(prompt.format(who=who or "-"), listing, []),
                default=None,
            )
            indexes = chosen if isinstance(chosen, list) else []
            kept += [batch[i] for i in indexes if isinstance(i, int) and 0 <= i < len(batch)]
        return kept

    # -- what is shown and saved -------------------------------------------------------------

    @staticmethod
    def _reply_subject(prefix: str, subject: str) -> str:
        return subject if subject.lower().startswith(prefix.lower()) else f"{prefix} {subject}"

    @staticmethod
    def _detail(drafts: list[tuple[Message, str]]) -> str:
        """What the user is asked to approve: for each draft who, the subject and how it starts."""
        lines = []
        for message, body in drafts:
            start = " ".join(body.split())[:120]
            lines.append(
                f"To: {message.name or message.address} <{message.address}>\n"
                f"Subject: {message.subject}\n{start}\n"
            )
        return "\n".join(lines)

    @staticmethod
    def _report(
        ctx: JobContext, path: Path | None, who: str, drafts: list[tuple[Message, str]]
    ) -> Path:
        """Write (or rewrite) the file with every draft written so far."""
        prompts = ctx.prompts
        lines = [prompts.followups_title.format(who=who or "-"), ""]
        for message, body in drafts:
            lines += [
                f"## {message.name or message.address} <{message.address}>",
                f"*{prompts.re_prefix} {message.subject}*",
                "",
                body,
                "",
            ]
        text = "\n".join(lines)
        if path is None:
            path = ctx.outputs.text(prompts.followups_file, text)
            ctx.partial(path)
        else:
            path.write_text(text, encoding="utf-8")
        return path
