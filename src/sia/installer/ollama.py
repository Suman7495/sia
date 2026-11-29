"""Getting Ollama, and the model, ready."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from sia.config import InstallerSettings
from sia.installer.commands import CommandRunner
from sia.installer.download import Downloader
from sia.installer.errors import SetupError
from sia.installer.reporter import Reporter


class OllamaSetup:
    """Checks for Ollama, installs and starts it if needed, and downloads a model."""

    POLL_SECONDS = 1.0
    INSTALL_ELSEWHERE = (
        "Install Ollama from https://ollama.com/download, then run 'sia setup' again."
    )

    def __init__(
        self,
        settings: InstallerSettings,
        runner: CommandRunner,
        client: httpx.Client,
        reporter: Reporter,
        platform: str = sys.platform,
        sleep: Callable[[float], object] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the helper.

        Args:
            settings: Addresses and timeouts.
            runner: Runs other programs.
            client: HTTP client for Ollama's API and the download.
            reporter: Where to report progress.
            platform: A ``sys.platform`` value. Only macOS can install Ollama here.
            sleep: Waits for a number of seconds. Replaced in tests.
            clock: Returns monotonic time in seconds. Replaced in tests.
        """
        self._settings = settings
        self._runner = runner
        self._client = client
        self._reporter = reporter
        self._platform = platform
        self._sleep = sleep
        self._clock = clock
        self._downloader = Downloader(client, reporter)

    def is_installed(self) -> bool:
        """Say whether Ollama is on this machine, as the app or the command."""
        return shutil.which("ollama") is not None or self._settings.ollama_app.exists()

    def is_running(self) -> bool:
        """Say whether Ollama's server is answering."""
        try:
            response = self._client.get(f"{self._settings.ollama_url}/api/version")
        except httpx.HTTPError:
            return False
        return response.status_code == httpx.codes.OK

    def install(self) -> str:
        """Install Ollama: with Homebrew if there is one, otherwise from the official download.

        Returns:
            How it was installed: ``brew`` or ``download`` (what uninstalling needs to know).

        Raises:
            SetupError: If it cannot be installed here, or the install fails.
        """
        if self._platform != "darwin":
            raise SetupError(self.INSTALL_ELSEWHERE)
        if (
            shutil.which("brew")
            and self._runner.run(["brew", "install", "--cask", "ollama"]).succeeded
        ):
            return "brew"
        self._reporter.note("Downloading Ollama from ollama.com")
        destination = self._settings.ollama_app.parent
        with tempfile.TemporaryDirectory() as scratch:
            archive = Path(scratch) / "Ollama-darwin.zip"
            self._downloader.save(self._settings.ollama_download_url, archive, "Ollama")
            result = self._runner.run(["ditto", "-xk", str(archive), str(destination)])
        if not result.succeeded:
            raise SetupError(f"Could not unpack Ollama into {destination}: {result.stderr.strip()}")
        return "download"

    def ensure_running(self) -> None:
        """Start Ollama if it is not running, and wait until it answers.

        The app is opened first. A freshly installed app can sit waiting for a click (macOS asks
        whether to open an app from the internet, and Ollama has a first-run screen), and nobody
        is there during setup, so if it has not come up in ``ollama_app_seconds`` the server
        inside the app is started directly.

        Raises:
            SetupError: If it cannot be started here, or does not come up in time.
        """
        if self.is_running():
            return
        if self._platform != "darwin":
            raise SetupError(
                "Ollama is not running. Start it with 'ollama serve', then run 'sia setup' again."
            )
        self._trust_the_app()
        self._runner.run(["open", "-a", "Ollama"])
        if self._wait_until_running(self._settings.ollama_app_seconds):
            return
        binary = self._settings.ollama_app / self._settings.ollama_binary
        if binary.exists():
            self._reporter.note("The Ollama app is not answering yet; starting its server directly")
            self._runner.start([str(binary), "serve"])
        if self._wait_until_running(self._settings.wait_seconds):
            return
        raise SetupError(
            "Ollama did not start. Open the Ollama app once (macOS may ask you to confirm it), "
            "then run 'sia setup' again."
        )

    def _wait_until_running(self, seconds: float) -> bool:
        deadline = self._clock() + seconds
        while self._clock() < deadline:
            if self.is_running():
                return True
            self._sleep(self.POLL_SECONDS)
        return self.is_running()

    def _trust_the_app(self) -> None:
        """Remove the "downloaded from the internet" flag, if macOS itself accepts the app.

        Homebrew keeps the flag, and the first open then waits for a click. ``spctl`` says
        whether the app is a notarized, correctly signed one; only then is the flag removed.
        """
        app = self._settings.ollama_app
        if not app.exists():
            return
        if self._runner.run(["spctl", "--assess", "--type", "execute", str(app)]).succeeded:
            self._runner.run(["xattr", "-dr", "com.apple.quarantine", str(app)])

    def has_model(self, name: str) -> bool:
        """Say whether ``name`` has already been downloaded.

        Raises:
            SetupError: If Ollama cannot be reached.
        """
        try:
            response = self._client.get(f"{self._settings.ollama_url}/api/tags")
            models = response.json().get("models", [])
        except (httpx.HTTPError, ValueError) as error:
            raise SetupError(f"Could not ask Ollama which models it has: {error}") from error
        known = {model.get("name") for model in models}
        return name in known or f"{name}:latest" in known

    def pull(self, name: str) -> None:
        """Download ``name`` through Ollama, showing progress.

        Raises:
            SetupError: If the download fails or Ollama reports an error.
        """
        label = f"downloading {name}"
        try:
            with self._client.stream(
                "POST",
                f"{self._settings.ollama_url}/api/pull",
                json={"model": name, "stream": True},
                timeout=httpx.Timeout(10.0, read=None),
            ) as response:
                if response.status_code != httpx.codes.OK:
                    raise SetupError(
                        f"Ollama refused to download {name} (HTTP {response.status_code})."
                    )
                for line in response.iter_lines():
                    self._handle_pull_line(line, name, label)
        except httpx.HTTPError as error:
            raise SetupError(f"The download of {name} was interrupted: {error}") from error

    def _handle_pull_line(self, line: str, name: str, label: str) -> None:
        """Act on one line of Ollama's streamed download status."""
        if not line.strip():
            return
        status = json.loads(line)
        if "error" in status:
            raise SetupError(f"Ollama could not download {name}: {status['error']}")
        total, completed = status.get("total"), status.get("completed", 0)
        if total:
            self._reporter.progress(label, completed / total)

    # --- taking away what Sia added -------------------------------------------------------

    def model_names(self) -> list[str]:
        """The models Ollama has, or an empty list if it cannot be asked."""
        try:
            response = self._client.get(f"{self._settings.ollama_url}/api/tags")
            return [str(m.get("name")) for m in response.json().get("models", []) if m.get("name")]
        except (httpx.HTTPError, ValueError):
            return []

    def delete_model(self, name: str) -> bool:
        """Remove the downloaded model ``name``; say whether Ollama had it and removed it."""
        try:
            response = self._client.request(
                "DELETE", f"{self._settings.ollama_url}/api/delete", json={"model": name}
            )
        except httpx.HTTPError:
            return False
        return response.status_code == httpx.codes.OK

    def remove(self, via: str, keep_models: bool) -> list[str]:
        """Quit Ollama and remove the app Sia installed; say what was removed.

        Args:
            via: How Sia installed it (``brew`` or ``download``).
            keep_models: Leave Ollama's models folder (it holds models that are not Sia's).

        Raises:
            SetupError: If the app could not be removed (it says what to do by hand).
        """
        removed: list[str] = []
        self._quit()
        app = self._settings.ollama_app
        if via == "brew" and self._runner.run(["brew", "uninstall", "--cask", "ollama"]).succeeded:
            removed.append("the Ollama app (Homebrew)")
        elif app.exists():
            self._remove_app(app)
            removed.append("the Ollama app")
        cli = self._settings.ollama_cli
        if cli.is_symlink() and not cli.exists():  # its target went with the app
            try:
                cli.unlink()
                removed.append("the ollama command")
            except OSError:
                pass  # owned by root: harmless as a dangling link, and removing it needs a password
        data = self._settings.ollama_data or Path.home() / ".ollama"
        if not keep_models and data.exists():
            shutil.rmtree(data, ignore_errors=True)
            removed.append(f"Ollama's data folder ({data})")
        return removed

    def _quit(self) -> None:
        """Ask the Ollama app to quit, and wait until its server stops answering."""
        self._runner.run(["osascript", "-e", 'tell application "Ollama" to quit'])
        deadline = self._clock() + self._settings.wait_seconds
        while self.is_running() and self._clock() < deadline:
            self._sleep(self.POLL_SECONDS)

    def _remove_app(self, app: Path) -> None:
        try:
            shutil.rmtree(app)
        except OSError:
            # Not ours to delete without a password (the app was put there by an installer):
            # the Finder moves it to the Trash and asks for one if it must.
            result = self._runner.run(
                ["osascript", "-e", f'tell application "Finder" to delete POSIX file "{app}"']
            )
            if not result.succeeded or app.exists():
                raise SetupError(f"Could not remove {app}. Drag it to the Trash by hand.") from None
