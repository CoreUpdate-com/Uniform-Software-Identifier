"""Package URL mirror.

Every USI of a package type has exactly one Package URL and the conversion is
lossless in both directions. USI adds nothing to what PURL already names: it
uses the same type names and the same normalisation rules (``spec/types.json``
is generated from the PURL type definitions).

Two things differ in shape, not in content:

- distribution packages (deb, rpm, apk, alpm): the USI namespace is the
  os-release ID and the release is a field; in PURL the namespace is a vendor
  and the release lives in the ``distro`` qualifier. An rpm epoch is part of
  the USI version and a qualifier in PURL.
- a PURL subpath becomes the ``subpath`` qualifier.

A distribution PURL without ``distro`` does not say which release it is: it
converts to a pattern whose release is ``*``.

Product identifiers (type ``-``) and the USI-only types have no Package URL.
"""

from __future__ import annotations

import re

from . import types as types_module
from .ident import ANY, Usi, UsiError
from .registry import Registry

_ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_SAFE = frozenset(_ALNUM + ".-_~:")
_EPOCH_RE = re.compile(r"^(\d+):(.+)$")


def _encode(value: str) -> str:
    return "".join(ch if ch in _SAFE else "".join(f"%{b:02X}" for b in ch.encode("utf-8")) for ch in value)


def _decode(text: str) -> str:
    raw = bytearray()
    i = 0
    while i < len(text):
        if text[i] == "%":
            try:
                raw.append(int(text[i + 1 : i + 3], 16))
            except ValueError as exc:
                raise UsiError(f"invalid percent-encoding in PURL: {text!r}") from exc
            if len(text) < i + 3:
                raise UsiError(f"invalid percent-encoding in PURL: {text!r}")
            i += 3
        else:
            raw.extend(text[i].encode("utf-8"))
            i += 1
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UsiError(f"percent-encoded bytes are not UTF-8 in PURL: {text!r}") from exc


def to_purl(usi: Usi, registry: Registry) -> str:
    usi = types_module.normalize(usi)
    rules = types_module.load().get(usi.type) if usi.type is not ANY else None
    if usi.type is ANY or (rules is not None and not rules.purl):
        raise UsiError(f"type {usi.type!r} has no Package URL equivalent")
    distro_type = rules is not None and rules.kind == "distro"
    wildcards = [f for f in (usi.namespace, usi.name, usi.version) if f is ANY]
    if wildcards or (usi.release is ANY and not distro_type):
        raise UsiError("a pattern has no Package URL (only an unknown distribution release can be left out)")
    qualifiers = dict(usi.qualifiers)
    subpath = qualifiers.pop("subpath", None)
    version = usi.version
    if distro_type:
        namespace = registry.purl_namespace(usi.namespace)
        if usi.release is not ANY:
            qualifiers["distro"] = usi.namespace if usi.release is None else f"{usi.namespace}-{usi.release}"
        if usi.type == "rpm" and version is not None:
            match = _EPOCH_RE.match(version)
            if match:
                qualifiers["epoch"], version = match.group(1), match.group(2)
    else:
        namespace = usi.namespace
    out = "pkg:" + usi.type + "/"
    if namespace:
        out += "/".join(_encode(segment) for segment in namespace.split("/")) + "/"
    out += _encode(usi.name)
    if version is not None:
        out += "@" + _encode(version)
    if qualifiers:
        out += "?" + "&".join(f"{k}={_encode(v)}" for k, v in sorted(qualifiers.items()))
    if subpath:
        out += "#" + "/".join(_encode(segment) for segment in subpath.split("/"))
    return out


def from_purl(purl: str, registry: Registry) -> Usi:
    """Convert a Package URL. The result is canonical; it is a pattern when a
    distribution PURL carries no usable ``distro`` qualifier."""
    scheme, sep, body = purl.partition(":")
    if not sep or scheme.lower() != "pkg":
        raise UsiError(f"not a PURL: {purl!r}")
    body = body.lstrip("/")
    body, _, subpath = body.partition("#")
    body, _, query = body.partition("?")
    type_, sep, path = body.partition("/")
    type_ = type_.lower()
    if not sep or not type_:
        raise UsiError(f"PURL without a type or a name: {purl!r}")
    # The version separator is the last "@" of the last path segment, and never
    # its first character: "@babel/core" is a scope, "node@20@20.10.0" a name
    # containing "@".
    last = path.strip("/").rsplit("/", 1)[-1]
    cut = last.rfind("@")
    if cut > 0:
        path = path.strip("/")
        path, at, version = path[: len(path) - len(last) + cut], "@", last[cut + 1 :]
    else:
        at, version = "", ""
    segments = [_decode(s) for s in path.strip("/").split("/") if s]
    if not segments:
        raise UsiError(f"PURL without a name: {purl!r}")
    name, namespace = segments[-1], "/".join(segments[:-1]) or None
    version = _decode(version) if at and version else None
    qualifiers = {}
    for item in filter(None, query.split("&")):
        key, _, value = item.partition("=")
        if value:
            qualifiers[key.lower()] = _decode(value)
    parts = [_decode(s) for s in subpath.strip("/").split("/") if s and s not in (".", "..")]
    if parts:
        qualifiers["subpath"] = "/".join(parts)

    rules = types_module.load().get(type_)
    if rules is not None and not rules.purl:
        raise UsiError(f"{type_!r} is not a Package URL type")
    release = None
    if rules is not None and rules.kind == "distro":
        if namespace is None:
            raise UsiError(f"a {type_} PURL requires a vendor namespace: {purl!r}")
        found = registry.by_distro(qualifiers["distro"]) if "distro" in qualifiers else None
        if found is None and qualifiers.get("distro", "").lower() == namespace.lower():
            found = (namespace.lower(), None)  # "distro=arch": a distribution without releases
        if found is not None:
            namespace, release = found
            del qualifiers["distro"]
            # The same canonical form as an installed system gives: the os-release ID
            # ("redhat-8" -> rhel) and the release at the distribution's granularity
            # ("ubuntu-24.04.3" -> 24.04). Unknown distributions keep the value verbatim.
            if namespace not in registry.namespaces:
                namespace = registry.by_purl_namespace(type_, namespace)
            ns = registry.namespaces.get(namespace)
            if ns is not None and release is not None:
                release = ns.normalize_release(release) or ANY
            elif ns is not None and release is None and ns.releases:
                release = ANY  # "distro=ubuntu": a distribution with releases, the release is unknown
        else:
            # No release, or a distro value that cannot be read: say so with a pattern.
            namespace, release = registry.by_purl_namespace(type_, namespace.lower()), ANY
        if type_ == "rpm" and version is not None:
            epoch = qualifiers.pop("epoch", None)
            if epoch not in (None, "0"):
                version = f"{epoch}:{version}"
    return types_module.normalize(Usi(type_, namespace, release, name, version, tuple(qualifiers.items())))
