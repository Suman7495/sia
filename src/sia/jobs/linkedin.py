"""Sending LinkedIn connection requests, slowly, from the user's own signed-in Chrome.

There is no official way to send connection requests, so the page is driven the way a person
would: open the profile, press Connect, add the note, press Send. That is against LinkedIn's
terms and a restricted account is a real risk, which is why the pace, the daily cap and the
hours are settings that default to slow, why the user says yes to the whole list first, and why
the task stops at the first sign of trouble (sign-in wall, weekly limit).

Not verified against a live LinkedIn: LinkedIn changes its pages. A step that does not find
what it expects says so and the person is left alone, never guessed at.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Protocol

from sia.config import LinkedInSettings

logger = logging.getLogger(__name__)


class Outcome(Enum):
    """What happened to one request."""

    SENT = "sent"
    SENT_NO_NOTE = "sent without a note"
    ALREADY = "already connected or pending"
    NO_BUTTON = "no connect button"
    FAILED = "failed"
    DRY = "ready"


@dataclass(frozen=True)
class SendResult:
    """The result for one profile.

    Attributes:
        outcome: What happened.
        detail: Why, in a few words, when it did not work.
    """

    outcome: Outcome
    detail: str = ""


class LinkedInStopped(Exception):
    """Sending cannot go on at all (not the person, the situation).

    Attributes:
        reason: ``not_mac``, ``chrome_closed``, ``js_off``, ``logged_out`` or ``limit``.
    """

    def __init__(self, reason: str) -> None:
        """Create it.

        Args:
            reason: Why sending cannot go on.
        """
        super().__init__(reason)
        self.reason = reason


class LinkedInSender(Protocol):
    """Sends a connection request to one profile."""

    def check(self) -> None:
        """Raise :class:`LinkedInStopped` if requests cannot be sent now."""

    def send(
        self, profile: str, note: str, dry_run: bool, wait: Callable[[float], None]
    ) -> SendResult:
        """Open ``profile`` and ask to connect with ``note`` (or only look, if ``dry_run``).

        ``wait`` pauses (and raises when the task is stopped). Raises :class:`LinkedInStopped`.
        """

    def close(self) -> None:
        """Close what was opened."""


class LinkedInLog:
    """Which profiles were already asked, and when, so a second run never asks twice."""

    def __init__(self, path: Path | None) -> None:
        """Create it.

        Args:
            path: The file (``0600``); ``None`` keeps it in memory only.
        """
        self._path = path
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, str]] = {}
        if path is not None and path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                self._entries = {str(k): dict(v) for k, v in loaded.items()}
            except (OSError, ValueError, AttributeError, TypeError):
                logger.warning("the LinkedIn log could not be read", exc_info=True)

    @staticmethod
    def key(profile: str) -> str:
        """A profile's address in one plain form."""
        return re.sub(r"^https?://(?:www\.)?", "", profile.strip().lower()).rstrip("/")

    def asked(self, profile: str) -> bool:
        """Whether a request to this profile was sent (or was already there) before."""
        with self._lock:
            entry = self._entries.get(self.key(profile))
            return entry is not None and entry.get("result") in {
                Outcome.SENT.value, Outcome.SENT_NO_NOTE.value, Outcome.ALREADY.value,
            }  # fmt: skip

    def sent_on(self, day: str) -> int:
        """How many requests were sent on ``day`` (``YYYY-MM-DD``)."""
        with self._lock:
            return sum(
                1
                for entry in self._entries.values()
                if entry.get("at", "").startswith(day)
                and entry.get("result") in {Outcome.SENT.value, Outcome.SENT_NO_NOTE.value}
            )

    def record(self, profile: str, outcome: Outcome, at: datetime) -> None:
        """Remember what happened to a profile."""
        with self._lock:
            self._entries[self.key(profile)] = {
                "at": at.isoformat(timespec="seconds"),
                "result": outcome.value,
            }
            self._save()

    def _save(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._path.with_suffix(".tmp")
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(self._entries, handle)
            temporary.replace(self._path)
        except OSError:
            logger.warning("the LinkedIn log could not be saved", exc_info=True)


class ChromeLinkedIn:
    """Drives Google Chrome on a Mac through AppleScript and JavaScript on the page.

    Needs Chrome open and signed in to LinkedIn, with View > Developer > Allow JavaScript from
    Apple Events turned on. One tab is opened for the work and closed at the end.
    """

    PAGE = r"""
const CFG = %(config)s, MODE = %(mode)s, ARG = %(arg)s;
const words = (list) => new RegExp('(?:^|[^\\p{L}])(?:' + list.join('|') + ')(?:$|[^\\p{L}])', 'iu');
const text = (e) => ((e.innerText || e.textContent || '') + '').trim();
const aria = (e) => (e.getAttribute('aria-label') || '').trim();
const isWord = (e, list) => {
  const t = text(e).split('\n')[0].trim();
  return list.some((w) => t.toLowerCase() === w.toLowerCase()) || (
    aria(e) && words(list).test(aria(e)) && !/disconnect|remove|connections?\b/i.test(aria(e)));
};
const all = (root, sel) => [...(root || document).querySelectorAll(sel)];
const buttons = (root) => all(root, 'button,a[role=button],[role=button],a,[role=menuitem],li[role=menuitem]');
const done = (s, extra) => JSON.stringify(Object.assign({s}, extra || {}));
const dialog = () => document.querySelector('[role=dialog],[role=alertdialog],.artdeco-modal');
const settle = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const path = location.pathname;
  if (CFG.login_paths.some((p) => path.indexOf(p) >= 0)) return done('logged_out');
  const body = document.body ? document.body.innerText : '';
  if (new RegExp(CFG.limit_pattern, 'i').test(body)) return done('limit');
  if (MODE === 'ready') return done(document.readyState === 'complete' && document.querySelector('main') ? 'ready' : 'loading');
  if (MODE === 'inspect' || MODE === 'look') {
    const main = document.querySelector('main') || document;
    const found = buttons(main);
    if (found.some((b) => isWord(b, CFG.pending_words))) return done('already');
    const connect = found.find((b) => isWord(b, CFG.connect_words) && b.offsetParent !== null);
    const message = found.some((b) => /^(message|nachricht|envoyer un message|enviar mensaje)$/i.test(text(b).split('\n')[0].trim()));
    if (connect) {
      if (MODE === 'look') return done('ready');
      connect.click();
      return done('clicked');
    }
    const more = found.find((b) => isWord(b, CFG.more_words) && /more|mehr|plus|más|action/i.test(aria(b) + text(b)) && b.offsetParent !== null);
    if (more && MODE === 'inspect') { more.click(); return done('more', {message}); }
    return done('no_button', {message, buttons: found.length});
  }
  if (MODE === 'menu') {
    const item = buttons(document).find((b) => isWord(b, CFG.connect_words) && b.closest('[role=menu],.artdeco-dropdown__content,.artdeco-dropdown__content-inner'));
    if (item) { item.click(); return done('clicked'); }
    return done('no_button');
  }
  const box = dialog();
  if (MODE === 'dialog') return done(box ? 'dialog' : 'no_dialog');
  if (!box) return done('no_dialog');
  if (all(box, 'input[type=email],input[name=email]').length) return done('email_required');
  if (MODE === 'add_note') {
    const add = buttons(box).find((b) => isWord(b, CFG.add_note_words));
    if (!add) return done('no_note_button');
    add.click();
    return done('note_opened');
  }
  if (MODE === 'fill') {
    const area = box.querySelector('textarea');
    if (!area) return done('no_textarea');
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(area, ARG);
    area.dispatchEvent(new Event('input', {bubbles: true}));
    area.dispatchEvent(new Event('change', {bubbles: true}));
    return done(area.value === ARG ? 'filled' : 'not_filled');
  }
  if (MODE === 'send') {
    const withoutNote = buttons(box).find((b) => isWord(b, CFG.send_without_note_words));
    const plain = buttons(box).find((b) => text(b).toLowerCase() === 'send' || isWord(b, CFG.send_words));
    const button = ARG ? plain : (withoutNote || plain);
    if (!button || button.disabled) return done('no_send');
    button.click();
    return done('clicked');
  }
  return done('unknown_mode');
})()
"""  # noqa: E501

    def __init__(
        self,
        settings: LinkedInSettings,
        run: Callable[[list[str]], str] | None = None,
        platform: str = sys.platform,
    ) -> None:
        """Create it.

        Args:
            settings: Pace, hours and the words of LinkedIn's buttons.
            run: Runs ``osascript`` with arguments and returns what it printed (tests give a
                fake).
            platform: ``sys.platform``; only ``darwin`` works.
        """
        self._settings = settings
        self._run = run or self._osascript
        self._platform = platform
        self._tab: tuple[int, int] | None = None

    # -- the protocol -------------------------------------------------------------------------

    def check(self) -> None:
        """Raise :class:`LinkedInStopped` unless Chrome is open and may be scripted."""
        if self._platform != "darwin":
            raise LinkedInStopped("not_mac")
        running = self._script(
            [
                'tell application "System Events" to return (name of processes) '
                'contains "Google Chrome"'
            ]
        )
        if running.strip().lower() != "true":
            raise LinkedInStopped("chrome_closed")

    def send(
        self, profile: str, note: str, dry_run: bool, wait: Callable[[float], None]
    ) -> SendResult:
        """Ask ``profile`` to connect; see :class:`LinkedInSender`."""
        self._open(profile, wait)
        first = self._page("look" if dry_run else "inspect")
        status = first.get("s")
        if status == "already":
            return SendResult(Outcome.ALREADY)
        if status == "ready":
            return SendResult(Outcome.DRY)
        if status == "more":
            wait(1.0)
            status = self._page("menu").get("s")
            if status != "clicked":
                return self._without_button(first)
        elif status == "no_button":
            return self._without_button(first)
        elif status != "clicked":
            return SendResult(Outcome.FAILED, f"the page said {status}")
        wait(1.5)
        return self._finish(profile, note, wait)

    def close(self) -> None:
        """Close the tab that was opened."""
        if self._tab is not None:
            window, tab = self._tab
            with contextlib.suppress(LinkedInStopped):
                self._script(
                    [
                        'tell application "Google Chrome"',
                        f"close tab id {tab} of window id {window}",
                        "end tell",
                    ]
                )
            self._tab = None

    # -- steps --------------------------------------------------------------------------------

    def _finish(self, profile: str, note: str, wait: Callable[[float], None]) -> SendResult:
        """What happens after Connect was pressed: the dialog, the note, Send, and the proof."""
        status = self._page("dialog").get("s")
        used_note = False
        if status == "dialog":
            if note and self._page("add_note").get("s") == "note_opened":
                wait(1.0)
                used_note = self._page("fill", note).get("s") == "filled"
            if note and not used_note and not self._settings.send_without_note:
                return SendResult(Outcome.FAILED, "a note could not be added")
            sent = self._page("send", used_note)
            if sent.get("s") == "email_required":
                return SendResult(Outcome.FAILED, "LinkedIn asks for the person's e-mail address")
            if sent.get("s") != "clicked":
                return SendResult(Outcome.FAILED, "the Send button was not found")
        elif status == "email_required":
            return SendResult(Outcome.FAILED, "LinkedIn asks for the person's e-mail address")
        wait(self._settings.settle_seconds)
        proof = self._page("look")
        if proof.get("s") == "limit":
            raise LinkedInStopped("limit")
        if self._page("inspect").get("s") != "already":
            return SendResult(
                Outcome.FAILED, "the request could not be confirmed (not shown as pending)"
            )
        return SendResult(Outcome.SENT if used_note or not note else Outcome.SENT_NO_NOTE)

    @staticmethod
    def _without_button(found: dict[str, object]) -> SendResult:
        if found.get("message"):  # a Message button and no Connect: most likely connected already
            return SendResult(Outcome.ALREADY)
        return SendResult(Outcome.NO_BUTTON, f"{found.get('buttons', 0)} buttons seen")

    def _open(self, profile: str, wait: Callable[[float], None]) -> None:
        """Load ``profile`` in the work tab and wait for it to be ready."""
        if self._tab is None:
            made = self._script(
                [
                    "on run argv",
                    'tell application "Google Chrome"',
                    "if (count of windows) is 0 then make new window",
                    "tell front window",
                    "set t to make new tab at end of tabs with properties {URL:item 1 of argv}",
                    'return ((id of it) as text) & "," & ((id of t) as text)',
                    "end tell",
                    "end tell",
                    "end run",
                ],
                profile,
            )
            try:
                window, tab = (int(part) for part in made.strip().split(","))
            except ValueError as error:
                raise LinkedInStopped("chrome_closed") from error
            self._tab = (window, tab)
        else:
            window, tab = self._tab
            self._script(
                [
                    "on run argv",
                    'tell application "Google Chrome"',
                    f"set URL of tab id {tab} of window id {window} to item 1 of argv",
                    "end tell",
                    "end run",
                ],
                profile,
            )
        for _ in range(20):
            wait(1.0)
            if self._page("ready").get("s") in {"ready", "logged_out", "limit"}:
                break
        wait(self._settings.settle_seconds)
        state = self._page("ready").get("s")
        if state == "logged_out":
            raise LinkedInStopped("logged_out")
        if state == "limit":
            raise LinkedInStopped("limit")

    def _page(self, mode: str, argument: str | bool = "") -> dict[str, object]:
        """Run one step of the page script; its answer as a dict (``s`` is the status)."""
        if self._tab is None:
            raise LinkedInStopped("chrome_closed")
        window, tab = self._tab
        settings = self._settings
        config = {
            "connect_words": list(settings.connect_words),
            "pending_words": list(settings.pending_words),
            "more_words": list(settings.more_words),
            "add_note_words": list(settings.add_note_words),
            "send_words": list(settings.send_words),
            "send_without_note_words": list(settings.send_without_note_words),
            "limit_pattern": settings.limit_pattern,
            "login_paths": list(settings.login_paths),
        }
        code = self.PAGE % {
            "config": json.dumps(config),
            "mode": json.dumps(mode),
            "arg": json.dumps(argument),
        }
        answer = self._script(
            [
                "on run argv",
                'tell application "Google Chrome"',
                f"tell tab id {tab} of window id {window}",
                "return execute javascript (item 1 of argv)",
                "end tell",
                "end tell",
                "end run",
            ],
            code,
        )
        try:
            parsed = json.loads(answer.strip() or "{}")
        except ValueError:
            return {"s": "unreadable"}
        return parsed if isinstance(parsed, dict) else {"s": "unreadable"}

    # -- osascript ----------------------------------------------------------------------------

    def _script(self, lines: list[str], *arguments: str) -> str:
        command = ["osascript"]
        for line in lines:
            command += ["-e", line]
        return self._run([*command, *arguments])

    @staticmethod
    def _osascript(command: list[str]) -> str:
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=45, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise LinkedInStopped("chrome_closed") from error
        if done.returncode != 0:
            message = done.stderr.lower()
            logger.info("osascript failed: %s", done.stderr.strip()[:200])
            if "javascript through applescript is turned off" in message:
                raise LinkedInStopped("js_off")
            raise LinkedInStopped("chrome_closed")
        return done.stdout
