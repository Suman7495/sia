"""Finding companies on the web, and the person at a company with a given role."""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit

from tzara.jobs.core import JobContext, JobFailed
from tzara.tools.web import SearchBackend, SearchHit, WebError

logger = logging.getLogger(__name__)


@dataclass
class Company:
    """A company found on a page.

    Attributes:
        name: Its name, as the page writes it.
        website: Its address, if the page gives it.
        location: Where it is, if the page says.
        note: Why it fits, in the page's words.
        source: The page it was found on.
    """

    name: str
    website: str = ""
    location: str = ""
    note: str = ""
    source: str = ""


@dataclass
class Contact:
    """A person at a company, as a public search result shows them.

    Attributes:
        name: Their name.
        title: Their role.
        url: The result's address (a profile page).
    """

    name: str
    title: str
    url: str


class CompanyFinder:
    """Searches for pages that list companies of a kind, and reads the companies off them.

    Nothing here is made up by the model: a company counts only if its name stands in the text
    of a page that was read, and every row keeps the address of that page.
    """

    DEFAULT_QUERIES = ("{who} {region}", "list of {who} {region}", "top {who} {region}")
    ALNUM = re.compile(r"[^a-z0-9]+")
    SITE = re.compile(r"^(?:https?://)?[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?:/\S*)?$", re.IGNORECASE)

    def __init__(self, ctx: JobContext) -> None:
        """Create it.

        Args:
            ctx: The task's context.
        """
        self._ctx = ctx
        self._pages = 0
        self._skip = frozenset(ctx.services.skip_hosts)

    def find(self, who: str, region: str, want: int) -> list[Company]:
        """Find up to ``want`` companies matching ``who`` in ``region``.

        Raises:
            JobFailed: If the web is off or nothing was found.
        """
        ctx = self._ctx
        backend, reader = ctx.services.backend, ctx.services.reader
        if backend is None or reader is None:
            raise JobFailed(ctx.prompts.web_off)
        found: dict[str, Company] = {}
        for query_number, query in enumerate(self._queries(who, region), start=1):
            if len(found) >= want or query_number > ctx.settings.discovery_queries:
                break
            ctx.step(ctx.prompts.step_searching.format(query=query), 0.05 + 0.2 * query_number / 10)
            hits = ctx.isolated(f"search {query}", lambda q=query: self._search(backend, q), None)
            if hits:
                self._read(hits, who, region, found, want)
        if not found:
            raise JobFailed(ctx.prompts.nothing_found)
        return list(found.values())[:want]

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
                    who=who, region=region, count=ctx.settings.discovery_queries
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
            if len(found) >= want * 2 or self._pages >= ctx.settings.discovery_pages:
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
                    hit
                    for hit in ctx.isolated(query, search, []) or []
                    if "linkedin.com/in/" in hit.url
                ]
                for hit in profiles:
                    shown.setdefault(hit.url, hit)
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
            if all(person.url != hit.url for person in people):
                people.append(Contact(name, str(pick.get("title") or "").strip(), hit.url))
            if len(people) >= limit:
                break
        return people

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
        headline = {
            w for w in self._words(hit.title) if w not in company_words and w not in name_parts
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
