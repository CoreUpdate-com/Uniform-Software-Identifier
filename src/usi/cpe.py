"""Syntactic projection to a CPE 2.3 formatted string.

Lossy and one-way: it lets a USI travel through fields typed as CPE. It is NOT
the NVD name of the product; that mapping is a dictionary relation, defined for
product identifiers only.
"""

from __future__ import annotations

from .ident import ANY, Usi, UsiError


def _value(value: str) -> str:
    out = []
    for ch in value.lower():
        if ch == " ":
            out.append("_")
        elif ch.isascii() and (ch.isalnum() or ch in "_.-"):
            out.append(ch)
        elif ch.isascii():
            out.append("\\" + ch)
        else:
            out.extend(f"\\%{b:02x}" for b in ch.encode("utf-8"))
    text = "".join(out)
    # A bare "-" or "*" would read as the logical values NA / ANY.
    return "\\" + text if text in ("-", "*") else text


def to_cpe23(usi: Usi, part: str = "a") -> str:
    """Return a valid 11-attribute CPE 2.3 string.

    ``part`` (a / o / h) is not in a USI: the class of a product is a fact of
    the registry, so the caller passes it. The vendor slot takes the namespace
    (``ubuntu__26.04``), the target_sw slot the type of an observed identifier.
    """
    if part not in ("a", "o", "h"):
        raise UsiError(f"invalid CPE part: {part!r}")
    if usi.is_pattern:
        raise UsiError("a pattern has no CPE projection")
    quals = dict(usi.qualifiers)

    def q(key: str, default: str = "*") -> str:
        return _value(quals[key]) if key in quals else default

    if usi.namespace is None:
        vendor = "*"
    else:
        vendor = _value(usi.namespace if usi.release is None else f"{usi.namespace}__{usi.release}")
    version = "*" if usi.version is None else _value(usi.version)
    target_sw = q("tsw", "*" if usi.is_product else _value(usi.type))
    return ":".join(
        [
            "cpe", "2.3", part, vendor, _value(usi.name), version,
            "*",            # update
            "*",            # edition (legacy)
            q("lang"),      # language
            q("edition"),   # sw_edition
            target_sw,      # target_sw
            q("arch"),      # target_hw
            "*",            # other
        ]
    )
