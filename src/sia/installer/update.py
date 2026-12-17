"""``sia update``: install the newest release in a way that cannot leave Sia broken.

The order is the whole point:

1. **Authenticate.** The release's manifest must be signed by the pinned certificate and be newer
   than what is installed. Every file is downloaded only if the manifest lists it and is checked
   against it. Nothing downloaded has been run so far.
2. **Prepare, touching nothing installed.** The app is unpacked beside the old one and checked
   (sealed, signed by the pinned identity, the right version). The Python package is installed
   into a throw-away environment and imported there.
3. **Swap, with a way back.** The server stops, the app is renamed aside and the new one put in
   its place, the package is installed, the server starts and **must report the new version**.
4. **Roll back** if any of step 3 fails: the old app returns, the previous package is installed
   again from the cache, the server starts and must report the old version.

A failure in steps 1 or 2 changes nothing. Steps 3 and 4 are the only ones that do.
"""

from __future__ import annotations

import fcntl
import importlib.metadata
import logging
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol

import httpx

from sia.config import InstallerSettings, SiaConfig
from sia.installer.commands import CommandRunner, SubprocessRunner
from sia.installer.download import Downloader
from sia.installer.errors import AppNotPublished, SetupError
from sia.installer.fetch import ReleaseFetcher
from sia.installer.macapp import AppInstaller, AppSwap
from sia.installer.release import Manifest, ReleaseRejected, ReleaseVerifier, Version
from sia.installer.reporter import Reporter
from sia.installer.service import ServiceInstaller
from sia.paths import DataLocation
from sia.server.daemon import DaemonManager, DaemonStatus

logger = logging.getLogger(__name__)


class Outcome(Enum):
    """How an update ended. Only ``UPDATED`` means the new version runs."""

    UP_TO_DATE = "up to date"
    AVAILABLE = "available"
    UPDATED = "updated"
    REJECTED = "rejected"
    FAILED = "failed, nothing was changed"
    ROLLED_BACK = "failed, the previous version was restored"
    ROLLBACK_FAILED = "failed, and the previous version could not be restored"


@dataclass(frozen=True)
class UpdateResult:
    """What ``sia update`` did and says about it."""

    outcome: Outcome
    version: str
    message: str

    @property
    def ok(self) -> bool:
        """Whether the machine is in a good state (up to date, updated, or an update is offered)."""
        return self.outcome in (Outcome.UP_TO_DATE, Outcome.AVAILABLE, Outcome.UPDATED)


class PackagePort(Protocol):
    """Installs the Python package."""

    def preflight(self, wheel: Path, constraints: Path, workdir: Path, version: Version) -> None:
        """Install into a throw-away environment and check it imports and reports ``version``."""

    def install(self, wheel: Path, constraints: Path) -> None:
        """Install for real, replacing the current package."""


class ServerPort(Protocol):
    """The background server."""

    def stop(self) -> None:
        """Stop the running server."""

    def start(self) -> None:
        """Start it (the login job runs the installed package)."""

    def status(self) -> DaemonStatus:
        """What the server reports."""


@dataclass(frozen=True)
class CachedRelease:
    """The files of an installed release, kept so that it can be put back."""

    version: Version
    wheel: Path
    constraints: Path


class ReleaseCache:
    """Keeps the wheel and constraints of the release that is installed, for rollback."""

    def __init__(self, directory: Path) -> None:
        """Create it over ``directory``."""
        self._directory = directory

    def put(self, version: Version, wheel: Path, constraints: Path) -> None:
        """Keep these files as the installed release, dropping older copies."""
        target = self._directory / str(version)
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, mode=0o700)
        shutil.copy2(wheel, target / wheel.name)
        shutil.copy2(constraints, target / constraints.name)
        for other in self._directory.iterdir():
            if other.name != str(version):
                shutil.rmtree(other, ignore_errors=True)

    def get(self, version: Version) -> CachedRelease | None:
        """The cached files of ``version``, or ``None`` if there are none."""
        target = self._directory / str(version)
        wheels = sorted(target.glob("*.whl")) if target.is_dir() else []
        constraints = sorted(target.glob("*.lock")) if target.is_dir() else []
        if len(wheels) != 1 or len(constraints) != 1:
            return None
        return CachedRelease(version, wheels[0], constraints[0])


class UvPackages:
    """Installs the package with ``uv``, every dependency held to the release's tested version."""

    def __init__(self, runner: CommandRunner, uv: str = "uv") -> None:
        """Create it over what runs commands and the ``uv`` program."""
        self._runner = runner
        self._uv = uv

    def preflight(self, wheel: Path, constraints: Path, workdir: Path, version: Version) -> None:
        """Install into ``workdir`` and check the result imports and says it is ``version``."""
        environment = workdir / "venv"
        python = str(environment / "bin" / "python")
        check = (
            "import importlib.metadata as m, sia.server.app, sia.cli.launcher;"
            "print(m.version('sia'))"
        )
        steps = [
            [self._uv, "venv", str(environment)],
            [self._uv, "pip", "install", "--python", python, "-c", str(constraints), str(wheel)],
            [python, "-c", check],
        ]
        for step in steps:
            result = self._runner.run(step)
            if not result.succeeded:
                raise SetupError(f"The new package does not work here: {result.stderr.strip()}")
        if result.stdout.strip() != str(version):
            raise SetupError(f"The new package reports {result.stdout.strip()}, not {version}.")

    def install(self, wheel: Path, constraints: Path) -> None:
        """Replace the installed package with ``wheel``."""
        result = self._runner.run(
            [self._uv, "tool", "install", "--force", "-c", str(constraints), str(wheel)]
        )
        if not result.succeeded:
            raise SetupError(f"Could not install the package: {result.stderr.strip()}")


class UpdateTransaction:
    """One update, start to finish. See the module's description for the order."""

    def __init__(
        self,
        settings: InstallerSettings,
        fetcher: ReleaseFetcher,
        apps: AppInstaller,
        packages: PackagePort,
        server: ServerPort,
        cache: ReleaseCache,
        reporter: Reporter,
        workdir: Path,
        installed: Version,
        sleep: Callable[[float], object] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create it from its parts.

        Args:
            settings: Where releases are, how long to wait for the server.
            fetcher: Gets and authenticates a release.
            apps: Installs the macOS app.
            packages: Installs the Python package.
            server: The background server.
            cache: The installed release's files, for rollback.
            reporter: Where to report progress.
            workdir: Where the update works (staging) and keeps its lock; created ``0700``.
            installed: The version that runs now.
            sleep: Waits; replaced in tests.
            clock: Monotonic time; replaced in tests.
        """
        self._settings = settings
        self._fetcher = fetcher
        self._apps = apps
        self._packages = packages
        self._server = server
        self._cache = cache
        self._reporter = reporter
        self._workdir = workdir
        self._installed = installed
        self._sleep = sleep
        self._clock = clock

    def run(self, check_only: bool = False) -> UpdateResult:
        """Check for a newer release and, unless ``check_only``, install it.

        Returns:
            What happened. It never raises for a failed update: the result says whether anything
            was changed, and what state the machine is in.
        """
        installed = str(self._installed)
        try:
            manifest = self._fetcher.manifest()
        except ReleaseRejected as error:
            return UpdateResult(Outcome.REJECTED, installed, str(error))
        except (AppNotPublished, SetupError) as error:
            return UpdateResult(Outcome.FAILED, installed, f"{error} Nothing was changed.")
        if not self._fetcher.verifier.check_newer(manifest, self._installed):
            return UpdateResult(Outcome.UP_TO_DATE, installed, f"Sia {installed} is up to date.")
        version = str(manifest.version)
        if check_only:
            return UpdateResult(Outcome.AVAILABLE, version, f"Sia {version} is available.")
        self._workdir.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._locked() as got:
            if not got:
                return UpdateResult(Outcome.FAILED, installed, "Another update is running.")
            with tempfile.TemporaryDirectory(dir=self._workdir) as scratch:
                return self._update(manifest, Path(scratch))

    # -- the steps -------------------------------------------------------------------------

    def _update(self, manifest: Manifest, scratch: Path) -> UpdateResult:
        installed, version = str(self._installed), str(manifest.version)
        self._reporter.step(f"Updating Sia {installed} to {version}")
        try:
            staged = self._prepare(manifest, scratch)
        except ReleaseRejected as error:
            self._apps.discard_staging()
            return UpdateResult(Outcome.REJECTED, installed, f"{error} Nothing was changed.")
        except SetupError as error:
            self._apps.discard_staging()
            return UpdateResult(Outcome.FAILED, installed, f"{error} Nothing was changed.")
        wheel, constraints, unpacked = staged
        previous = self._cache.get(self._installed)
        state = _Progress()
        try:
            self._swap(manifest, wheel, constraints, unpacked, state)
        except Exception as error:  # anything at all: the machine must end in a known state
            logger.warning("the update failed after changes started: %r", error)
            return self._roll_back(error, previous, state)
        self._cache.put(manifest.version, wheel, constraints)
        if state.swap is not None:
            state.swap.commit()
        return UpdateResult(Outcome.UPDATED, version, f"Sia is now {version}.")

    def _prepare(self, manifest: Manifest, scratch: Path) -> tuple[Path, Path, Path]:
        """Authenticate and check everything; nothing installed is touched."""
        wheels = [
            name
            for name in manifest.files
            if name.startswith(self._settings.wheel_prefix) and name.endswith(".whl")
        ]
        if len(wheels) != 1:
            raise ReleaseRejected("The signed release must hold exactly one Python package.")
        self._reporter.note("Downloading and checking the release")
        archive = self._fetcher.fetch(manifest, self._settings.app_asset, scratch)
        wheel = self._fetcher.fetch(manifest, wheels[0], scratch)
        constraints = self._fetcher.fetch(manifest, self._settings.constraints_asset, scratch)
        self._reporter.note("Checking the app")
        unpacked = self._apps.stage(archive, manifest.version)
        self._reporter.note("Trying the new package in a separate environment")
        self._packages.preflight(wheel, constraints, scratch, manifest.version)
        return wheel, constraints, unpacked

    def _swap(
        self, manifest: Manifest, wheel: Path, constraints: Path, unpacked: Path, state: _Progress
    ) -> None:
        self._reporter.note("Installing")
        state.stopped = True
        self._server.stop()
        state.swap = self._apps.place(unpacked)
        state.package_changed = True
        self._packages.install(wheel, constraints)
        self._server.start()
        self._wait_for(str(manifest.version))
        self._apps.open()

    def _roll_back(
        self, error: Exception, previous: CachedRelease | None, state: _Progress
    ) -> UpdateResult:
        installed = str(self._installed)
        self._reporter.warn(f"The update failed ({error}); restoring Sia {installed}")
        problems: list[str] = []
        steps: list[tuple[str, Callable[[], object]]] = []
        if state.swap is not None:
            steps.append(("the app", state.swap.rollback))
        if state.package_changed:
            if previous is None:
                problems.append(
                    "the previous Python package was not kept (the first update made this way), "
                    "so it could not be put back: run install.sh to repair"
                )
            else:
                steps.append(
                    (
                        "the package",
                        lambda: self._packages.install(previous.wheel, previous.constraints),
                    )
                )
        if state.stopped:
            steps.append(("the server", self._restart_old))
        for label, step in steps:
            try:
                step()
            except Exception as failure:  # keep going: restore as much as possible
                problems.append(f"{label}: {failure}")
        if problems:
            return UpdateResult(
                Outcome.ROLLBACK_FAILED,
                installed,
                f"{error}. Restoring failed: {'; '.join(problems)}.",
            )
        return UpdateResult(
            Outcome.ROLLED_BACK, installed, f"{error}. Sia {installed} is back and running."
        )

    def _restart_old(self) -> None:
        self._server.stop()
        self._server.start()
        self._wait_for(str(self._installed))
        self._apps.open()

    def _wait_for(self, version: str) -> None:
        """Wait until the running server is healthy **and reports** ``version``."""
        deadline = self._clock() + self._settings.wait_seconds
        reported: str | None = None
        while self._clock() < deadline:
            status = self._server.status()
            reported = status.version
            if status.running and status.state != "failed" and reported == version:
                return
            self._sleep(1.0)
        raise SetupError(
            f"The server did not come up as {version} (it reports {reported or 'nothing'})."
        )

    @contextmanager
    def _locked(self) -> Iterator[bool]:
        """Only one update at a time (two would swap the app under each other)."""
        path = self._workdir / "update.lock"
        with path.open("w") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


@dataclass
class _Progress:
    """What the swap has done so far, so a rollback undoes exactly that."""

    stopped: bool = False
    swap: AppSwap | None = None
    package_changed: bool = False


def installed_version() -> Version:
    """The version of the Sia that is running this code."""
    return Version.parse(importlib.metadata.version("sia"))


class LoginServer:
    """The server as the login job runs it: stop it, start it again, ask how it is."""

    def __init__(self, daemon: _Daemon, job: _Job) -> None:
        """Create it from the server manager and the login job."""
        self._daemon = daemon
        self._job = job

    def stop(self) -> None:
        """Stop the running server (the login job is left installed)."""
        self._daemon.stop()

    def start(self) -> None:
        """(Re)install the login job, which starts the server from the installed package."""
        self._job.install()

    def status(self) -> DaemonStatus:
        """What the running server reports."""
        return self._daemon.status()


class _Daemon(Protocol):
    def stop(self) -> bool: ...
    def status(self) -> DaemonStatus: ...


class _Job(Protocol):
    def install(self) -> None: ...


class Updater:
    """Builds the real :class:`UpdateTransaction`, wired to this machine."""

    @staticmethod
    def create(config: SiaConfig, reporter: Reporter | None = None) -> UpdateTransaction:
        """An update of the Sia that is running, over the real network, ``uv`` and macOS."""
        reporter = reporter or Reporter()
        runner = SubprocessRunner()
        client = httpx.Client(timeout=httpx.Timeout(10.0, read=300.0))
        installed = installed_version()
        data = config.server.data_dir or DataLocation.default_dir()
        fetcher = ReleaseFetcher(
            config.installer,
            Downloader(client, reporter, config.installer.release_hosts),
            ReleaseVerifier(),
        )
        apps = AppInstaller(config.installer, str(installed), runner, fetcher, reporter)
        uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
        return UpdateTransaction(
            config.installer,
            fetcher,
            apps,
            UvPackages(runner, uv),
            LoginServer(
                DaemonManager(config),
                ServiceInstaller(config.installer, runner, os.environ).server_job(),
            ),
            ReleaseCache(data / "releases"),
            reporter,
            data / "updates",
            installed,
        )
