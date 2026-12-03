"""The type table (``spec/types.json``) and the canonical form it defines.

The table is part of the specification, not of the daily dictionary: it is
small, changes only with a release of the format, and every implementation
embeds it. Package types mirror Package URL.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from . import _paths
from .ident import ANY, Usi, UsiError

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._+-]*$")
_ZERO_EPOCH_RE = re.compile(r"^0+:(?=.)")
_PEP503_RE = re.compile(r"[-_.]+")


@dataclass(frozen=True)
class TypeDef:
    key: str
    kind: str  # distro | package | native | product
    purl: bool
    namespace: str  # required | optional | prohibited
    release: str  # optional | prohibited
    namespace_case: str  # lower | preserve
    name_case: str
    name_rule: str | None  # pep503 | mlflow | slug
    version_case: str
    version_rule: str | None  # drop_zero_epoch
    source: str | None


def default_path() -> Path:
    env = os.environ.get("USI_TYPES")
    return Path(env) if env else _paths.root() / "spec" / "types.json"


@lru_cache(maxsize=None)
def load(path: Path | None = None) -> dict[str, TypeDef]:
    data = json.loads((Path(path) if path else default_path()).read_text(encoding="utf-8"))
    return {key: TypeDef(key=key, **entry) for key, entry in data["types"].items()}


def _fold(value, mode: str):
    return value.lower() if isinstance(value, str) and mode == "lower" else value


def normalize(usi: Usi, types: dict[str, TypeDef] | None = None) -> Usi:
    """Return the canonical form of an identifier or pattern.

    Equality of identifiers is string equality of canonical forms. A type the
    table does not know is left untouched: it was added by a later release of
    the format, or it is a private ``x-`` type.
    """
    if usi.type is ANY:
        return usi
    rules = (types or load()).get(usi.type)
    if rules is None:
        return usi
    namespace, release, name, version = usi.namespace, usi.release, usi.name, usi.version
    if rules.namespace == "prohibited" and namespace not in (None, ANY):
        raise UsiError(f"type {usi.type!r} takes no namespace")
    if rules.namespace == "required" and namespace is None:
        raise UsiError(f"type {usi.type!r} requires a namespace")
    if rules.release == "prohibited" and release not in (None, ANY):
        raise UsiError(f"type {usi.type!r} takes no release")
    namespace = _fold(namespace, rules.namespace_case)
    if rules.kind in ("distro", "product"):
        release = _fold(release, "lower")
    name = _fold(name, rules.name_case)
    if isinstance(name, str):
        if rules.name_rule == "pep503":
            name = _PEP503_RE.sub("-", name)
        elif rules.name_rule == "mlflow" and "databricks" in (usi.qualifier("repository_url") or "").lower():
            name = name.lower()  # Databricks model names are case-insensitive, Azure ML ones are not
        elif rules.name_rule == "slug" and not _SLUG_RE.match(name):
            raise UsiError(f"a registry name must be a slug: {name!r}")
    if rules.kind == "product":
        if isinstance(namespace, str) and not _SLUG_RE.match(namespace):
            raise UsiError(f"a hardware model must be a slug: {namespace!r}")
        if release is not None and namespace is None:
            raise UsiError("a release without a namespace: the release is the revision of a hardware model")
    version = _fold(version, rules.version_case)
    if isinstance(version, str) and rules.version_rule == "drop_zero_epoch":
        version = _ZERO_EPOCH_RE.sub("", version)
    return replace(usi, namespace=namespace, release=release, name=name, version=version)
