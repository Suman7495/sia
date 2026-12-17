"""CI's side of a release: list the files, sign the list, and check the result before publishing.

``python -m sia.installer.package --dir DIR --version 1.2.3 --commit SHA`` reads the signing key
from ``SIA_SIGNING_P12`` (base64) and ``SIA_SIGNING_PASSWORD``, writes ``manifest.json`` and
``manifest.json.sig`` beside the files, then verifies them exactly as an installed Sia will. A
release that Sia would refuse is therefore never published.
"""

from __future__ import annotations

import argparse
import base64
import os
from pathlib import Path

from cryptography import x509

from sia.config import InstallerSettings
from sia.installer.release import (
    Manifest,
    ManifestWriter,
    ReleaseRejected,
    ReleaseVerifier,
    Version,
)


class ReleasePackager:
    """Writes and checks the signed manifest of a folder of release files."""

    def __init__(
        self, settings: InstallerSettings | None = None, trusted: x509.Certificate | None = None
    ) -> None:
        """Create it with the names of the files a release must hold.

        Args:
            settings: The names of the files.
            trusted: The certificate that must have signed (the pinned one; tests pass their own).
        """
        self._settings = settings or InstallerSettings()
        self._trusted = trusted

    def files(self, directory: Path) -> list[Path]:
        """The files of the release: the app, one Python package and the dependency pins.

        Raises:
            ReleaseRejected: If one is missing, or there is more than one package.
        """
        settings = self._settings
        wheels = sorted(directory.glob(f"{settings.wheel_prefix}*.whl"))
        if len(wheels) != 1:
            raise ReleaseRejected(
                f"Expected one Python package in {directory}, found {len(wheels)}."
            )
        files = [directory / settings.app_asset, wheels[0], directory / settings.constraints_asset]
        for path in files:
            if not path.is_file():
                raise ReleaseRejected(f"{path.name} is missing from the release.")
        return files

    def package(
        self, directory: Path, version: Version, commit: str, p12: bytes, password: str
    ) -> Manifest:
        """Write ``manifest.json`` and its signature into ``directory``, and check them.

        Returns:
            The manifest as an installed Sia reads it.

        Raises:
            ReleaseRejected: If a file is missing, the key is not the pinned one, or the result
                does not verify.
        """
        files = self.files(directory)
        manifest = ManifestWriter.build(version, commit, files)
        signature = ManifestWriter.sign(manifest, p12, password, self._trusted)
        (directory / Manifest.NAME).write_bytes(manifest)
        (directory / Manifest.SIGNATURE).write_bytes(signature)
        return self.check(directory, version)

    def check(self, directory: Path, version: Version) -> Manifest:
        """Verify a folder of release files as an installed Sia would (the pinned key)."""
        key = self._trusted.public_key() if self._trusted else None
        verifier = ReleaseVerifier(key)  # type: ignore[arg-type]
        parsed = verifier.verify(
            (directory / Manifest.NAME).read_bytes(), (directory / Manifest.SIGNATURE).read_bytes()
        )
        if parsed.version != version:
            raise ReleaseRejected(f"The manifest is for {parsed.version}, not {version}.")
        for path in self.files(directory):
            verifier.check_file(parsed, path.name, path)
        return parsed

    @classmethod
    def main(cls, argv: list[str] | None = None) -> int:
        """The command CI runs. Prints what it signed; a refusal exits with a message."""
        parser = argparse.ArgumentParser(prog="python -m sia.installer.package")
        parser.add_argument("--dir", type=Path, required=True)
        parser.add_argument("--version", required=True)
        parser.add_argument("--commit", required=True)
        arguments = parser.parse_args(argv)
        try:
            p12 = base64.b64decode(os.environ["SIA_SIGNING_P12"])
            password = os.environ["SIA_SIGNING_PASSWORD"]
        except KeyError as error:
            raise SystemExit(f"{error.args[0]} is not set.") from error
        try:
            manifest = cls().package(
                arguments.dir, Version.parse(arguments.version), arguments.commit, p12, password
            )
        except ReleaseRejected as error:
            raise SystemExit(f"Release refused: {error}") from error
        print(f"Signed release {manifest.version} ({len(manifest.files)} files).")
        return 0


if __name__ == "__main__":
    raise SystemExit(ReleasePackager.main())
