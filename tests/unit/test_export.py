"""Static export: hashed JSON files any tool can read with one request per key."""

import gzip
import hashlib
import json

import pytest

from usi.index import export, naming, store

DAY = "2026-12-03"


@pytest.fixture()
def site(tmp_path):
    db = store.connect(tmp_path / "usi.sqlite")
    db.executemany("INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES (?, '', ?, ?, ?, ?, ?)", [
        ("firefox", "a", "mozilla firefox", "mozilla", "firefox", 3), ("firefox_esr", "a", "mozilla firefox esr", "mozilla", "firefox_esr", 1),
        ("curl", "a", "haxx curl", "haxx", "curl", 1),
    ])
    db.executemany("INSERT INTO product_alias (kind, key, slug, namespace, basis) VALUES (?, ?, ?, '', 'test')", [
        ("cpe", "mozilla:firefox", "firefox"), ("cpe", "haxx:curl", "curl"), ("winget", "Mozilla.Firefox", "firefox"),
        ("name", naming.compact("firefox"), "firefox"), ("name", naming.compact("curl"), "curl"),
    ])
    db.executemany("INSERT INTO cpe VALUES (?, 'a', ?, ?, ?, NULL, ?, 'auto', ?, ?)", [
        ("cpe:2.3:a:mozilla:firefox:140.0:*:*:*:*:*:*:*", "mozilla", "firefox", 0, "usi:-:-:-:firefox:140.0", DAY, DAY),
        ("cpe:2.3:a:mozilla:firefox:9.0:*:*:*:*:*:*:*", "mozilla", "firefox", 0, "usi:-:-:-:firefox:9.0", DAY, DAY),
        ("cpe:2.3:a:mozilla:firefox:*:*:*:*:*:*:*:*", "mozilla", "firefox", 0, "usi:-:-:-:firefox:*", DAY, DAY),
        ("cpe:2.3:a:haxx:curl:8.5.0:*:*:*:*:*:*:*", "haxx", "curl", 0, "usi:-:-:-:curl:8.5.0", DAY, DAY),
    ])
    db.execute("INSERT INTO winget VALUES ('Mozilla.Firefox', '141.0.2', 'Mozilla Firefox', ?, ?)", (DAY, DAY))
    db.executemany("INSERT INTO package VALUES (?, ?, ?, ?, ?, ?, NULL, ?, NULL, ?, ?)", [
        ("deb", "ubuntu", "24.04", "curl", "8.5.0-2ubuntu10.6", "curl", "security", DAY, DAY),
        ("deb", "ubuntu", "24.04", "libcurl4t64", "8.5.0-2ubuntu10.6", "curl", "security", DAY, DAY),
        ("deb", "debian", "12", "curl", "7.88.1-10+deb12u15", "curl", "security", DAY, DAY),
        ("cargo", "", "", "serde", "1.0.9", None, None, DAY, DAY),
        ("cargo", "", "", "serde", "1.0.200", None, None, DAY, DAY),
    ])
    db.execute("INSERT INTO pkgname VALUES ('pypi', '', 'requests', ?, ?)", (DAY, DAY))
    db.execute("INSERT INTO patch VALUES ('microsoft', 'KB5044284', 'Windows 11 Version 24H2 for x64-based Systems', '10.0.26100.2033', 'KB5043080', '2024-Oct', 'firefox', 'x64')")
    db.execute("INSERT INTO branch VALUES ('firefox_esr', 'firefox', 'ESR', 'Extended Support Release')")
    db.commit()
    out = tmp_path / "site"
    manifest = export.export(db, out, page="<p>page</p>", log=lambda *_: None)
    db.close()
    return out / "data" / "v1", manifest


def lookup(data, manifest, table, key):
    """What a client does: hash the key, open the one file, read the entry."""
    name = hashlib.sha256(key.encode("utf-8")).hexdigest()[: manifest["tables"][table]]
    return read(data / table / f"{name}.json.gz").get(key)


def read(path):
    return json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))


def test_the_file_of_a_key_is_given_by_its_hash(site):
    data, manifest = site
    assert manifest["format"] == "usi-static/1" and manifest["hash"] == "sha256"
    assert lookup(data, manifest, "cpe", "cpe:2.3:a:mozilla:firefox:140.0:*:*:*:*:*:*:*") == ["usi:-:-:-:firefox:140.0", 0]
    assert lookup(data, manifest, "pair", "haxx:curl") == ["curl", None]
    assert lookup(data, manifest, "name", "firefox") == ["firefox"]
    assert lookup(data, manifest, "meta", "usi:-:-:-:firefox") == ["mozilla firefox", "a", 3, 1, "reviewed"]  # a branch is declared for it
    assert lookup(data, manifest, "meta", "usi:-:-:-:curl")[4] == "provisional"
    for table, digits in manifest["tables"].items():
        for path in (data / table).glob("*.json.gz"):
            stem = path.name.split(".")[0]
            assert len(stem) == digits
            for key in read(path):
                assert hashlib.sha256(key.encode("utf-8")).hexdigest().startswith(stem)


def test_a_product_has_its_versions_cpe_names_and_links(site):
    data, manifest = site
    ver = lookup(data, manifest, "ver", "usi:-:-:-:firefox")
    assert ver["v"] == [["141.0.2", "winget"], ["140.0", "NVD"], ["9.0", "NVD"]]
    assert ver["p"] == {"10.0.26100.2033": ["usi:patch:microsoft:-:KB5044284"]}
    cpen = lookup(data, manifest, "cpen", "usi:-:-:-:firefox")
    assert cpen["pairs"] == [["cpe:2.3:a:mozilla:firefox:*:*:*:*:*:*:*:*", 3, 0]]
    assert cpen["n"]["140.0"] == [["cpe:2.3:a:mozilla:firefox:140.0:*:*:*:*:*:*:*", 0]]
    curl = lookup(data, manifest, "ver", "usi:-:-:-:curl")
    assert curl["k"]["8.5.0"]["t"] == 2 and curl["in"] == ["ubuntu 24.04", "debian 12"]


def test_packages_modules_and_updates(site):
    data, manifest = site
    deb = lookup(data, manifest, "pkg", "deb:*:curl")
    assert [g[:2] for g in deb["g"]] == [["ubuntu", "24.04"], ["debian", "12"]] and deb["prod"][0] == "curl"
    assert lookup(data, manifest, "pkg", "deb:*:libcurl4t64")["prod"] == ["curl", "source package curl"]
    assert lookup(data, manifest, "pkg", "cargo:-:serde")["v"] == ["1.0.200", "1.0.9"]
    assert lookup(data, manifest, "pkg", "pypi:-:requests") == {"live": 1}
    kb = lookup(data, manifest, "kb", "KB5044284")
    assert kb["b"][0]["usi"] == "usi:-:-:-:firefox:10.0.26100.2033" and kb["s"] == ["usi:patch:microsoft:-:KB5043080"]


def test_search_files_hold_every_word_prefix(site):
    data, _ = site
    entries = read(data / "search" / "fi.json.gz")
    assert {e[0] for e in entries} == {"firefox", "firefox_esr"}
    assert read(data / "branches.json.gz") == [["firefox_esr", "firefox", "ESR", "Extended Support Release"]]
    assert (data.parent.parent / "index.html").read_text(encoding="utf-8") == "<p>page</p>"
