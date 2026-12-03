"""Resolve a Linux inventory record (package name, version, host OS) to observed USIs.

Contract: a resolution never silently picks. It returns every candidate
identifier together with the basis that produced them:

    os       the host OS is known: the identifier is computed directly
    pattern  no host OS: the namespace is inferred from markers in the version
    none     nothing reliable can be said about the namespace

``index`` (confirmed by a repository index) is reserved for the next stage.
Every result of this stage is therefore unverified.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..ident import Usi, UsiError
from ..registry import NamespaceDef, Registry
from ..types import normalize

RESOLVER_VERSION = "linux-0.2"

CLASS_PACKAGE = "linux_package"
CLASS_PUBKEY = "rpm_pubkey"  # gpg-pubkey pseudo-packages: imported keys, not software
CLASS_INVALID = "invalid"

# ".el9", ".el9_6" and the modular form "module+el8.10.0+..."
_EL_TAG_RE = re.compile(r"[.+]el(\d+)")
_DEB_TAG_RE = re.compile(r"[+~]deb(\d+)u\d+")
_BPO_RE = re.compile(r"~bpo(\d+(?:\.\d+)?)")
_UBUNTU_RELEASE_RE = re.compile(r"(?:ubuntu\d*[.~+]|ubuntu|~|build\d+\.)(\d{2}\.\d{2})(?!\d)")
_UBUNTU_SYNC_RE = re.compile(r"build\d+\.\d{2}\.\d{2}(?!\d)")
_AMZN_RE = re.compile(r"\.amzn(\d+)")
_ESM_RE = re.compile(r"[~+]esm\d+")


@dataclass
class Resolution:
    cls: str
    candidates: list[str] = field(default_factory=list)
    basis: str = "none"
    origin: str | None = None
    flags: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "class": self.cls,
            "candidates": self.candidates,
            "basis": self.basis,
            "origin": self.origin,
            "flags": self.flags,
            "resolver_version": RESOLVER_VERSION,
        }


def _usi(ns: NamespaceDef, release: str | None, origin: str | None, name: str, version: str) -> str:
    """The observed identifier. A third-party origin is a qualifier, never identity:
    the package database does not record it, so it cannot be part of what every
    tool computes."""
    qualifiers = (("origin", origin),) if origin else ()
    return str(normalize(Usi(ns.family, ns.id, release, name, version, qualifiers)))


def _flags(ns: NamespaceDef, release: str, origin: str | None, version: str) -> list[str]:
    """Signals that the package may not belong to the host distribution archive."""
    flags = []
    if _ESM_RE.search(version):
        flags.append("pocket:esm")
    if _BPO_RE.search(version):
        flags.append("pocket:backports")
    if origin:
        return flags
    if ns.family == "rpm":
        tags = set(_EL_TAG_RE.findall(version))
        if tags and release not in tags:
            flags.append("dist_tag_mismatch")
    elif ns.id == "debian" and "ubuntu" in version:
        flags.append("dist_tag_mismatch")
    return flags


def _infer(registry: Registry, version: str) -> tuple[list[tuple[NamespaceDef, str]], list[str]]:
    """Infer (namespace, release) candidates from version markers alone."""
    spaces = registry.namespaces
    flags: list[str] = []
    match = _AMZN_RE.search(version)
    if match and "amzn" in spaces:
        return [(spaces["amzn"], match.group(1))], flags
    el = _EL_TAG_RE.findall(version)
    if el:
        major = el[-1]
        tagged = [
            ns for ns in spaces.values()
            if ns.family == "rpm" and any(tag.search(version) for tag in ns.version_tags)
        ]
        pool = tagged or [ns for ns in spaces.values() if ns.id == "rhel" or ns.rebuild_of == "rhel"]
        found = [(ns, major) for ns in sorted(pool, key=lambda n: n.id) if major in ns.releases]
        if not tagged and len(found) > 1:
            flags.append("el_family_ambiguous")
        return found, flags
    if "ubuntu" in version or _UBUNTU_SYNC_RE.search(version):
        # Ubuntu also ships Debian security syncs ("+deb13u1build0.24.04.2"),
        # so an Ubuntu marker wins over a debNNuM tag.
        releases = _BPO_RE.findall(version) or _UBUNTU_RELEASE_RE.findall(version)
        release = releases[-1] if releases else None
        if release and "ubuntu" in spaces and release in spaces["ubuntu"].releases:
            return [(spaces["ubuntu"], release)], flags
        if "ubuntu" in version:
            flags.append("release_unknown:ubuntu")
        return [], flags
    deb = _BPO_RE.findall(version) or _DEB_TAG_RE.findall(version)
    if deb and "debian" in spaces:
        return [(spaces["debian"], deb[-1])], flags
    return [], flags


def resolve(registry: Registry, name: str, version: str, os_name: str = "", os_version: str = "") -> Resolution:
    name, version = name.strip(), version.strip()
    if not name or not version:
        return Resolution(CLASS_INVALID, flags=["empty_name_or_version"])
    if name == "gpg-pubkey":
        return Resolution(CLASS_PUBKEY)
    ns = registry.by_os_name(os_name) if os_name else None
    release = ns.normalize_release(os_version) if ns else None
    try:
        if ns and release:
            origin = registry.origin_for(ns.family, name, version)
            return Resolution(
                CLASS_PACKAGE,
                [_usi(ns, release, origin, name, version)],
                "os",
                origin,
                _flags(ns, release, origin, version),
            )
        found, flags = _infer(registry, version)
        if os_name and not ns:
            flags.append("os_name_unknown")
        if not found:
            return Resolution(CLASS_PACKAGE, [], "none", None, flags)
        origin = registry.origin_for(found[0][0].family, name, version)
        candidates = [_usi(n, r, origin, name, version) for n, r in found]
        return Resolution(CLASS_PACKAGE, candidates, "pattern", origin, flags)
    except UsiError as exc:
        return Resolution(CLASS_INVALID, flags=[f"usi_error:{exc}"])
