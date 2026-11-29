"""E-mail addresses of a company's people: the ones its own site shows, and honest guesses."""

from __future__ import annotations

import html
import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

from sia.jobs.core import JobContext
from sia.jobs.mailcheck import DomainState, Verdict
from sia.tools.web import WebError

logger = logging.getLogger(__name__)


@dataclass
class SiteEmails:
    """What a company's own pages show.

    Attributes:
        domain: The company's site.
        personal: Addresses of people, each with the page it was seen on.
        generic: Addresses of a team (``info@``), each with its page.
        phones: Telephone numbers the pages show (a switchboard, not a person), each with its page.
        about: The start of the home page's text, to judge what the company does.
    """

    domain: str
    personal: list[tuple[str, str]] = field(default_factory=list)
    generic: list[tuple[str, str]] = field(default_factory=list)
    phones: list[tuple[str, str]] = field(default_factory=list)
    about: str = ""


class EmailFinder:
    """Finds addresses for people at a company, and says how sure it is.

    Only what is written on the company's own site counts as found. If the site shows how its
    people's addresses are built (``anna.berg@``), an address for another person is **inferred**
    and labelled so: a guess is never presented as verified.
    """

    EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
    AT = re.compile(r"\s*[\[({]\s*(?:at|@)\s*[\])}]\s*|\s+\(at\)\s+", re.IGNORECASE)
    DOT = re.compile(r"\s*[\[({]\s*(?:dot|punkt)\s*[\])}]\s*", re.IGNORECASE)
    HREF = re.compile(r"href=[\"']([^\"']+)[\"']", re.IGNORECASE)
    TEL_LINK = re.compile(r"href=[\"']tel:([^\"']+)[\"']", re.IGNORECASE)
    TEL_LABEL = re.compile(
        r"(?:tel(?:efon|ephone)?|phone|fon|mobil(?:e)?|call us)\b\.?\s*[:.]?\s*"
        r"(\+?\(?\d[\d\s().\/\u2011-]{5,22}\d)",
        re.IGNORECASE,
    )
    CLOAKED = re.compile(r"(?:data-cfemail=\"|email-protection#)([0-9a-fA-F]{6,})")
    PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
        ("first.last", re.compile(r"([a-z]{2,})\.([a-z]{2,})")),
        ("f.last", re.compile(r"([a-z])\.([a-z]{2,})")),
        ("first_last", re.compile(r"([a-z]{2,})_([a-z]{2,})")),
        ("first-last", re.compile(r"([a-z]{2,})-([a-z]{2,})")),
    )
    GERMAN = str.maketrans(
        {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "ae", "Ö": "oe", "Ü": "ue"}
    )
    TITLES = frozenset(
        {"dr", "prof", "dipl", "ing", "mba", "msc", "phd", "mr", "mrs", "ms", "herr", "frau"}
    )

    def __init__(self, ctx: JobContext) -> None:
        """Create it.

        Args:
            ctx: The task's context.
        """
        self._ctx = ctx
        self._generic = frozenset(ctx.settings.generic_emails)
        self._directories = frozenset(ctx.settings.directory_hosts) | ctx.services.skip_hosts
        self._cache: dict[str, SiteEmails] = {}

    # -- the company's site ------------------------------------------------------------------

    @staticmethod
    def domain_of(website: str) -> str:
        """The host of an address or a bare domain, without ``www.``; empty if it has none."""
        text = website.strip()
        host = urlsplit(text if "//" in text else "//" + text).hostname or ""
        return host.removeprefix("www.").lower() if "." in host else ""

    def find_domain(self, company: str, website: str) -> str:
        """The company's own site: the one given, or the first search result that is theirs."""
        known = self.domain_of(website)
        if known:
            return known
        backend = self._ctx.services.backend
        if backend is None:
            return ""
        first = next((w for w in self._words(company) if len(w) > 1), "")
        for template in self._ctx.prompts.site_queries:
            self._ctx.check()
            try:
                hits = backend.hits(template.format(company=company))
            except WebError:  # engines fail now and then: the next wording may answer
                continue
            for hit in hits:
                host = self.domain_of(hit.url)
                if not host or any(host == d or host.endswith("." + d) for d in self._directories):
                    continue
                if first and first in self._fold(f"{host} {hit.title}"):
                    return host
        return ""

    def site_emails(self, domain: str) -> SiteEmails:
        """The addresses the company's own pages show (the same site only, a few pages).

        The home page is read first (with ``www.`` if the bare name does not answer); the
        contact, imprint and team pages it links to come next, then the usual addresses of such
        pages.
        """
        if domain in self._cache:
            return self._cache[domain]
        found = SiteEmails(domain)
        reader = self._ctx.services.reader
        if reader is None:
            return found
        seen: set[str] = set()
        home, home_url = "", ""
        for host in (domain, f"www.{domain}"):
            self._ctx.check()
            try:
                home_url = f"https://{host}/"
                home = self._page_text(reader, home_url)
                break
            except WebError:
                continue
        if not home:
            self._cache[domain] = found
            return found
        found.about = self.page_words(home)[: self._ctx.settings.about_chars]
        base = urlsplit(home_url).hostname or domain
        urls = [home_url, *self._links(home, home_url, domain)]
        urls += [f"https://{base}/{path}" for path in self._ctx.settings.email_paths if path]
        texts = {home_url: home}
        for url in list(dict.fromkeys(urls))[: self._ctx.settings.email_pages]:
            self._ctx.check()
            try:
                text = texts.get(url) or self._page_text(reader, url)
            except WebError:
                continue
            for number in self.phones(text):
                if all(number != seen_number for seen_number, _ in found.phones):
                    found.phones.append((number, url))
            for address in self.addresses(text, domain):
                if address not in seen:
                    seen.add(address)
                    (found.generic if self.is_generic(address) else found.personal).append(
                        (address, url)
                    )
        self._cache[domain] = found
        return found

    @staticmethod
    def page_words(markup: str) -> str:
        """The readable words of a page's HTML: no scripts, styles or tags, one line."""
        text = re.sub(r"(?is)<(script|style|noscript|svg)\b.*?</\1>", " ", markup)
        text = re.sub(r"(?s)<!--.*?-->|<[^>]+>", " ", text)
        return " ".join(html.unescape(text).split())

    def _links(self, markup: str, page: str, domain: str) -> list[str]:
        """Addresses of the same site that the page links to and that look like contact pages."""
        words = [w for w in self._ctx.settings.email_paths if w]
        found: dict[int, list[str]] = {}
        for href in self.HREF.findall(markup):
            if href.lower().startswith(("mailto:", "tel:", "javascript:", "#")):
                continue
            url = urldefrag(urljoin(page, href.strip()))[0]
            host = urlsplit(url).hostname or ""
            if not (host == domain or host.endswith("." + domain)):
                continue
            path = urlsplit(url).path.lower()
            for rank, word in enumerate(words):
                if word in path:
                    found.setdefault(rank, []).append(url)
                    break
        return [url for rank in sorted(found) for url in found[rank]]

    @classmethod
    def _page_text(cls, reader: object, url: str) -> str:
        """A page as text where addresses show: its HTML if the reader can give it, else its text.

        The readable text of a page leaves out headers and footers, which is where companies
        put their address; the HTML has it (also in ``mailto:`` links).
        """
        raw = getattr(reader, "_fetch", None)  # PageReader: guarded, size-limited download
        if callable(raw):
            body, _, encoding = raw(url)
            return cls.uncloaked(html.unescape(body.decode(encoding, errors="replace")))
        fetch = getattr(reader, "fetch")  # noqa: B009
        return str(fetch(url).text)

    TYPO3 = re.compile(r"UnCryptMailto\(\s*['\"]([^'\"]+)['\"]")
    TYPO3_RANGES: tuple[tuple[int, int], ...] = ((0x2B, 0x3A), (0x40, 0x5A), (0x61, 0x7A))

    @classmethod
    def typo3_decoded(cls, encoded: str, offset: int = -2) -> str:
        """An address hidden by TYPO3's spam protection (``linkTo_UnCryptMailto('kygjrm6...')``).

        A common way German company sites hide their addresses: each character is moved a
        step within its group of the ASCII table.
        """
        out = []
        for char in encoded:
            code = ord(char)
            for low, high in cls.TYPO3_RANGES:
                if low <= code <= high:
                    code += offset
                    if code > high:
                        code = low + code - high - 1
                    elif code < low:
                        code = high - (low - code - 1)
                    break
            out.append(chr(code))
        return "".join(out)

    @classmethod
    def uncloaked(cls, markup: str) -> str:
        """``markup`` with hidden addresses (Cloudflare ``data-cfemail``, TYPO3) written out."""
        markup = cls.TYPO3.sub(lambda found: f" {cls.typo3_decoded(found.group(1))} ", markup)

        def decode(match: re.Match[str]) -> str:
            data = bytes.fromhex(match.group(1))
            return (
                " " + bytes(b ^ data[0] for b in data[1:]).decode("utf-8", errors="replace") + " "
            )

        try:
            return cls.CLOAKED.sub(decode, markup)
        except ValueError:
            return markup

    @classmethod
    def addresses(cls, text: str, domain: str) -> list[str]:
        """The addresses in ``text`` that belong to ``domain`` (also ``name [at] domain``)."""
        plain = cls.DOT.sub(".", cls.AT.sub("@", text))
        found = []
        for match in cls.EMAIL.findall(plain):
            address = match.lower().strip(".")
            host = address.rpartition("@")[2]
            if (host == domain or host.endswith("." + domain)) and address not in found:
                found.append(address)
        return found

    @classmethod
    def phones(cls, text: str) -> list[str]:
        """The telephone numbers in ``text``: ``tel:`` links, then numbers after "Tel" or "Phone".

        Only a number with 7 to 15 digits counts, so a date, a postcode or a year range is not
        taken for one. Spaces and punctuation are tidied into one spacing.
        """
        found: list[str] = []
        for raw in [*cls.TEL_LINK.findall(text), *cls.TEL_LABEL.findall(text)]:
            number = " ".join(re.sub(r"[^\d+() ]", " ", unquote(raw)).split())
            digits = re.sub(r"\D", "", number)
            if 7 <= len(digits) <= 15 and number not in found:
                found.append(number)
        return found

    def is_generic(self, address: str) -> bool:
        """Whether the address belongs to a team (``info@``), not to a person."""
        local = address.partition("@")[0]
        return local in self._generic or any(
            part in self._generic for part in re.split(r"[._-]", local)
        )

    # -- a person's address ------------------------------------------------------------------

    def for_person(self, site: SiteEmails | None, name: str) -> tuple[str, str]:
        """``(address, how we know)`` for a person, or ``("", "")``.

        The address is *found* if their own site shows it, *inferred* if the site shows how
        its people's addresses are built; otherwise nothing is made up.
        """
        parts = self._name_parts(name)
        if site is None or not site.domain or parts is None:
            return "", ""
        first, last = parts
        candidates = {self._render(p, first, last) for p, _ in self.PATTERNS}
        for address, page in site.personal:
            if address.partition("@")[0] in candidates:
                return address, self._ctx.prompts.email_found.format(page=page)
        pattern, example = self._pattern(site)
        if pattern:
            return (
                f"{self._render(pattern, first, last)}@{site.domain}",
                self._ctx.prompts.email_inferred.format(pattern=pattern, example=example),
            )
        return "", ""

    def discover(
        self, site: SiteEmails | None, domain: str, name: str, wait: Callable[[float], None]
    ) -> tuple[str, str, str]:
        """``(address, how we know, check)`` for a person: seen, tested, or an honest guess.

        1. An address on the company's own site, or one built like the site's own addresses.
        2. Otherwise the usual patterns are built one by one and the company's mail server is
           asked whether each mailbox exists (no mail is sent). The first that exists is the
           company's pattern: it is remembered and the next person starts with it.
        3. A server that says yes to anything, or cannot be asked from here, cannot confirm:
           the most common pattern is offered as a guess and labelled so.
        If every pattern is refused there is no address: nothing is made up.
        """
        prompts = self._ctx.prompts
        address, how = self.for_person(site, name)
        if address:
            return self.check(address, how)
        parts = self._name_parts(name)
        if not domain or parts is None:
            return "", "", ""
        first, last = parts
        book, checker = self._ctx.services.patterns, self._ctx.services.mailbox
        known = book.pattern_of(domain) if book is not None else ""
        order = list(dict.fromkeys([known, *self._ctx.settings.email_patterns]))
        order = [p for p in order if p]
        guess = f"{self._render(order[0], first, last)}@{domain}"
        guessed = prompts.email_guess.format(pattern=order[0])
        if checker is None:
            return self.check(guess, guessed)
        state = checker.domain_state(domain)
        if state is DomainState.NO_MAIL:
            return "", "", ""
        if state is not DomainState.PROBEABLE:
            kept = self.check(guess, guessed)
            if not kept[0]:
                return kept
            label = (
                prompts.email_check_catch_all
                if state is DomainState.CATCH_ALL
                else prompts.email_check_blocked
            )
            return kept[0], kept[1], label
        for pattern in order[: self._ctx.settings.email_max_probes]:
            self._ctx.check()
            candidate = f"{self._render(pattern, first, last)}@{domain}"
            verdict = checker.check(candidate)
            if verdict is Verdict.EXISTS:
                if book is not None and pattern != known:
                    book.learn(domain, pattern)
                text = prompts.email_known_pattern if pattern == known else prompts.email_verified
                return candidate, text.format(pattern=pattern), prompts.email_check_verified
            if verdict is Verdict.UNKNOWN:  # greylisted or rate-limited: stop asking, say so
                kept = self.check(candidate, prompts.email_guess.format(pattern=pattern))
                return kept[0], kept[1], prompts.email_check_blocked if kept[0] else ""
        return "", "", ""

    def check(self, address: str, how: str) -> tuple[str, str, str]:
        """``(address, how, check)``: the address kept, how we know it, what DNS says of its domain.

        A guessed address on a domain that takes no mail cannot be right and is dropped; one seen
        on the company's own site is kept, with the warning. Whether the mailbox itself exists is
        not known (see ``MailDomains``).
        """
        prompts = self._ctx.prompts
        if not address:
            return "", "", ""
        mail = self._ctx.services.mail_domains
        accepts = mail.accepts_mail(address.rpartition("@")[2]) if mail is not None else None
        if accepts is False:
            if not how.startswith(prompts.email_found.split("{")[0]):
                return "", "", ""
            return address, how, prompts.email_check_none
        label = prompts.email_check_ok if accepts else prompts.email_check_unknown
        return address, how, label

    def _pattern(self, site: SiteEmails) -> tuple[str, str]:
        """How the site's personal addresses are built, and one example; empty if unclear.

        Several ways seen with the same count is unclear: nothing is inferred then.
        """
        seen: dict[str, list[str]] = {}
        for address, _ in site.personal:
            local = address.partition("@")[0]
            for name, pattern in self.PATTERNS:
                if pattern.fullmatch(local):
                    seen.setdefault(name, []).append(address)
                    break
        ranked = sorted(seen.items(), key=lambda item: len(item[1]), reverse=True)
        if not ranked or (len(ranked) > 1 and len(ranked[1][1]) == len(ranked[0][1])):
            return "", ""
        return ranked[0][0], ranked[0][1][0]

    @staticmethod
    def _render(pattern: str, first: str, last: str) -> str:
        return {
            "first.last": f"{first}.{last}",
            "f.last": f"{first[0]}.{last}",
            "first_last": f"{first}_{last}",
            "first-last": f"{first}-{last}",
            "firstlast": f"{first}{last}",
            "flast": f"{first[0]}{last}",
            "first": first,
            "last": last,
            "last.first": f"{last}.{first}",
        }[pattern]

    @classmethod
    def _name_parts(cls, name: str) -> tuple[str, str] | None:
        """First and last name as they appear in an address, or ``None`` if there is no pair."""
        words = [
            w
            for w in re.findall(r"[^\W\d_]+", name.translate(cls.GERMAN))
            if w.lower().strip(".") not in cls.TITLES
        ]
        words = [cls._fold(w) for w in words]
        words = [w for w in words if w]
        return (words[0], words[-1]) if len(words) >= 2 and len(words[0]) > 1 else None

    @staticmethod
    def _fold(text: str) -> str:
        plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
        return plain.lower()

    @classmethod
    def _words(cls, text: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", cls._fold(text))
