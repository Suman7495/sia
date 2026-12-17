"""``install.sh`` installs only a release whose signature and hashes it has checked.

The script is run for real with ``sh``, against a release folder on disk (``SIA_RELEASE_URL``) and a
stand-in ``uv`` that records what it was asked to install. The key it checks with is a throw-away
one (``SIA_RELEASE_KEY``), because only CI holds the real private key.
"""

from __future__ import annotations

import base64
import re
import subprocess
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from sia.installer.package import ReleasePackager
from sia.installer.release import Version
from sia.installer.trust import ReleaseTrust
from test_update import SHA, Identity

SCRIPT = Path(__file__).resolve().parent.parent / "install.sh"


def pem(key: object) -> str:
    """A public key as the script holds it."""
    return key.public_bytes(  # type: ignore[attr-defined]
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()


class Release:
    """A signed release on disk, a fake ``uv`` and a place to run the script."""

    def __init__(self, root: Path) -> None:
        self.identity = Identity()
        self.files = root / "release"
        self.files.mkdir()
        (self.files / "Sia.app.zip").write_bytes(b"app")
        (self.files / "sia-1.2.3-py3-none-any.whl").write_bytes(b"wheel")
        (self.files / "requirements.lock").write_bytes(b"pins")
        ReleasePackager(trusted=self.identity.certificate).package(
            self.files, Version.parse("1.2.3"), SHA, self.identity.p12, "pw"
        )
        self.bin = root / "bin"
        self.bin.mkdir()
        self.log = root / "calls.txt"
        for name in ("uv", "sia"):
            tool = self.bin / name
            tool.write_text(
                f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n'
                f'[ "$1 $2" = "tool dir" ] && echo "{self.bin}"\nexit 0\n'
            )
            tool.chmod(0o755)
        self.home = root / "home"
        self.home.mkdir()

    def run(self, key: str | None = None, **env: str) -> subprocess.CompletedProcess[str]:
        """Run the script; ``key`` is the public key it should trust."""
        key = key if key is not None else pem(self.identity.certificate.public_key())
        environment = {
            "PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(self.home),
            "SIA_RELEASE_URL": f"file://{self.files}",
            "SIA_RELEASE_KEY": key,
            **env,
        }
        return subprocess.run(
            ["/bin/sh", str(SCRIPT), "--no-app"],
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    @property
    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def installed(self) -> bool:
        return any(call.startswith("uv tool install") for call in self.calls)


@pytest.fixture
def release(tmp_path: Path) -> Release:
    return Release(tmp_path)


class TestTheKeyInTheScript:
    def test_is_the_key_the_installed_sia_pins(self) -> None:
        text = SCRIPT.read_text()
        block = re.search(
            r'RELEASE_KEY="(-----BEGIN PUBLIC KEY-----.*?-----END PUBLIC KEY-----)"', text, re.S
        )
        assert block is not None
        assert block.group(1).strip() == pem(ReleaseTrust.public_key()).strip()


class TestInstallingARelease:
    def test_a_signed_release_is_installed_with_the_pinned_dependencies(
        self, release: Release
    ) -> None:
        result = release.run()
        assert result.returncode == 0, result.stderr + result.stdout
        install = next(call for call in release.calls if call.startswith("uv tool install"))
        assert "--force" in install
        assert re.search(r"-c \S+/requirements\.lock \S+/sia-1\.2\.3-py3-none-any\.whl$", install)
        assert any(call.startswith("sia setup") for call in release.calls)

    def test_a_signature_by_another_key_installs_nothing(self, release: Release) -> None:
        stranger = Identity()
        result = release.run(key=pem(stranger.certificate.public_key()))
        assert result.returncode != 0
        assert "not Sia's" in result.stderr
        assert not release.installed()

    def test_a_changed_package_installs_nothing(self, release: Release) -> None:
        (release.files / "sia-1.2.3-py3-none-any.whl").write_bytes(b"evil")
        result = release.run()
        assert result.returncode != 0
        assert "does not match the signed release" in result.stderr
        assert not release.installed()

    def test_changed_dependency_pins_install_nothing(self, release: Release) -> None:
        (release.files / "requirements.lock").write_bytes(b"evil==1")
        result = release.run()
        assert result.returncode != 0 and not release.installed()

    def test_a_changed_manifest_installs_nothing(self, release: Release) -> None:
        manifest = release.files / "manifest.json"
        manifest.write_bytes(manifest.read_bytes().replace(b"1.2.3", b"9.9.9"))
        result = release.run()
        assert result.returncode != 0 and not release.installed()

    def test_a_missing_signature_installs_nothing(self, release: Release) -> None:
        (release.files / "manifest.json.sig").unlink()
        assert release.run().returncode != 0
        assert not release.installed()

    def test_a_signature_of_garbage_installs_nothing(self, release: Release) -> None:
        (release.files / "manifest.json.sig").write_bytes(base64.b64decode("AAAA"))
        assert release.run().returncode != 0
        assert not release.installed()

    def test_nothing_is_left_in_the_temporary_folder_tree_of_the_run(
        self, release: Release
    ) -> None:
        # A failed check must not leave the downloaded package where something could pick it up.
        (release.files / "sia-1.2.3-py3-none-any.whl").write_bytes(b"evil")
        assert release.run().returncode != 0
        assert not list(release.home.rglob("*.whl"))


class TestDevelopmentSource:
    def test_an_unchecked_source_is_installed_only_with_a_loud_warning(
        self, release: Release
    ) -> None:
        result = release.run(SIA_SOURCE="/some/checkout")
        assert result.returncode == 0
        assert "NOT checked against Sia's release signature" in result.stdout
        assert any(call == "uv tool install --force /some/checkout" for call in release.calls)

    def test_a_dry_run_changes_nothing(self, release: Release) -> None:
        result = release.run(SIA_DRY_RUN="1")
        assert result.returncode == 0
        assert not release.installed()
