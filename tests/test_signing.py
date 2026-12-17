"""Signing and the Input Monitoring permission: what keeps the hotkey from breaking after an update.

macOS ties the permission to the app's code signature. An ad-hoc build, or a release signed with a
different certificate, brings the prompt back (or the hotkey stops working with no prompt at
all). These tests run the real scripts with a stand-in ``security`` and ``codesign`` on the PATH.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "app" / "scripts"
OLD_NAME = "Tz" + "ara"  # written in two pieces so this file does not match its own search
LEAF = "ab12cd34ef56ab12cd34ef56ab12cd34ef56ab12"


class Stubs:
    """A folder of fake ``security`` and ``codesign`` programs, put first on the PATH."""

    def __init__(self, folder: Path) -> None:
        """Create the folder."""
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def program(self, name: str, output: str, status: int = 0) -> None:
        """Make ``name`` print ``output`` and exit with ``status``."""
        path = self.folder / name
        path.write_text(f"#!/bin/sh\ncat <<'EOF'\n{output}\nEOF\nexit {status}\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def env(self) -> dict[str, str]:
        """The environment for a script that should find these programs first."""
        return {**os.environ, "PATH": f"{self.folder}:{os.environ['PATH']}"}


class TestCertificateName:
    """The certificate has one name, everywhere, and it is Sia's."""

    def _release_name(self) -> str:
        text = (ROOT / ".github/workflows/release.yml").read_text()
        found = re.search(r"SIA_SIGN_IDENTITY:\s*(.+)", text)
        assert found, "release.yml no longer names the signing certificate"
        return found.group(1).strip()

    def test_the_release_signs_with_sia_signing(self) -> None:
        assert self._release_name() == "Sia Signing"

    def test_every_script_defaults_to_the_name_the_release_uses(self) -> None:
        for script in ("build_app", "import_signing_identity", "create_signing_identity"):
            text = (SCRIPTS / f"{script}.sh").read_text()
            found = re.search(r"SIA_SIGN_IDENTITY:-([^}]+)\}", text)
            assert found, f"{script}.sh has no default certificate name"
            assert found.group(1) == self._release_name(), script

    def test_the_release_secrets_have_one_name_each(self) -> None:
        text = (ROOT / ".github/workflows/release.yml").read_text()
        assert "secrets.SIA_SIGNING_P12 }}" in text
        assert "secrets.SIA_SIGNING_PASSWORD }}" in text
        assert "||" not in "".join(line for line in text.splitlines() if "SIGNING_" in line)

    def test_nothing_tracked_carries_the_old_name(self) -> None:
        listed = subprocess.run(
            ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.split()
        found = []
        for name in listed:
            path = ROOT / name
            text_file = path.is_file() and path.suffix not in {".png", ".icns", ".lock", ".xlsx"}
            if text_file and OLD_NAME.lower() in path.read_text(errors="ignore").lower():
                found.append(name)
        assert not found, f"still named in: {found}"


class TestReleaseSigning:
    """A release is refused unless it keeps every user's permission."""

    def test_the_release_build_requires_a_real_signature(self) -> None:
        text = (ROOT / ".github/workflows/release.yml").read_text()
        assert re.search(r"make app-release\s*\n\s*env:\s*\n\s*SIA_REQUIRE_SIGNING", text)

    def test_the_build_refuses_to_sign_ad_hoc_when_a_signature_is_required(
        self, tmp_path: Path
    ) -> None:
        stubs = Stubs(tmp_path / "bin")
        stubs.program("security", "Policy: Code Signing\n     0 identities found")
        done = subprocess.run(
            ["bash", str(SCRIPTS / "build_app.sh")],
            capture_output=True,
            text=True,
            env={**stubs.env(), "SIA_REQUIRE_SIGNING": "1"},
        )
        assert done.returncode != 0
        assert "Sia Signing" in done.stderr

    def test_the_build_runs_the_signature_check_for_a_release(self) -> None:
        text = (SCRIPTS / "build_app.sh").read_text()
        assert re.search(r'SIA_REQUIRE_SIGNING.*\n\s*scripts/check_signature\.sh "\$APP"', text)


class TestSignatureCheck:
    """``check_signature.sh`` against signatures of every kind."""

    def _run(self, tmp_path: Path, designated: str, pinned: str | None = None):
        scripts = tmp_path / "app" / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy(SCRIPTS / "check_signature.sh", scripts)
        if pinned is not None:
            (tmp_path / "app" / "signing-leaf.txt").write_text(pinned + "\n")
        stubs = Stubs(tmp_path / "bin")
        stubs.program("codesign", designated)
        return subprocess.run(
            ["bash", str(scripts / "check_signature.sh"), str(tmp_path / "Sia.app")],
            capture_output=True,
            text=True,
            env=stubs.env(),
        )

    CERTIFICATE = (
        f'designated => identifier "ai.telekinesis.sia.app" and certificate leaf = H"{LEAF}"'
    )

    def test_a_certificate_signature_passes(self, tmp_path: Path) -> None:
        assert self._run(tmp_path, self.CERTIFICATE).returncode == 0

    def test_an_ad_hoc_signature_fails(self, tmp_path: Path) -> None:
        done = self._run(tmp_path, 'designated => cdhash H"0123456789abcdef"')
        assert done.returncode != 0
        assert "ad-hoc" in done.stderr

    def test_an_unsigned_app_fails(self, tmp_path: Path) -> None:
        done = self._run(tmp_path, "Sia.app: code object is not signed at all")
        assert done.returncode != 0

    def test_the_pinned_certificate_passes(self, tmp_path: Path) -> None:
        assert self._run(tmp_path, self.CERTIFICATE, pinned=LEAF.upper()).returncode == 0

    def test_another_certificate_than_the_pinned_one_fails(self, tmp_path: Path) -> None:
        done = self._run(tmp_path, self.CERTIFICATE, pinned="f" * 40)
        assert done.returncode != 0
        assert "different certificate" in done.stderr.lower()

    @pytest.mark.skipif(shutil.which("codesign") is None, reason="needs macOS")
    def test_a_really_ad_hoc_signed_app_fails(self, tmp_path: Path) -> None:
        app = tmp_path / "Sia.app" / "Contents" / "MacOS"
        app.mkdir(parents=True)
        (tmp_path / "Sia.app" / "Contents" / "Info.plist").write_text(
            '<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleExecutable</key>'
            "<string>Sia</string><key>CFBundleIdentifier</key><string>ai.telekinesis.sia.app</string>"
            "</dict></plist>"
        )
        shutil.copy("/bin/ls", app / "Sia")
        subprocess.run(
            ["codesign", "--force", "--sign", "-", str(tmp_path / "Sia.app")],
            check=True,
            capture_output=True,
        )
        done = subprocess.run(
            ["bash", str(SCRIPTS / "check_signature.sh"), str(tmp_path / "Sia.app")],
            capture_output=True,
            text=True,
        )
        assert done.returncode != 0


class TestWhatTheReleaseWorkflowPublishes:
    """What an installed Sia trusts is the signed manifest: CI must write it and publish it."""

    WORKFLOW = (
        Path(__file__).resolve().parent.parent / ".github/workflows/release.yml"
    ).read_text()

    def test_it_signs_the_release_with_the_secret_key(self) -> None:
        assert "python -m sia.installer.package" in self.WORKFLOW
        assert "SIA_SIGNING_P12: ${{ secrets.SIA_SIGNING_P12 }}" in self.WORKFLOW

    def test_it_publishes_the_signed_folder_and_nothing_loose(self) -> None:
        publish = self.WORKFLOW.split("- name: Publish")[1].split("sync:")[0]
        assert "dist/*" in publish
        assert (
            "Sia.app.zip.sha256" not in publish
        )  # a hash that travels with the file proves nothing

    def test_the_manifest_is_signed_after_the_release_commit_exists(self) -> None:
        # The manifest names the commit; signing before the version commit would name the wrong one.
        assert self.WORKFLOW.index("Commit the version to main") < self.WORKFLOW.index(
            "Sign the release"
        )
