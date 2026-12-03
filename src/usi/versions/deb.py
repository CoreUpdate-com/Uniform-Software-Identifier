"""dpkg version ordering (Debian Policy 5.6.12; algorithm of dpkg lib/dpkg/version.c)."""

from __future__ import annotations


def split(version: str) -> tuple[int, str, str]:
    """Split ``[epoch:]upstream[-revision]`` into (epoch, upstream, revision)."""
    epoch = 0
    head, sep, rest = version.partition(":")
    if sep and head.isascii() and head.isdigit():
        epoch, version = int(head), rest
    upstream, sep, revision = version.rpartition("-")
    if not sep:
        upstream, revision = version, ""
    return epoch, upstream, revision


def _is_digit(ch: str) -> bool:
    return "0" <= ch <= "9"


def _order(ch: str) -> int:
    if ch == "~":
        return -1
    if _is_digit(ch):
        return 0
    if ch.isascii() and ch.isalpha():
        return ord(ch)
    return ord(ch) + 256


def _compare_part(a: str, b: str) -> int:
    i = j = 0
    la, lb = len(a), len(b)
    while i < la or j < lb:
        first_diff = 0
        while (i < la and not _is_digit(a[i])) or (j < lb and not _is_digit(b[j])):
            ac = _order(a[i]) if i < la else 0
            bc = _order(b[j]) if j < lb else 0
            if ac != bc:
                return ac - bc
            i += 1
            j += 1
        while i < la and a[i] == "0":
            i += 1
        while j < lb and b[j] == "0":
            j += 1
        while i < la and j < lb and _is_digit(a[i]) and _is_digit(b[j]):
            if not first_diff:
                first_diff = ord(a[i]) - ord(b[j])
            i += 1
            j += 1
        if i < la and _is_digit(a[i]):
            return 1
        if j < lb and _is_digit(b[j]):
            return -1
        if first_diff:
            return first_diff
    return 0


def compare(a: str, b: str) -> int:
    """Return -1, 0 or 1 like ``dpkg --compare-versions``."""
    ea, ua, ra = split(a)
    eb, ub, rb = split(b)
    result = (ea > eb) - (ea < eb) or _compare_part(ua, ub) or _compare_part(ra, rb)
    return (result > 0) - (result < 0)
