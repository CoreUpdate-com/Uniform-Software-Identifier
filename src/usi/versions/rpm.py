"""rpm version ordering (algorithm of rpmvercmp in rpmio/rpmvercmp.c)."""

from __future__ import annotations

import re

_ARCH_SUFFIX_RE = re.compile(
    r"\.(x86_64|i[3-6]86|noarch|aarch64|armv7hl|armv7l|ppc64le|ppc64|s390x|riscv64|src)$"
)


def split(evr: str) -> tuple[int, str, str | None]:
    """Split ``[epoch:]version[-release]`` into (epoch, version, release)."""
    epoch = 0
    head, sep, rest = evr.partition(":")
    if sep and head.isascii() and head.isdigit():
        epoch, evr = int(head), rest
    version, sep, release = evr.rpartition("-")
    if not sep:
        return epoch, evr, None
    return epoch, version, release


def split_arch(evra: str) -> tuple[str, str | None]:
    """Split a trailing architecture off ``...-release.arch``: (evr, arch)."""
    match = _ARCH_SUFFIX_RE.search(evra)
    if match and "-" in evra[: match.start()]:
        return evra[: match.start()], match.group(1)
    return evra, None


def _alnum(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


def _digit(ch: str) -> bool:
    return "0" <= ch <= "9"


def vercmp(a: str, b: str) -> int:
    """Compare two version or release strings like rpmvercmp()."""
    if a == b:
        return 0
    i = j = 0
    la, lb = len(a), len(b)
    while i < la or j < lb:
        while i < la and not (_alnum(a[i]) or a[i] in "~^"):
            i += 1
        while j < lb and not (_alnum(b[j]) or b[j] in "~^"):
            j += 1
        a_tilde = i < la and a[i] == "~"
        b_tilde = j < lb and b[j] == "~"
        if a_tilde or b_tilde:
            if not a_tilde:
                return 1
            if not b_tilde:
                return -1
            i += 1
            j += 1
            continue
        a_caret = i < la and a[i] == "^"
        b_caret = j < lb and b[j] == "^"
        if a_caret or b_caret:
            if i >= la:
                return -1
            if j >= lb:
                return 1
            if not a_caret:
                return 1
            if not b_caret:
                return -1
            i += 1
            j += 1
            continue
        if i >= la or j >= lb:
            break
        si, sj = i, j
        numeric = _digit(a[i])
        if numeric:
            while i < la and _digit(a[i]):
                i += 1
            while j < lb and _digit(b[j]):
                j += 1
        else:
            while i < la and a[i].isascii() and a[i].isalpha():
                i += 1
            while j < lb and b[j].isascii() and b[j].isalpha():
                j += 1
        sa, sb = a[si:i], b[sj:j]
        if not sb:
            # Numeric segments always sort after alphabetic ones.
            return 1 if numeric else -1
        if numeric:
            sa, sb = sa.lstrip("0"), sb.lstrip("0")
            if len(sa) != len(sb):
                return 1 if len(sa) > len(sb) else -1
        if sa != sb:
            return 1 if sa > sb else -1
    if i >= la and j >= lb:
        return 0
    return 1 if i < la else -1


def compare(a: str, b: str) -> int:
    """Compare two ``[epoch:]version[-release]`` strings. A missing epoch is 0."""
    ea, va, ra = split(a)
    eb, vb, rb = split(b)
    if ea != eb:
        return 1 if ea > eb else -1
    result = vercmp(va, vb)
    if result:
        return result
    if ra is None or rb is None:
        # rpm only compares releases when both sides carry one.
        return 0
    return vercmp(ra, rb)
