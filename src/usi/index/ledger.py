"""The names ledger: once a product name is given, it stays.

The automatic rules of ``naming`` are computed again from the whole NVD feed
every day, and their answer can change when NVD adds a vendor or a hardware
entry. The ledger keeps the name each source key received the first time, and
that name wins over today's computation:

- a key already in the ledger keeps its name;
- a new key that today's rules put with known keys joins their product (an
  addition, not a rename);
- a new group gets the name the rules give it, unless that name is already
  held or was retired; then it gets ``<vendor>_<product>``, then a number;
- a key absent from today's feed keeps its entry: it is never retired for that;
- a reviewed decision (registry/products/) may move a key; NVD may deprecate a
  pair into another product. Both are recorded, and a name nothing leads to any
  more becomes a redirect to the name that replaced it;
- the firmware of a model (``o:`` or ``a:<vendor>:<model>_firmware``) takes the form
  ``usi:-:<vendor>_<model>:-:firmware`` and a device (``h:<vendor>:<model>``)
  the form ``usi:-:<vendor>_<model>:-:hardware``, even when an earlier day gave
  it a plain name (before December 2026 the firmware rule needed the hardware in
  NVD, and hardware had plain names). The plain name is retired without a
  redirect, since a redirect cannot change the form of an identifier, and it is
  never given again (kind ``retired`` in the ledger).

Keys: ``cpe`` "part:vendor:product", ``winget`` the package identifier.
"""

from __future__ import annotations

import gzip
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from .cpe_names import MODEL_RULES, slugify

FOLLOWS_NVD = "NVD deprecated this name into another product name"


def load(db: sqlite3.Connection, kind: str) -> dict[str, tuple[str | None, str]]:
    return {key: (namespace or None, slug) for key, namespace, slug in db.execute("SELECT key, namespace, slug FROM name_ledger WHERE kind = ?", (kind,))}


def retired(db: sqlite3.Connection) -> set[str]:
    """Names given once and taken back without a redirect: never given again."""
    return {slug for (slug,) in db.execute("SELECT slug FROM name_ledger WHERE kind = 'retired'")}


def redirects(db: sqlite3.Connection) -> dict[str, str]:
    return dict(db.execute("SELECT old, new FROM redirect"))


def resolve(name: str, moved: dict[str, str]) -> str:
    seen = set()
    while name in moved and name not in seen:
        seen.add(name)
        name = moved[name]
    return name


def cpe_key(part: str, vendor: str, product: str) -> str:
    return f"{part}:{vendor}:{product}"


def stabilise(computed: dict[tuple, tuple], known: dict[str, tuple], retired: set[str]) -> tuple[dict[tuple, tuple], dict]:
    """Today's names for the NVD pairs, given the ledger.

    computed: {(part, vendor, product): (namespace, slug, basis)} from naming.assign.
    known: the ledger, {"part:vendor:product": (namespace, slug)}.
    Returns (final names in the same form, report) where report lists
    "new" {key: (namespace, slug)} (new pairs, also those joining a known product),
    "created" {(namespace, slug)} (product names given for the first time) and
    "changed" {key: (old, new, basis)}.
    """
    final: dict[tuple, tuple] = {}
    new: dict[str, tuple] = {}
    created: set[tuple] = set()  # names given for the first time today (pairs joining a known product excluded)
    changed: dict[str, tuple] = {}
    fresh: list[tuple] = []
    for pair, (namespace, slug, basis) in computed.items():
        key = cpe_key(*pair)
        held = known.get(key)
        if held is None:
            fresh.append(pair)
        elif held == (namespace, slug):
            final[pair] = (namespace, slug, basis)
        elif basis.startswith("reviewed decision") or basis == FOLLOWS_NVD or (basis in MODEL_RULES and held[0] is None):
            final[pair] = (namespace, slug, basis)
            changed[key] = (held, (namespace, slug), basis)
        else:
            final[pair] = (held[0], held[1], "name kept from an earlier day")
    held_names = {slug for namespace, slug in known.values() if namespace is None} | retired
    known_names = set(known.values())
    # New pairs, grouped as today's rules group them.
    groups: dict[tuple, list[tuple]] = defaultdict(list)
    for pair in fresh:
        groups[computed[pair][:2]].append(pair)
    members: dict[tuple, list[tuple]] = defaultdict(list)
    for pair, value in computed.items():
        if pair in final:
            members[value[:2]].append(final[pair][:2])
    for (namespace, slug), group in sorted(groups.items(), key=lambda kv: (kv[0][0] or "", kv[0][1])):
        basis = computed[group[0]][2]
        joined = members.get((namespace, slug))
        if joined:  # known pairs with the same name today: the new ones join their product
            target, _ = Counter(joined).most_common(1)[0]
            name, why = target, basis + "; joins a known product"
        elif namespace is not None or basis.startswith("reviewed decision") or slug not in held_names:
            name, why = (namespace, slug), basis
        else:  # the name is held by another product, or was retired: never given twice
            vendor, product = group[0][1], group[0][2]
            base = candidate = slugify(f"{vendor}_{product}")
            number = 2
            while candidate in held_names:
                candidate = f"{base}.{number}"
                number += 1
            name, why = (None, candidate), basis + f"; the name {slug} is already held"
        if name[0] is None:
            held_names.add(name[1])
        if not joined and name not in known_names:
            created.add(name)
        for pair in group:
            final[pair] = (name[0], name[1], why)
            new[cpe_key(*pair)] = name
    return final, {"new": new, "changed": changed, "created": created}


def write(db: sqlite3.Connection, kind: str, new: dict[str, tuple], changed: dict[str, tuple], today: str, log=print) -> int:
    """Record new entries and changes; turn names nothing leads to any more into redirects. Returns the redirects made."""
    db.executemany("INSERT OR IGNORE INTO name_ledger (kind, key, namespace, slug, first_seen, changed) VALUES (?, ?, ?, ?, ?, NULL)",
                   [(kind, key, namespace or "", slug, today) for key, (namespace, slug) in new.items()])
    db.executemany("UPDATE name_ledger SET namespace = ?, slug = ?, changed = ? WHERE kind = ? AND key = ?",
                   [(new_[0] or "", new_[1], today, kind, key) for key, (_, new_, _) in changed.items()])
    targets: dict[str, set[str]] = defaultdict(set)
    notes: dict[str, str] = {}
    for key, (old, new_, basis) in changed.items():
        if old[0] is None and new_[0] is None:
            targets[old[1]].add(new_[1])
            notes[old[1]] = basis
    # Winget packages linked to an NVD product follow it: they never hold its old name in place.
    followers = ("winget",) if kind == "cpe" else ()
    # A plain name that became a model's firmware or device: no redirect can say that; the name is retired.
    for old in sorted({old[1] for old, new_, _ in changed.values() if old[0] is None and new_[0] is not None}):
        if not held(db, old, followers):
            db.execute("INSERT OR IGNORE INTO name_ledger (kind, key, namespace, slug, first_seen, changed) VALUES ('retired', ?, '', ?, ?, NULL)",
                       (old, old, today))
    return retire(db, targets, notes, today, log, followers)


def held(db: sqlite3.Connection, name: str, followers: tuple[str, ...] = ()) -> bool:
    """A key other than a follower still leads to the plain name."""
    skip = ("retired",) + followers
    return bool(db.execute(f"SELECT 1 FROM name_ledger WHERE slug = ? AND namespace = '' AND kind NOT IN ({','.join('?' * len(skip))}) LIMIT 1",
                           (name, *skip)).fetchone())


def retire(db: sqlite3.Connection, targets: dict[str, set[str]], notes: dict[str, str], today: str, log=print,
           followers: tuple[str, ...] = ()) -> int:
    made = 0
    for old, found in sorted(targets.items()):
        if held(db, old, followers):
            continue  # other keys still lead to the old name: it stays a product
        if len(found) != 1:
            log(f"  names: {old!r} now leads to several products ({', '.join(sorted(found))}): no redirect")
            continue
        new = found.pop()
        if new == old or db.execute("SELECT 1 FROM redirect WHERE old = ?", (old,)).fetchone():
            continue
        db.execute("INSERT INTO redirect (old, new, date, note) VALUES (?, ?, ?, ?)", (old, new, today, notes.get(old)))
        db.execute("UPDATE redirect SET new = ? WHERE new = ?", (new, old))  # chains point at the last name
        made += 1
    return made


def rename(db: sqlite3.Connection, old: str, new: str, today: str, note: str | None) -> int:
    """A reviewed rename (registry/products/renamed.yaml): every key leading to old leads to new."""
    if old == new or db.execute("SELECT 1 FROM redirect WHERE old = ? AND new = ?", (old, new)).fetchone():
        return 0
    moved = db.execute("UPDATE name_ledger SET slug = ?, changed = ? WHERE slug = ? AND namespace = '' AND kind <> 'retired'", (new, today, old)).rowcount
    db.execute("INSERT OR REPLACE INTO redirect (old, new, date, note) VALUES (?, ?, ?, ?)", (old, new, today, note))
    db.execute("UPDATE redirect SET new = ? WHERE new = ?", (new, old))
    return moved


def dump(db: sqlite3.Connection, path: Path) -> Path:
    """The ledger and the redirects as one gzip TSV: the part of the dictionary that cannot be computed again."""
    with gzip.open(path, "wt", encoding="utf-8", newline="\n") as handle:
        handle.write("kind\tkey\tnamespace\tname\tfirst_seen\tchanged\n")
        for row in db.execute("SELECT kind, key, namespace, slug, first_seen, coalesce(changed, '') FROM name_ledger ORDER BY kind, key"):
            handle.write("\t".join(row) + "\n")
        for old, new, date, note in db.execute("SELECT old, new, date, coalesce(note, '') FROM redirect ORDER BY old"):
            handle.write(f"redirect\t{old}\t\t{new}\t{date}\t{note}\n")
    return path


def restore(db: sqlite3.Connection, path: Path) -> int:
    """Load a file written by ``dump`` into an empty ledger (start from scratch without losing the names)."""
    if db.execute("SELECT 1 FROM name_ledger LIMIT 1").fetchone():
        raise RuntimeError("the names ledger is not empty: it is restored only into a new dictionary")
    total = 0
    with gzip.open(path, "rt", encoding="utf-8", newline="\n") as handle:
        next(handle)
        for line in handle:
            kind, key, namespace, name, first_seen, changed = line.rstrip("\n").split("\t", 5)
            if kind == "redirect":
                db.execute("INSERT OR REPLACE INTO redirect (old, new, date, note) VALUES (?, ?, ?, ?)", (key, name, first_seen, changed or None))
            else:
                db.execute("INSERT INTO name_ledger (kind, key, namespace, slug, first_seen, changed) VALUES (?, ?, ?, ?, ?, ?)",
                           (kind, key, namespace, name, first_seen, changed or None))
            total += 1
    db.commit()
    return total
