"""A release is what a signed manifest says it is: nothing else is trusted.

CI writes a manifest (the version, the commit and the SHA-256 of every file of the release), signs
it with the "Sia Signing" key, and publishes both. The installed Sia checks the signature against
its pinned certificate (:mod:`sia.installer.trust`) **before reading anything in the manifest**,
then checks every downloaded file against it. A file that is not listed, is a different size or has
another hash is never used. Nothing downloaded is run until all of this has passed.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12

from sia.installer.errors import SetupError
from sia.installer.trust import PublicKey, ReleaseTrust


class ReleaseRejected(SetupError):
    """A release was not accepted. Nothing of it was installed."""


@dataclass(frozen=True, order=True)
class Version:
    """A release number such as ``0.1.7``, compared the way people expect (0.10 is after 0.9)."""

    parts: tuple[int, ...]

    PATTERN: ClassVar[re.Pattern[str]] = re.compile(r"^v?(\d+(?:\.\d+){1,3})$")

    @classmethod
    def parse(cls, text: str) -> Version:
        """Read ``0.1.7`` or ``v0.1.7``.

        Raises:
            ReleaseRejected: If it is not a version.
        """
        found = cls.PATTERN.match(text.strip())
        if found is None:
            raise ReleaseRejected(f"{text!r} is not a version number.")
        return cls(tuple(int(part) for part in found.group(1).split(".")))

    def __str__(self) -> str:
        """The number without a ``v``."""
        return ".".join(str(part) for part in self.parts)

    @property
    def tag(self) -> str:
        """The git tag of the release."""
        return f"v{self}"


@dataclass(frozen=True)
class FileEntry:
    """One file of a release, as the manifest lists it."""

    name: str
    sha256: str
    size: int


@dataclass(frozen=True)
class Manifest:
    """What a release contains.

    Attributes:
        version: The release number.
        commit: The git commit the release was built from.
        files: The release's files by name.
    """

    version: Version
    commit: str
    files: dict[str, FileEntry]

    SCHEMA: ClassVar[int] = 1
    NAME: ClassVar[str] = "manifest.json"
    SIGNATURE: ClassVar[str] = "manifest.json.sig"
    SAFE_NAME: ClassVar[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
    SHA256: ClassVar[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")

    @classmethod
    def parse(cls, data: bytes) -> Manifest:
        """Read a manifest strictly: anything unexpected is a rejection, not a default.

        Raises:
            ReleaseRejected: If it is not exactly the format this version of Sia understands.
        """
        try:
            raw = json.loads(data)
        except ValueError as error:
            raise ReleaseRejected("The release manifest is not readable.") from error
        if not isinstance(raw, dict) or raw.get("schema") != cls.SCHEMA:
            raise ReleaseRejected("The release manifest is of a kind this Sia does not know.")
        files: dict[str, FileEntry] = {}
        listed = raw.get("files")
        if not isinstance(listed, dict) or not listed:
            raise ReleaseRejected("The release manifest lists no files.")
        for name, entry in listed.items():
            if not cls.SAFE_NAME.match(name) or not isinstance(entry, dict):
                raise ReleaseRejected(f"The release manifest has an unsafe file name: {name!r}.")
            digest, size = entry.get("sha256"), entry.get("size")
            if not (isinstance(digest, str) and cls.SHA256.match(digest)):
                raise ReleaseRejected(f"The manifest's hash for {name} is not a SHA-256.")
            if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                raise ReleaseRejected(f"The manifest's size for {name} is not a size.")
            files[name] = FileEntry(name, digest, size)
        commit = raw.get("commit")
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{7,64}", commit):
            raise ReleaseRejected("The release manifest has no commit.")
        version = Version.parse(str(raw.get("version", "")))
        if raw.get("tag") != version.tag:
            raise ReleaseRejected("The release manifest's tag and version disagree.")
        return cls(version, commit, files)

    def entry(self, name: str) -> FileEntry:
        """The listing of ``name``.

        Raises:
            ReleaseRejected: If the release does not list it.
        """
        found = self.files.get(name)
        if found is None:
            raise ReleaseRejected(f"{name} is not part of this signed release.")
        return found


class ManifestWriter:
    """Makes and signs the manifest of a release: the CI side."""

    @staticmethod
    def build(version: Version, commit: str, files: list[Path]) -> bytes:
        """The manifest for ``files`` (canonical JSON, so the same files give the same bytes)."""
        listing: dict[str, Any] = {}
        for path in sorted(files, key=lambda item: item.name):
            data = path.read_bytes()
            listing[path.name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        document = {
            "schema": Manifest.SCHEMA,
            "version": str(version),
            "tag": version.tag,
            "commit": commit,
            "files": listing,
        }
        return json.dumps(document, sort_keys=True, indent=2).encode() + b"\n"

    @staticmethod
    def sign(
        manifest: bytes,
        p12: bytes,
        password: str,
        trusted: x509.Certificate | None = None,
    ) -> bytes:
        """Sign ``manifest`` with the key in the PKCS#12 file (the release signing secret).

        The key stays in memory: it is never written to disk. The certificate in the file must be
        the pinned one, so a release signed with another key is refused here, not by every user.
        """
        key, certificate, _ = pkcs12.load_key_and_certificates(p12, password.encode())
        if key is None or certificate is None:
            raise ReleaseRejected("The signing file holds no key and certificate.")
        pinned = (trusted or ReleaseTrust.certificate()).fingerprint(hashes.SHA256())
        if certificate.fingerprint(hashes.SHA256()) != pinned:
            raise ReleaseRejected("The signing key is not the pinned Sia Signing certificate.")
        if isinstance(key, rsa.RSAPrivateKey):
            return key.sign(manifest, padding.PKCS1v15(), hashes.SHA256())
        if isinstance(key, ec.EllipticCurvePrivateKey):
            return key.sign(manifest, ec.ECDSA(hashes.SHA256()))
        raise ReleaseRejected("The signing key is of an unsupported kind.")


class ReleaseVerifier:
    """Decides whether a release may be installed. Reads nothing it has not authenticated."""

    CHUNK = 1 << 20

    def __init__(self, public_key: PublicKey | None = None) -> None:
        """Create it with the key to trust (the pinned one; tests pass their own)."""
        self._key = public_key or ReleaseTrust.public_key()

    def verify(self, manifest: bytes, signature: bytes) -> Manifest:
        """The manifest, if the pinned key signed exactly these bytes.

        Raises:
            ReleaseRejected: If the signature does not verify, or the manifest is not valid.
        """
        try:
            if isinstance(self._key, rsa.RSAPublicKey):
                self._key.verify(signature, manifest, padding.PKCS1v15(), hashes.SHA256())
            else:
                self._key.verify(signature, manifest, ec.ECDSA(hashes.SHA256()))
        except InvalidSignature as error:
            raise ReleaseRejected(
                "The release's signature is not Sia's, so it was not installed."
            ) from error
        return Manifest.parse(manifest)

    def check_newer(self, manifest: Manifest, installed: Version) -> bool:
        """Whether the release is newer than ``installed``.

        An older or equal one is never installed by an update: a signed release of last year with a
        known hole must not be offered again to someone who has the fixed one.
        """
        return manifest.version > installed

    def check_file(self, manifest: Manifest, name: str, path: Path) -> None:
        """Check a downloaded file against the manifest's entry for it.

        Raises:
            ReleaseRejected: If the release does not list it, or its size or hash differ.
        """
        entry = manifest.entry(name)
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as handle:
            while chunk := handle.read(self.CHUNK):
                digest.update(chunk)
                size += len(chunk)
        if size != entry.size or digest.hexdigest() != entry.sha256:
            raise ReleaseRejected(f"{name} does not match the signed release, so it was not used.")
