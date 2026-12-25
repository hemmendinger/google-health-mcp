"""The documents agree with the code where a mistake would mislead the owner."""

from __future__ import annotations

import re
import sysconfig
from pathlib import Path

import pytest
from conftest import linux_only

from google_health_mcp import auth, config
from google_health_mcp.server import HealthTools

PROJECT = Path(__file__).parents[1]
README = (PROJECT / "README.md").read_text(encoding="utf-8")
DOCUMENTS = [PROJECT / "README.md", *sorted((PROJECT / "docs").glob("*.md"))]


def test_the_readme_lists_every_tool() -> None:
    table = README.partition("## What an AI app can ask for")[2].partition("## ")[0]
    assert set(re.findall(r"`([a-z_]+)`", table)) == set(HealthTools.TITLES)


@linux_only
def test_the_readme_has_the_sign_in_line_that_the_server_gives(monkeypatch: pytest.MonkeyPatch) -> None:
    home = config.state_folder().parent
    monkeypatch.setattr(sysconfig, "get_path", lambda _: str(home / "google-health-mcp/.venv/bin"))
    command = auth.sign_in_hint().partition("computer: ")[2]
    assert command.startswith("ssh -t ")
    assert command in README


def test_the_readme_has_the_limits_of_the_settings() -> None:
    rows = f"{config.DEFAULT_MAX_ROWS} to {config.HIGHEST_MAX_ROWS} | {config.DEFAULT_MAX_ROWS} |"
    chars = f"{config.DEFAULT_MAX_CHARS} to {config.HIGHEST_MAX_CHARS} | {config.DEFAULT_MAX_CHARS} |"
    assert rows in README
    assert chars in README


@pytest.mark.parametrize("document", DOCUMENTS, ids=lambda path: path.name)
def test_links_to_other_documents_work(document: Path) -> None:
    for target in re.findall(r"\]\((?!https?:)([^)]+)\)", document.read_text(encoding="utf-8")):
        name, _, anchor = target.partition("#")
        path = document.parent / name if name else document
        assert path.exists(), target
        if anchor:
            headings = re.findall(r"(?m)^#+ (.+)$", path.read_text(encoding="utf-8"))
            anchors = [re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings]
            assert anchor in anchors, target
