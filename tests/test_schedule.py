import plistlib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from economy_flow_rag import cli
from economy_flow_rag.schedule import launch_agent


def project(tmp_path: Path) -> Path:
    (tmp_path / ".venv/bin").mkdir(parents=True)
    (tmp_path / ".venv/bin/economy-flow-rag").write_text("")
    (tmp_path / "data").mkdir()
    (tmp_path / "data/sources.json").write_text("{}")
    return tmp_path


def test_weekdays_at_seven_with_absolute_paths(tmp_path: Path) -> None:
    root = project(tmp_path).resolve()
    agent = plistlib.loads(launch_agent(root, root / "data/sources.json", "Asia/Seoul"))
    assert agent["StartCalendarInterval"] == [
        {"Weekday": day, "Hour": 7, "Minute": 0} for day in (1, 2, 3, 4, 5)
    ]
    assert agent["ProgramArguments"] == [
        str(root / ".venv/bin/economy-flow-rag"),
        "collect",
        "--config",
        str(root / "data/sources.json"),
    ]
    assert agent["WorkingDirectory"] == str(root)
    assert agent["RunAtLoad"] is False and agent["KeepAlive"] is False


def test_other_timezones_and_missing_files_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="Asia/Seoul"):
        launch_agent(project(tmp_path), tmp_path / "data/sources.json", "UTC")
    with pytest.raises(ValueError, match="Missing"):
        launch_agent(tmp_path, tmp_path / "absent.json", "Asia/Seoul")
    monkeypatch.setattr(cli, "host_timezone", lambda: "UTC")
    output = tmp_path / "agent.plist"
    result = CliRunner().invoke(cli.app, ["schedule", "--output", str(output)])
    assert result.exit_code == 2 and not output.exists()
