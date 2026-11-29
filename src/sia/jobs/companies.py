"""Finding companies on the web, and the person at a company with a given role."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from sia.jobs.core import JobContext, JobFailed
from sia.tools.web import SearchBackend, SearchHit, WebError

logger = logging.getLogger(__name__)


@dataclass
class Contact:
    """A person at a company, as a public search result shows them.

    Attributes:
        name: Their name.
        title: Their role.
        url: The profile's address, in its plain form (``https://www.linkedin.com/in/name``).
        match: How well the result shows the person at the company (the prompts' wording).
        evidence: The result's own text (headline and snippet), where the team is read from.
        division: Their team or division, as the profile writes it; empty if it names none.
        works_with: For a colleague, the person they were found through.
    """

    name: str
    title: str
    url: str
    match: str = ""
    evidence: str = ""
    division: str = ""
    works_with: str = ""


@dataclass
class Company:
    """A company found on a page.

    Attributes:
        name: Its name, as the page writes it.
        website: Its address, if the page gives it.
        location: Where it is, if the page says.
        note: Why it fits, in the page's words.
        source: The page it was found on.
        linkedin: Its LinkedIn company page, if that is where it was found.
        contacts: People already found at it (when it was found through a person).
    """

    name: str
    website: str = ""
    location: str = ""
    note: str = ""
    source: str = ""
    linkedin: str = ""
    contacts: list[Contact] = field(default_factory=list)


class CompanyFinder:
    """Searches for pages that list companies of a kind, and reads the companies off them.

    Nothing here is made up by the model: a company counts only if its name stands in the text
    of a page that was read, and every row keeps the address of that page.
    """

    DEFAULT_QUERIES = ("{who} {region}", "list of {who} {region}", "top {who} {region}")
    ALNUM = re.compile(r"[^a-z0-9]+")
    SITE = re.compile(r"^(?:https?://)?[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?:/\S*)?$", re.IGNORECASE)

    def __init__(self, ctx: JobContext, known: Callable[[Company], bool] | None = None) -> None:
        """Create it.

        Args:
            ctx: The task's context.
            known: Tells whether a company was in an earlier list; those are left out.
        """
        self._ctx = ctx
        self._pages = 0
        self._skip = frozenset(ctx.services.skip_hosts) | frozenset(
            ctx.settings.discovery_skip_hosts
        )
        self._known = known
        self._left_out = 0

    def find(
        self, who: str, region: str, want: int, roles: list[str] | None = None
    ) -> list[Company]:
        """Find up to ``want`` companies matching ``who`` in ``region``.

        LinkedIn company pages come first, then people holding ``roles`` (their companies, with
        the person already known), then directories and other pages.

        Raises:
            JobFailed: If the web is off or nothing was found.
        """
        ctx = self._ctx
        backend, reader = ctx.services.backend, ctx.services.reader
        if backend is None or reader is None:
            raise JobFailed(ctx.prompts.web_off)
        found: dict[str, Company] = {}
        # Earlier lists took the obvious companies: look further for new ones.
        extra = ctx.settings.leads_more_queries if self._known else 0
        self._from_linkedin(backend, who, region, found)
        if len(found) < want:
            self._from_people(backend, who, region, roles or [], found)
        for query_number, query in enumerate(self._queries(who, region), start=1):
            if len(found) >= want or query_number > ctx.settings.discovery_queries + extra:
                break
            ctx.step(ctx.prompts.step_searching.format(query=query), 0.05 + 0.2 * query_number / 10)
            hits = ctx.isolated(f"search {query}", lambda q=query: self._search(backend, q), None)
            if hits:
                self._read(hits, who, region, found, want)
        if not found:
            raise JobFailed(
                ctx.prompts.nothing_new.format(count=self._left_out)
                if self._left_out
                else ctx.prompts.nothing_found
            )
        return list(found.values())[:want]

    COMPANY_PAGE = re.compile(
        r"^https?://(?:[\w-]+\.)*linkedin\.com/company/([^/?#\s]+)", re.IGNORECASE
    )

    @classmethod
    def company_page(cls, url: str) -> str:
        """A LinkedIn company page's plain address, or ``""`` if ``url`` is not one."""
        found = cls.COMPANY_PAGE.match(url.strip())
        return f"https://www.linkedin.com/company/{found.group(1)}" if found else ""

    def _from_linkedin(
        self, backend: SearchBackend, who: str, region: str, found: dict[str, Company]
    ) -> None:
        """Companies of the kind from LinkedIn company pages, as the public search shows them.

        The first and best source: each is a real company page, with its industry, place and size
        in the result. A company counts only if its name is in the title of such a page.
        """
        ctx = self._ctx
        hits: dict[str, SearchHit] = {}
        for template in ctx.prompts.linkedin_company_queries:
            query = template.format(who=who, region=region).strip()
            ctx.step(ctx.prompts.step_searching.format(query=query), None)
            for raw in ctx.isolated(query, lambda q=query: self._search(backend, q), []) or []:
                hit = ContactFinder.tidy(raw)
                if self.company_page(hit.url):
                    hits.setdefault(self.company_page(hit.url), hit)
        pages = list(hits.items())
        size = ctx.settings.linkedin_batch
        for start in range(0, len(pages), size):
            batch = pages[start : start + size]
            listing = "\n".join(f"{hit.title} | {hit.snippet}" for _, hit in batch)
            companies = ctx.isolated(
                "linkedin companies", lambda t=listing: self._extract(t, "", who, region), []
            )
            for company in companies or []:
                match = next(
                    (
                        (page, hit)
                        for page, hit in batch
                        if company.name.lower() in hit.title.lower()
                    ),
                    None,
                )
                if match is None:
                    continue  # not the title of a company page: not taken
                company.linkedin, company.source = match[0], match[0]
                if self._known and self._known(company):
                    self._left_out += 1
                    continue
                found.setdefault(self.key(company), company)

    def _from_people(
        self,
        backend: SearchBackend,
        who: str,
        region: str,
        roles: list[str],
        found: dict[str, Company],
    ) -> None:
        """Companies through the people who hold the role: LinkedIn profiles of that role.

        The profile names the company in its headline. The model reads the headlines, code checks
        every answer: the company must be in the result's text, the person's name in the profile's
        address and a word of the role in the headline. The person is kept with the company.
        """
        ctx = self._ctx
        roles = roles[: ctx.settings.contact_roles]
        if not roles:
            return
        hits: dict[str, SearchHit] = {}
        for role in roles:
            for template in ctx.prompts.people_queries:
                query = template.format(who=who, region=region, role=role).strip()
                ctx.step(ctx.prompts.step_searching.format(query=query), None)
                found_here = 0
                for raw in ctx.isolated(query, lambda q=query: self._search(backend, q), []) or []:
                    hit = ContactFinder.tidy(raw)
                    url = ContactFinder.profile_url(hit.url)
                    history = ctx.services.leads
                    if url and (history is None or not history.knows_person(url)):
                        hits.setdefault(url, hit)
                        found_here += 1
                if found_here:
                    break
        finder = ContactFinder(ctx)
        pages = list(hits.values())
        size = ctx.settings.linkedin_batch
        for start in range(0, len(pages), size):
            batch = pages[start : start + size]
            listing = "\n".join(f"[{i}] {h.title} | {h.snippet}" for i, h in enumerate(batch))
            answer = ctx.isolated(
                "people",
                lambda t=listing: ctx.ask_json(
                    ctx.prompts.pick_people.format(who=who, region=region, roles=", ".join(roles)),
                    t,
                    [],
                ),
                [],
            )
            for pick in answer if isinstance(answer, list) else []:
                self._take_person(finder, batch, pick, roles, found)

    def _take_person(
        self,
        finder: ContactFinder,
        batch: list[SearchHit],
        pick: object,
        roles: list[str],
        found: dict[str, Company],
    ) -> None:
        if not isinstance(pick, dict):
            return
        index = pick.get("result")
        name = str(pick.get("name") or "").strip()
        company_name = str(pick.get("company") or "").strip()
        if (
            not isinstance(index, int)
            or not 0 <= index < len(batch)
            or not name
            or not company_name
        ):
            return
        hit = batch[index]
        if not finder.shows(hit, company_name, ", ".join(roles), name):
            return
        contact = finder.contact(hit, name, str(pick.get("title") or ""), company_name)
        company = Company(company_name, source=hit.url, contacts=[contact])
        if self._known and self._known(company):
            self._left_out += 1
            return
        existing = found.setdefault(self.key(company), company)
        if existing is not company and all(c.url != contact.url for c in existing.contacts):
            existing.contacts.append(contact)

    @staticmethod
    def _search(backend: SearchBackend, query: str) -> list[SearchHit]:
        """The results of a search; no results at all is an answer, not a failure."""
        try:
            return backend.hits(query)
        except WebError:
            return []

    def _queries(self, who: str, region: str) -> list[str]:
        ctx = self._ctx
        asked = ctx.isolated(
            "search queries",
            lambda: ctx.ask_json(
                ctx.prompts.discovery_queries.format(
                    who=who,
                    region=region,
                    count=ctx.settings.discovery_queries,
                    variety=ctx.prompts.discovery_variety if self._known else "",
                ),
                who + " " + region,
                [],
            ),
            [],
        )
        queries = (
            [q.strip() for q in asked if isinstance(q, str) and q.strip()]
            if isinstance(asked, list)
            else []
        )
        return queries or [t.format(who=who, region=region).strip() for t in self.DEFAULT_QUERIES]

    def _read(
        self, hits: list[SearchHit], who: str, region: str, found: dict[str, Company], want: int
    ) -> None:
        ctx = self._ctx
        reader = ctx.services.reader
        assert reader is not None
        for hit in hits:
            extra = ctx.settings.leads_more_queries if self._known else 0
            if len(found) >= want * 2 or self._pages >= ctx.settings.discovery_pages + extra:
                return
            host = (urlsplit(hit.url).hostname or "").removeprefix("www.")
            if any(host == bad or host.endswith("." + bad) for bad in self._skip):
                continue
            ctx.step(ctx.prompts.step_reading.format(host=host), None)
            self._pages += 1
            try:
                text = reader.fetch(hit.url).text
            except WebError:
                text = ""
            text = (text or f"{hit.title}\n{hit.snippet}")[: ctx.settings.page_chars]
            extracted = ctx.isolated(
                host, lambda t=text, u=hit.url: self._extract(t, u, who, region), []
            )
            for company in extracted or []:
                if self._known and self._known(company):
                    self._left_out += 1
                    continue
                found.setdefault(self.key(company), company)

    def _extract(self, text: str, source: str, who: str, region: str) -> list[Company]:
        cls = type(self)
        ctx = self._ctx
        items = ctx.ask_json(ctx.prompts.extract_companies.format(who=who, region=region), text, [])
        lowered = text.lower()
        companies = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if len(name) < 2 or name.lower() not in lowered:
                continue  # not on the page: made up
            if len(name.split()) > ctx.settings.company_name_words:
                continue  # a slogan or a sentence, not a name
            site = str(item.get("website") or "").strip()
            companies.append(
                Company(
                    name,
                    site if cls.SITE.match(site) else "",
                    str(item.get("location") or "").strip(),
                    str(item.get("note") or "").strip(),
                    source,
                )
            )
        return companies

    @classmethod
    def key(cls, company: Company) -> str:
        """What makes two entries the same company: its site, else its name."""
        host = (
            urlsplit(
                company.website if "//" in company.website else "//" + company.website
            ).hostname
            or ""
        )
        return host.removeprefix("www.") or cls.ALNUM.sub("", company.name.lower())


class ContactFinder:
    """Finds who holds a role at a company from public search results.

    Only the text of the result is used, never the page behind it, and a person is named only if
    the result itself shows both the company and the role. The model picks, code checks.
    """

    MIN_NAME_PART = 3
    SNIPPET_CHARS = 100
    MIN_ROLE_WORD = 3
    SHORT_STEM = 6

    def __init__(self, ctx: JobContext) -> None:
        """Create it.

        Args:
            ctx: The task's context.
        """
        self._ctx = ctx
        self._filler = frozenset(ctx.settings.role_filler_words)
        self._history = ctx.services.leads

    def find(self, company: str, role: str) -> Contact | None:
        """The person at ``company`` with ``role``, or ``None``."""
        found = self.find_many(company, [role], 1)
        return found[0] if found else None

    def find_many(self, company: str, roles: list[str], limit: int) -> list[Contact]:
        """Up to ``limit`` people at ``company`` holding one of ``roles``, each shown by a hit."""
        ctx = self._ctx
        backend = ctx.services.backend
        roles = [r.strip() for r in roles if r and r.strip()][: ctx.settings.contact_roles]
        if backend is None or not roles:
            return []
        shown: dict[str, SearchHit] = {}
        for role in roles:
            ctx.check()
            # The first form finds profiles on the engines that answer a site: search; the next is
            # for when it finds none.
            for template in ctx.prompts.contact_queries:
                query = template.format(company=company, role=role)

                def search(query: str = query) -> list[SearchHit]:
                    try:
                        return backend.hits(query)
                    except WebError:  # nothing found is an answer, not a failure
                        return []

                profiles = [
                    self.tidy(hit)
                    for hit in ctx.isolated(query, search, []) or []
                    if self.profile_url(hit.url)
                ]
                for hit in profiles:
                    if self._history is None or not self._history.knows_person(hit.url):
                        shown.setdefault(self.profile_url(hit.url), hit)
                if profiles:
                    break
        listed = list(shown.values())[: ctx.settings.contacts_listed]
        if not listed:
            return []
        listing = "\n".join(f"[{i}] {h.title} | {h.snippet}" for i, h in enumerate(listed))
        answer = ctx.ask_json(
            ctx.prompts.pick_contacts.format(company=company, roles=", ".join(roles), limit=limit),
            listing,
            [],
        )
        picks = answer if isinstance(answer, list) else [answer] if isinstance(answer, dict) else []
        people: list[Contact] = []
        for pick in picks:
            if not isinstance(pick, dict):
                continue
            index, name = pick.get("result"), str(pick.get("name") or "").strip()
            if not isinstance(index, int) or not 0 <= index < len(listed) or not name:
                continue
            hit = listed[index]
            if not self.shows(hit, company, ", ".join(roles), name):
                continue
            url = self.profile_url(hit.url)
            if all(person.url != url for person in people):
                people.append(self.contact(hit, name, str(pick.get("title") or ""), company))
            if len(people) >= limit:
                break
        return people

    def contact(self, hit: SearchHit, name: str, title: str, company: str) -> Contact:
        """The person a result shows, with its proof kept."""
        return Contact(
            name,
            title.strip(),
            self.profile_url(hit.url),
            self.match(hit, company),
            f"{hit.title} | {hit.snippet}",
        )

    def division_of(self, person: Contact, company: str = "") -> str:
        """The team or division the profile's own text names, or empty.

        The model reads it; the answer counts only if it stands word for word in that text.
        """
        ctx = self._ctx
        answer = ctx.isolated(
            f"division of {person.name}",
            lambda: ctx.ask_json(ctx.prompts.division, person.evidence, {}),
            {},
        )
        division = str(answer.get("division") or "").strip() if isinstance(answer, dict) else ""
        low, firm = division.lower(), company.lower()
        if not division or low not in person.evidence.lower():
            return ""
        if firm and (low in firm or firm in low):  # the company's name is not a division
            return ""
        title = person.title.lower()
        if title and (low in title or title in low):  # their job title is not a team
            return ""
        return division

    def team_of(self, lead: Contact, company: str, region: str) -> list[Contact]:
        """Colleagues of ``lead`` at ``company``: the same team or function.

        Found through profile searches built from the division (or, if the profile names none,
        the telling words of the role). A colleague counts only if the result shows the company
        and the person's name is in the profile address, and a telling word of the lead's team
        or role stands in the colleague's own headline, so a person from another department is
        not taken for a teammate.
        """
        ctx = self._ctx
        backend, limit = ctx.services.backend, ctx.settings.team_members_per_lead
        focus_text = lead.division or lead.title
        focus = [w for w in self._words(focus_text) if len(w) >= self.MIN_ROLE_WORD]
        focus = [w for w in focus if w not in self._filler]
        company_words = set(self._words(company))
        focus = [w for w in focus if w not in company_words]
        if backend is None or not focus or limit <= 0:
            return []
        shown: dict[str, SearchHit] = {}
        for template in ctx.prompts.team_queries:
            query = template.format(
                company=company, focus=lead.division or " ".join(focus[:3]), region=region
            ).strip()

            def search(query: str = query) -> list[SearchHit]:
                try:
                    return backend.hits(query)
                except WebError:
                    return []

            for raw in ctx.isolated(query, search, []) or []:
                hit = self.tidy(raw)
                url = self.profile_url(hit.url)
                history = ctx.services.leads
                if url and url != lead.url and (history is None or not history.knows_person(url)):
                    shown.setdefault(url, hit)
            if shown:
                break
        listed = list(shown.values())[: ctx.settings.contacts_listed]
        if not listed:
            return []
        listing = "\n".join(f"[{i}] {h.title} | {h.snippet}" for i, h in enumerate(listed))
        team = f" ({lead.division})" if lead.division else ""
        answer = ctx.ask_json(
            ctx.prompts.pick_team.format(
                lead=lead.name, role=lead.title, company=company, team=team, limit=limit
            ),
            listing,
            [],
        )
        colleagues: list[Contact] = []
        for pick in answer if isinstance(answer, list) else []:
            if not isinstance(pick, dict):
                continue
            index, name = pick.get("result"), str(pick.get("name") or "").strip()
            if not isinstance(index, int) or not 0 <= index < len(listed) or not name:
                continue
            hit = listed[index]
            headline = {w for w in self._words(hit.title) if w not in company_words}
            same_area = any(self._has(headline, word) for word in focus)
            if not same_area or not self.shows(hit, company, "", name):
                continue
            person = self.contact(hit, name, str(pick.get("title") or ""), company)
            person.division, person.works_with = lead.division, lead.name
            if all(c.url != person.url for c in colleagues):
                colleagues.append(person)
            if len(colleagues) >= limit:
                break
        return colleagues

    def shows(self, hit: SearchHit, company: str, role: str, name: str) -> bool:
        """Whether the result itself shows this person, at this company, in this role.

        The company's name and a word of the role must stand in the result's text, and the
        person's name in the profile's address. The company's own words do not count towards
        the role: "Founder of Hahn Automation" is not a head of automation.
        """
        address = self._fold(hit.url)
        name_parts = [w for w in self._words(name) if len(w) >= self.MIN_NAME_PART]
        company_words = [w for w in self._words(company) if len(w) > 1][:2]
        # The person's own name is not evidence of the company ("Felix Baumann" is not Baumann
        # Automation), and a word of the snippet far from its start may be about anything else.
        said = [w for w in self._words(f"{hit.title} {hit.snippet}") if w not in name_parts]
        # The role is in the headline ("Name - Role - Company"): a snippet mentions whatever the
        # company does, which made a CISO a "head of automation".
        # LinkedIn snippets open with the headline, then a middle dot ("Head of X at Y \u00b7 ...").
        # Without that mark the snippet is free text about the company, not the person's role.
        first_line = (
            hit.snippet.split(" \u00b7 ")[0][: self.SNIPPET_CHARS]
            if " \u00b7 " in hit.snippet
            else ""
        )
        headline = {
            w
            for w in self._words(f"{hit.title} {first_line}")
            if w not in company_words and w not in name_parts
        }
        # Each role must be met as a whole: "CTO" or "head of automation" (both words), never one
        # word borrowed from another role of the list.
        matched = [self._role_met(headline, one) for one in role.split(",") if one.strip()]
        return (
            bool(company_words)
            and all(w in said for w in company_words)
            and (not matched or any(matched))
            and any(part in address for part in name_parts)
        )

    TITLE_END = re.compile(r"\s*\|\s*LinkedIn|\s*(?:\.\.\.|\u2026)", re.IGNORECASE)

    @classmethod
    def tidy(cls, hit: SearchHit) -> SearchHit:
        """The result with its own title only.

        Some engines glue the titles of the following results onto each one
        ("Anna Berg - CTO - Alpha | LinkedInJan Melter - ..."). The title ends where "| LinkedIn"
        or "..." begins.
        """
        found = cls.TITLE_END.search(hit.title)
        title = hit.title[: found.start()] if found else hit.title
        return SearchHit(title.strip()[:200], hit.url, hit.snippet)

    PROFILE = re.compile(r"^https?://(?:[\w-]+\.)*linkedin\.com/in/([^/?#\s]+)", re.IGNORECASE)

    @classmethod
    def profile_url(cls, url: str) -> str:
        """A LinkedIn profile's plain address (no country site, query or sub-page), or ``""``.

        A company page, a post or any other address is not a profile.
        """
        found = cls.PROFILE.match(url.strip())
        return f"https://www.linkedin.com/in/{found.group(1)}" if found else ""

    def match(self, hit: SearchHit, company: str) -> str:
        """How firmly the result ties the person to the company, in the prompts' words.

        ``strong``: the company is named in the profile's headline (title). Otherwise it is
        only in the snippet, and the person may have worked there once or be named in passing.
        """
        title_words = set(self._words(hit.title))
        words = [w for w in self._words(company) if len(w) > 1][:2]
        strong = bool(words) and all(w in title_words for w in words)
        prompts = self._ctx.prompts
        return prompts.match_strong if strong else prompts.match_check

    def _role_met(self, tokens: set[str], role: str) -> bool:
        """Whether every telling word of one role (not "head", "of") is among ``tokens``."""
        words = [w for w in self._words(role) if len(w) >= self.MIN_ROLE_WORD]
        distinct = [w for w in words if w not in self._filler] or words
        return bool(distinct) and all(self._has(tokens, w) for w in distinct)

    @classmethod
    def _has(cls, tokens: set[str], word: str) -> bool:
        """Whether ``word`` is one of ``tokens`` (long words also match by their first letters)."""
        if word in tokens:
            return True
        return len(word) >= cls.SHORT_STEM and any(
            t.startswith(word[: cls.SHORT_STEM]) for t in tokens
        )

    @staticmethod
    def _fold(text: str) -> str:
        """Lower case, without accents (Krüger -> kruger), for comparing."""
        plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
        return plain.lower()

    @classmethod
    def _words(cls, text: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", cls._fold(text))
