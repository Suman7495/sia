"""Whether a company's domain can receive mail: a DNS question, asked with the standard library."""

from __future__ import annotations

import logging
import os
import re
import secrets
import smtplib
import socket
import struct
import threading
import time
from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar, Protocol

logger = logging.getLogger(__name__)


class DomainState(Enum):
    """What can be done to check mailboxes at a domain."""

    PROBEABLE = "probeable"  # the server says no to addresses that do not exist: asking works
    CATCH_ALL = "catch_all"  # it says yes to anything: asking tells nothing
    BLOCKED = "blocked"  # it cannot be asked from here (port 25 closed, no answer)
    NO_MAIL = "no_mail"  # the domain takes no mail


class Verdict(Enum):
    """What a mail server said about one address."""

    EXISTS = "exists"
    MISSING = "missing"
    UNKNOWN = "unknown"  # a temporary answer (greylisting, rate limit) or a policy refusal


class MailboxChecker(Protocol):
    """Asks whether a mailbox exists, without sending any mail."""

    def domain_state(self, domain: str) -> DomainState:
        """Whether asking about ``domain``'s mailboxes can tell anything."""

    def check(self, address: str) -> Verdict:
        """Whether the mail server of ``address`` has that mailbox."""


class MailDomains:
    """Answers "does this domain have a mail server?" from DNS (MX records, else an address).

    An address on a domain with no mail server cannot be right, whatever pattern it follows.
    Whether the *mailbox* exists is not asked: that needs an SMTP conversation on port 25, which
    most home and office networks block and which mail servers answer unreliably.
    """

    MX: ClassVar[int] = 15
    ADDRESS: ClassVar[int] = 1
    NAME_ERROR: ClassVar[int] = 3
    FALLBACK_SERVERS: ClassVar[tuple[str, ...]] = ("1.1.1.1", "8.8.8.8")

    def __init__(self, timeout: float = 2.0, resolv_conf: Path = Path("/etc/resolv.conf")) -> None:
        """Create it.

        Args:
            timeout: Seconds to wait for each name server.
            resolv_conf: Where the system lists its name servers.
        """
        self._timeout = timeout
        self._servers = self._read_servers(resolv_conf)
        self._known: dict[str, bool | None] = {}
        self._lock = threading.Lock()

    def accepts_mail(self, domain: str) -> bool | None:
        """``True`` if ``domain`` receives mail, ``False`` if it does not, ``None`` if unknown."""
        domain = domain.strip().strip(".").lower()
        if not domain or "." not in domain:
            return False
        with self._lock:
            if domain in self._known:
                return self._known[domain]
        answer, null_mx = self._ask(domain, self.MX)
        if answer is True:
            result: bool | None = True
        elif answer is None:
            result = None
        elif null_mx:  # the domain says it takes no mail: its address does not matter
            result = False
        else:  # no MX record: a mail server may still be the domain's own address (RFC 5321)
            result = self._ask(domain, self.ADDRESS)[0]
        with self._lock:
            self._known[domain] = result
        return result

    def hosts(self, domain: str) -> list[str]:
        """The mail servers of ``domain``, the preferred first (its own name if it has no MX)."""
        domain = domain.strip().strip(".").lower()
        question = self.question(domain, self.MX)
        for server in self._servers:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.settimeout(self._timeout)
                    sock.sendto(question, (server, 53))
                    data, _ = sock.recvfrom(4096)
            except OSError:
                continue
            found = self.mx_hosts(data, question[:2])
            if found is not None:
                return found or [domain]
        return []

    @classmethod
    def mx_hosts(cls, data: bytes, ident: bytes) -> list[str] | None:
        """The MX hosts in a DNS answer, by preference; ``None`` if it is not a usable answer."""
        if len(data) < 12 or data[:2] != ident:
            return None
        flags, questions, answers = struct.unpack(">HHH", data[2:8])
        if flags & 0xF not in {0, cls.NAME_ERROR}:
            return None
        hosts: list[tuple[int, str]] = []
        try:
            position = 12
            for _ in range(questions):
                position = cls._skip_name(data, position) + 4
            for _ in range(answers):
                position = cls._skip_name(data, position)
                record, _, _, length = struct.unpack(">HHIH", data[position : position + 10])
                position += 10
                if record == cls.MX:
                    (preference,) = struct.unpack(">H", data[position : position + 2])
                    host = cls._read_name(data, position + 2)
                    if host:
                        hosts.append((preference, host))
                position += length
        except (struct.error, IndexError):
            return None
        return [host for _, host in sorted(hosts)]

    @classmethod
    def _read_name(cls, data: bytes, position: int) -> str:
        """A domain name from DNS data, following compression pointers."""
        labels: list[str] = []
        for _ in range(64):  # a pointer loop in hostile data ends here
            length = data[position]
            if length == 0:
                break
            if length & 0xC0 == 0xC0:
                position = ((length & 0x3F) << 8) | data[position + 1]
                continue
            labels.append(data[position + 1 : position + 1 + length].decode("ascii", "ignore"))
            position += length + 1
        return ".".join(labels)

    # -- DNS ----------------------------------------------------------------------------------

    def _ask(self, domain: str, kind: int) -> tuple[bool | None, bool]:
        """``(has records of kind, is a null MX)``; the first is ``None`` if nobody answered."""
        question = self.question(domain, kind)
        for server in self._servers:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.settimeout(self._timeout)
                    sock.sendto(question, (server, 53))
                    data, _ = sock.recvfrom(4096)
            except OSError:
                continue
            parsed = self.has_records(data, question[:2], kind)
            if parsed is not None:
                return parsed, kind == self.MX and not parsed and self.is_null_mx(data)
        return None, False

    @staticmethod
    def question(domain: str, kind: int) -> bytes:
        """A DNS query for ``kind`` records of ``domain``."""
        ident = os.urandom(2)
        labels = b"".join(
            bytes([len(part)]) + part for part in (p.encode("idna") for p in domain.split(".") if p)
        )
        return (
            ident
            + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00"
            + labels
            + b"\x00"
            + struct.pack(">HH", kind, 1)
        )

    @classmethod
    def has_records(cls, data: bytes, ident: bytes, kind: int) -> bool | None:
        """Whether a DNS answer holds a record of ``kind``; ``None`` if it is not a usable answer.

        A name that does not exist, or an MX whose host is "." (the domain says it takes no
        mail), is ``False``.
        """
        if len(data) < 12 or data[:2] != ident:
            return None
        flags, questions, answers = struct.unpack(">HHH", data[2:8])
        code = flags & 0xF
        if code == cls.NAME_ERROR:
            return False
        if code != 0:
            return None  # the server failed: another may know
        try:
            position = 12
            for _ in range(questions):
                position = cls._skip_name(data, position) + 4
            for _ in range(answers):
                position = cls._skip_name(data, position)
                record, _, _, length = struct.unpack(">HHIH", data[position : position + 10])
                position += 10
                if record == kind:
                    # An MX whose host is "." (a "null MX") says the domain takes no mail.
                    return not (
                        kind == cls.MX and data[position + 2 : position + length] == b"\x00"
                    )
                position += length
        except (struct.error, IndexError):
            return None
        return False

    @classmethod
    def is_null_mx(cls, data: bytes) -> bool:
        """Whether the answer is an MX whose only host is "." (the domain takes no mail)."""
        try:
            _, questions, answers = struct.unpack(">HHH", data[2:8])
            position = 12
            for _ in range(questions):
                position = cls._skip_name(data, position) + 4
            position = cls._skip_name(data, position)
            record, _, _, length = struct.unpack(">HHIH", data[position : position + 10])
            return (
                record == cls.MX
                and answers > 0
                and data[position + 12 : position + 10 + length] == b"\x00"
            )
        except (struct.error, IndexError):
            return False

    @staticmethod
    def _skip_name(data: bytes, position: int) -> int:
        while True:
            length = data[position]
            if length == 0:
                return position + 1
            if length & 0xC0 == 0xC0:  # a pointer ends the name
                return position + 2
            position += length + 1

    @classmethod
    def _read_servers(cls, path: Path) -> list[str]:
        try:
            lines = path.read_text().splitlines()
        except OSError:
            lines = []
        servers = [
            parts[1]
            for parts in (line.split() for line in lines)
            if len(parts) >= 2 and parts[0] == "nameserver" and "." in parts[1]
        ]
        return [*servers, *cls.FALLBACK_SERVERS][:4]


class SmtpChecker:
    """Asks a company's own mail server whether a mailbox exists: ``RCPT TO``, then stop.

    The conversation is the first half of sending a mail and ends before any is sent (no
    ``DATA``). A server that answers "yes" to a made-up address (a catch-all, which includes
    Microsoft 365) cannot be asked; a network that closes port 25 cannot ask at all. Both are
    reported, never read as an answer. Asking is slow and polite: one question at a time, a pause
    between them.
    """

    def __init__(
        self,
        domains: MailDomains,
        *,
        timeout: float = 8.0,
        pause: float = 1.0,
        sender: str = "",
        helo: str = "",
        missing: str = r"user unknown|no such user|does not exist|5\.1\.1",
        connect: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Create it.

        Args:
            domains: Gives the mail servers of a domain.
            timeout: Seconds to wait for a server.
            pause: Seconds between two questions.
            sender: The ``MAIL FROM`` address (empty: the null sender).
            helo: The name given to the server (empty: this computer's host name).
            missing: Words in a refusal that say the mailbox is not there.
            connect: Makes an SMTP connection (tests give a fake).
            sleep: Waits (tests give a no-op).
        """
        self._domains = domains
        self._timeout = timeout
        self._pause = pause
        self._sender = sender
        # gethostname is a system call; getfqdn asks DNS and stalled for a minute on some networks.
        self._helo = helo or socket.gethostname()
        self._missing = re.compile(missing, re.IGNORECASE)
        self._connect = connect or smtplib.SMTP
        self._sleep = sleep
        self._states: dict[str, DomainState] = {}
        self._lock = threading.Lock()
        self._silent_domains = 0

    def domain_state(self, domain: str) -> DomainState:
        """Ask about a made-up mailbox: a "yes" means the domain accepts everything."""
        domain = domain.lower()
        with self._lock:
            if domain in self._states:
                return self._states[domain]
        state = self._state(domain)
        with self._lock:
            self._states[domain] = state
        return state

    def check(self, address: str) -> Verdict:
        """Whether ``address`` exists, as its mail server answers."""
        answer = self._rcpt(address.rpartition("@")[2].lower(), address)
        if answer is None:
            return Verdict.UNKNOWN
        code, message = answer
        if code in {250, 251}:
            return Verdict.EXISTS
        if code in {550, 551, 553} and self._missing.search(message):
            return Verdict.MISSING
        return Verdict.UNKNOWN

    # -- the conversation ---------------------------------------------------------------------

    def _state(self, domain: str) -> DomainState:
        if self._domains.accepts_mail(domain) is False:
            return DomainState.NO_MAIL
        if self._silent_domains >= 3:  # three servers in a row never answered: the port is shut
            return DomainState.BLOCKED
        made_up = f"sia-{secrets.token_hex(6)}@{domain}"
        answer = self._rcpt(domain, made_up)
        if answer is None:
            with self._lock:
                self._silent_domains += 1
            return DomainState.BLOCKED
        with self._lock:
            self._silent_domains = 0
        code, _ = answer
        if code in {250, 251}:
            return DomainState.CATCH_ALL
        return DomainState.PROBEABLE if code >= 400 else DomainState.BLOCKED

    def _rcpt(self, domain: str, address: str) -> tuple[int, str] | None:
        """``(code, message)`` of the server's answer to ``RCPT TO``; ``None`` if none came."""
        self._sleep(self._pause)
        for host in self._domains.hosts(domain)[:2]:
            try:
                server = self._connect(timeout=self._timeout, local_hostname=self._helo)
                try:
                    server.connect(host, 25)
                    server.ehlo_or_helo_if_needed()
                    code, message = server.mail(self._sender)
                    if code >= 400:
                        return code, message.decode("utf-8", errors="replace")
                    code, message = server.rcpt(address)
                    return code, message.decode("utf-8", errors="replace")
                finally:
                    try:
                        server.quit()
                    except (smtplib.SMTPException, OSError):
                        server.close()
            except (smtplib.SMTPException, OSError, UnicodeError) as error:
                logger.info("mail server %s did not answer: %s", host, type(error).__name__)
        return None
