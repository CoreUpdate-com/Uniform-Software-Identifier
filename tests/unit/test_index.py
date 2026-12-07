"""Dictionary: CPE conversion, source parsing and search. No network: tiny hand-made data."""

import sqlite3
from pathlib import Path

import pytest

from usi import registry as registry_module
from usi.index import search as search_module
from usi.index import sources, store
from usi.index.cpe_names import Converter, slugify, split

CPE_NAMES = [
    ("cpe:2.3:a:haxx:curl:8.18.0:*:*:*:*:*:*:*", False),
    ("cpe:2.3:a:curl:curl:7.1:*:*:*:*:*:*:*", True),
    ("cpe:2.3:a:jenkins:git:4.0:*:*:*:*:jenkins:*:*", False),
    ("cpe:2.3:a:git-scm:git:2.40.0:*:*:*:*:*:*:*", False),
    ("cpe:2.3:h:tp-link:archer_c7:v5:*:*:*:*:*:*:*", False),
    ("cpe:2.3:o:tp-link:archer_c7_firmware:3.15.3:*:*:*:*:*:*:*", False),
    ("cpe:2.3:o:juniper:junos:19.1:r1-s4:*:*:*:*:*:*", False),
    ("cpe:2.3:a:microsoft:.net_framework:4.8:-:*:*:*:*:*:*", False),
    ("cpe:2.3:a:notepad-plus-plus:notepad\\+\\+:8.9.1:*:*:*:*:*:*:*", False),
    ("cpe:2.3:a:mozilla:firefox:*:*:*:*:esr:*:*:*", False),
    ("cpe:2.3:a:mozilla:firefox:-:*:*:*:*:*:*:*", False),
]


@pytest.fixture(scope="module")
def converter():
    conv = Converter()
    for name, deprecated in CPE_NAMES:
        conv.observe(name, deprecated)
    return conv


@pytest.mark.parametrize(
    "cpe,expected",
    [
        ("cpe:2.3:a:haxx:curl:8.18.0:*:*:*:*:*:*:*", "usi:-:-:-:curl:8.18.0"),
        # A deprecated vendor does not make the product ambiguous.
        ("cpe:2.3:a:curl:curl:7.1:*:*:*:*:*:*:*", "usi:-:-:-:curl:7.1"),
        # The same product string under two vendors: two different programs, never merged on the name.
        ("cpe:2.3:a:jenkins:git:4.0:*:*:*:*:jenkins:*:*", "usi:-:-:-:jenkins_git:4.0?tsw=jenkins"),
        ("cpe:2.3:a:git-scm:git:2.40.0:*:*:*:*:*:*:*", "usi:-:-:-:git-scm_git:2.40.0"),
        ("cpe:2.3:h:tp-link:archer_c7:v5:*:*:*:*:*:*:*", "usi:-:tp-link_archer_c7:-:hardware:v5"),
        ("cpe:2.3:o:tp-link:archer_c7_firmware:3.15.3:*:*:*:*:*:*:*", "usi:-:tp-link_archer_c7:-:firmware:3.15.3"),
        ("cpe:2.3:o:juniper:junos:19.1:r1-s4:*:*:*:*:*:*", "usi:-:-:-:junos:19.1-r1-s4"),
        ("cpe:2.3:a:microsoft:.net_framework:4.8:-:*:*:*:*:*:*", "usi:-:-:-:dotnet_framework:4.8"),
        ("cpe:2.3:a:notepad-plus-plus:notepad\\+\\+:8.9.1:*:*:*:*:*:*:*", "usi:-:-:-:notepad++:8.9.1"),
        ("cpe:2.3:a:mozilla:firefox:*:*:*:*:esr:*:*:*", "usi:-:-:-:firefox:*?edition=esr"),
        ("cpe:2.3:a:mozilla:firefox:-:*:*:*:*:*:*:*", "usi:-:-:-:firefox"),
    ],
)
def test_cpe_conversion(converter, cpe, expected):
    assert converter.convert(cpe) == expected


def test_cpe_split_and_slug():
    fields = split("cpe:2.3:a:vendor:pro\\:duct:1\\:2:*:*:*:*:*:*:*")
    assert (fields["product"], fields["version"]) == ("pro:duct", "1:2")
    assert split("cpe:/a:old:style") is None
    assert slugify("Some Product!") == "some_product"
    assert slugify(".net") == "dotnet"


def test_stanzas_keep_first_lines_only():
    text = "Package: curl\nVersion: 8.5.0-2ubuntu10.6\nDescription: tool\n more text\n\nPackage: libcurl4t64\nVersion: 8.5.0-2ubuntu10.6\nSource: curl\n"
    stanzas = list(sources._stanzas(text.splitlines(keepends=True)))
    assert [s["Package"] for s in stanzas] == ["curl", "libcurl4t64"]
    assert stanzas[0]["Description"] == "tool" and stanzas[1]["Source"] == "curl"


@pytest.fixture()
def db(tmp_path):
    db = store.connect(tmp_path / "usi.sqlite")
    day = "2026-12-02"
    db.executemany(
        "INSERT INTO package VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("deb", "ubuntu", "24.04", "curl", "8.5.0-2ubuntu10", "curl", "8.5.0-2ubuntu10", "release", "main", day, day),
            ("deb", "ubuntu", "24.04", "curl", "8.5.0-2ubuntu10.6", "curl", "8.5.0-2ubuntu10.6", "security", "main", day, day),
            ("deb", "debian", "12", "curl", "7.88.1-10+deb12u15", "curl", "7.88.1-10+deb12u15", "security", "main", day, day),
            ("deb", "debian", "12", "libtimedate-perl", "2.3300-2", "libtimedate-perl", "2.3300-2", "release", "main", day, day),
            ("deb", "ubuntu", "24.04", "libtimedate-perl", "2.3300-2", "libtimedate-perl", "2.3300-2", "release", "main", day, day),
            ("rpm", "rocky", "9", "curl", "7.76.1-35.el9_7.3", "curl", None, "release", "BaseOS", day, day),
        ],
    )
    db.execute("INSERT INTO winget VALUES ('7zip.7zip', '24.09', '7-Zip', ?, ?)", (day, day))
    db.execute("INSERT INTO winget_key VALUES ('norm_name', '7zip', '7zip.7zip', '24.09')")
    db.execute("INSERT INTO winget_key VALUES ('productcode', '{23170f69-40c1-2702-2409-000001000000}', '7zip.7zip', '24.09')")
    db.execute("INSERT INTO product VALUES ('7-zip', '', 'a', '7-zip 7-zip', '7-zip', '7-zip', 120)")
    db.execute("INSERT INTO product VALUES ('firefox', '', 'a', 'mozilla firefox', 'mozilla', 'firefox', 900)")
    db.execute("INSERT INTO product VALUES ('firefox_esr', '', 'a', 'mozilla firefox esr', 'mozilla', 'firefox_esr', 300)")
    db.execute("INSERT INTO cpe VALUES ('cpe:2.3:a:7-zip:7-zip:24.09:*:*:*:*:*:*:*', 'a', '7-zip', '7-zip', 0, '7-Zip 24.09', 'usi:-:-:-:7-zip:24.09', 'auto', ?, ?)", (day, day))
    db.execute(
        "INSERT INTO label (text, kind, ref) SELECT label || ' ' || replace(slug, '_', ' '), 'product', 'usi:-:-:-:' || slug FROM product"
    )
    db.commit()
    yield db
    db.close()


@pytest.fixture(scope="module")
def registry():
    return registry_module.load()


def find(db, registry, *args, **kwargs):
    return [(r["basis"], r["usi"]) for r in search_module.search(db, registry, *args, **kwargs)]


def test_package_with_host_and_version_is_confirmed_by_the_index(db, registry):
    assert find(db, registry, "curl", "8.5.0-2ubuntu10.6", "Ubuntu", "24.04.3") == [("index", "usi:deb:ubuntu:24.04:curl:8.5.0-2ubuntu10.6")]


def test_version_missing_from_the_index_is_still_computed_from_the_host(db, registry):
    assert find(db, registry, "curl", "8.5.0-2ubuntu10.9", "Ubuntu", "24.04") == [("os", "usi:deb:ubuntu:24.04:curl:8.5.0-2ubuntu10.9")]


def test_without_host_every_release_that_ships_the_version_is_returned(db, registry):
    assert find(db, registry, "libtimedate-perl", "2.3300-2") == [
        ("index", "usi:deb:debian:12:libtimedate-perl:2.3300-2"),
        ("index", "usi:deb:ubuntu:24.04:libtimedate-perl:2.3300-2"),
    ]


def test_name_only_gives_patterns_per_release(db, registry):
    results = find(db, registry, "curl", os_name="Debian")
    assert results == [("name", "usi:deb:debian:12:curl:*")]


def test_windows_display_name(db, registry):
    results = search_module.search(db, registry, "7-Zip 24.09 (x64 edition)", "24.9.0.0")
    assert ("cpe", "usi:-:-:-:7-zip:24.09") in [(r["basis"], r["usi"]) for r in results]
    assert any(r["basis"] == "winget" and "7zip.7zip" in r["evidence"] and "24.09 listed" in r["evidence"] for r in results)


def test_msi_product_code(db, registry):
    results = search_module.search(db, registry, "{23170F69-40C1-2702-2409-000001000000}")
    assert results and results[0]["basis"] == "winget" and "7zip.7zip 24.09" in results[0]["evidence"]


def test_closest_product_first(db, registry):
    results = find(db, registry, "Mozilla Firefox (x64 fr)", "140.0")
    assert results[0] == ("label", "usi:-:-:-:firefox:140.0")
    assert ("label", "usi:-:-:-:firefox_esr:140.0") in results


def test_unknown_name_gives_nothing(db, registry):
    assert find(db, registry, "zzz-not-a-thing", "1.0") == []


def test_centos_3_header_line():
    match = sources._HEADER_RE.match("2:aspell-en-gb-0.33.7.1-25.3.rhel3.i386=RedHat/RPMS/aspell-en-gb-0.33.7.1-25.3.rhel3.i386.rpm")
    assert (match["epoch"], match["name"], match["ver"], match["rel"], match["arch"]) == ("2", "aspell-en-gb", "0.33.7.1", "25.3.rhel3", "i386")


def test_rpm_targets_expand_point_releases():
    entry = {"namespace": "centos", "majors": {"3": {"dirs": ["3.8", "3.9"], "repos": ["os", "updates"], "url": "https://v/{dir}/{repo}/i386/", "format": "headers"}}}
    assert list(sources.rpm_targets(entry)) == [
        ("3", "3.8/os", "https://v/3.8/os/i386/", "headers"), ("3", "3.8/updates", "https://v/3.8/updates/i386/", "headers"),
        ("3", "3.9/os", "https://v/3.9/os/i386/", "headers"), ("3", "3.9/updates", "https://v/3.9/updates/i386/", "headers"),
    ]
    plain = {"namespace": "rhel", "releases": ["9"], "repos": ["baseos"], "url": "https://u/ubi{release}/{repo}/os/"}
    assert list(sources.rpm_targets(plain)) == [("9", "baseos", "https://u/ubi9/baseos/os/", "repodata")]


def test_language_registries(db, registry):
    day = "2026-12-02"
    db.executemany(
        "INSERT INTO package VALUES (?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, ?, ?)",
        [
            ("gem", "", "", "rails", "7.1.3", day, day),
            ("cargo", "", "", "serde", "1.0.200", day, day),
            ("golang", "github.com/gorilla", "", "mux", "v1.8.0", day, day),
        ],
    )
    db.executemany("INSERT INTO pkgname VALUES (?, ?, ?, ?, ?)", [("pypi", "", "zope-interface", day, day), ("npm", "@angular", "core", day, day), ("npm", "", "rails", day, day)])
    db.commit()
    assert find(db, registry, "serde", "1.0.200") == [("index", "usi:cargo:-:-:serde:1.0.200")]
    assert find(db, registry, "serde", "9.9.9") == [("name", "usi:cargo:-:-:serde:9.9.9")]
    assert find(db, registry, "github.com/gorilla/mux", "v1.8.0") == [("index", "usi:golang:github.com/gorilla:-:mux:v1.8.0")]
    # The name is normalised as the registry does; versions of pypi and npm are not indexed.
    assert find(db, registry, "Zope.Interface", "6.0") == [("name", "usi:pypi:-:-:zope-interface:6.0")]
    assert find(db, registry, "@angular/core", "17.3.0") == [("name", "usi:npm:@angular:-:core:17.3.0")]
    # A name that exists on several registries returns every candidate, or one with --type.
    assert find(db, registry, "rails", "7.1.3") == [("index", "usi:gem:-:-:rails:7.1.3"), ("name", "usi:npm:-:-:rails:7.1.3")]
    assert find(db, registry, "rails", "7.1.3", only="gem") == [("index", "usi:gem:-:-:rails:7.1.3")]


SAP_RULES = {"sap": {
    "levels": ["sp_level_", "patch_level", "sp"],
    "undotted": ["sap_basis"],
    "products": {"basis": "sap_basis", "sap_kernel_krnl64uc": {"product": "sap_kernel", "variant": "krnl64uc"},
                 "internet_communication_manager": {"product": "sap_icm", "part_of": "sap_kernel"}, "web_dispatcher": "sap_web_dispatcher"},
    "in_version": {"sap_basis": "sap_basis", "kernel": "sap_kernel", "krnl64uc": {"product": "sap_kernel", "variant": "krnl64uc"},
                   "kernel64uc": {"product": "sap_kernel", "variant": "krnl64uc"}, "webdisp": "sap_web_dispatcher"},
}}


@pytest.mark.parametrize(
    "cpe,expected",
    [
        # The component NVD wrote inside the version field of a marketing product.
        ("cpe:2.3:a:sap:netweaver_application_server_abap:sap_basis_757:*:*:*:*:*:*:*", "usi:-:-:-:sap_basis:757"),
        ("cpe:2.3:a:sap:netweaver_as_abap:kernel64uc_7.22ext:*:*:*:*:*:*:*", "usi:-:-:-:sap_kernel:7.22ext?edition=krnl64uc"),
        ("cpe:2.3:a:sap:adaptive_server_enterprise:kernel_7.53:*:*:*:*:*:*:*", "usi:-:-:-:sap_kernel:7.53"),
        # The component named alone gives no version.
        ("cpe:2.3:a:sap:netweaver_application_server_abap:krnl64uc:*:*:*:*:*:*:*", "usi:-:-:-:sap_kernel?edition=krnl64uc"),
        # An NVD product that is the component under another name.
        ("cpe:2.3:a:sap:basis:756:*:*:*:*:*:*:*", "usi:-:-:-:sap_basis:756"),
        ("cpe:2.3:a:sap:sap_kernel_krnl64uc:7.22:*:*:*:*:*:*:*", "usi:-:-:-:sap_kernel:7.22?edition=krnl64uc"),
        # A component shipped inside the kernel keeps its name and takes the kernel release and variant.
        ("cpe:2.3:a:sap:internet_communication_manager:krnl64uc_7.22:*:*:*:*:*:*:*", "usi:-:-:-:sap_icm:7.22?edition=krnl64uc"),
        ("cpe:2.3:a:sap:internet_communication_manager:7.53:*:*:*:*:*:*:*", "usi:-:-:-:sap_icm:7.53"),
        # Otherwise the token says more than the product NVD filed the name under.
        ("cpe:2.3:a:sap:internet_communication_manager:webdisp_7.53:*:*:*:*:*:*:*", "usi:-:-:-:sap_web_dispatcher:7.53"),
        ("cpe:2.3:a:sap:web_dispatcher:7.22ext:*:*:*:*:*:*:*", "usi:-:-:-:sap_web_dispatcher:7.22ext"),
        # A support package level is written after the release; any other update stays as NVD wrote it.
        ("cpe:2.3:a:sap:basis:7.00:sp_level_0031:*:*:*:*:*:*", "usi:-:-:-:sap_basis:700.31"),
        ("cpe:2.3:a:sap:basis:7.00:ehp2:*:*:*:*:*:*", "usi:-:-:-:sap_basis:700-ehp2"),
        # "7.57" and "757" are one release of an ABAP component; a one-digit minor is left alone.
        ("cpe:2.3:a:sap:basis:7.57:*:*:*:*:*:*:*", "usi:-:-:-:sap_basis:757"),
        ("cpe:2.3:a:sap:basis:7.5:*:*:*:*:*:*:*", "usi:-:-:-:sap_basis:7.5"),
        ("cpe:2.3:a:sap:business_client:6.0:patch_level10:*:*:*:*:*:*", "usi:-:-:-:business_client:6.0-patch_level10"),
        # A plain version stays with the product NVD names; another vendor is not concerned.
        ("cpe:2.3:a:sap:netweaver_application_server_abap:7.50:*:*:*:*:*:*:*", "usi:-:-:-:netweaver_application_server_abap:7.50"),
        ("cpe:2.3:a:other:tool:kernel_7.53:*:*:*:*:*:*:*", "usi:-:-:-:tool:kernel_7.53"),
    ],
)
def test_a_technical_component_is_named_whatever_product_nvd_filed_it_under(cpe, expected):
    assert Converter(components=SAP_RULES).convert(cpe) == expected


def test_a_source_that_fails_today_does_not_stop_the_others(tmp_path, monkeypatch):
    from usi.index import build, registries

    def broken(*args, **kwargs):
        raise RuntimeError("cannot download https://example.invalid/versions")

    monkeypatch.setattr(registries, "gems", broken)
    monkeypatch.setattr(registries, "crates", lambda *a, **k: iter([("serde", "1.0.200")]))
    counts = build.sync(tmp_path / "usi.sqlite", tmp_path / "cache", only=("gem", "cargo"), log=lambda *_: None)
    assert counts["failed_today"] == ["gem"]
    db = sqlite3.connect(tmp_path / "usi.sqlite")
    assert db.execute("SELECT name, version FROM package WHERE type = 'cargo'").fetchall() == [("serde", "1.0.200")]
    assert db.execute("SELECT value FROM meta WHERE key = 'last_failures'").fetchone() == ("gem",)
    db.close()


def test_every_source_is_read_over_https():
    import re

    text = (Path(__file__).resolve().parents[2] / "registry" / "sources.yaml").read_text(encoding="utf-8")
    assert not re.findall(r"http://", text)
