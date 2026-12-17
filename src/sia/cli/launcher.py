"""The ``sia`` command: chat, or run and manage the background server."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import ClassVar

from sia.config import ConfigError, SiaConfig
from sia.logs import LogConfigurator
from sia.mcp import McpConfigFile, McpHub
from sia.memory import PersonalMemory
from sia.server.daemon import DaemonError, DaemonManager, DaemonStatus
from sia.server.files import ServerPaths

logger = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BAD_CONFIG = 2
EXIT_NOT_RUNNING = 3


class Launcher:
    """Runs one ``sia`` subcommand.

    ``sia`` with no subcommand opens the chat. The others control the server
    that the overlay talks to: ``serve`` runs it in this terminal, and ``start``,
    ``stop`` and ``status`` manage a copy running in the background.
    """

    DESCRIPTION = "Sia, your personal AI assistant."
    COMMANDS: ClassVar[dict[str, str]] = {
        "serve": "run the server in this terminal",
        "start": "start the server in the background",
        "stop": "stop the background server",
        "status": "show whether the background server is running",
        "setup": "set up Ollama, the model, the server and the macOS app",
        "update": "install the newest release, checked against Sia's signature",
        "uninstall": "remove the server's login job and the macOS app",
    }

    def __init__(
        self,
        config: SiaConfig,
        log_path: Path | None = None,
        out: Callable[[str], None] = print,
        err: Callable[[str], None] | None = None,
        arguments: argparse.Namespace | None = None,
    ) -> None:
        """Create a launcher.

        Args:
            config: Configuration.
            log_path: The log file, shown when something fails. ``None`` if
                logging to a file is unavailable.
            out: Prints a line of normal output.
            err: Prints a line of error output. Defaults to stderr.
            arguments: The parsed command line, for the options of ``setup``.
        """
        self._config = config
        self._log_path = log_path
        self._out = out
        self._err = err or (lambda line: print(line, file=sys.stderr))
        self._arguments = arguments or argparse.Namespace()

    @classmethod
    def main(cls, argv: Sequence[str] | None = None) -> int:
        """Run the ``sia`` command. This is the console-script entry point.

        Args:
            argv: Command-line arguments. Defaults to ``sys.argv[1:]``.

        Returns:
            The process exit status.
        """
        arguments = cls._parse_arguments(argv)
        command = arguments.command or "chat"
        try:
            config = SiaConfig.from_env()
        except ConfigError as error:
            print(f"sia: {error}", file=sys.stderr)
            return EXIT_BAD_CONFIG

        log_path = LogConfigurator(config.log).install()
        logger.info("sia %s: model=%s, num_ctx=%d", command, config.model, config.ollama.num_ctx)
        return getattr(cls(config, log_path, arguments=arguments), command)()

    def chat(self) -> int:
        """Open the interactive chat."""
        # Imported here so that `sia status` does not pay for loading the agent.
        from sia.agent.memory import ConversationMemory
        from sia.cli.run import SiaCLI

        directory = ServerPaths.from_settings(self._config.server).directory
        personal = PersonalMemory.open(self._config.memory, directory)
        mcp = None
        if self._config.mcp.enabled:
            servers, _problems = McpConfigFile.load(directory / self._config.mcp.file_name)
            auth_file = directory / "mcp-auth.json"
            mcp = McpHub(self._config.mcp, servers, auth_file) if servers else None
        try:
            SiaCLI(
                config=self._config,
                log_path=self._log_path,
                memory=ConversationMemory(log=personal.log if personal else None),
                personal=personal,
                mcp=mcp,
            ).run()
        finally:
            if mcp is not None:
                mcp.close()
        return EXIT_OK

    def serve(self) -> int:
        """Run the server in this terminal until it is stopped."""
        from sia.server.app import SiaServer

        SiaServer.serve(self._config)
        return EXIT_OK

    def start(self) -> int:
        """Start the server in the background."""
        try:
            status = DaemonManager(self._config).start()
        except DaemonError as error:
            self._err(f"sia: {error}")
            return EXIT_FAILED
        self._report(status)
        return EXIT_OK

    def stop(self) -> int:
        """Stop the background server."""
        try:
            stopped = DaemonManager(self._config).stop()
        except DaemonError as error:
            self._err(f"sia: {error}")
            return EXIT_FAILED
        self._out("Stopped the Sia server." if stopped else "The Sia server is not running.")
        return EXIT_OK

    def setup(self) -> int:
        """Set up Ollama, the model, the server and the macOS app."""
        from sia.installer.setup import (
            Installer,
            SetupOptions,
        )

        options = SetupOptions(
            model=not getattr(self._arguments, "no_model", False),
            service=not getattr(self._arguments, "no_service", False),
            app=not getattr(self._arguments, "no_app", False),
            open_at_login=getattr(self._arguments, "open_at_login", False),
        )
        return Installer.create(self._config).setup(options)

    def update(self) -> int:
        """Install the newest release if it is genuine, or say why not; ``--check`` only looks."""
        from sia.installer.update import Updater

        result = Updater.create(self._config).run(
            check_only=getattr(self._arguments, "check", False)
        )
        if result.ok:
            self._out(result.message)
        else:
            self._err(result.message)
        return EXIT_OK if result.ok else EXIT_FAILED

    def uninstall(self) -> int:
        """Remove the server's login job and the macOS app."""
        from sia.installer.setup import Installer

        return Installer.create(self._config).uninstall()

    def status(self) -> int:
        """Show whether the background server is running."""
        status = DaemonManager(self._config).status()
        self._report(status)
        return EXIT_OK if status.running else EXIT_NOT_RUNNING

    def _report(self, status: DaemonStatus) -> None:
        """Print a description of the server's state."""
        if not status.running or status.info is None:
            self._out("The Sia server is not running.")
            return
        self._out(f"The Sia server is running on {status.info.url} (pid {status.info.pid}).")
        if status.model:
            self._out(f"Model: {status.model} ({status.state}).")
        if status.error:
            self._out(f"Error: {status.error}")
        if status.state == "failed" and self._log_path is not None:
            self._out(f"Details are in the log: {self._log_path}")

    @classmethod
    def _parse_arguments(cls, argv: Sequence[str] | None) -> argparse.Namespace:
        """Parse the command line, exiting with usage help on a mistake."""
        parser = argparse.ArgumentParser(prog="sia", description=cls.DESCRIPTION)
        subcommands = parser.add_subparsers(dest="command", title="commands", metavar="COMMAND")
        for name, summary in cls.COMMANDS.items():
            subparser = subcommands.add_parser(name, help=summary, description=summary)
            if name == "setup":
                cls._add_setup_options(subparser)
            if name == "update":
                subparser.add_argument(
                    "--check", action="store_true", help="only say whether a newer release exists"
                )
        return parser.parse_args(argv)

    @staticmethod
    def _add_setup_options(parser: argparse.ArgumentParser) -> None:
        """Add the options that choose which parts of setup to do."""
        parser.add_argument("--no-model", action="store_true", help="do not download the model")
        parser.add_argument(
            "--no-service", action="store_true", help="do not run the server at login"
        )
        parser.add_argument("--no-app", action="store_true", help="do not install the macOS app")
        parser.add_argument(
            "--open-at-login", action="store_true", help="also open the app at login"
        )
