"""Other names of a product: renames, publishers that changed, abbreviations."""

import re
from pathlib import Path

import pytest
import yaml

from usi.index import build, naming, store, suggest

REGISTRY = Path(__file__).resolve().parents[2] / "registry"
DAY = "2026-12-02"


def pair(active, versions=()):
    p = naming.Pair()
    p.active, p.versions = active, set(versions)
    p.tsw[""] = active
    return p


def test_a_renamed_product_joins_the_product_and_does_not_take_its_name():
    pairs = {
        ("a", "wireshark", "wireshark"): pair(393, ["1.0.0", "4.2.0"]),
        ("a", "ethereal", "ethereal"): pair(9, ["0.8.5", "0.99.0"]),
        ("o", "vmware", "esxi"): pair(548, ["7.0", "8.0"]),
        ("o", "vmware", "vsphere_esxi"): pair(33, ["5.5"]),
    }
    merges = {"ethereal:ethereal": "wireshark", "vmware:vsphere_esxi": "esxi", "broadcom:esxi": "esxi"}
    names = naming.assign(pairs, set(), {}, set(), merges)
    assert names[("a", "wireshark", "wireshark")][1] == names[("a", "ethereal", "ethereal")][1] == "wireshark"
    assert names[("o", "vmware", "esxi")][1] == names[("o", "vmware", "vsphere_esxi")][1] == "esxi"
    assert names[("a", "ethereal", "ethereal")][2].startswith("reviewed decision")


def test_the_registry_file_is_well_formed():
    entries = build._synonyms(REGISTRY)
    assert len(entries) >= 15
    for entry in entries:
        assert re.fullmatch(r"[a-z0-9][a-z0-9._+-]*", entry["product"]), entry
        assert entry.get("formerly") or entry.get("also"), entry
        for key in entry.get("cpe") or ():
            assert re.fullmatch(r"[^:\s]+:[^:\s]+", key), key
    products = [entry["product"] for entry in entries]
    assert len(products) == len(set(products))
    # One name leads to one product only.
    names = [naming.compact(n) for e in entries for n in (e.get("formerly") or []) + (e.get("also") or [])]
    assert len(names) == len(set(names))
    assert yaml.safe_load((REGISTRY / "products" / "synonyms.yaml").read_text(encoding="utf-8"))["synonyms"] == entries


@pytest.fixture()
def db(tmp_path):
    db = store.connect(tmp_path / "usi.sqlite")
    db.executemany("INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES (?, '', ?, ?, ?, ?, ?)", [
        ("wireshark", "a", "wireshark wireshark", "wireshark", "wireshark", 402),
        ("esxi", "o", "vmware esxi", "vmware", "esxi", 581),
        ("esx", "o", "vmware esx", "vmware", "esx", 30),
    ])
    db.executemany("INSERT INTO product_alias (kind, key, slug, namespace, basis) VALUES (?, ?, ?, '', 'test')", [
        ("cpe", "wireshark:wireshark", "wireshark"), ("cpe", "ethereal:ethereal", "wireshark"), ("cpe", "vmware:esxi", "esxi"),
        ("name", "wireshark", "wireshark"), ("name", "esxi", "esxi"), ("name", "vmwareesxi", "esxi"), ("name", "esx", "esx"),
    ])
    db.executemany("INSERT INTO synonym (key, slug, name, kind, note) VALUES (?, ?, ?, ?, ?)", [
        (naming.compact("Ethereal"), "wireshark", "Ethereal", "former name", "Ethereal was renamed Wireshark in 2006."),
        (naming.compact("Broadcom ESXi"), "esxi", "Broadcom ESXi", "other name", None),
        (naming.compact("VMware ESXi"), "esxi", "VMware ESXi", "other name", None),
    ])
    db.executemany("INSERT INTO cpe VALUES (?, 'a', ?, ?, 0, NULL, ?, 'auto', ?, ?)", [
        ("cpe:2.3:a:wireshark:wireshark:4.2.0:*:*:*:*:*:*:*", "wireshark", "wireshark", "usi:-:-:-:wireshark:4.2.0", DAY, DAY),
        ("cpe:2.3:a:ethereal:ethereal:0.99.0:*:*:*:*:*:*:*", "ethereal", "ethereal", "usi:-:-:-:wireshark:0.99.0", DAY, DAY),
    ])
    db.execute("INSERT INTO label (text, kind, ref) SELECT label || ' ' || slug, 'product', 'usi:-:-:-:' || slug FROM product")
    db.execute("INSERT INTO label (text, kind, ref) SELECT name, 'synonym', 'usi:-:-:-:' || slug FROM synonym")
    db.commit()
    yield db
    db.close()


def test_a_former_name_leads_to_the_product_and_says_so(db):
    first = suggest.suggest(db, "ethereal")[0]
    assert first["base"] == "usi:-:-:-:wireshark"
    assert first["via"] == {"name": "Ethereal", "kind": "former name"}
    assert first["note"] == "Ethereal was renamed Wireshark in 2006."
    # Typing the beginning of the former name is enough.
    assert suggest.suggest(db, "ether")[0]["via"]["name"] == "Ethereal"


def test_the_product_lists_its_other_names(db):
    first = suggest.suggest(db, "wireshark")[0]
    assert first["base"] == "usi:-:-:-:wireshark" and "via" not in first
    assert first["aka"] == [{"name": "Ethereal", "kind": "former name"}]


def test_a_publisher_change_is_one_product(db):
    for query in ("vmware esxi", "broadcom esxi", "esxi"):
        assert suggest.suggest(db, query)[0]["base"] == "usi:-:-:-:esxi", query
    assert suggest.suggest(db, "broadcom esxi")[0]["via"] == {"name": "Broadcom ESXi", "kind": "other name"}
    assert {a["name"] for a in suggest.suggest(db, "esxi")[0]["aka"]} == {"Broadcom ESXi", "VMware ESXi"}


def test_versions_published_under_the_former_name_belong_to_the_product(db):
    found = [v["version"] for v in suggest.versions(db, "usi:-:-:-:wireshark")["groups"][0]["versions"]]
    assert found == ["4.2.0", "0.99.0"]


def test_cpe_names_of_an_identifier(db):
    found = suggest.cpes(db, "usi:-:-:-:wireshark")
    # Both ways NVD writes the product, the current name first.
    assert [p["cpe"] for p in found["products"]] == [
        "cpe:2.3:a:ethereal:ethereal:*:*:*:*:*:*:*:*", "cpe:2.3:a:wireshark:wireshark:*:*:*:*:*:*:*:*",
    ] or [p["cpe"] for p in found["products"]] == [
        "cpe:2.3:a:wireshark:wireshark:*:*:*:*:*:*:*:*", "cpe:2.3:a:ethereal:ethereal:*:*:*:*:*:*:*:*",
    ]
    assert found["names"] == [] and found["related"] is None
    exact = suggest.cpes(db, "usi:-:-:-:wireshark:0.99.0")
    assert [n["cpe"] for n in exact["names"]] == ["cpe:2.3:a:ethereal:ethereal:0.99.0:*:*:*:*:*:*:*"]
    assert suggest.cpes(db, "usi:-:-:-:esx")["products"] == []


def test_a_package_has_no_cpe_of_its_own_but_points_to_the_product(db):
    found = suggest.cpes(db, "usi:deb:debian:12:wireshark:4.0.17-0+deb12u1")
    assert found["products"] == [] and found["related"]["usi"] == "usi:-:-:-:wireshark"
    assert len(found["related"]["products"]) == 2
