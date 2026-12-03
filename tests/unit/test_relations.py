"""Links between identifiers: package and product, update and build. A link is never a synonym."""

import pytest

from usi.index import naming, store, suggest
from usi.index.build import microsoft_product

DAY = "2026-12-02"


@pytest.mark.parametrize(
    "type_,version,expected",
    [
        ("deb", "8.5.0-2ubuntu10.6", "8.5.0"),
        ("deb", "7.88.1-10+deb12u15", "7.88.1"),
        ("deb", "2:9.0.1378-2+deb12u2", "9.0.1378"),
        ("deb", "18.19.1+dfsg-6ubuntu5", "18.19.1"),
        ("deb", "3.0.13-0ubuntu3.17", "3.0.13"),
        ("rpm", "1:3.5.9-1.el9_9", "3.5.9"),
        ("rpm", "7.76.1-44.el9_9.1", "7.76.1"),
        ("apk", "3.5.10-r0", "3.5.10"),
        ("deb", "1.0~rc1-1", "1.0~rc1"),  # a release candidate is the publisher's own version
    ],
)
def test_the_publisher_version_a_package_is_built_from(type_, version, expected):
    assert suggest.upstream_version(type_, version) == expected


def test_microsoft_product_names():
    known = {"windows_11_24h2", "windows_10_22h2", "windows_server_2022_23h2"}
    assert microsoft_product("Windows 11 Version 24H2 for x64-based Systems", known) == ("windows_11_24h2", "x64")
    assert microsoft_product("Windows 10 Version 22H2 for 32-bit Systems", known) == ("windows_10_22h2", "x86")
    assert microsoft_product("Windows Server 2022, 23H2 Edition (Server Core installation)", known) == ("windows_server_2022_23h2", None)
    assert microsoft_product("Microsoft Office 2019 for 64-bit editions", known) == (None, None)


@pytest.fixture()
def db(tmp_path):
    db = store.connect(tmp_path / "usi.sqlite")
    db.executemany("INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES (?, '', ?, ?, ?, ?, 10)", [
        ("curl", "a", "haxx curl", "haxx", "curl"), ("windows_11_24h2", "o", "microsoft windows 11 24h2", "microsoft", "windows_11_24h2"),
    ])
    db.executemany("INSERT INTO product_alias (kind, key, slug, namespace, basis) VALUES (?, ?, ?, '', 'test')", [
        ("cpe", "haxx:curl", "curl"), ("name", naming.compact("curl"), "curl"),
    ])
    db.executemany("INSERT INTO package VALUES (?, ?, ?, ?, ?, ?, NULL, 'release', 'main', ?, ?)", [
        ("deb", "ubuntu", "24.04", "curl", "8.5.0-2ubuntu10.6", "curl", DAY, DAY),
        ("deb", "ubuntu", "24.04", "libcurl4t64", "8.5.0-2ubuntu10.6", "curl", DAY, DAY),
        ("deb", "debian", "12", "curl", "7.88.1-10+deb12u15", "curl", DAY, DAY),
        ("rpm", "rocky", "9", "libcurl", "7.76.1-35.el9_7.3", "curl", DAY, DAY),
        ("deb", "ubuntu", "24.04", "unrelated", "8.5.0-1", "unrelated", DAY, DAY),
    ])
    db.executemany("INSERT INTO patch VALUES ('microsoft', ?, ?, ?, ?, '2024-Oct', ?, ?)", [
        ("KB5044284", "Windows 11 Version 24H2 for x64-based Systems", "10.0.26100.2033", "KB5043080", "windows_11_24h2", "x64"),
        ("KB5044284", "Windows 11 Version 24H2 for ARM64-based Systems", "10.0.26100.2033", "KB5043080", "windows_11_24h2", "arm64"),
    ])
    db.commit()
    yield db
    db.close()


def test_a_package_leads_to_the_product_version_it_is_built_from(db):
    found = suggest.relations(db, "usi:deb:ubuntu:24.04:curl:8.5.0-2ubuntu10.6")
    assert found["product"]["usi"] == "usi:-:-:-:curl:8.5.0"
    # A library package of the same source leads to the same product.
    assert suggest.relations(db, "usi:deb:ubuntu:24.04:libcurl4t64:8.5.0-2ubuntu10.6")["product"]["usi"] == "usi:-:-:-:curl:8.5.0"
    assert suggest.relations(db, "usi:deb:ubuntu:24.04:unrelated:8.5.0-1")["product"] is None


def test_a_product_version_lists_the_packages_built_from_it(db):
    found = suggest.relations(db, "usi:-:-:-:curl:8.5.0")
    assert [p["usi"] for p in found["packages"]] == [
        "usi:deb:ubuntu:24.04:libcurl4t64:8.5.0-2ubuntu10.6", "usi:deb:ubuntu:24.04:curl:8.5.0-2ubuntu10.6",
    ]
    assert suggest.relations(db, "usi:-:-:-:curl:7.76.1")["packages"][0]["usi"] == "usi:rpm:rocky:9:libcurl:7.76.1-35.el9_7.3"


def test_a_product_without_version_says_where_it_is_packaged(db):
    found = suggest.relations(db, "usi:-:-:-:curl")
    assert found["packages"] == [] and found["packaged_in"] == ["ubuntu 24.04", "rocky 9", "debian 12"]


def test_an_update_leads_to_the_build_it_brings_and_back(db):
    found = suggest.relations(db, "usi:patch:microsoft:-:KB5044284")
    assert found["builds"] == [{"usi": "usi:-:-:-:windows_11_24h2:10.0.26100.2033", "product": "Windows 11 Version 24H2 for ARM64-based Systems",
                                "build": "10.0.26100.2033", "arch": ["arm64", "x64"]}]
    assert found["supersedes"] == ["usi:patch:microsoft:-:KB5043080"]
    assert suggest.relations(db, "usi:-:-:-:windows_11_24h2:10.0.26100.2033")["patches"] == ["usi:patch:microsoft:-:KB5044284"]


def test_a_language_package_leads_to_the_product_nvd_lists_for_its_ecosystem(db):
    db.executemany("INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES (?, '', 'a', ?, ?, ?, 5)", [
        ("angular", "angular angular", "angular", "angular"), ("angularjs", "angularjs angular", "angularjs", "angular"),
    ])
    db.executemany("INSERT INTO product_alias (kind, key, slug, namespace, basis) VALUES (?, ?, ?, '', 'test')", [
        ("cpe", "angular:angular", "angular"), ("cpe", "angularjs:angular", "angularjs"),
        ("name", naming.compact("angular"), "angular"), ("name", naming.compact("angular"), "angularjs"),
    ])
    db.executemany("INSERT INTO cpe VALUES (?, 'a', ?, 'angular', ?, NULL, ?, 'auto', ?, ?)", [
        ("cpe:2.3:a:angular:angular:17.3.0:*:*:*:*:node.js:*:*", "angular", 0, "usi:-:-:-:angular:17.3.0?tsw=node.js", DAY, DAY),
        ("cpe:2.3:a:angularjs:angular:1.2.0:*:*:*:*:node.js:*:*", "angularjs", 1, "usi:-:-:-:angularjs:1.2.0?tsw=node.js", DAY, DAY),
    ])
    db.commit()
    # The scope of an npm package names the project; "core" alone would say nothing.
    found = suggest.cpes(db, "usi:npm:@angular:-:core:17.3.0")
    assert found["related"]["usi"] == "usi:-:-:-:angular"
    assert [p["cpe"] for p in found["related"]["products"]] == ["cpe:2.3:a:angular:angular:*:*:*:*:*:node.js:*:*"]
    assert suggest.relations(db, "usi:npm:@angular:-:core:17.3.0")["product"]["usi"] == "usi:-:-:-:angular:17.3.0"
    assert suggest.cpes(db, "usi:npm:@nobody:-:core:1.0.0")["related"] is None
