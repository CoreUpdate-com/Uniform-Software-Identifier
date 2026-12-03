"""Loader for the human-curated registry (``registry/`` in the repository)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

from . import _paths


def default_root() -> Path:
    env = os.environ.get("USI_REGISTRY")
    if env:
        return Path(env)
    return _paths.root() / "registry"


@dataclass(frozen=True)
class NamespaceDef:
    id: str
    name: str
    family: str  # deb | rpm | apk: package format and version ordering
    purl_type: str
    purl_namespace: str
    os_names: tuple[str, ...] = ()
    release_components: int = 1
    releases: dict[str, str | None] = field(default_factory=dict)
    rebuild_of: str | None = None
    osv_ecosystem: str | None = None
    version_tags: tuple[re.Pattern, ...] = ()

    def normalize_release(self, version_id: str) -> str | None:
        """Reduce an os-release VERSION_ID to this namespace's release granularity."""
        version_id = version_id.strip().lower()
        if not version_id:
            return None
        parts = version_id.split(".")
        if len(parts) < self.release_components or not all(p.isalnum() for p in parts):
            return None
        return ".".join(parts[: self.release_components])


@dataclass(frozen=True)
class OriginRule:
    id: str
    name: str
    family: str | None
    version_regex: re.Pattern | None
    name_regex: re.Pattern | None

    def matches(self, family: str, name: str, version: str) -> bool:
        if self.family and self.family != family:
            return False
        if self.name_regex and self.name_regex.search(name):
            return True
        return bool(self.version_regex and self.version_regex.search(version))


@dataclass(frozen=True)
class Registry:
    namespaces: dict[str, NamespaceDef]
    origins: tuple[OriginRule, ...]

    def by_os_name(self, os_name: str) -> NamespaceDef | None:
        key = os_name.strip().casefold()
        for ns in self.namespaces.values():
            if any(key == alias.casefold() for alias in ns.os_names):
                return ns
        return None

    def origin_for(self, family: str, name: str, version: str) -> str | None:
        for rule in self.origins:
            if rule.matches(family, name, version):
                return rule.id
        return None

    def by_distro(self, distro: str) -> tuple[str, str | None] | None:
        """Split a PURL ``distro`` qualifier into (os-release ID, release).

        ``ubuntu-26.04`` and ``debian`` are understood for every distribution,
        known or not; a bare codename (``bookworm``) only for known ones.
        """
        distro = distro.strip().lower()
        if not distro:
            return None
        for ns_id in sorted(self.namespaces, key=len, reverse=True):
            if distro == ns_id:
                return ns_id, None
            if distro.startswith(ns_id + "-"):
                return ns_id, distro[len(ns_id) + 1 :]
        for ns in self.namespaces.values():
            for release, codename in ns.releases.items():
                if codename and codename == distro:
                    return ns.id, release
        ident, sep, release = distro.rpartition("-")
        if sep and ident and release[:1].isdigit():
            return ident, release
        return None

    def by_purl_namespace(self, purl_type: str, vendor: str) -> str:
        """The os-release ID behind a PURL vendor namespace (``redhat`` -> ``rhel``)."""
        found = [ns.id for ns in self.namespaces.values() if ns.purl_type == purl_type and ns.purl_namespace == vendor]
        return found[0] if len(found) == 1 else vendor

    def purl_namespace(self, ns_id: str) -> str:
        ns = self.namespaces.get(ns_id)
        return ns.purl_namespace if ns else ns_id


def _compile(pattern: str | None) -> re.Pattern | None:
    return re.compile(pattern) if pattern else None


@lru_cache(maxsize=None)
def load(root: Path | None = None) -> Registry:
    root = Path(root) if root else default_root()
    namespaces = {}
    for path in sorted((root / "namespaces").glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        ns = NamespaceDef(
            id=data["id"],
            name=data["name"],
            family=data["family"],
            purl_type=data["purl"]["type"],
            purl_namespace=data["purl"]["namespace"],
            os_names=tuple(data.get("os_names") or ()),
            release_components=int(data.get("release_components", 1)),
            releases={str(k): v for k, v in (data.get("releases") or {}).items()},
            rebuild_of=data.get("rebuild_of"),
            osv_ecosystem=data.get("osv_ecosystem"),
            version_tags=tuple(re.compile(p) for p in data.get("version_tags") or ()),
        )
        if ns.id != path.stem:
            raise ValueError(f"{path}: id {ns.id!r} does not match the file name")
        namespaces[ns.id] = ns
    rules = yaml.safe_load((root / "rules" / "origins.yaml").read_text(encoding="utf-8"))
    origins = tuple(
        OriginRule(
            id=item["id"],
            name=item["name"],
            family=item.get("family"),
            version_regex=_compile(item.get("version_regex")),
            name_regex=_compile(item.get("name_regex")),
        )
        for item in rules["origins"]
    )
    return Registry(namespaces, origins)
