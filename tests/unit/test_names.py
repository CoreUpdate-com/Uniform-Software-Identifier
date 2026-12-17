"""From a display name to a product name. Names are public product names."""

import pytest

from usi.index import naming, store
from usi.index.names import NameIndex


@pytest.fixture()
def names(tmp_path):
    db = store.connect(tmp_path / "usi.sqlite")
    rows = [
        # (kind, key, slug, basis)
        ("cpe", "python:python", "python", "vendor is the product's own name"),
        ("cpe", "microsoft:python", "microsoft_python", "another product has the plain name"),
        ("cpe", "citrix:workspace", "citrix_workspace", "only one product has this name"),
        ("cpe", "microsoft:office", "microsoft_office", "no product clearly owns the plain name"),
        ("cpe", "cybozu:office", "cybozu_office", "no product clearly owns the plain name"),
        ("name", naming.compact("python"), "python", "NVD product name"),
        ("name", naming.compact("python"), "microsoft_python", "NVD product name"),
        ("name", naming.compact("citrix workspace"), "citrix_workspace", "NVD vendor and product name"),
        ("name", naming.compact("office"), "microsoft_office", "NVD product name"),
        ("name", naming.compact("office"), "cybozu_office", "NVD product name"),
        ("name", naming.compact("microsoft office"), "microsoft_office", "NVD vendor and product name"),
        ("name", naming.compact("7-zip"), "7-zip", "NVD product name"),
    ]
    db.executemany("INSERT INTO product_alias (kind, key, slug, namespace, basis) VALUES (?, ?, ?, '', ?)", rows)
    db.commit()
    yield NameIndex(db)
    db.close()


def test_exact_name(names):
    assert names.lookup("7-zip") == ("7-zip", "name", True)
    assert names.lookup("microsoft office") == ("microsoft_office", "name", True)


def test_the_product_that_owns_its_plain_name_wins(names):
    assert names.lookup("python") == ("python", "name", True)


def test_a_name_nobody_clearly_owns_stays_ambiguous(names):
    assert names.lookup("office") == (None, "several products have this name", False)


def test_part_of_a_known_product_does_not_carry_its_version(names):
    assert names.lookup("citrix workspace inside") == ("citrix_workspace", "part", False)
    assert names.lookup("workspace") == (None, "not in the dictionary", False)


@pytest.mark.parametrize(
    "key,product,keep",
    [
        ("microsoft visual c++ 2022 x64 minimum runtime", "visual_c++_redistributable", True),
        ("microsoft visual c++ 2015-2022 redistributable", "visual_c++_redistributable", True),
        ("microsoft .net host fx resolver", "dotnet", True),
        ("microsoft windows desktop runtime", "dotnet", True),
        ("microsoft .net framework 4.8 sdk", "dotnet_framework", False),
        ("office 16 click-to-run extensibility component", "microsoft_office", True),
        ("microsoft outlook mui 2016", "microsoft_office", True),
        ("microsoft teams meeting add-in for microsoft office", "teams", False),
        ("python standard library", "python", False),
        ("mozilla maintenance service", "firefox", False),
    ],
)
def test_family_rules(names, key, product, keep):
    assert names.lookup(key) == (product, "family", keep)


def test_family_rule_can_give_the_version(names):
    assert names.family("java 8 update 451") == ("oracle_jre", "=1.8.0_451")
    assert names.family("microsoft teams") is None


def test_dotted_identifier(names):
    assert names.lookup_identifier("Microsoft.Office")[0] == "microsoft_office"


def _index_with(tmp_path, names):
    db = store.connect(tmp_path / "parts.sqlite")
    db.executemany("INSERT INTO product_alias (kind, key, slug, namespace, basis) VALUES ('name', ?, ?, '', 'test')",
                   [(naming.compact(name), slug) for name, slug in names])
    db.commit()
    return NameIndex(db)


@pytest.mark.parametrize(
    "key,expected",
    [
        # The rest names a component: a part of the product, without its version.
        ("citrix workspace inside", ("citrix_workspace", "part", False)),
        ("lenovo vantage service", ("vantage", "part", False)),
        ("acme suite desktop headers", ("acme_suite", "part", False)),
        # The rest is a version, an edition or a language: the product itself.
        ("citrix workspace 2507", ("citrix_workspace", "name", True)),
        ("microsoft 365 apps for business", ("365_apps", "name", True)),
        ("autodesk dwg trueview 2022 - français", ("dwg_trueview", "name", True)),
        # The rest names another product, or nothing that says "component": no guess.
        ("microsoft azure information protection", (None, "not in the dictionary", False)),
        ("acme suite extension sdk", (None, "not in the dictionary", False)),
        ("acme suite certification kit", (None, "not in the dictionary", False)),
        ("acme suite data tools", (None, "not in the dictionary", False)),
        ("acme suite plug-in for other suite", (None, "not in the dictionary", False)),
        # A name of two characters is never a prefix.
        ("sage x3 office addins", (None, "not in the dictionary", False)),
    ],
)
def test_a_prefix_is_a_product_or_a_component_only_when_the_rest_says_so(tmp_path, key, expected):
    index = _index_with(tmp_path, [("citrix workspace", "citrix_workspace"), ("lenovo vantage", "vantage"), ("acme suite", "acme_suite"),
                                   ("microsoft 365 apps", "365_apps"), ("autodesk dwg trueview", "dwg_trueview"), ("microsoft azure", "azure"),
                                   
                                   ("sage x3", "x3")])
    assert index.lookup(key) == expected


def test_a_mechanical_component_is_named_without_version_language_and_architecture():
    from usi.resolve import windows
    found = windows.analyze("platform.sdk.java-4.0-core-32", "14.3.2.4121")
    assert (found.cls, found.key) == (windows.CLASS_COMPONENT, "platform.sdk.java")
    assert windows.analyze("<Product Name>", "1.0").cls == windows.CLASS_JUNK


def test_a_listed_product_is_created_and_its_names_lead_to_it(tmp_path):
    from usi.index import build
    (tmp_path / "products").mkdir()
    (tmp_path / "products" / "listed.yaml").write_text(
        "products:\n  - {product: acme_agent, vendor: acme, names: [Acme Agent, AcmeAgent]}\n"
        "  - {product: taken, vendor: acme, names: [Taken]}\n", encoding="utf-8")
    db = store.connect(tmp_path / "usi.sqlite")
    db.execute("INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES ('taken', '', 'a', 'other taken', 'other', 'taken', 3)")
    logged = []
    build._store_listed(db, tmp_path, logged.append)
    build._listed_names(db, tmp_path)
    assert db.execute("SELECT vendor, label FROM product WHERE slug = 'acme_agent'").fetchone() == ("acme", "acme agent")
    keys = {key for (key,) in db.execute("SELECT key FROM product_alias WHERE kind = 'name' AND slug = 'acme_agent'")}
    assert keys == {naming.compact("Acme Agent"), naming.compact("acme_agent")}
    assert not db.execute("SELECT 1 FROM product_alias WHERE slug = 'taken'").fetchone()  # another publisher's product keeps its name
    assert any("taken" in line for line in logged)
    assert "acme_agent" in build.reviewed_names(tmp_path)


def test_a_built_in_application_is_a_part_of_its_system(names):
    assert names.builtin("macos", "Utilitaire d’archive") == "macos"
    assert names.builtin("macos", "Me\u0301te\u0301o") == "macos"  # macOS writes accents apart
    assert names.builtin("ios", "Réglages") == "ios"
    assert names.builtin("ios", "Safari") == "ios"  # updated with iOS
    assert names.builtin("macos", "Safari") is None  # updated on its own on macOS
    assert names.builtin("windows", "Photos") is None


def test_a_rule_for_one_system_does_not_apply_to_another(names):
    assert names.lookup("photos")[0] == "microsoft_photos"
    assert names.lookup("photos", system="ios") != ("microsoft_photos", "family", True)
