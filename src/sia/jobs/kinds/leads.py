"""Research and build a database: companies of a kind, and the people to talk to at each."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from sia.jobs.companies import Company, CompanyFinder, Contact, ContactFinder
from sia.jobs.core import Job, JobBlocked, JobContext, JobResult
from sia.jobs.emails import EmailFinder, SiteEmails
from sia.jobs.outputs import Cell, Link, XlsxWriter
from sia.prompts import JobPrompts

logger = logging.getLogger(__name__)


class LeadsJob(Job):
    """Company lists, such as "100 German manufacturers and their head of automation".

    The request is read once by the model into what to find; the searching, reading, checking and
    the spreadsheet are done in code. One row is one person: their role, team, LinkedIn profile
    (as a public search result shows it), e-mail address (found on the company's own site, or
    inferred from how it builds addresses, and labelled which) and a score. For each person
    found, the people who work with them (the same team) get rows of their own, so a team can be
    approached together. A company that does not fit the request, or has neither a website nor a
    person, stays in the sheet marked "Dropped" with the reason. What the web did not show is left
    empty, never guessed. The sheet is saved as it grows, so a stop keeps what was found.
    """

    kind = "leads"
    title = "Lead list"

    # The columns of ``prompts.leads_columns``, in order.
    KEYS: tuple[str, ...] = (
        "score", "person", "role", "team", "works_with", "email", "email_check", "phone",
        "linkedin", "match", "company", "website", "company_linkedin", "email_source",
        "phone_source", "generic", "why", "found_on", "status",
    )  # fmt: skip

    @classmethod
    def index(cls, key: str) -> int:
        """The position of the column ``key`` in a row."""
        return cls.KEYS.index(key)

    @classmethod
    def header(cls, prompts: JobPrompts, key: str) -> str:
        """The title of the column ``key``."""
        return prompts.leads_columns[cls.index(key)]

    def preflight(self, ctx: JobContext, request: str) -> None:
        """The web must be on: there is nothing else to find companies in."""
        if ctx.services.backend is None or ctx.services.reader is None:
            raise JobBlocked(ctx.prompts.web_off)

    def run(self, ctx: JobContext, request: str) -> JobResult:
        """Make the spreadsheet for ``request``."""
        prompts, settings = ctx.prompts, ctx.settings
        ctx.step(prompts.step_understanding, 0.02)
        plan = ctx.ask_json(prompts.plan_leads, request, {})
        plan = plan if isinstance(plan, dict) else {}
        who = str(plan.get("who") or request).strip()
        region = str(plan.get("region") or "").strip()
        roles = self._roles(plan)
        wanted = plan.get("count")
        count = min(wanted if isinstance(wanted, int) and wanted > 0 else 25, settings.max_rows)

        history = ctx.services.leads
        repeat = re.search(settings.leads_repeat_pattern, request, re.IGNORECASE)
        known = (
            (lambda c: history.knows_company(CompanyFinder.key(c), c.name))
            if history is not None and not repeat
            else None
        )
        companies = CompanyFinder(ctx, known).find(who, region, count, roles)
        contacts, emails = ContactFinder(ctx), EmailFinder(ctx)
        rows: list[list[Cell]] = []
        path = self._save(ctx, None, who, rows, companies)
        done: list[Company] = []
        dropped: list[tuple[str, str]] = []
        try:
            for number, company in enumerate(companies, start=1):
                if len(rows) >= settings.max_rows:
                    break
                ctx.step(
                    prompts.step_contact.format(
                        company=company.name, number=number, total=len(companies)
                    ),
                    0.1 + 0.85 * number / len(companies),
                )
                made = ctx.isolated(
                    company.name,
                    lambda c=company: self._company(
                        ctx, contacts, emails, c, roles, who, region, dropped
                    ),
                )
                if made is None:  # it could not be checked: the company stays in the sheet
                    made = [self._skipped(prompts, company)]
                rows += made
                done.append(company)
                if number % settings.save_every == 0:
                    path = self._save(ctx, path, who, rows, companies[number:])
        finally:
            path = self._save(ctx, path, who, rows, [c for c in companies if c not in done])
            if history is not None:  # the next list is a new one
                history.add(
                    [(CompanyFinder.key(c), c.name) for c in done],
                    [
                        self._url(row[self.index("linkedin")])
                        for row in rows
                        if row[self.index("linkedin")]
                    ],
                )

        people = [row for row in rows if row[self.index("person")]]
        colleagues = [row for row in people if row[self.index("works_with")]]
        note = ""
        if dropped:
            examples = "; ".join(f"{name}: {why}" for name, why in dropped[:3])
            note = prompts.dropped_note.format(count=len(dropped), examples=examples)
        return JobResult(
            prompts.leads_done.format(
                companies=len(companies) - len(dropped),
                people=len(people),
                colleagues=len(colleagues),
                emails=sum(1 for row in people if row[self.index("email")]),
                phones=sum(1 for row in people if row[self.index("phone")]),
                linkedin=sum(1 for row in people if row[self.index("linkedin")]),
                roles=", ".join(roles) or "-",
                folder=path.parent,
            )
            + note
            + ctx.skipped_note(),
            [path],
        )

    @staticmethod
    def _url(cell: Cell) -> str:
        return cell.url if isinstance(cell, Link) else str(cell)

    @staticmethod
    def _skipped(prompts: JobPrompts, company: Company) -> list[Cell]:
        return LeadsJob._row(
            prompts, company.name, company.website, why=company.note, found_on=company.source,
            status=prompts.status_skipped, company_linkedin=company.linkedin,
        )  # fmt: skip

    @classmethod
    def _row(
        cls,
        prompts: JobPrompts,
        company: str,
        website: str,
        *,
        score: int = 0,
        person: str = "",
        role: str = "",
        team: str = "",
        works_with: str = "",
        email: str = "",
        email_check: str = "",
        phone: str = "",
        linkedin: str = "",
        match: str = "",
        email_source: str = "",
        phone_source: str = "",
        generic: str = "",
        why: str = "",
        found_on: str = "",
        status: str = "",
        company_linkedin: str = "",
    ) -> list[Cell]:
        """One row in the order of ``prompts.leads_columns``: score and person first.

        The website, the LinkedIn profiles and the e-mail are links, so a click opens them.
        """
        site = website.removeprefix("https://").removeprefix("http://").strip("/")
        cells: dict[str, Cell] = {
            "score": score or "",
            "person": person,
            "role": role,
            "team": team,
            "works_with": works_with,
            "email": Link(f"mailto:{email}", email) if email else "",
            "email_check": email_check,
            "phone": phone,
            "linkedin": Link(linkedin, linkedin.removeprefix("https://www.")) if linkedin else "",
            "match": match,
            "company": company,
            "website": Link(f"https://{site}", site) if site else "",
            "company_linkedin": (
                Link(company_linkedin, company_linkedin.removeprefix("https://www."))
                if company_linkedin
                else ""
            ),
            "email_source": email_source,
            "phone_source": phone_source,
            "generic": generic,
            "why": why,
            "found_on": found_on,
            "status": status,
        }
        return [cells[key] for key in cls.KEYS]

    @staticmethod
    def _roles(plan: dict) -> list[str]:
        """The roles asked for: a list, or one role, or none."""
        asked = plan.get("roles") or plan.get("role") or []
        found = [asked] if isinstance(asked, str) else asked if isinstance(asked, list) else []
        return [str(role).strip() for role in found if str(role).strip()]

    # -- one company --------------------------------------------------------------------------

    def _company(
        self,
        ctx: JobContext,
        contacts: ContactFinder,
        emails: EmailFinder,
        company: Company,
        roles: list[str],
        who: str,
        region: str,
        dropped: list[tuple[str, str]],
    ) -> list[list[Cell]]:
        """The rows for one company: each person found, their team, or the company alone."""
        prompts = ctx.prompts
        domain = ctx.isolated(
            f"{company.name} site", lambda: emails.find_domain(company.name, company.website), ""
        )
        site: SiteEmails | None = (
            ctx.isolated(f"{company.name} e-mail", lambda: emails.site_emails(domain), None)
            if domain
            else None
        )
        website = domain or company.website
        common: dict[str, Any] = {
            "why": company.note,
            "found_on": company.source,
            "company_linkedin": company.linkedin,
        }
        fits, reason = self._fit(ctx, company, site, who, region)
        if fits is False:
            dropped.append((company.name, reason))
            return [
                self._row(
                    prompts,
                    company.name,
                    website,
                    status=prompts.status_dropped.format(why=reason),
                    **common,
                )
            ]
        people = self._people(ctx, contacts, company, roles)
        if not people and not website:
            reason = prompts.status_no_site
            dropped.append((company.name, reason))
            return [
                self._row(
                    prompts,
                    company.name,
                    "",
                    status=prompts.status_dropped.format(why=reason),
                    **common,
                )
            ]
        generic = site.generic[0][0] if site and site.generic else ""
        phone, phone_page = site.phones[0] if site and site.phones else ("", "")
        shared: dict[str, Any] = {
            **common,
            "phone": phone,
            "phone_source": prompts.phone_found.format(page=phone_page) if phone else "",
            "generic": generic,
        }
        if not people:
            return [
                self._row(
                    prompts,
                    company.name,
                    website,
                    status=prompts.status_no_contact,
                    score=self._score(ctx, website=website, phone=phone, fit=fits is True),
                    **shared,
                )
            ]
        rows: list[list[Cell]] = []
        seen = {person.url for person in people}
        for lead in people:
            team = self._team(ctx, contacts, lead, company, region)  # also reads the division
            rows.append(self._person_row(ctx, emails, site, company, website, lead, fits, shared))
            for colleague in team:
                if colleague.url in seen:
                    continue
                seen.add(colleague.url)
                rows.append(
                    self._person_row(ctx, emails, site, company, website, colleague, fits, shared)
                )
        return rows

    def _people(
        self, ctx: JobContext, contacts: ContactFinder, company: Company, roles: list[str]
    ) -> list[Contact]:
        """The people with the roles asked for: those already found, then a search for more."""
        limit = ctx.settings.contacts_per_company
        people = list(company.contacts)[:limit]
        if roles and len(people) < limit:
            more = ctx.isolated(
                f"{company.name} people",
                lambda: contacts.find_many(company.name, roles, limit - len(people)),
                [],
            )
            people += [p for p in more or [] if all(p.url != q.url for q in people)]
        return people[:limit]

    def _team(
        self,
        ctx: JobContext,
        contacts: ContactFinder,
        lead: Contact,
        company: Company,
        region: str,
    ) -> list[Contact]:
        """The people who work with ``lead``; the lead's division is read on the way."""
        if not ctx.settings.team_enabled:
            return []
        lead.division = ctx.isolated(
            f"{lead.name} division", lambda: contacts.division_of(lead, company.name), ""
        )
        return (
            ctx.isolated(
                f"{lead.name} team", lambda: contacts.team_of(lead, company.name, region), []
            )
            or []
        )

    def _person_row(
        self,
        ctx: JobContext,
        emails: EmailFinder,
        site: SiteEmails | None,
        company: Company,
        website: str,
        person: Contact,
        fits: bool | None,
        shared: dict[str, Any],
    ) -> list[Cell]:
        prompts = ctx.prompts
        domain = emails.domain_of(website)
        address, how, check = emails.discover(site, domain, person.name, ctx.sleep)
        found = how.startswith(prompts.email_found.split("{")[0])
        score = self._score(
            ctx,
            person=True,
            strong=person.match.startswith(prompts.match_strong.split(":")[0]),
            teammate=bool(person.works_with),
            email=self._email_kind(prompts, address, found, check),
            phone=shared["phone"],
            linkedin=person.url,
            fit=fits is True,
            website=website,
        )
        return self._row(
            prompts,
            company.name,
            website,
            score=score,
            person=person.name,
            role=person.title,
            team=person.division,
            works_with=person.works_with,
            email=address,
            email_check=check,
            linkedin=person.url,
            match=person.match,
            email_source=how,
            status=prompts.status_found,
            **shared,
        )

    @staticmethod
    def _email_kind(prompts: JobPrompts, address: str, found: bool, check: str) -> str:
        """How much the address is worth to the score: tested, seen, a guess on a mail domain."""
        if not address:
            return ""
        if check == prompts.email_check_verified:
            return "verified"
        if found:
            return "found"
        return "ok" if check == prompts.email_check_ok else "unknown"

    @staticmethod
    def _score(
        ctx: JobContext,
        *,
        person: bool = False,
        strong: bool = False,
        teammate: bool = False,
        email: str = "",
        phone: str = "",
        linkedin: str = "",
        fit: bool = False,
        website: str = "",
    ) -> int:
        """How actionable a lead is, 0 to 100: who they are, how sure, and how to reach them."""
        w = ctx.settings.lead_score_weights
        points = w["person"] if person else 0
        if person:
            points += w["strong"] if strong else w["check"]
            points += 0 if teammate else w["lead"]
        email_points = {
            "verified": w["email_verified"],
            "found": w["email_found"],
            "ok": w["email_guess_ok"],
            "unknown": w["email_guess_unknown"],
        }
        points += email_points.get(email, 0)
        points += w["phone"] if phone else 0
        points += w["linkedin"] if linkedin else 0
        points += w["fit"] if fit else 0
        points += w["website"] if website else 0
        return min(points, 100)

    def _fit(
        self, ctx: JobContext, company: Company, site: SiteEmails | None, who: str, region: str
    ) -> tuple[bool | None, str]:
        """Whether the company matches the request: ``True``, ``False`` (with why) or ``None``.

        Judged by the model from the company's own home page and what the directory said. Only a
        clear "no" with a reason drops a company; no text, an unclear answer or a failure keep it.
        """
        about = site.about if site else ""
        text = "\n".join(
            part
            for part in (
                f"Company: {company.name}",
                f"Directory: {company.note}" if company.note else "",
                f"Location: {company.location}" if company.location else "",
                f"Page: {about}" if about else "",
            )
            if part
        )
        if len(about) + len(company.note) + len(company.location) < ctx.settings.fit_min_chars:
            return None, ""
        answer = ctx.isolated(
            f"{company.name} fit",
            lambda: ctx.ask_json(ctx.prompts.company_fit.format(who=who, region=region), text, {}),
            {},
        )
        if not isinstance(answer, dict):
            return None, ""
        reason = str(answer.get("reason") or "").strip()
        logger.info("fit of %s: %s (%s)", company.name, answer.get("fits"), reason[:80])
        if answer.get("fits") is False and reason:
            return False, reason[:160]
        return (True if answer.get("fits") is True else None), ""

    @classmethod
    def _save(
        cls,
        ctx: JobContext,
        path: Path | None,
        who: str,
        rows: list[list[Cell]],
        waiting: list[Company],
    ) -> Path:
        """Write the sheet as it is now: the best leads first, then the companies not done yet."""
        prompts = ctx.prompts
        pending: list[list[Cell]] = [
            cls._row(
                prompts,
                c.name,
                c.website,
                why=c.note,
                found_on=c.source,
                status=prompts.status_pending,
                company_linkedin=c.linkedin,
            )
            for c in waiting
        ]
        headers = list(prompts.leads_columns)
        if path is None:
            path = ctx.outputs.table(
                prompts.leads_file.format(what=who[:50]), headers, [*cls._ordered(rows), *pending]
            )
            ctx.partial(path)
        else:
            XlsxWriter.write(path, headers, [*cls._ordered(rows), *pending])
        return path

    @classmethod
    def _ordered(cls, rows: list[list[Cell]]) -> list[list[Cell]]:
        """Rows grouped by company (a team stays together): the best company first.

        Inside a company the person with the highest score comes first.
        """
        score, company = cls.index("score"), cls.index("company")

        def points(row: list[Cell]) -> int:
            value = row[score]
            return value if isinstance(value, int) else 0

        best: dict[str, int] = {}
        for row in rows:
            name = str(row[company])
            best[name] = max(best.get(name, 0), points(row))
        return sorted(rows, key=lambda r: (-best[str(r[company])], str(r[company]), -points(r)))
