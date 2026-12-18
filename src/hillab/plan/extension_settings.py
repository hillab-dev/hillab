"""Settings a plan gives an extension: the ``with:`` beside the key that names it (decision 0030).

A test's ``with:`` belongs to its ``runner``. The extension validates it with its own optional
``Settings``, a pydantic model, as a driver validates its inventory settings (decision 0021). An
extension without ``Settings`` takes no settings, so a non-empty ``with:`` is an error. A key
the model doesn't have is an error too, unless the model sets ``extra="allow"``: a typo in a
plan should not pass silently.

The helper knows nothing about runners: anything with an optional ``Settings`` attribute will
do, so a simulation provider (a variant's ``provider``) or a build system (a build's
``system``) can take a ``with:`` of its own the same way.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

Loc = tuple[str | int, ...]
M = TypeVar("M", bound=BaseModel)


def settings_class(extension: object) -> type[BaseModel] | None:
    """The extension's ``Settings`` model (on the object or its class), or None."""
    cls = getattr(extension, "Settings", None)
    if isinstance(cls, type) and issubclass(cls, BaseModel):
        return cls
    return None


@dataclass(frozen=True)
class Checked:
    """``with:`` checked: the model, or the errors as (where under ``with:``, why)."""

    settings: BaseModel | None = None
    errors: list[tuple[Loc, str]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_json(self) -> dict[str, Any]:
        """The settings with their defaults filled in, as plain JSON values (what an attempt
        spec carries to a worker); empty without a model."""
        return (
            self.settings.model_dump(mode="json", by_alias=True)
            if self.settings is not None
            else {}
        )


def check(
    extension: object, given: Mapping[str, Any] | None, *, from_json: bool = False
) -> Checked:
    """Validate ``given`` (a plan's ``with:``) against ``extension``'s ``Settings``.
    ``from_json``: ``given`` came through JSON (an attempt spec), so validate it as JSON."""
    given = dict(given or {})
    model = settings_class(extension)
    if model is None:
        if given:
            return Checked(errors=[((), "takes no settings (it has no Settings model)")])
        return Checked()
    errors: list[tuple[Loc, str]] = []
    if model.model_config.get("extra") != "allow":
        written = {f.alias or name for name, f in model.model_fields.items()}
        fields = written | set(model.model_fields)
        known = ", ".join(sorted(written)) or "none"
        errors += [((k,), f"not a setting (settings: {known})") for k in given if k not in fields]
        given = {k: v for k, v in given.items() if k in fields}
    try:
        settings = load(model, given) if from_json else model.model_validate(given)
    except ValidationError as e:
        errors += [(tuple(err["loc"]), err["msg"]) for err in e.errors()]
        return Checked(errors=errors)
    return Checked(settings=None if errors else settings, errors=errors)


def load(model: type[M], data: Mapping[str, Any]) -> M:
    """Settings that came through JSON (an attempt spec) as ``model``. Validated in JSON mode,
    so a strict model still takes a path or a date written as a string."""
    return model.model_validate_json(json.dumps(dict(data)))


def describe(loc: Loc, message: str) -> str:
    """``with.key: why``, or ``with: why`` for the whole mapping."""
    return f"with{''.join(f'.{p}' for p in loc)}: {message}"
