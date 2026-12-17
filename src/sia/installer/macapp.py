"""Installing the macOS app from a release: staged, authenticated, swapped back if it fails."""

from __future__ import annotations

import plistlib
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sia.config import InstallerSettings
from sia.installer.commands import CommandRunner
from sia.installer.download import DownloadError
from sia.installer.errors import AppNotPublished, SetupError
from sia.installer.fetch import ReleaseFetcher
from sia.installer.release import Version
from sia.installer.reporter import Reporter
from sia.installer.trust import ReleaseTrust


class AppSignature:
    """Checks that an app bundle is intact and signed with Sia's certificate, and no other.

    ``codesign`` verifies the bundle's own seal (every file) and that its signing certificate is
    the pinned one (``certificate leaf = H"..."``). An unsigned, ad-hoc or differently signed app
    fails both, so a zip that was swapped, or rebuilt by someone else, is not installed.
    """

    def __init__(self, runner: CommandRunner) -> None:
        """Create it with what runs ``codesign``."""
        self._runner = runner

    def check(self, app: Path) -> None:
        """Raise :class:`SetupError` unless ``app`` is sound and signed by the pinned identity."""
        sealed = self._runner.run(["codesign", "--verify", "--deep", "--strict", str(app)])
        if not sealed.succeeded:
            raise SetupError(
                f"The app's signature is broken or missing ({sealed.stderr.strip()}); "
                "it was not installed."
            )
        requirement = f'certificate leaf = H"{ReleaseTrust.leaf_hash()}"'
        signer = self._runner.run(["codesign", "--verify", f"-R={requirement}", str(app)])
        if not signer.succeeded:
            raise SetupError(
                "The app is not signed with Sia's certificate, so it was not installed."
            )


@dataclass
class AppSwap:
    """A new app in place and the old one set aside: keep the new one, or put the old one back."""

    app: Path
    previous: Path
    had_previous: bool

    def commit(self) -> None:
        """The new app is good: the old one is no longer needed."""
        shutil.rmtree(self.previous, ignore_errors=True)

    def rollback(self) -> None:
        """Put the old app back, removing the new one."""
        shutil.rmtree(self.app, ignore_errors=True)
        if self.had_previous and self.previous.exists():
            self.previous.rename(self.app)


class AppInstaller:
    """Downloads ``Sia.app`` from the release matching this version, authenticates it, installs it.

    The version is Sia's own, so the app and the server it talks to always agree on the protocol.
    The release's signed manifest vouches for the zip's hash, and the app inside must carry Sia's
    signature. It is unpacked beside its final place, checked, and only then swapped in: if
    anything fails the app that was there is still there. Apps fetched this way carry no
    quarantine flag, so macOS shows no "unidentified developer" warning.
    """

    PROCESS_NAME = "Sia"
    STAGING = ".Sia.app.staging"
    PREVIOUS = ".Sia.app.previous"

    def __init__(
        self,
        settings: InstallerSettings,
        version: str,
        runner: CommandRunner,
        fetcher: ReleaseFetcher,
        reporter: Reporter,
        platform: str = sys.platform,
    ) -> None:
        """Create the installer.

        Args:
            settings: Where releases are published and where the app goes.
            version: The release to fetch, e.g. ``0.1.0`` for the tag ``v0.1.0``.
            runner: Runs other programs.
            fetcher: Gets and authenticates a release.
            reporter: Where to report progress.
            platform: A ``sys.platform`` value. The app only exists for macOS.
        """
        self._settings = settings
        self._version = version
        self._runner = runner
        self._fetcher = fetcher
        self._reporter = reporter
        self._platform = platform
        self._signature = AppSignature(runner)

    @property
    def app_path(self) -> Path:
        """Where the app is, or will be, installed."""
        directory = self._settings.app_dir or Path.home() / "Applications"
        return directory / self._settings.app_name

    def install(self) -> Path:
        """Fetch, authenticate and install the app of this version, replacing any earlier copy.

        Returns:
            Where the app now is.

        Raises:
            AppNotPublished: If there is no release for this version.
            SetupError: If this is not macOS, the release or the app is not genuine, the download
                fails, or it cannot be unpacked. The earlier copy is then still in place.
        """
        if self._platform != "darwin":
            raise SetupError("The Sia app is for macOS.")
        self._reporter.note(f"Downloading {self._settings.app_asset} for version {self._version}")
        try:
            manifest = self._fetcher.manifest(Version.parse(self._version))
            with tempfile.TemporaryDirectory() as scratch:
                archive = self._fetcher.fetch(manifest, self._settings.app_asset, Path(scratch))
                swap = self.swap_in(archive, manifest.version)
        except DownloadError as error:
            if error.status == 404:
                raise AppNotPublished(
                    f"There is no app build for version {self._version} yet. "
                    "To get the app, build it yourself with 'make app'."
                ) from error
            raise
        swap.commit()
        self._runner.run(["xattr", "-dr", "com.apple.quarantine", str(self.app_path)])
        return self.app_path

    def stage(self, archive: Path, version: Version) -> Path:
        """Unpack an authenticated zip beside the app's place and check what came out.

        Nothing of the installed app is touched. The app must carry the pinned signature and
        report the version the signed manifest names.

        Raises:
            SetupError: If it cannot be unpacked or is not the right app.
        """
        staging = self.app_path.parent / self.STAGING
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        try:
            # ditto keeps the executable bits and the code signature that zipfile would lose.
            result = self._runner.run(["ditto", "-xk", str(archive), str(staging)])
            if not result.succeeded:
                raise SetupError(f"Could not unpack the app: {result.stderr.strip()}")
            unpacked = staging / self._settings.app_name
            if not unpacked.is_dir():
                raise SetupError("The release's app archive does not hold the Sia app.")
            self._signature.check(unpacked)
            self._check_version(unpacked, version)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return unpacked

    def swap_in(self, archive: Path, version: Version) -> AppSwap:
        """Stage the app, then put it in place with the old one set aside.

        Raises:
            SetupError: If staging fails (nothing changed) or the swap does (the old app is put
                back).
        """
        return self.place(self.stage(archive, version))

    def discard_staging(self) -> None:
        """Remove what :meth:`stage` unpacked, when the update is not going ahead."""
        shutil.rmtree(self.app_path.parent / self.STAGING, ignore_errors=True)

    def place(self, unpacked: Path) -> AppSwap:
        """Put a staged, checked app in the place of the installed one, which is set aside.

        Raises:
            SetupError: If the swap fails; the old app is then back where it was.
        """
        previous = self.app_path.parent / self.PREVIOUS
        shutil.rmtree(previous, ignore_errors=True)
        self._runner.run(["pkill", "-x", self.PROCESS_NAME])
        had_previous = self.app_path.exists()
        swap = AppSwap(self.app_path, previous, had_previous)
        try:
            if had_previous:
                self.app_path.rename(previous)
            unpacked.rename(self.app_path)
        except OSError as error:
            swap.rollback()
            raise SetupError(f"Could not put the new app in place: {error}") from error
        finally:
            shutil.rmtree(self.app_path.parent / self.STAGING, ignore_errors=True)
        return swap

    def open(self) -> None:
        """Launch the installed app."""
        self._runner.run(["open", str(self.app_path)])

    def uninstall(self) -> bool:
        """Quit the app and delete it.

        Returns:
            True if there was an app to remove.
        """
        self._runner.run(["pkill", "-x", self.PROCESS_NAME])
        if not self.app_path.exists():
            return False
        shutil.rmtree(self.app_path)
        return True

    def _check_version(self, app: Path, version: Version) -> None:
        """The app's own Info.plist must say the version the signed manifest says."""
        try:
            info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
            found = Version.parse(str(info.get("CFBundleShortVersionString", "")))
        except (OSError, ValueError, plistlib.InvalidFileException, SetupError) as error:
            raise SetupError("The app does not say which version it is.") from error
        if found != version:
            raise SetupError(
                f"The app is version {found} but the signed release is {version}, "
                "so it was not installed."
            )
