"""A HIL Lab plug-in that adds a line to a file for every finished run.

A separately installed package, as any team's own plug-in would be. It has one hook,
``after_run``, and is on when ``config.yaml`` has an entry for it::

    plugins:
      runlog:
        path: /var/log/hillab/runs.log
        format: json

Settings: ``path``, the file; ``format``, ``text`` (the default) or ``json``, an object per line.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hillab.extensions import AfterRunHook

__all__ = ["RunLog", "RunLogSettings", "plugin"]


class RunLogSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Path = Field(description="The file to add a line to. ~ is the user HIL Lab runs as")
    format: Literal["text", "json"] = "text"

    @field_validator("path")
    @classmethod
    def _absolute(cls, path: Path) -> Path:
        path = path.expanduser()
        if not path.is_absolute():
            # it would depend on where the daemon was started
            raise ValueError("must be an absolute path")
        return path


class RunLog(AfterRunHook):  # the base class lets a type checker compare the hook's signature
    name = "runlog"
    Settings = RunLogSettings

    def configured(self, config: Any) -> bool:
        return self.name in config.plugins

    def after_run(self, config: Any, root: Path, run: Any) -> None:
        settings = config.plugin_settings(self.name)
        # An error here is reported by HIL Lab and never changes the run, so there's nothing to
        # catch.
        settings.path.parent.mkdir(parents=True, exist_ok=True)
        with settings.path.open("a", encoding="utf-8") as f:
            f.write(_line(run, settings.format) + "\n")


def _line(run: Any, fmt: str) -> str:
    fields = {
        "finished_at": run.finished_at,
        "run_id": run.run_id,
        "project": run.project,
        "commit": run.commit,
        "outcome": run.outcome,
    }
    if fmt == "json":
        return json.dumps(fields)
    return " ".join(str(v or "-") for v in fields.values())


plugin = RunLog()
