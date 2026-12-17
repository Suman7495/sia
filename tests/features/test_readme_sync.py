"""The README's feature table and the feature tests must list the same features."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARK = re.compile(r"""mark\.feature\(\s*["']([^"']+)["']\s*\)""")


class FeatureList:
    """The feature names the README promises and the ones the tests guard."""

    @staticmethod
    def promised() -> list[str]:
        """Names in the first column of the README's Features table."""
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        section = text.split("## Features", 1)[1].split("\n## ", 1)[0]
        rows = [line for line in section.splitlines() if line.startswith("|")]
        return [row.split("|")[1].strip() for row in rows[2:]]

    @staticmethod
    def guarded() -> set[str]:
        """Names used in ``pytest.mark.feature`` by the files of this folder."""
        found: set[str] = set()
        for path in Path(__file__).parent.glob("test_*.py"):
            found.update(MARK.findall(path.read_text(encoding="utf-8")))
        return found


class TestReadmeSync:
    def test_the_table_has_features(self):
        assert len(FeatureList.promised()) >= 15

    def test_every_promised_feature_has_a_test(self):
        missing = [name for name in FeatureList.promised() if name not in FeatureList.guarded()]
        assert not missing, f"README promises these, but no test guards them: {missing}"

    def test_no_test_guards_a_feature_the_readme_dropped(self):
        extra = sorted(FeatureList.guarded() - set(FeatureList.promised()))
        assert not extra, f"tests name features that are not in the README table: {extra}"
