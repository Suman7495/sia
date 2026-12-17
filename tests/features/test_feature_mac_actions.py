"""Mac actions: open apps, websites and files, control music. Nothing here touches the real Mac."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.feature("Mac actions")


def call(tool: str, /, **args):
    return [{"name": tool, "args": args, "id": "call-1"}]


def test_open_an_app(product):
    sia = product(tool_calls=call("open_app", name="Safari"), reply="Opened Safari.")
    reply = sia.ask("open Safari")
    assert ["open", "-a", "Safari"] in sia.mac.commands
    assert "open_app" in reply.tools


def test_open_a_website(product):
    sia = product(tool_calls=call("open_website", url="https://github.com"), reply="Done.")
    sia.ask("open github")
    assert ["open", "https://github.com"] in sia.mac.commands


def test_open_a_file_or_folder(product, tmp_path):
    (tmp_path / "plan.txt").write_text("x")
    sia = product(tool_calls=call("open_path", path=str(tmp_path / "plan.txt")), reply="Done.")
    sia.ask("open my plan")
    assert any(command[-1].endswith("plan.txt") for command in sia.mac.commands)


def test_music_is_controlled_through_the_running_player(product):
    sia = product(tool_calls=call("control_media", action="pause"), reply="Paused.")
    sia.ask("pause the music")
    assert any("osascript" in command[0] for command in sia.mac.commands)


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("open_website", {"url": "file:///etc/passwd"}),
        ("open_website", {"url": "javascript:alert(1)"}),
        ("open_app", {"name": "-a /bin/sh"}),
        ("open_app", {"name": "../../bin/sh"}),
    ],
)
def test_requests_that_could_run_code_are_refused(product, tool, args):
    sia = product(tool_calls=call(tool, **args), reply="Refused.")
    sia.ask("do it")
    assert sia.mac.commands == []


def test_a_program_cannot_be_opened_as_a_file(product, tmp_path):
    script = tmp_path / "run.sh"
    script.write_text("echo hi")
    sia = product(tool_calls=call("open_path", path=str(script)), reply="Refused.")
    sia.ask("open the script")
    assert sia.mac.commands == []
