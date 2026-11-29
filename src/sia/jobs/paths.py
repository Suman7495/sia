"""Finding a file or folder the user named in a request, spaces in its name and all."""

from __future__ import annotations

import re
from pathlib import Path


class RequestPaths:
    """Reads paths out of a sentence ("notes for /Users/me/Board call.txt, please")."""

    QUOTES = "\"'" + "".join(chr(code) for code in (0x201C, 0x201D, 0x2018, 0x2019))
    START = re.compile(rf"(?:^|(?<=[\s{QUOTES}(]))(?:~|/)")
    EDGE = f" \t\n{QUOTES}.,;:!?)"
    MAX_WORDS = 14

    @classmethod
    def find(cls, request: str, folder: bool) -> Path | None:
        """The longest existing folder (or file) named in ``request``, or ``None``.

        A path may hold spaces, so each start of a path is tried with one more word at a time.
        """
        best: Path | None = None
        for start in cls.START.finditer(request):
            words = request[start.start() :].split()[: cls.MAX_WORDS]
            for count in range(1, len(words) + 1):
                text = " ".join(words[:count]).strip(cls.EDGE)
                path = Path(text).expanduser()
                found = path.is_dir() if folder else path.is_file()
                if found and (best is None or len(str(path)) > len(str(best))):
                    best = path
        return best
