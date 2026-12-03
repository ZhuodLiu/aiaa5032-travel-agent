"""Implementation registry: several implementations per interface coexist and
a config file picks one. Ablations are config changes, not code changes.

    @register("planner", "z3_local_repair")
    class LocalRepairPlanner: ...

    planner = build("planner", "z3_local_repair", db=db)
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

KINDS = ("constraint_manager", "retriever", "planner", "validator", "policy")

_REGISTRY: dict[str, dict[str, type]] = {k: {} for k in KINDS}


def register(kind: str, name: str) -> Callable[[type], type]:
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}; expected one of {KINDS}")

    def deco(cls: type) -> type:
        if name in _REGISTRY[kind]:
            raise ValueError(f"{kind}:{name} already registered by {_REGISTRY[kind][name]}")
        _REGISTRY[kind][name] = cls
        return cls

    return deco


def build(kind: str, name: str, **kwargs: Any) -> Any:
    """Instantiate ``kind:name``. ``name`` may also be a dotted path
    ``package.module:ClassName`` for implementations that are not registered."""
    if ":" in name:
        mod, _, cls_name = name.partition(":")
        return getattr(importlib.import_module(mod), cls_name)(**kwargs)
    if name not in _REGISTRY[kind]:
        _autoload(kind)
    try:
        cls = _REGISTRY[kind][name]
    except KeyError as e:
        raise KeyError(f"no {kind} named {name!r}; known: {sorted(_REGISTRY[kind])}") from e
    return cls(**kwargs)


def available(kind: str) -> list[str]:
    _autoload(kind)
    return sorted(_REGISTRY[kind])


# Modules that register implementations on import. Add your module's package
# here (one line) so configs can refer to it by short name.
_PACKAGES = [
    "mocks",
    "modules.a_constraints",
    "modules.b_retrieval",
    "modules.c_planner",
    "modules.d_harness",
]
_loaded = False


def _autoload(_kind: str) -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    for pkg in _PACKAGES:
        try:
            importlib.import_module(pkg)
        except ModuleNotFoundError as e:
            if e.name != pkg:
                raise
