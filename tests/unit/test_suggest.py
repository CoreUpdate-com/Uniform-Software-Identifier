"""Search as a person types. Tiny hand-made dictionary, no network."""

import pytest

from usi.ident import UsiError
from usi.index import naming, store, suggest

DAY = "2026-12-02"


@pytest.fixture()
def db(tmp_path):
    db = store.connect(tmp_path / "usi.sqlite")
    products = [
        ("firefox", "a", "mozilla firefox", "mozilla", "firefox", 1011),
        ("firefox_esr", "a", "mozilla firefox esr", "mozilla", "firefox_esr", 300),
        ("firefox_focus", "a", "mozilla firefox focus", "mozilla", "firefox_focus", 12),
        ("notepad++", "a", "notepad-plus-plus notepad++", "notepad-plus-plus", "notepad++", 381),
        ("sharex", "a", "ShareX", "ShareX", "ShareX", 0),
        ("curl", "a", "haxx curl", "haxx", "curl", 236),
    ]
    db.executemany("INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES (?, '', ?, ?, ?, ?, ?)", products)
    db.execute("INSERT INTO label (text, kind, ref) SELECT label || ' ' || replace(slug, '_', ' '), 'product', 'usi:-:-:-:' || slug FROM product")
    aliases = [("cpe", f"{vendor}:{product}", slug) for slug, _, _, vendor, product, names in products if names]
    aliases += [("name", naming.compact(text), slug) for text, slug in (
        ("firefox", "firefox"), ("mozilla firefox", "firefox"), ("notepad++", "notepad++"), ("curl", "curl"), ("sharex", "sharex"),
    )]
    aliases += [("winget", "Mozilla.Firefox", "firefox"), ("winget", "ShareX.ShareX", "sharex")]
    db.executemany("INSERT INTO product_alias (kind, key, slug, namespace, basis) VALUES (?, ?, ?, '', 'test')", aliases)
    db.executemany("INSERT INTO cpe VALUES (?, 'a', ?, ?, 0, NULL, ?, 'auto', ?, ?)", [
        ("cpe:2.3:a:mozilla:firefox:140.0:*:*:*:*:*:*:*", "mozilla", "firefox", "usi:-:-:-:firefox:140.0", DAY, DAY),
        ("cpe:2.3:a:mozilla:firefox:9.0:*:*:*:*:*:*:*", "mozilla", "firefox", "usi:-:-:-:firefox:9.0", DAY, DAY),
        ("cpe:2.3:a:mozilla:firefox:*:*:*:*:*:*:*:*", "mozilla", "firefox", "usi:-:-:-:firefox:*", DAY, DAY),
    ])
    db.execute("INSERT INTO winget VALUES ('Mozilla.Firefox', '141.0.2', 'Mozilla Firefox', ?, ?)", (DAY, DAY))
    db.executemany("INSERT INTO package VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, NULL, ?, ?)", [
        ("deb", "ubuntu", "24.04", "curl", "8.5.0-2ubuntu10", "release", DAY, DAY),
        ("deb", "ubuntu", "24.04", "curl", "8.5.0-2ubuntu10.6", "security", DAY, DAY),
        ("deb", "debian", "12", "curl", "7.88.1-10+deb12u15", "security", DAY, DAY),
        ("rpm", "rocky", "9", "curl", "7.76.1-35.el9_7.3", "release", DAY, DAY),
        ("cargo", "", "", "curl", "0.4.47", None, DAY, DAY),
        ("cargo", "", "", "serde", "1.0.200", None, DAY, DAY),
        ("cargo", "", "", "serde", "1.0.9", None, DAY, DAY),
    ])
    db.execute("INSERT INTO pkgname VALUES ('pypi', '', 'requests', ?, ?)", (DAY, DAY))
    db.commit()
    yield db
    db.close()


def bases(db, query):
    return [item["base"] for item in suggest.suggest(db, query)]


def test_the_product_named_exactly_so_comes_first(db):
    assert bases(db, "firefox")[0] == "usi:-:-:-:firefox"
    assert bases(db, "Mozilla Firefox")[0] == "usi:-:-:-:firefox"
    assert set(bases(db, "firefox")) >= {"usi:-:-:-:firefox_esr", "usi:-:-:-:firefox_focus"}
    assert bases(db, "notepad++") == ["usi:-:-:-:notepad++"]


def test_a_prefix_is_enough(db):
    assert "usi:-:-:-:firefox" in bases(db, "firef")
    assert bases(db, "sharex") == ["usi:-:-:-:sharex"]


def test_packages_and_modules_of_that_exact_name_follow_the_product(db):
    assert bases(db, "curl") == ["usi:-:-:-:curl", "usi:deb:*:*:curl", "usi:rpm:*:*:curl", "usi:cargo:-:-:curl"]
    assert bases(db, "serde") == ["usi:cargo:-:-:serde"]
    assert bases(db, "Requests") == ["usi:pypi:-:-:requests"]
    assert bases(db, "no such thing at all") == []


def test_versions_of_a_product_merge_nvd_and_winget_newest_first(db):
    found = suggest.versions(db, "usi:-:-:-:firefox")["groups"][0]["versions"]
    assert [(v["version"], v["source"]) for v in found] == [("141.0.2", "winget"), ("140.0", "NVD"), ("9.0", "NVD")]


def test_versions_of_the_firmware_of_a_hardware_model(db):
    db.executemany("INSERT INTO cpe VALUES (?, 'o', 'dell', 'latitude_7440_firmware', 0, NULL, ?, 'auto', ?, ?)", [
        ("cpe:2.3:o:dell:latitude_7440_firmware:1.12.0:*:*:*:*:*:*:*", "usi:-:dell_latitude_7440:-:firmware:1.12.0", DAY, DAY),
        ("cpe:2.3:o:dell:latitude_7440_firmware:1.22.0:*:*:*:*:*:*:*", "usi:-:dell_latitude_7440:-:firmware:1.22.0", DAY, DAY),
        ("cpe:2.3:o:dell:latitude_7450_firmware:1.3.0:*:*:*:*:*:*:*", "usi:-:dell_latitude_7450:-:firmware:1.3.0", DAY, DAY),
    ])
    found = suggest.versions(db, "usi:-:dell_latitude_7440:-:firmware")["groups"][0]["versions"]
    assert [v["version"] for v in found] == ["1.22.0", "1.12.0"]


def test_versions_of_a_distribution_package_are_grouped_by_release(db):
    groups = suggest.versions(db, "usi:deb:*:*:curl")["groups"]
    assert [(g["label"], [v["version"] for v in g["versions"]]) for g in groups] == [
        ("ubuntu 24.04", ["8.5.0-2ubuntu10.6", "8.5.0-2ubuntu10"]),
        ("debian 12", ["7.88.1-10+deb12u15"]),
    ]


def test_versions_of_a_module(db):
    assert [v["version"] for v in suggest.versions(db, "usi:cargo:-:-:serde")["groups"][0]["versions"]] == ["1.0.200", "1.0.9"]
    # PyPI versions are asked from the registry; with live=False nothing is listed and the version is typed by hand.
    assert suggest.versions(db, "usi:pypi:-:-:requests", live=False)["groups"][0]["versions"] == []


def test_build_the_final_identifier(db):
    assert suggest.build("usi:-:-:-:firefox", "140.0") == "usi:-:-:-:firefox:140.0"
    assert suggest.build("usi:-:-:-:firefox") == "usi:-:-:-:firefox"
    assert suggest.build("usi:deb:*:*:curl", "8.5.0-2ubuntu10.6", "ubuntu", "24.04") == "usi:deb:ubuntu:24.04:curl:8.5.0-2ubuntu10.6"
    assert suggest.build("usi:deb:*:*:curl", "0:8.5.0-2") == "usi:deb:*:*:curl:8.5.0-2"
    assert suggest.build("usi:pypi:-:-:requests", " 2.32.3 ") == "usi:pypi:-:-:requests:2.32.3"
    with pytest.raises(UsiError):
        suggest.build("not an identifier", "1.0")


def test_natural_order():
    assert sorted(["1.9", "1.10", "1.2"], key=suggest.natural) == ["1.2", "1.9", "1.10"]


def test_an_identifier_pasted_as_it_is(db):
    # A USI, canonicalised.
    item = suggest.suggest(db, "USI:-:-:-:Firefox:140.0")[0]
    assert (item["base"], item["version"], item["kind"], item["direct"]) == ("usi:-:-:-:firefox", "140.0", "USI", True)
    # A Package URL; without a distribution release it is a pattern.
    item = suggest.suggest(db, "pkg:deb/ubuntu/curl@8.5.0-2ubuntu10.6?distro=ubuntu-24.04")[0]
    assert (item["base"], item["version"], item["how"]) == ("usi:deb:ubuntu:24.04:curl", "8.5.0-2ubuntu10.6", "purl")
    assert suggest.suggest(db, "pkg:pypi/Requests@2.32.3")[0]["base"] == "usi:pypi:-:-:requests"
    assert suggest.suggest(db, "pkg:deb/ubuntu/curl@8.5.0")[0]["base"] == "usi:deb:ubuntu:*:curl"


def test_a_cpe_name_pasted_as_it_is(db):
    exact = suggest.suggest(db, "cpe:2.3:a:mozilla:firefox:140.0:*:*:*:*:*:*:*")[0]
    assert (exact["base"], exact["version"], exact["how"]) == ("usi:-:-:-:firefox", "140.0", "cpe_exact")
    # Short forms and the 2.2 URI are completed; a version NVD does not list still converts.
    for text in ("cpe:2.3:a:mozilla:firefox:150.0", "cpe:/a:mozilla:firefox:150.0"):
        item = suggest.suggest(db, text)[0]
        assert (item["base"], item["version"], item["how"]) == ("usi:-:-:-:firefox", "150.0", "cpe_pair"), text
    unknown = suggest.suggest(db, "cpe:2.3:a:somevendor:someapp:1.0")[0]
    assert (unknown["base"], unknown["how"]) == ("usi:-:-:-:someapp", "cpe_unknown")


def test_a_malformed_identifier_says_why(db):
    for text in ("cpe:2.3:zz", "pkg:curl", "usi:deb"):
        item = suggest.suggest(db, text)[0]
        assert item["error"] and item["detail"], text


def test_a_release_channel_is_not_a_version_of_the_product(db):
    from usi.index.build import winget_channel

    assert winget_channel("Mozilla.Firefox.Nightly.MSIX") == "nightly"
    assert winget_channel("Mozilla.Firefox.DeveloperEdition.fr") == "developer"
    assert winget_channel("Microsoft.VisualStudioCode.Insiders") == "insiders"
    assert winget_channel("Mozilla.Firefox.fr") is None and winget_channel("Beta.Tool") is None
    db.execute("INSERT INTO product_alias (kind, key, slug, namespace, basis) VALUES ('winget', 'Mozilla.Firefox.Nightly', 'firefox', '', 'variant, channel nightly')")
    db.execute("INSERT INTO winget VALUES ('Mozilla.Firefox.Nightly', '163.2612.109.0', 'Firefox Nightly', ?, ?)", (DAY, DAY))
    found = suggest.versions(db, "usi:-:-:-:firefox")["groups"][0]["versions"]
    assert "163.2612.109.0" not in [v["version"] for v in found]


def test_names_have_a_status_and_a_replaced_name_keeps_leading_to_its_product(db, monkeypatch):
    monkeypatch.setattr(suggest, "_reviewed", lambda: frozenset({"firefox"}))
    db.execute("INSERT INTO redirect (old, new, date, note) VALUES ('old_curl_name', 'curl', '2026-12-05', 'test')")
    by_base = {item["base"]: item for item in suggest.suggest(db, "firefox")}
    assert by_base["usi:-:-:-:firefox"]["status"] == "reviewed"
    assert by_base["usi:-:-:-:firefox_focus"]["status"] == "provisional"
    moved = suggest.suggest(db, "usi:-:-:-:old_curl_name:8.5.0")[0]
    assert moved["base"] == "usi:-:-:-:curl" and moved["version"] == "8.5.0" and moved["how"] == "renamed"
