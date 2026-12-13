"""Secrets for trusted runs (decision 0016, section 5). Stream D.

The engine asks a ``Broker`` whether a run's jobs may have the secrets their plan names, and
for the values of each attempt's; the default broker has no secrets, so a job that names one
fails as it would with an unknown secret.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from jigworks.home import Config


@dataclass(frozen=True)
class Delivery:
    """One secret for one attempt. ``value`` is never logged, recorded or put in a spec."""

    name: str
    value: str
    as_: Literal["env", "file"] = "env"

    def __repr__(self) -> str:
        return f"Delivery({self.name!r}, value=***, as_={self.as_!r})"


class Broker:
    """No secrets (stream D replaces it)."""

    def check_run(self, prepared: Any) -> dict[str, str]:
        """Job id -> why its secrets are refused, for each job that can't have them."""
        return {}

    def deliveries(
        self, prepared: Any, job: Any, attempt: int, worker: str | None
    ) -> list[Delivery]:
        return []

    def ended(self, run_id: str, job_id: str, attempt: int) -> None:
        return None


def validate_config(config: Config) -> list[str]:
    """Errors in ``secrets:`` (a literal value, an unbound secret...)."""
    return []
