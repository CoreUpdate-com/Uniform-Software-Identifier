"""Branches: release lines that live side by side (Firefox and Firefox ESR)."""

from pathlib import Path

import pytest

from usi.index import build, naming, store, suggest
from usi.index.cpe_names import Converter

REGISTRY = Path(__file__).resolve().parents[2] / "registry"


def test_the_registry_file_is_well_formed():
    entries = build._branches(REGISTRY)
    assert {"firefox_esr", "thunderbird_esr"} <= {entry["product"] for entry in entries}
    for entry in entries:
        assert entry["product"] != entry["of"] and entry["label"] and entry.get("note")


def test_a_cpe_edition_that_is_a_branch_becomes_the_branch_product():
    names = {("a", "mozilla", "firefox"): (None, "firefox", "test"), ("a", "mozilla", "firefox_esr"): (None, "firefox_esr", "test")}
    converter = Converter(names, {("firefox", "esr"): "firefox_esr"})
    # NVD writes Firefox ESR both as its own product and as an edition of Firefox: one identifier.
    assert converter.convert("cpe:2.3:a:mozilla:firefox:115.0:*:*:*:esr:*:*:*") == "usi:-:-:-:firefox_esr:115.0"
    assert converter.convert("cpe:2.3:a:mozilla:firefox_esr:115.0:*:*:*:*:*:*:*") == "usi:-:-:-:firefox_esr:115.0"
    # The main line, and an edition that is not a branch, are untouched.
    assert converter.convert("cpe:2.3:a:mozilla:firefox:140.0:*:*:*:*:*:*:*") == "usi:-:-:-:firefox:140.0"
    assert converter.convert("cpe:2.3:a:mozilla:firefox:140.0:*:*:*:beta:*:*:*") == "usi:-:-:-:firefox:140.0?edition=beta"


@pytest.fixture()
def db(tmp_path):
    db = store.connect(tmp_path / "usi.sqlite")
    db.executemany("INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES (?, '', 'a', ?, 'mozilla', ?, ?)", [
        ("firefox", "mozilla firefox", "firefox", 1011), ("firefox_esr", "mozilla firefox esr", "firefox_esr", 300),
        ("firefox_focus", "mozilla firefox focus", "firefox_focus", 12),
    ])
    db.executemany("INSERT INTO product_alias (kind, key, slug, namespace, basis) VALUES ('name', ?, ?, '', 'test')", [
        (naming.compact("firefox"), "firefox"), (naming.compact("firefox esr"), "firefox_esr"),
    ])
    db.execute("INSERT INTO branch VALUES ('firefox_esr', 'firefox', 'ESR', 'A separate release line.')")
    db.execute("INSERT INTO label (text, kind, ref) SELECT label || ' ' || replace(slug, '_', ' '), 'product', 'usi:-:-:-:' || slug FROM product")
    db.commit()
    yield db
    db.close()


def test_a_branch_is_shown_right_after_its_product_and_is_not_a_synonym(db):
    items = suggest.suggest(db, "firefox")
    assert [item["base"] for item in items[:2]] == ["usi:-:-:-:firefox", "usi:-:-:-:firefox_esr"]
    assert items[0]["branches"] == [{"product": "firefox_esr", "label": "ESR"}]
    assert items[1]["branch_of"] == {"product": "firefox", "label": "ESR", "note": "A separate release line."}
    assert "via" not in items[1] and items[0]["aka"] == []


def test_typing_the_branch_gives_the_branch_first(db):
    first = suggest.suggest(db, "firefox esr")[0]
    assert first["base"] == "usi:-:-:-:firefox_esr" and first["branch_of"]["product"] == "firefox"
