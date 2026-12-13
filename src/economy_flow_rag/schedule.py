"""A launchd agent that runs `economy-flow-rag collect` on weekdays at 07:00 Asia/Seoul."""

import os
import plistlib
from pathlib import Path

LABEL = "dev.holali.economy-flow-rag.collect"
TIMEZONE = "Asia/Seoul"


def host_timezone() -> str:
    return os.path.realpath("/etc/localtime").partition("zoneinfo/")[2]


def launch_agent(project: Path, config: Path, timezone: str) -> bytes:
    """launchd calendars follow the system timezone, so refuse any host outside Asia/Seoul."""
    if timezone != TIMEZONE:
        raise ValueError(f"System timezone is {timezone or 'unknown'}; it must be {TIMEZONE}")
    project, config = project.resolve(), config.resolve()
    executable = project / ".venv/bin/economy-flow-rag"
    for path in (executable, config):
        if not path.is_file():
            raise ValueError(f"Missing file: {path}")
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [str(executable), "collect", "--config", str(config)],
            "WorkingDirectory": str(project),
            "StandardOutPath": str(project / "data/collect.log"),
            "StandardErrorPath": str(project / "data/collect.error.log"),
            "StartCalendarInterval": [
                {"Weekday": weekday, "Hour": 7, "Minute": 0} for weekday in range(1, 6)
            ],
            "RunAtLoad": False,
            "KeepAlive": False,
        }
    )
