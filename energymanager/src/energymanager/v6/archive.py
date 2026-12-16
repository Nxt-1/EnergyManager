"""Versioned JSON for immutable worker evidence. Never deserialize executable objects."""

from base64 import b64decode, b64encode
from dataclasses import fields, is_dataclass
from datetime import datetime
from typing import Any
from ..domain import instant
from . import (
    activities, authority, assessment, evaluation, preferences, recovery, replay, service, chronology, request,
)

_TYPES = {
    t.__name__: t
    for module in (
        activities,
        authority,
        assessment,
        evaluation,
        preferences,
        recovery,
        replay,
        service,
        chronology,
        request,
    )
    for t in vars(module).values()
    if isinstance(t, type) and t.__module__ == module.__name__ and is_dataclass(t)
}


def pack(x: Any) -> Any:
    if isinstance(x, bytes):
        return {"@": "bytes", "v": b64encode(x).decode("ascii")}
    if isinstance(x, datetime):
        return {"@": "date", "v": x.isoformat()}
    if is_dataclass(x):
        name = type(x).__name__
        if _TYPES.get(name) is not type(x):
            raise ValueError(f"Unknown evidence record {name}")
        return {"@": name, "v": [pack(getattr(x, f.name)) for f in fields(x)]}
    if isinstance(x, tuple):
        return {"@": "tuple", "v": [pack(a) for a in x]}
    if isinstance(x, list):
        return list(map(pack, x))
    if isinstance(x, dict):
        if "@" in x or any(type(k) is not str for k in x):
            return {"@": "mapping", "v": pack(tuple(x.items()))}
        return {k: pack(v) for k, v in x.items()}
    return x


def unpack(x: Any) -> Any:
    if isinstance(x, list):
        return list(map(unpack, x))
    if not isinstance(x, dict):
        return x
    if "@" not in x:
        return {k: unpack(v) for k, v in x.items()}
    kind, v = x["@"], x["v"]
    if kind == "bytes":
        return b64decode(v, validate=True)
    if kind == "date":
        return instant(v)
    if kind == "tuple":
        return tuple(map(unpack, v))
    if kind == "mapping":
        return dict(unpack(v))
    return _TYPES[kind](*map(unpack, v))
