"""What Sia itself put on this computer, so uninstalling removes that and nothing else."""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

logger = logging.getLogger(__name__)


class InstallRecord:
    """Remembers that Sia installed Ollama, and which models Sia downloaded.

    An Ollama that was already on the Mac, and models the user pulled themselves, are never in
    here, so uninstalling Sia never removes them. The file is in Sia's data folder (``0600``).
    """

    def __init__(self, path: Path | None) -> None:
        """Create it.

        Args:
            path: The file; ``None`` keeps the record in memory only (tests).
        """
        self._path = path
        self._lock = threading.Lock()
        self._ollama_via = ""
        self._models: list[str] = []
        if path is not None and path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self._ollama_via = str(data.get("ollama_via") or "")
                self._models = [str(name) for name in data.get("models", [])]
            except (OSError, ValueError, AttributeError):
                logger.warning("the install record could not be read", exc_info=True)

    @property
    def ollama_via(self) -> str:
        """How Sia installed Ollama (``brew`` or ``download``); empty if it did not."""
        return self._ollama_via

    @property
    def models(self) -> list[str]:
        """The models Sia downloaded."""
        with self._lock:
            return list(self._models)

    def installed_ollama(self, via: str) -> None:
        """Note that Sia installed Ollama, by ``via``."""
        with self._lock:
            self._ollama_via = via
            self._save()

    def pulled(self, model: str) -> None:
        """Note that Sia downloaded ``model``."""
        with self._lock:
            if model not in self._models:
                self._models.append(model)
            self._save()

    def removed(self, model: str) -> None:
        """Forget ``model``: it is gone, so uninstalling has nothing to remove."""
        with self._lock:
            keep = [m for m in self._models if m not in (model, f"{model}:latest")]
            if len(keep) != len(self._models):
                self._models = keep
                self._save()

    def clear(self) -> None:
        """Forget everything (it was removed)."""
        with self._lock:
            self._ollama_via, self._models = "", []
            if self._path is not None:
                try:
                    self._path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("the install record could not be removed", exc_info=True)

    def _save(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._path.with_suffix(".tmp")
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump({"ollama_via": self._ollama_via, "models": self._models}, handle)
            temporary.replace(self._path)
        except OSError:
            logger.warning("the install record could not be saved", exc_info=True)
