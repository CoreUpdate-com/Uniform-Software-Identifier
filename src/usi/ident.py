"""USI identifiers and patterns: parsing and formatting.

Normative text lives in ``spec/``; this module is the reference implementation
of the syntax. It is pure: no registry, no type table, no I/O. Type-specific
rules (case, name normalisation, epochs) are applied by ``usi.types.normalize``.

    usi:<type>:<namespace>:<release>:<name>[:<version>][?<qualifiers>]

Three kinds of field value:

    a literal   the value
    ``-``       not applicable (stored as ``None``)
    ``*``       any value, or unknown (stored as ``ANY``): patterns only
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

SCHEME = "usi"
MAX_LENGTH = 2048
PRODUCT = "-"  # the type of identifiers named by the USI registry


class UsiError(ValueError):
    """Raised for a string or a field that is not a valid USI."""


class _Any:
    """The pattern wildcard. A single instance exists: ``ANY``."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "ANY"


ANY = _Any()

_ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
# Characters that may appear literally in each field. Everything else is
# percent-encoded (UTF-8, uppercase hex).
_FIELD_SAFE = frozenset(_ALNUM + "-._~+@/")
_VERSION_SAFE = frozenset(_ALNUM + "-._~+@/:^()!,")
_QVALUE_SAFE = frozenset(_ALNUM + "-._~+@/:")

_TYPE_RE = re.compile(r"^(?:-|[a-z][a-z0-9.+-]*)$")
_QKEY_RE = re.compile(r"^[a-z][a-z0-9._-]*$")
_BAD_PCT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _encode(value: str, safe: frozenset[str]) -> str:
    out = []
    for ch in value:
        if ch in safe:
            out.append(ch)
        else:
            out.extend(f"%{b:02X}" for b in ch.encode("utf-8"))
    return "".join(out)


def _decode(text: str, safe: frozenset[str], what: str) -> str:
    if _BAD_PCT_RE.search(text):
        raise UsiError(f"invalid percent-encoding in {what}: {text!r}")
    for ch in text:
        if ch != "%" and ch not in safe:
            raise UsiError(f"character {ch!r} must be percent-encoded in {what}: {text!r}")
    raw = bytearray()
    i = 0
    while i < len(text):
        if text[i] == "%":
            raw.append(int(text[i + 1 : i + 3], 16))
            i += 3
        else:
            raw.append(ord(text[i]))
            i += 1
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UsiError(f"percent-encoded bytes are not UTF-8 in {what}: {text!r}") from exc


def _write(value, safe: frozenset[str]) -> str:
    if value is None:
        return "-"
    if value is ANY:
        return "*"
    # A literal "-" would read as "not applicable"; "*" is never in a safe set.
    return "%2D" if value == "-" else _encode(value, safe)


def _check(value, what: str, optional: bool) -> None:
    if value is ANY:
        return
    if value is None:
        if not optional:
            raise UsiError(f"{what} is required")
        return
    if not isinstance(value, str) or not value:
        raise UsiError(f"empty {what}")
    if _CONTROL_RE.search(value):
        raise UsiError(f"control character in {what}")


@dataclass(frozen=True)
class Usi:
    """An identifier, or a pattern when a field is ``ANY``. Values are stored decoded."""

    type: str | _Any
    namespace: str | None | _Any
    release: str | None | _Any
    name: str | _Any
    version: str | None | _Any = None
    qualifiers: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.type is not ANY and not (isinstance(self.type, str) and _TYPE_RE.match(self.type)):
            raise UsiError(f"invalid type: {self.type!r}")
        _check(self.namespace, "namespace", optional=True)
        _check(self.release, "release", optional=True)
        _check(self.name, "name", optional=False)
        _check(self.version, "version", optional=True)
        seen = set()
        for key, value in self.qualifiers:
            if not _QKEY_RE.match(key):
                raise UsiError(f"invalid qualifier key: {key!r}")
            if key in seen:
                raise UsiError(f"duplicate qualifier key: {key!r}")
            if not value or _CONTROL_RE.search(value):
                raise UsiError(f"empty or invalid value for qualifier {key!r}")
            seen.add(key)
        object.__setattr__(self, "qualifiers", tuple(sorted(self.qualifiers)))
        if len(str(self)) > MAX_LENGTH:
            raise UsiError(f"longer than {MAX_LENGTH} characters")

    @property
    def is_pattern(self) -> bool:
        return any(v is ANY for v in (self.type, self.namespace, self.release, self.name, self.version))

    @property
    def is_product(self) -> bool:
        """Named by the USI registry (type ``-``), as opposed to observed on a system."""
        return self.type == PRODUCT

    @property
    def identity(self) -> str:
        """The string that defines identity: everything before ``?``."""
        out = [SCHEME, _write(self.type, _FIELD_SAFE) if self.type is ANY else self.type]
        out += [_write(v, _FIELD_SAFE) for v in (self.namespace, self.release, self.name)]
        if self.version is not None:
            out.append(_write(self.version, _VERSION_SAFE))
        return ":".join(out)

    def qualifier(self, key: str) -> str | None:
        return dict(self.qualifiers).get(key)

    def without_qualifiers(self) -> "Usi":
        return replace(self, qualifiers=())

    def without_version(self) -> "Usi":
        return replace(self, version=None)

    def __str__(self) -> str:
        text = self.identity
        if self.qualifiers:
            text += "?" + "&".join(f"{k}={_encode(v, _QVALUE_SAFE)}" for k, v in self.qualifiers)
        return text


def _field(raw: str, what: str, pattern: bool, optional: bool):
    if not raw:
        raise UsiError(f"empty {what}")
    if raw == "*":
        if not pattern:
            raise UsiError(f"'*' in {what}: a pattern is not an identifier")
        return ANY
    if raw == "-":
        if not optional:
            raise UsiError(f"{what} is never '-'")
        return None
    return _decode(raw, _VERSION_SAFE if what == "version" else _FIELD_SAFE, what)


def _parse(text: str, pattern: bool) -> Usi:
    if not isinstance(text, str):
        raise UsiError("a USI must be a string")
    if len(text) > MAX_LENGTH:
        raise UsiError(f"longer than {MAX_LENGTH} characters")
    head, sep, query = text.partition("?")
    fields = head.split(":", 5)
    scheme = fields[0].lower()
    if scheme != SCHEME:
        if scheme.startswith(SCHEME + "."):
            raise UsiError(f"unsupported revision of the format: {fields[0]!r}")
        raise UsiError(f"not a USI (scheme {fields[0]!r})")
    if len(fields) < 5:
        raise UsiError(f"expected at least 5 fields: {text!r}")
    type_raw = fields[1].lower()
    if type_raw == "*":
        if not pattern:
            raise UsiError("'*' in type: a pattern is not an identifier")
        type_ = ANY
    else:
        type_ = type_raw
    version = None
    if len(fields) == 6:
        version = _field(fields[5], "version", pattern, optional=False)
    qualifiers = []
    if sep:
        if not query:
            raise UsiError("empty qualifier list after '?'")
        for item in query.split("&"):
            key, eq, value = item.partition("=")
            if not eq:
                raise UsiError(f"qualifier without '=': {item!r}")
            qualifiers.append((key.lower(), _decode(value, _QVALUE_SAFE, f"qualifier {key}")))
    return Usi(
        type_,
        _field(fields[2], "namespace", pattern, optional=True),
        _field(fields[3], "release", pattern, optional=True),
        _field(fields[4], "name", pattern, optional=False),
        version,
        tuple(qualifiers),
    )


def parse(text: str) -> Usi:
    """Parse an identifier. A string containing ``*`` as a field is rejected.

    Cut at the first ``?``, then split on ``:`` at most five times: the version
    is the last field and keeps its own colons (epochs, digests). The syntax is
    all this function checks; apply ``usi.types.normalize`` for the canonical form.
    """
    return _parse(text, pattern=False)


def parse_pattern(text: str) -> Usi:
    """Parse a pattern (a query). Every identifier is also a valid pattern."""
    return _parse(text, pattern=True)


def matches(pattern: Usi, usi: Usi) -> bool:
    """True when ``usi`` equals ``pattern`` field by field, ``ANY`` matching anything.

    Qualifiers are not identity: a qualifier of the pattern must be present with
    the same value, qualifiers the pattern does not mention are ignored.
    """
    for want, got in (
        (pattern.type, usi.type),
        (pattern.namespace, usi.namespace),
        (pattern.release, usi.release),
        (pattern.name, usi.name),
        (pattern.version, usi.version),
    ):
        if want is not ANY and want != got:
            return False
    have = dict(usi.qualifiers)
    return all(have.get(key) == value for key, value in pattern.qualifiers)
