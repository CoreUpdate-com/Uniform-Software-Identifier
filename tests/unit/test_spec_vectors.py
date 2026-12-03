"""The spec vectors are the normative contract: every implementation must pass them."""

import json
from pathlib import Path

import pytest

from usi import registry as registry_module
from usi.cpe import to_cpe23
from usi.ident import ANY, UsiError, parse, parse_pattern
from usi.purl import from_purl, to_purl
from usi.types import normalize
from usi.versions import apk, deb, rpm

VECTORS = Path(__file__).resolve().parents[2] / "spec" / "vectors"
IDENT = json.loads((VECTORS / "ident.json").read_text(encoding="utf-8"))
PROJECTIONS = json.loads((VECTORS / "projections.json").read_text(encoding="utf-8"))
PURL = json.loads((VECTORS / "purl.json").read_text(encoding="utf-8"))
VERCMP = json.loads((VECTORS / "vercmp.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def registry():
    return registry_module.load()


def shown(value):
    return "*" if value is ANY else value


@pytest.mark.parametrize("case", IDENT["valid"], ids=lambda c: c["input"])
def test_parse_and_canon(case):
    usi = normalize(parse_pattern(case["input"]))
    assert str(usi) == case["canonical"]
    assert usi.is_pattern == case["pattern"]
    assert [shown(v) for v in (usi.type, usi.namespace, usi.release, usi.name, usi.version)] == [
        case["type"], case["namespace"], case["release"], case["name"], case["version"],
    ]
    assert dict(usi.qualifiers) == case["qualifiers"]
    # The canonical form is a fixed point.
    assert str(normalize(parse_pattern(case["canonical"]))) == case["canonical"]
    if case["pattern"]:
        with pytest.raises(UsiError):
            parse(case["input"])
    else:
        assert parse(case["canonical"]) == usi


@pytest.mark.parametrize("case", IDENT["invalid"], ids=lambda c: c["reason"])
def test_rejects_invalid(case):
    reader = parse if case.get("as") == "identifier" else parse_pattern
    with pytest.raises(UsiError):
        normalize(reader(case["input"]))


@pytest.mark.parametrize("case", PROJECTIONS["purl"], ids=lambda c: c["usi"])
def test_purl_mirror_is_lossless_both_ways(case, registry):
    usi = normalize(parse(case["usi"]))
    assert str(usi) == case["usi"]
    assert to_purl(usi, registry) == case["purl"]
    assert from_purl(case["purl"], registry) == usi


@pytest.mark.parametrize("case", PROJECTIONS["purl_patterns"], ids=lambda c: c["purl"])
def test_purl_without_release_is_a_pattern(case, registry):
    usi = from_purl(case["purl"], registry)
    assert (str(usi), usi.is_pattern) == (case["usi"], True)
    assert to_purl(usi, registry) == case["purl"]


@pytest.mark.parametrize("case", PROJECTIONS["purl_rewrites"], ids=lambda c: c["purl"])
def test_from_purl_normalises(case, registry):
    usi = from_purl(case["purl"], registry)
    assert str(usi) == case["usi"]
    assert to_purl(usi, registry) == case["purl_back"]


@pytest.mark.parametrize("case", PROJECTIONS["no_purl"], ids=lambda c: c["usi"])
def test_no_purl(case, registry):
    with pytest.raises(UsiError):
        to_purl(normalize(parse_pattern(case["usi"])), registry)


@pytest.mark.parametrize("case", PROJECTIONS["from_purl_invalid"], ids=lambda c: c["reason"])
def test_from_purl_rejects(case, registry):
    with pytest.raises(UsiError):
        from_purl(case["purl"], registry)


def test_every_package_url_test_case_survives_the_round_trip(registry):
    """Package URL's own 'validate' tests: PURL -> USI -> PURL gives the canonical PURL."""
    known = {item["purl"] for item in PROJECTIONS["known_purl_test_differences"]}
    different = []
    for case in PURL["validate"]:
        usi = from_purl(case["input"], registry)
        assert normalize(parse_pattern(str(usi))) == usi, case["input"]
        if to_purl(usi, registry) != case["canonical"]:
            different.append(case["input"])
    assert len(PURL["validate"]) > 150
    assert set(different) == known


@pytest.mark.parametrize("case", PROJECTIONS["cpe23"], ids=lambda c: c["usi"])
def test_cpe_projection(case):
    assert to_cpe23(normalize(parse(case["usi"])), case["part"]) == case["cpe23"]


@pytest.mark.parametrize("family,module", [("deb", deb), ("rpm", rpm), ("apk", apk)])
def test_version_ordering_matches_the_package_manager(family, module):
    mismatches = [(a, b, want, module.compare(a, b)) for a, b, want in VERCMP[family] if module.compare(a, b) != want]
    assert not mismatches, mismatches[:10]
    assert len(VERCMP[family]) > 500
