"""The installed simulation providers, from the ``hillab.providers`` entry point group
(decision 0031), and what core asks of them: their kind, requirements, targets, settings.

A provider's optional attributes (``base.py``) are read here with their defaults, so core never
needs to know which providers exist.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hillab.extensions import PROVIDERS
from hillab.util.registry import Registry

if TYPE_CHECKING:
    from hillab.placement import Requirement
    from hillab.plan.extension_settings import Checked
    from hillab.station.providers.base import Kind, Provider

registry: Registry[Any] = Registry.of(PROVIDERS)

# Variant keys from before a variant took ``with:``, still accepted: each is passed to the
# provider as its setting of the same name, when it has one (``sim_length``: bsim).
LEGACY_KEYS = ("sim_length",)


def get(name: str) -> Provider | None:
    """The provider called ``name``, made from its class; None when none is installed."""
    obj = registry.get(name)
    if obj is None:
        return None
    return obj() if isinstance(obj, type) else obj


def require(name: str) -> Provider:
    """The provider called ``name``; a ValueError naming the installed ones otherwise."""
    obj = registry.require(name)
    return obj() if isinstance(obj, type) else obj


def names() -> list[str]:
    return registry.names()


def unknown(name: str) -> str:
    """The message for a provider that isn't installed."""
    return (
        f"unknown provider {name!r} (installed: {', '.join(names()) or 'none'}); "
        "a plug-in adds one under the hillab.providers entry point group"
    )


def kind_of(name: str) -> Kind:
    """The variant kind of the provider ``name`` (``host``, ``emulated``, ``hardware``); a
    ValueError when it isn't installed."""
    p = get(name)
    if p is None:
        raise ValueError(unknown(name))
    return p.kind


def requirements(name: str | None, target: str | None) -> list[Requirement]:
    """What the provider needs from where the attempt runs (decision 0009); nothing for one
    that isn't installed (``hillab check`` reports it)."""
    p = get(name) if name else None
    return list(p.requires(target)) if p is not None else []


def realizes(name: str, target: str) -> bool:
    """Whether ``name`` runs a build for ``target`` (any, without ``realizes``)."""
    p = get(name)
    test = getattr(p, "realizes", None)
    return bool(test(target)) if callable(test) else True


def claimed(target: str) -> bool:
    """Whether ``target`` is only a simulator's (a ``lab`` variant leaves those out): its
    ``claims`` says, or without one its ``realizes``."""
    for name in names():
        p = get(name)
        test = getattr(p, "claims", None) or getattr(p, "realizes", None)
        if p is not None and p.kind != "hardware" and callable(test) and test(target):
            return True
    return False


def multi_node(name: str) -> bool:
    return bool(getattr(get(name), "multi_node", False))


def media(name: str) -> frozenset[str]:
    return frozenset(getattr(get(name), "media", ()) or ())


def seeded(name: str) -> bool:
    return bool(getattr(get(name), "seeded", False))


def runs_in_runtime(name: str) -> bool:
    return bool(getattr(get(name), "runs_in_runtime", False))


def given(provider: object | None, variant: Any) -> dict[str, Any]:
    """What a variant gives its provider: its ``with:``, and the legacy keys (``LEGACY_KEYS``)
    the provider has a setting for. ``with:`` wins; ``hillab check`` reports a key in both."""
    from hillab.plan.extension_settings import settings_class

    model = settings_class(provider) if provider is not None else None
    out: dict[str, Any] = {}
    if model is not None:
        fields = {f.alias or n for n, f in model.model_fields.items()} | set(model.model_fields)
        for key in LEGACY_KEYS:
            value = getattr(variant, key, None)
            if value is not None and key in fields:
                out[key] = value
    return {**out, **variant.with_}


def check_settings(variant: Any) -> Checked:
    """The variant's settings for its provider, checked against the provider's ``Settings``."""
    from hillab.plan import extension_settings as ext

    p = get(variant.provider)
    return ext.check(p, given(p, variant))


def settings_json(variant: Any) -> dict[str, Any]:
    """The variant's provider settings with defaults filled in, as JSON values (what the
    attempt spec carries); the ``with:`` as written when they don't check (or the provider
    isn't installed here), for the attempt to check again where it runs."""
    p = get(variant.provider)
    checked = check_settings(variant)
    if checked.ok:
        return checked.as_json()
    return given(p, variant)
