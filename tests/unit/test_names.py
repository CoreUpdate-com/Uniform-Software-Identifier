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
