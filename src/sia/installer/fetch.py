"""Getting a release: its signed manifest first, then only the files the manifest lists."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from sia.config import InstallerSettings
from sia.installer.download import DownloadError
from sia.installer.errors import AppNotPublished
from sia.installer.release import Manifest, ReleaseRejected, ReleaseVerifier, Version


class Downloading(Protocol):
    """What the fetcher needs from a downloader."""

    def data(self, url: str) -> bytes:
        """A small file's bytes."""

    def save(self, url: str, destination: Path, label: str) -> None:
        """Download ``url`` to ``destination``."""


class ReleaseFetcher:
    """Downloads and authenticates a release. Nothing it returns has been run."""

    def __init__(
        self, settings: InstallerSettings, downloader: Downloading, verifier: ReleaseVerifier
    ) -> None:
        """Create it from where releases are, how to download, and whom to trust."""
        self._settings = settings
        self._downloader = downloader
        self._verifier = verifier

    @property
    def verifier(self) -> ReleaseVerifier:
        """What decides whether a release or a file of it is genuine."""
        return self._verifier

    def manifest(self, version: Version | None = None) -> Manifest:
        """The signed manifest of ``version`` (the newest release if none is given).

        Raises:
            AppNotPublished: If there is no such release.
            ReleaseRejected: If its signature is not Sia's, or it is not valid, or it is for
                another version than the one asked for.
        """

        def url(asset: str) -> str:
            if version is None:
                return self._settings.latest_url.format(asset=asset)
            return self._settings.release_url.format(version=version, asset=asset)

        try:
            manifest = self._downloader.data(url(Manifest.NAME))
            signature = self._downloader.data(url(Manifest.SIGNATURE))
        except DownloadError as error:
            if error.status == 404:
                raise AppNotPublished(f"There is no release to install yet ({error}).") from error
            raise
        verified = self._verifier.verify(manifest, signature)
        if version is not None and verified.version != version:
            raise ReleaseRejected(
                f"Asked for version {version}, the signed release says {verified.version}."
            )
        return verified

    def fetch(self, manifest: Manifest, name: str, directory: Path) -> Path:
        """Download ``name`` of the release into ``directory`` and check it against the manifest.

        Raises:
            ReleaseRejected: If the release does not list it, or it does not match.
        """
        manifest.entry(name)  # an unlisted file is never even downloaded
        destination = directory / name
        url = self._settings.release_url.format(version=manifest.version, asset=name)
        self._downloader.save(url, destination, name)
        self._verifier.check_file(manifest, name, destination)
        return destination
