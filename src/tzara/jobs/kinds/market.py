"""Business intelligence: a market, its competitors compared, and a strategy report."""

from __future__ import annotations

import logging

from tzara.jobs.companies import CompanyFinder
from tzara.jobs.core import Job, JobBlocked, JobContext, JobResult
from tzara.jobs.outputs import XlsxWriter
from tzara.tools.web import WebError

logger = logging.getLogger(__name__)


class MarketJob(Job):
    """Market reports, such as "compare the top 20 industrial robotics software vendors".

    Competitors are found like any company list. Each is then researched with the same research
    the chat uses, and the model fills a fixed set of fields from that evidence only. The report
    is written one section at a time from the table, so a small model never has to hold the whole
    market in its head. One competitor that cannot be researched is skipped, not fatal; the sheet
    is saved as it grows.
    """

    kind = "market"
    title = "Market report"

    def preflight(self, ctx: JobContext, request: str) -> None:
        """The web must be on."""
        if ctx.services.researcher is None or ctx.services.backend is None:
            raise JobBlocked(ctx.prompts.web_off)

    def run(self, ctx: JobContext, request: str) -> JobResult:
        """Make the comparison and the report for ``request``."""
        prompts = ctx.prompts
        researcher = ctx.services.researcher
        assert researcher is not None
        ctx.step(prompts.step_understanding, 0.02)
        plan = ctx.ask_json(prompts.plan_market, request, {})
        plan = plan if isinstance(plan, dict) else {}
        market = str(plan.get("market") or request).strip()
        wanted = plan.get("count")
        count = min(wanted if isinstance(wanted, int) and wanted > 0 else 10, ctx.settings.max_rows)

        competitors = CompanyFinder(ctx).find(
            prompts.competitors_of.format(market=market), "", count
        )
        fields = list(prompts.market_fields)
        headers = [
            prompts.market_company_column,
            prompts.market_website_column,
            *fields,
            prompts.market_source_column,
        ]
        rows: list[list[str]] = []
        sheet = ctx.outputs.table(prompts.market_file.format(market=market[:50]), headers, rows)
        ctx.partial(sheet)
        for number, company in enumerate(competitors, start=1):
            ctx.step(
                prompts.step_profiling.format(
                    company=company.name, number=number, total=len(competitors)
                ),
                0.25 + 0.55 * number / len(competitors),
            )

            def profile(company=company) -> list[str]:  # type: ignore[no-untyped-def]
                try:
                    evidence = researcher.research(
                        f"{company.name} {market} product customers pricing funding"
                    )
                except WebError as error:
                    logger.info("task: no evidence for %s: %s", company.name, error)
                    evidence = ""
                found = (
                    ctx.ask_json(
                        prompts.profile_company.format(
                            company=company.name, fields=", ".join(fields)
                        ),
                        evidence,
                        {},
                    )
                    if evidence
                    else {}
                )
                found = found if isinstance(found, dict) else {}
                return [
                    company.name,
                    company.website,
                    *[str(found.get(f) or "") for f in fields],
                    company.source,
                ]

            row = ctx.isolated(company.name, profile)
            if row:
                rows.append(row)
                XlsxWriter.write(sheet, headers, rows)
        sections = []
        table = "\n".join(" | ".join(row[:-1]) for row in rows)[: ctx.settings.chunk_chars * 2]
        for number, section in enumerate(ctx.settings.market_sections, start=1):
            heading = section.split(":")[0]
            ctx.step(
                prompts.step_writing_section.format(section=heading),
                0.8 + 0.18 * number / len(ctx.settings.market_sections),
            )
            text = ctx.isolated(
                heading,
                lambda section=section: ctx.ask(
                    prompts.write_section.format(market=market, section=section), table
                ),
            )
            sections.append(f"## {heading}\n\n" + (text or prompts.section_missing))
        report = ctx.outputs.text(
            prompts.market_file.format(market=market[:50]) + " - report",
            f"# {market}\n\n" + "\n\n".join(sections) + "\n\n" + prompts.market_caveat,
        )
        return JobResult(
            prompts.market_done.format(count=len(rows), market=market) + ctx.skipped_note(),
            [sheet, report],
        )
