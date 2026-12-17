"""The update chain: authenticate, stage, swap, health-check, roll back.

Each case breaks the chain at one place and looks at what is left on the (temporary) machine: the
guarantee is that an update which fails leaves the installed Sia as it was, or puts it back, and
that nothing downloaded runs before it has been authenticated.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import json
import plistlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

from sia.config import InstallerSettings
from sia.installer.commands import CommandResult
from sia.installer.download import Downloader, DownloadError
from sia.installer.errors import SetupError
from sia.installer.fetch import ReleaseFetcher
from sia.installer.macapp import AppInstaller, AppSignature
from sia.installer.package import ReleasePackager
from sia.installer.release import (
    Manifest,
    ManifestWriter,
    ReleaseRejected,
    ReleaseVerifier,
    Version,
)
from sia.installer.reporter import Reporter
from sia.installer.trust import ReleaseTrust
from sia.installer.update import (
    Outcome,
    ReleaseCache,
    UpdateTransaction,
)
from sia.server.daemon import DaemonStatus

ROOT = Path(__file__).resolve().parents[1]


class Identity:
    """A throw-away signing identity, standing in for the real one (whose key CI alone holds)."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test Signing")])
        now = datetime.datetime.now(datetime.UTC)
        self.certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=30))
            .sign(self.key, hashes.SHA256())
        )

    @property
    def p12(self) -> bytes:
        return pkcs12.serialize_key_and_certificates(
            b"t", self.key, self.certificate, None, serialization.BestAvailableEncryption(b"pw")
        )

    def sign(self, manifest: bytes) -> bytes:
        return ManifestWriter.sign(manifest, self.p12, "pw", trusted=self.certificate)

    @property
    def verifier(self) -> ReleaseVerifier:
        return ReleaseVerifier(self.certificate.public_key())  # type: ignore[arg-type]


class TestThePinnedIdentity:
    def test_the_pinned_certificate_is_the_one_the_app_is_signed_with(self):
        leaf = (ROOT / "app" / "signing-leaf.txt").read_text().strip()
        assert ReleaseTrust.leaf_hash() == leaf

    def test_a_release_signed_with_any_other_key_is_refused_by_the_signer_itself(self):
        other = Identity()
        with pytest.raises(ReleaseRejected, match=r"pinned"):
            ManifestWriter.sign(b"{}", other.p12, "pw")  # default trust: the pinned certificate

    def test_the_pinned_key_does_not_verify_a_signature_from_another_key(self):
        other = Identity()
        document = ManifestWriter.build(Version.parse("0.2.0"), "abc1234", [])
        with pytest.raises(ReleaseRejected, match=r"signature"):
            ReleaseVerifier().verify(document, other.sign(document))


def release_files(tmp_path: Path, version: str = "0.2.0") -> dict[str, Path]:
    directory = tmp_path / f"release-{version}"
    directory.mkdir(exist_ok=True)
    files = {
        "Sia.app.zip": b"app-" + version.encode(),
        f"sia-{version}-py3-none-any.whl": b"wheel-" + version.encode(),
        "requirements.lock": b"pins",
    }
    paths = {}
    for name, data in files.items():
        paths[name] = directory / name
        paths[name].write_bytes(data)
    return paths


def manifest_for(version: str, paths: dict[str, Path], commit: str = "abc1234") -> bytes:
    return ManifestWriter.build(Version.parse(version), commit, list(paths.values()))


class TestTheManifest:
    def test_a_signed_manifest_is_read_and_its_files_checked(self, tmp_path):
        identity = Identity()
        paths = release_files(tmp_path)
        document = manifest_for("0.2.0", paths)
        manifest = identity.verifier.verify(document, identity.sign(document))
        assert str(manifest.version) == "0.2.0" and set(manifest.files) == set(paths)
        for name, path in paths.items():
            identity.verifier.check_file(manifest, name, path)

    def test_one_changed_byte_of_the_manifest_breaks_the_signature(self, tmp_path):
        identity = Identity()
        document = manifest_for("0.2.0", release_files(tmp_path))
        signature = identity.sign(document)
        with pytest.raises(ReleaseRejected, match=r"signature"):
            identity.verifier.verify(document.replace(b"0.2.0", b"0.9.9", 1), signature)

    def test_a_signature_that_is_not_one_is_refused_not_crashed_on(self, tmp_path):
        identity = Identity()
        document = manifest_for("0.2.0", release_files(tmp_path))
        for junk in (b"", b"x" * 256, b"\x00" * 3):
            with pytest.raises(ReleaseRejected):
                identity.verifier.verify(document, junk)

    def test_a_file_whose_bytes_changed_is_not_used(self, tmp_path):
        identity = Identity()
        paths = release_files(tmp_path)
        document = manifest_for("0.2.0", paths)
        manifest = identity.verifier.verify(document, identity.sign(document))
        paths["Sia.app.zip"].write_bytes(b"app-0.2.0 plus something else")
        with pytest.raises(ReleaseRejected, match="does not match"):
            identity.verifier.check_file(manifest, "Sia.app.zip", paths["Sia.app.zip"])

    def test_a_same_size_file_with_other_content_is_not_used_either(self, tmp_path):
        identity = Identity()
        paths = release_files(tmp_path)
        document = manifest_for("0.2.0", paths)
        manifest = identity.verifier.verify(document, identity.sign(document))
        data = paths["Sia.app.zip"].read_bytes()
        paths["Sia.app.zip"].write_bytes(bytes([data[0] ^ 1]) + data[1:])
        with pytest.raises(ReleaseRejected):
            identity.verifier.check_file(manifest, "Sia.app.zip", paths["Sia.app.zip"])

    def test_a_file_the_release_does_not_list_is_never_used(self, tmp_path):
        identity = Identity()
        document = manifest_for("0.2.0", release_files(tmp_path))
        manifest = identity.verifier.verify(document, identity.sign(document))
        with pytest.raises(ReleaseRejected, match="not part of"):
            manifest.entry("evil.sh")

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda d: d.update(schema=2),
            lambda d: d.update(tag="v9.9.9"),
            lambda d: d.update(version="latest", tag="vlatest"),
            lambda d: d.update(commit="not a commit"),
            lambda d: d.update(files={}),
            lambda d: d.update(files={"../escape": {"sha256": "0" * 64, "size": 1}}),
            lambda d: d.update(files={"a/b": {"sha256": "0" * 64, "size": 1}}),
            lambda d: d.update(files={"ok": {"sha256": "zz", "size": 1}}),
            lambda d: d.update(files={"ok": {"sha256": "0" * 64, "size": -1}}),
            lambda d: d.update(files={"ok": {"sha256": "0" * 64, "size": True}}),
        ],
    )
    def test_a_signed_but_malformed_manifest_is_still_refused(self, tmp_path, mutate):
        identity = Identity()
        document = json.loads(manifest_for("0.2.0", release_files(tmp_path)))
        mutate(document)
        raw = json.dumps(document).encode()
        with pytest.raises(ReleaseRejected):
            identity.verifier.verify(raw, identity.sign(raw))

    def test_versions_compare_as_numbers_and_an_older_release_is_never_offered(self, tmp_path):
        identity = Identity()
        paths = release_files(tmp_path)
        document = manifest_for("0.10.0", paths)
        manifest = identity.verifier.verify(document, identity.sign(document))
        verifier = identity.verifier
        assert verifier.check_newer(manifest, Version.parse("0.9.0"))
        assert not verifier.check_newer(manifest, Version.parse("0.10.0"))  # the same: not again
        assert not verifier.check_newer(manifest, Version.parse("0.11.0"))  # older: a downgrade

    def test_the_same_files_always_give_the_same_manifest_bytes(self, tmp_path):
        paths = release_files(tmp_path)
        assert manifest_for("0.2.0", paths) == manifest_for("0.2.0", dict(reversed(paths.items())))


class TestDownloadsStayOnTheAllowedHosts:
    def downloader(self, handler, hosts=("github.com", "objects.githubusercontent.com")):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        return Downloader(client, Reporter(), hosts)

    def test_a_redirect_to_another_host_is_refused(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "github.com":
                return httpx.Response(302, headers={"location": "https://evil.example/x"})
            return httpx.Response(200, content=b"payload")

        with pytest.raises(DownloadError, match=r"evil\.example"):
            self.downloader(handler).data("https://github.com/a/b")

    def test_plain_http_is_refused_even_on_an_allowed_host(self):
        handler = lambda request: httpx.Response(200, content=b"x")  # noqa: E731
        with pytest.raises(DownloadError):
            self.downloader(handler).data("http://github.com/a")

    def test_the_allowed_redirect_chain_of_a_real_release_works(self, tmp_path):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "github.com":
                return httpx.Response(
                    302, headers={"location": "https://objects.githubusercontent.com/x"}
                )
            return httpx.Response(200, content=b"payload")

        target = tmp_path / "f"
        self.downloader(handler).save("https://github.com/a/b", target, "f")
        assert target.read_bytes() == b"payload"


class FakeRunner:
    """Pretends to be macOS and uv: records every command, and fails the ones a test names."""

    def __init__(self, bundle_version: str = "0.2.0") -> None:
        self.commands: list[list[str]] = []
        self.fail: set[str] = set()
        self.bundle_version = bundle_version

    def run(self, args: Sequence[str]) -> CommandResult:
        args = list(args)
        self.commands.append(args)
        if args[0] in self.fail or (args[0] == "codesign" and self._requirement(args) in self.fail):
            return CommandResult(1, "", f"{args[0]} refused")
        if args[0] == "ditto":
            app = Path(args[-1]) / "Sia.app" / "Contents"
            app.mkdir(parents=True)
            (app / "Info.plist").write_bytes(
                plistlib.dumps({"CFBundleShortVersionString": self.bundle_version})
            )
            (app / "marker").write_text(f"new-{self.bundle_version}")
        return CommandResult(0, "", "")

    def start(self, args: Sequence[str]) -> bool:
        return True

    @staticmethod
    def _requirement(args: list[str]) -> str:
        return "codesign-requirement" if any(a.startswith("-R=") for a in args) else "codesign-seal"

    def ran(self, program: str) -> list[list[str]]:
        return [c for c in self.commands if c[0] == program]


class TestTheAppSignature:
    def test_the_check_asks_for_the_pinned_certificate_and_nothing_else(self, tmp_path):
        runner = FakeRunner()
        AppSignature(runner).check(tmp_path)
        seal, requirement = runner.commands
        assert "--deep" in seal and "--strict" in seal
        assert f'-R=certificate leaf = H"{ReleaseTrust.leaf_hash()}"' in requirement

    @pytest.mark.parametrize("failing", ["codesign-seal", "codesign-requirement"])
    def test_an_unsealed_or_wrongly_signed_app_is_refused(self, tmp_path, failing):
        runner = FakeRunner()
        runner.fail.add(failing)
        with pytest.raises(SetupError, match=r"not installed"):
            AppSignature(runner).check(tmp_path)


class FakeDownloader:
    """Serves a release from memory, and lets a test change what it serves."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.fail_on: set[str] = set()
        self.asked: list[str] = []

    def data(self, url: str) -> bytes:
        self.asked.append(url)
        name = url.rsplit("/", 1)[-1]
        if name in self.fail_on:
            raise DownloadError(url, 503)
        return self.files[name]

    def save(self, url: str, destination: Path, label: str) -> None:
        self.asked.append(url)
        name = url.rsplit("/", 1)[-1]
        if name in self.fail_on:
            raise DownloadError(url, 503)
        destination.write_bytes(self.files[name])


class FakePackages:
    """The Python package as the machine has it: a version, and what an install does to it."""

    def __init__(self, version: str) -> None:
        self.version = version
        self.installs: list[str] = []
        self.preflights = 0
        self.fail_preflight = False
        self.fail_install_of: set[str] = set()

    def preflight(self, wheel: Path, constraints: Path, workdir: Path, version: Version) -> None:
        self.preflights += 1
        if self.fail_preflight:
            raise SetupError("the new package does not import")

    def install(self, wheel: Path, constraints: Path) -> None:
        version = wheel.name.split("-")[1]
        self.installs.append(version)
        if version in self.fail_install_of:
            raise SetupError("uv could not install it")
        self.version = version


class FakeServer:
    """The server: it reports whatever version the package has when it was last started."""

    def __init__(self, packages: FakePackages) -> None:
        self.packages = packages
        self.running_version: str | None = packages.version
        self.stops = 0
        self.starts = 0
        self.never_healthy = False

    def stop(self) -> None:
        self.stops += 1
        self.running_version = None

    def start(self) -> None:
        self.starts += 1
        self.running_version = self.packages.version

    def status(self) -> DaemonStatus:
        if self.running_version is None or self.never_healthy:
            return DaemonStatus(running=False)
        return DaemonStatus(running=True, state="ready", version=self.running_version)


@dataclass
class Machine:
    """Everything an update touches, in a temporary folder, with the old Sia 0.1.0 installed."""

    tmp_path: Path
    identity: Identity = field(default_factory=Identity)
    runner: FakeRunner = field(default_factory=FakeRunner)
    downloader: FakeDownloader = field(default_factory=FakeDownloader)

    def __post_init__(self) -> None:
        self.settings = InstallerSettings(app_dir=self.tmp_path / "Applications")
        self.app = self.settings.app_dir / "Sia.app"  # type: ignore[operator]
        (self.app / "Contents").mkdir(parents=True)
        (self.app / "Contents" / "marker").write_text("old-0.1.0")
        self.packages = FakePackages("0.1.0")
        self.server = FakeServer(self.packages)
        self.cache = ReleaseCache(self.tmp_path / "releases")
        old = self.tmp_path / "old"
        old.mkdir()
        (old / "sia-0.1.0-py3-none-any.whl").write_bytes(b"w")
        (old / "requirements.lock").write_bytes(b"c")
        self.cache.put(
            Version.parse("0.1.0"), old / "sia-0.1.0-py3-none-any.whl", old / "requirements.lock"
        )
        self.publish("0.2.0")

    def publish(self, version: str, sign_with: Identity | None = None) -> None:
        paths = release_files(self.tmp_path, version)
        document = manifest_for(version, paths)
        self.downloader.files = {name: path.read_bytes() for name, path in paths.items()}
        self.downloader.files["manifest.json"] = document
        self.downloader.files["manifest.json.sig"] = (sign_with or self.identity).sign(document)
        self.runner.bundle_version = version

    def transaction(self, installed: str = "0.1.0", **overrides: Any) -> UpdateTransaction:
        fetcher = ReleaseFetcher(
            self.settings,
            self.downloader,
            self.identity.verifier,
        )
        apps = AppInstaller(self.settings, installed, self.runner, fetcher, Reporter())
        clock = iter(range(0, 10_000))
        return UpdateTransaction(
            self.settings, fetcher, apps, self.packages, self.server, self.cache, Reporter(),
            self.tmp_path / "work", Version.parse(installed),
            sleep=lambda _s: None, clock=lambda: float(next(clock)),
            **overrides,
        )  # fmt: skip

    def untouched(self) -> bool:
        """The old installation, exactly: the app, the package, the server."""
        return (
            (self.app / "Contents" / "marker").read_text() == "old-0.1.0"
            and self.packages.version == "0.1.0"
            and self.packages.installs == []
            and self.server.stops == 0
            and self.server.running_version == "0.1.0"
            and not (self.app.parent / ".Sia.app.previous").exists()
            and not (self.app.parent / ".Sia.app.staging").exists()
        )


@pytest.fixture(name="machine")
def machine_fixture(tmp_path):
    return Machine(tmp_path)


class TestAGoodUpdate:
    def test_everything_is_replaced_and_the_server_reports_the_new_version(self, machine):
        result = machine.transaction().run()
        assert result.outcome is Outcome.UPDATED, result.message
        assert (machine.app / "Contents" / "marker").read_text() == "new-0.2.0"
        assert machine.packages.version == "0.2.0" and machine.server.running_version == "0.2.0"
        assert not (machine.app.parent / ".Sia.app.previous").exists()

    def test_the_release_is_kept_for_rolling_back_the_next_one_and_the_old_is_dropped(
        self, machine
    ):
        machine.transaction().run()
        assert machine.cache.get(Version.parse("0.2.0")) is not None
        assert machine.cache.get(Version.parse("0.1.0")) is None

    def test_nothing_is_run_before_the_release_has_been_authenticated(self, machine):
        machine.transaction().run()
        first_install = next(i for i, c in enumerate(machine.runner.commands) if c[0] == "pkill")
        checked = [c[0] for c in machine.runner.commands[:first_install]]
        assert checked.index("ditto") < checked.index("codesign")  # unpacked only to be checked
        assert machine.packages.preflights == 1  # and the package tried apart from the live one

    def test_up_to_date_changes_nothing(self, machine):
        result = machine.transaction(installed="0.2.0").run()
        assert result.outcome is Outcome.UP_TO_DATE and machine.untouched()

    def test_check_only_changes_nothing(self, machine):
        result = machine.transaction().run(check_only=True)
        assert result.outcome is Outcome.AVAILABLE and machine.untouched()
        assert not any("Sia.app.zip" in url for url in machine.downloader.asked)


class TestAnUpdateThatCannotBeTrustedChangesNothing:
    def test_a_manifest_signed_by_another_key_is_rejected_before_anything_is_downloaded(
        self, machine
    ):
        machine.publish("0.2.0", sign_with=Identity())
        result = machine.transaction().run()
        assert result.outcome is Outcome.REJECTED and machine.untouched()
        assert not any(
            url.endswith(".zip") or url.endswith(".whl") for url in machine.downloader.asked
        )

    def test_a_tampered_app_zip_is_rejected(self, machine):
        machine.downloader.files["Sia.app.zip"] = b"not the app"
        result = machine.transaction().run()
        assert result.outcome is Outcome.REJECTED and machine.untouched()
        assert machine.runner.ran("ditto") == []  # not even unpacked

    def test_a_tampered_wheel_is_rejected_before_it_is_installed_anywhere(self, machine):
        machine.downloader.files["sia-0.2.0-py3-none-any.whl"] = b"malicious"
        result = machine.transaction().run()
        assert result.outcome is Outcome.REJECTED and machine.untouched()
        assert machine.packages.preflights == 0

    def test_a_tampered_constraints_file_is_rejected(self, machine):
        machine.downloader.files["requirements.lock"] = b"evil==1"
        assert machine.transaction().run().outcome is Outcome.REJECTED
        assert machine.untouched()

    def test_an_old_signed_release_is_not_a_way_back_to_a_vulnerable_version(self, machine):
        machine.publish("0.0.9")
        result = machine.transaction().run()
        assert result.outcome is Outcome.UP_TO_DATE and machine.untouched()

    def test_a_release_with_two_python_packages_is_ambiguous_and_refused(self, machine):
        paths = release_files(machine.tmp_path, "0.2.0")
        extra = paths["requirements.lock"].parent / "sia-0.2.0-evil-py3-none-any.whl"
        extra.write_bytes(b"x")
        document = manifest_for("0.2.0", {**paths, extra.name: extra})
        machine.downloader.files["manifest.json"] = document
        machine.downloader.files["manifest.json.sig"] = machine.identity.sign(document)
        machine.downloader.files[extra.name] = b"x"
        assert machine.transaction().run().outcome is Outcome.REJECTED and machine.untouched()

    @pytest.mark.parametrize("failing", ["codesign-seal", "codesign-requirement"])
    def test_an_app_that_is_not_signed_with_sias_certificate_is_refused(self, machine, failing):
        machine.runner.fail.add(failing)
        result = machine.transaction().run()
        assert result.outcome is Outcome.FAILED and machine.untouched()
        assert "Nothing was changed" in result.message

    def test_an_app_that_says_another_version_than_the_signed_release_is_refused(self, machine):
        machine.runner.bundle_version = "0.1.5"  # a validly signed but older app, swapped in
        result = machine.transaction().run()
        assert result.outcome is Outcome.FAILED and machine.untouched()

    def test_an_app_zip_that_cannot_be_unpacked_leaves_the_old_app(self, machine):
        machine.runner.fail.add("ditto")
        assert machine.transaction().run().outcome is Outcome.FAILED and machine.untouched()

    def test_a_package_that_does_not_import_is_found_before_the_live_one_is_touched(self, machine):
        machine.packages.fail_preflight = True
        result = machine.transaction().run()
        assert result.outcome is Outcome.FAILED and machine.untouched()

    def test_a_download_that_fails_midway_leaves_everything(self, machine):
        machine.downloader.fail_on.add("sia-0.2.0-py3-none-any.whl")
        assert machine.transaction().run().outcome is Outcome.FAILED and machine.untouched()

    def test_no_answer_from_the_release_server_is_not_a_reason_to_change_anything(self, machine):
        machine.downloader.fail_on.add("manifest.json")
        assert machine.transaction().run().outcome is Outcome.FAILED and machine.untouched()


class TestAFailureAfterTheSwapStartedIsRolledBack:
    def assert_old_is_back(self, machine, result):
        assert result.outcome is Outcome.ROLLED_BACK, result.message
        assert (machine.app / "Contents" / "marker").read_text() == "old-0.1.0"
        assert machine.packages.version == "0.1.0" and machine.server.running_version == "0.1.0"
        assert not (machine.app.parent / ".Sia.app.previous").exists()

    def test_a_package_install_that_fails_puts_the_old_app_and_package_back(self, machine):
        machine.packages.fail_install_of.add("0.2.0")
        result = machine.transaction().run()
        self.assert_old_is_back(machine, result)
        assert machine.packages.installs == ["0.2.0", "0.1.0"]

    def test_a_server_that_never_reports_the_new_version_is_rolled_back(self, machine):
        class Stuck(FakeServer):
            def status(self) -> DaemonStatus:
                found = super().status()
                if found.version == "0.2.0":
                    return DaemonStatus(running=True, state="ready", version="0.1.0")  # still old
                return found

        machine.server = Stuck(machine.packages)
        self.assert_old_is_back(machine, machine.transaction().run())

    def test_a_server_whose_model_failed_to_load_is_not_healthy(self, machine):
        class Broken(FakeServer):
            def status(self) -> DaemonStatus:
                found = super().status()
                if found.version == "0.2.0":
                    return DaemonStatus(running=True, state="failed", version="0.2.0")
                return found

        machine.server = Broken(machine.packages)
        self.assert_old_is_back(machine, machine.transaction().run())

    def test_a_swap_that_cannot_rename_restores_the_old_app(self, machine, monkeypatch):
        real = Path.rename

        def refuse(self: Path, target: Any) -> Path:
            if self.name == "Sia.app" and ".Sia.app.staging" in str(self):
                raise OSError("disk full")
            return real(self, target)

        monkeypatch.setattr(Path, "rename", refuse)
        result = machine.transaction().run()
        assert result.outcome is Outcome.ROLLED_BACK, result.message
        assert (machine.app / "Contents" / "marker").read_text() == "old-0.1.0"

    def test_a_rollback_that_fails_says_so_and_what_to_do(self, machine):
        machine.packages.fail_install_of.update({"0.2.0", "0.1.0"})
        result = machine.transaction().run()
        assert result.outcome is Outcome.ROLLBACK_FAILED
        assert "package" in result.message
        assert (machine.app / "Contents" / "marker").read_text() == "old-0.1.0"  # the app still did

    def test_with_no_kept_package_the_message_says_how_to_repair(self, machine):
        machine.cache = ReleaseCache(machine.tmp_path / "empty")  # the first update of this kind
        (machine.tmp_path / "empty").mkdir()
        machine.packages.fail_install_of.add("0.2.0")
        result = machine.transaction().run()
        assert result.outcome is Outcome.ROLLBACK_FAILED and "install.sh" in result.message

    def test_only_one_update_runs_at_a_time(self, machine):
        import fcntl

        work = machine.tmp_path / "work"
        work.mkdir()
        with (work / "update.lock").open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            result = machine.transaction().run()
        assert result.outcome is Outcome.FAILED and "running" in result.message
        assert machine.untouched()

    def test_the_working_folder_is_empty_afterwards_whatever_happened(self, machine):
        machine.packages.fail_install_of.add("0.2.0")
        machine.transaction().run()
        assert [p for p in (machine.tmp_path / "work").iterdir() if p.name != "update.lock"] == []


def test_the_installed_app_is_never_replaced_by_the_staged_one_until_it_passed(machine):
    """The invariant behind every case above, stated once: no signature, no swap."""
    machine.runner.fail.add("codesign-requirement")
    machine.transaction().run()
    assert machine.runner.ran("pkill") == []  # the running app was not even asked to quit


def test_a_namespace_is_not_a_release():
    assert not hasattr(SimpleNamespace(), "version")
    assert Manifest.NAME == "manifest.json" and hashlib.sha256(b"").hexdigest()


SHA = "0123456789abcdef0123456789abcdef01234567"


class TestPackager:
    """CI's packager writes what an installed Sia accepts, and refuses what it would refuse."""

    @pytest.fixture
    def folder(self, tmp_path: Path) -> Path:
        (tmp_path / "Sia.app.zip").write_bytes(b"app")
        (tmp_path / "sia-1.2.3-py3-none-any.whl").write_bytes(b"wheel")
        (tmp_path / "requirements.lock").write_bytes(b"pins")
        return tmp_path

    def test_it_signs_a_folder_and_the_result_verifies(self, folder: Path) -> None:
        identity = Identity()
        manifest = ReleasePackager(trusted=identity.certificate).package(
            folder, Version.parse("1.2.3"), SHA, identity.p12, "pw"
        )
        assert manifest.version == Version.parse("1.2.3")
        assert set(manifest.files) == {
            "Sia.app.zip",
            "sia-1.2.3-py3-none-any.whl",
            "requirements.lock",
        }
        # Read back the way an installed Sia reads it.
        signed = (folder / Manifest.NAME).read_bytes()
        assert identity.verifier.verify(signed, (folder / Manifest.SIGNATURE).read_bytes())

    def test_a_key_that_is_not_the_pinned_one_signs_nothing(self, folder: Path) -> None:
        with pytest.raises(ReleaseRejected, match="pinned"):
            ReleasePackager().package(folder, Version.parse("1.2.3"), SHA, Identity().p12, "pw")
        assert not (folder / Manifest.NAME).exists()

    def test_a_missing_file_is_refused(self, folder: Path) -> None:
        (folder / "requirements.lock").unlink()
        with pytest.raises(ReleaseRejected, match=r"requirements\.lock"):
            ReleasePackager().files(folder)

    def test_two_packages_are_refused(self, folder: Path) -> None:
        (folder / "sia-0.0.1-py3-none-any.whl").write_bytes(b"old")
        with pytest.raises(ReleaseRejected, match="one Python package"):
            ReleasePackager().files(folder)

    def test_a_manifest_for_another_version_is_refused(self, folder: Path) -> None:
        identity = Identity()
        packager = ReleasePackager(trusted=identity.certificate)
        packager.package(folder, Version.parse("1.2.3"), SHA, identity.p12, "pw")
        with pytest.raises(ReleaseRejected, match=r"not 1\.2\.4"):
            packager.check(folder, Version.parse("1.2.4"))

    def test_a_file_changed_after_signing_is_refused(self, folder: Path) -> None:
        identity = Identity()
        packager = ReleasePackager(trusted=identity.certificate)
        packager.package(folder, Version.parse("1.2.3"), SHA, identity.p12, "pw")
        (folder / "Sia.app.zip").write_bytes(b"evil")
        with pytest.raises(ReleaseRejected, match="does not match"):
            packager.check(folder, Version.parse("1.2.3"))

    def test_the_command_reads_the_key_from_the_environment(
        self, folder: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SIA_SIGNING_P12", raising=False)
        with pytest.raises(SystemExit, match="SIA_SIGNING_P12"):
            ReleasePackager.main(["--dir", str(folder), "--version", "1.2.3", "--commit", SHA])
        monkeypatch.setenv("SIA_SIGNING_P12", base64.b64encode(Identity().p12).decode())
        monkeypatch.setenv("SIA_SIGNING_PASSWORD", "pw")
        with pytest.raises(SystemExit, match="Release refused"):
            ReleasePackager.main(["--dir", str(folder), "--version", "1.2.3", "--commit", SHA])
