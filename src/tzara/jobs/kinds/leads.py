"""Research and build a database: companies of a kind, and the people to talk to at each."""

from __future__ import annotations

from pathlib import Path

from tzara.jobs.companies import Company, CompanyFinder, Contact, ContactFinder
from tzara.jobs.core import Job, JobBlocked, JobContext, JobResult
from tzara.jobs.emails import EmailFinder
from tzara.jobs.outputs import Cell
from tzara.prompts import JobPrompts


class LeadsJob(Job):
    """Company lists, such as "100 German manufacturers and their head of automation".

    The request is read once by the model into what to find; the searching, reading, checking and
    the spreadsheet are done in code. One row is one person: with their role, LinkedIn profile (as
    a public search result shows it) and e-mail address (found on the company's own site, or
    inferred from how it builds addresses, and labelled which). What the web did not show is left
    empty, never guessed. The sheet is saved as it grows, so a stop keeps what was found.
    """

    kind = "leads"
    title = "Company list"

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

        companies = CompanyFinder(ctx).find(who, region, count)
        contacts, emails = ContactFinder(ctx), EmailFinder(ctx)
        rows: list[list[Cell]] = []
        path = self._save(ctx, None, who, rows, companies)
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
                company.name, lambda c=company: self._company(ctx, contacts, emails, c, roles)
            )
            if made is None:  # it could not be checked: the company stays in the sheet
                made = [self._skipped(prompts, company)]
            rows += made
            if number % settings.save_every == 0:
                path = self._save(ctx, path, who, rows, companies[number:])
        path = self._save(ctx, path, who, rows, [])

        columns = list(prompts.leads_columns)
        person, email, phone, linkedin = (columns[i] for i in (0, 2, 3, 4))
        people = [row for row in rows if row[columns.index(person)]]
        return JobResult(
            prompts.leads_done.format(
                companies=len(companies),
                people=len(people),
                emails=sum(1 for row in people if row[columns.index(email)]),
                phones=sum(1 for row in people if row[columns.index(phone)]),
                linkedin=sum(1 for row in people if row[columns.index(linkedin)]),
                roles=", ".join(roles) or "-",
                folder=path.parent,
            )
            + ctx.skipped_note(),
            [path],
        )

    @staticmethod
    def _skipped(prompts: JobPrompts, company: Company) -> list[Cell]:
        return LeadsJob._row(
            prompts, company.name, company.website, why=company.note, found_on=company.source,
            status=prompts.status_skipped,
        )  # fmt: skip

    @staticmethod
    def _row(
        prompts: JobPrompts,
        company: str,
        website: str,
        *,
        person: str = "",
        role: str = "",
        email: str = "",
        phone: str = "",
        linkedin: str = "",
        email_source: str = "",
        phone_source: str = "",
        generic: str = "",
        why: str = "",
        found_on: str = "",
        status: str = "",
    ) -> list[Cell]:
        """One row in the order of ``prompts.leads_columns``: person, then contact details."""
        return [
            person, role, email, phone, linkedin, company, website, email_source, phone_source,
            generic, why, found_on, status,
        ]  # fmt: skip

    @staticmethod
    def _worth(row: list[Cell]) -> int:
        """How actionable a row is: a person, then an e-mail, a LinkedIn profile, a phone."""
        return sum(weight for cell, weight in zip(row[:5], (8, 0, 4, 1, 2), strict=True) if cell)

    @staticmethod
    def _roles(plan: dict) -> list[str]:
        """The roles asked for: a list, or one role, or none."""
        asked = plan.get("roles") or plan.get("role") or []
        found = [asked] if isinstance(asked, str) else asked if isinstance(asked, list) else []
        return [str(role).strip() for role in found if str(role).strip()]

    def _company(
        self,
        ctx: JobContext,
        contacts: ContactFinder,
        emails: EmailFinder,
        company: Company,
        roles: list[str],
    ) -> list[list[Cell]]:
        """The rows for one company: one per person found, or one for the company alone."""
        prompts = ctx.prompts
        domain = ctx.isolated(
            f"{company.name} site", lambda: emails.find_domain(company.name, company.website), ""
        )
        site = (
            ctx.isolated(f"{company.name} e-mail", lambda: emails.site_emails(domain), None)
            if domain
            else None
        )
        generic = site.generic[0][0] if site and site.generic else ""
        phone, phone_page = site.phones[0] if site and site.phones else ("", "")
        phone_source = prompts.phone_found.format(page=phone_page) if phone else ""
        people: list[Contact] = (
            ctx.isolated(
                f"{company.name} people",
                lambda: contacts.find_many(company.name, roles, ctx.settings.contacts_per_company),
                [],
            )
            if roles
            else []
        )
        website = domain or company.website
        common = {
            "phone": phone,
            "phone_source": phone_source,
            "generic": generic,
            "why": company.note,
            "found_on": company.source,
        }
        if not people:
            return [
                self._row(
                    prompts, company.name, website, status=prompts.status_no_contact, **common
                )
            ]
        rows: list[list[Cell]] = []
        for person in people:
            address, how = emails.for_person(site, person.name)
            rows.append(
                self._row(
                    prompts,
                    company.name,
                    website,
                    person=person.name,
                    role=person.title,
                    linkedin=person.url,
                    email=address,
                    email_source=how,
                    status=prompts.status_found,
                    **common,
                )
            )
        return rows

    @staticmethod
    def _save(
        ctx: JobContext,
        path: Path | None,
        who: str,
        rows: list[list[Cell]],
        waiting: list[Company],
    ) -> Path:
        """Write the sheet as it is now: the rows done, then the companies not looked at yet."""
        prompts = ctx.prompts
        pending: list[list[Cell]] = [
            LeadsJob._row(
                prompts,
                c.name,
                c.website,
                why=c.note,
                found_on=c.source,
                status=prompts.status_pending,
            )
            for c in waiting
        ]
        rows = sorted(rows, key=LeadsJob._worth, reverse=True)  # the best leads on top
        headers = list(prompts.leads_columns)
        if path is None:
            path = ctx.outputs.table(
                prompts.leads_file.format(what=who[:50]), headers, [*rows, *pending]
            )
            ctx.partial(path)
        else:
            from tzara.jobs.outputs import XlsxWriter

            XlsxWriter.write(path, headers, [*rows, *pending])
        return path
