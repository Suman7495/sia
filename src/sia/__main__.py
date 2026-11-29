"""Entry point for ``python -m sia``."""

from sia.cli.launcher import Launcher

if __name__ == "__main__":
    raise SystemExit(Launcher.main())
