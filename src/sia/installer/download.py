"""Downloading files, with a progress bar."""

from __future__ import annotations

from pathlib import Path

import httpx

from sia.installer.errors import SetupError
from sia.installer.reporter import Reporter


class DownloadError(SetupError):
    """A download did not complete.

    Attributes:
        status: The HTTP status the server answered with, or ``None`` if it never did.
    """

    def __init__(self, url: str, status: int | None, detail: str = "") -> None:
        """Describe a failed download.

        Args:
            url: What was being fetched.
            status: The HTTP status, if there was one.
            detail: Extra explanation, such as a network error.
        """
        reason = f"HTTP {status}" if status is not None else detail or "no answer"
        super().__init__(f"Could not download {url} ({reason}).")
        self.status = status


class Downloader:
    """Fetches files over HTTP, following redirects (release downloads redirect)."""

    def __init__(
        self,
        client: httpx.Client,
        reporter: Reporter,
        hosts: tuple[str, ...] | None = None,
    ) -> None:
        """Create a downloader.

        Args:
            client: The HTTP client to use.
            reporter: Where to show progress.
            hosts: If given, the only hosts a download may come from, over https, at every
                redirect and in the end. ``None`` allows any (other downloads, such as Ollama's).
        """
        self._client = client
        self._reporter = reporter
        self._hosts = hosts

    def _check_route(self, url: str, response: httpx.Response) -> None:
        """Refuse a download that went through, or ended at, an address that is not allowed."""
        if self._hosts is None:
            return
        for hop in [*response.history, response]:
            address = hop.url
            if address.scheme != "https" or address.host not in self._hosts:
                raise DownloadError(url, None, f"it was served from {address.host}, not allowed")

    def save(self, url: str, destination: Path, label: str) -> None:
        """Download ``url`` to ``destination``.

        Args:
            url: What to fetch.
            destination: File to write.
            label: What to call it in the progress line.

        Raises:
            DownloadError: If the server refuses or the connection fails.
        """
        try:
            with self._client.stream("GET", url, follow_redirects=True) as response:
                if response.status_code != httpx.codes.OK:
                    raise DownloadError(url, response.status_code)
                self._check_route(url, response)
                total = int(response.headers.get("content-length", 0))
                received = 0
                with destination.open("wb") as handle:
                    for chunk in response.iter_bytes():
                        handle.write(chunk)
                        received += len(chunk)
                        if total:
                            self._reporter.progress(f"downloading {label}", received / total)
        except httpx.HTTPError as error:
            raise DownloadError(url, None, str(error)) from error

    def text(self, url: str) -> str:
        """Fetch a small text file.

        Raises:
            DownloadError: If the server refuses or the connection fails.
        """
        try:
            response = self._client.get(url, follow_redirects=True)
        except httpx.HTTPError as error:
            raise DownloadError(url, None, str(error)) from error
        if response.status_code != httpx.codes.OK:
            raise DownloadError(url, response.status_code)
        self._check_route(url, response)
        return response.text

    def data(self, url: str) -> bytes:
        """Fetch a small file as bytes (a manifest, a signature).

        Raises:
            DownloadError: If the server refuses or the connection fails.
        """
        try:
            response = self._client.get(url, follow_redirects=True)
        except httpx.HTTPError as error:
            raise DownloadError(url, None, str(error)) from error
        if response.status_code != httpx.codes.OK:
            raise DownloadError(url, response.status_code)
        self._check_route(url, response)
        return response.content
