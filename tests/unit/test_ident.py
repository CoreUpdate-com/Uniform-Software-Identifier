import pytest

from usi.cpe import to_cpe23
from usi.ident import ANY, Usi, UsiError, matches, parse, parse_pattern
from usi.types import normalize


def test_builds_from_raw_values_and_encodes():
    usi = Usi("x-test", None, None, "weird name", "1.0 (beta)?")
    assert str(usi) == "usi:x-test:-:-:weird%20name:1.0%20(beta)%3F"
    assert parse(str(usi)) == usi


def test_colon_outside_the_version_is_encoded_so_the_version_stays_last():
    usi = Usi("x-test", "host:5000/team", None, "group:artifact", "2:1.0-1")
    assert str(usi) == "usi:x-test:host%3A5000/team:-:group%3Aartifact:2:1.0-1"
    assert parse(str(usi)) == usi


def test_non_ascii_round_trips():
    usi = Usi("x-test", None, None, "café", "1.0")
    assert str(usi) == "usi:x-test:-:-:caf%C3%A9:1.0"
    assert parse(str(usi)) == usi
    assert to_cpe23(usi) == "cpe:2.3:a:*:caf\\%c3\\%a9:1.0:*:*:*:*:x-test:*:*"


def test_not_applicable_any_and_literal_values_never_collide():
    assert parse("usi:x-test:-:-:pkg:1").namespace is None
    assert parse("usi:x-test:%2D:-:pkg:1").namespace == "-"
    assert parse_pattern("usi:x-test:*:-:pkg:1").namespace is ANY
    assert parse("usi:x-test:%2A:-:pkg:1").namespace == "*"
    for text in ("usi:x-test:-:-:pkg:1", "usi:x-test:%2D:-:pkg:1", "usi:x-test:%2A:-:pkg:1"):
        assert str(parse(text)) == text
    assert str(parse_pattern("usi:x-test:*:-:pkg:1")) == "usi:x-test:*:-:pkg:1"


def test_identity_stops_at_the_question_mark():
    a = normalize(parse("usi:deb:ubuntu:26.04:curl:8.18.0-1ubuntu2.8?arch=amd64"))
    b = normalize(parse("usi:deb:ubuntu:26.04:curl:8.18.0-1ubuntu2.8?arch=arm64&origin=docker"))
    assert a != b
    assert a.identity == b.identity == "usi:deb:ubuntu:26.04:curl:8.18.0-1ubuntu2.8"
    assert a.without_qualifiers() == b.without_qualifiers()


def test_zero_epoch_is_dropped_for_deb_and_rpm_only():
    assert normalize(parse("usi:rpm:rhel:8:ImageMagick:0:6.9.13.25-1.el8")).version == "6.9.13.25-1.el8"
    assert normalize(parse("usi:deb:debian:12:x:0:1.0-1")).version == "1.0-1"
    assert normalize(parse("usi:rpm:rhel:8:bind:32:9.11.20-5.el8")).version == "32:9.11.20-5.el8"
    assert normalize(parse("usi:-:-:-:example:0:1")).version == "0:1"


def test_equality_is_string_equality_of_canonical_forms():
    a = normalize(parse("USI:DEB:Ubuntu:26.04:Curl:0:8.18.0-1ubuntu2.8?ARCH=amd64"))
    b = normalize(parse("usi:deb:ubuntu:26.04:curl:8.18.0-1ubuntu2.8?arch=amd64"))
    assert a == b and str(a) == str(b)


def test_case_follows_the_type():
    assert normalize(parse("usi:rpm:rocky:9:GeoIP:1.6.12-9.el9")).name == "GeoIP"
    assert normalize(parse("usi:deb:debian:12:LibFoo:1.0")).name == "libfoo"
    assert normalize(parse("usi:npm:-:-:JSONStream:1.3.5")).name == "JSONStream"
    assert normalize(parse("usi:pypi:-:-:Zope.Interface:6.0")).name == "zope-interface"


def test_unknown_type_is_kept_verbatim():
    text = "usi:future-type:Some/Namespace:R2:Name:V1"
    assert str(normalize(parse(text))) == text


@pytest.mark.parametrize(
    "pattern,identifier,expected",
    [
        ("usi:deb:*:*:libtimedate-perl:2.3300-2", "usi:deb:debian:12:libtimedate-perl:2.3300-2", True),
        ("usi:deb:*:*:libtimedate-perl:2.3300-2", "usi:deb:ubuntu:24.04:libtimedate-perl:2.3300-2", True),
        ("usi:deb:*:*:libtimedate-perl:2.3300-2", "usi:rpm:rhel:9:libtimedate-perl:2.3300-2", False),
        ("usi:deb:debian:*:curl:*", "usi:deb:debian:12:curl:7.88.1-10+deb12u15", True),
        ("usi:deb:debian:*:curl:*", "usi:deb:ubuntu:24.04:curl:8.5.0-2ubuntu10.6", False),
        ("usi:*:*:*:curl:*", "usi:-:-:-:curl:8.18.0", True),
        ("usi:*:*:*:curl:*", "usi:-:-:-:curl", True),
        ("usi:-:-:-:curl", "usi:-:-:-:curl:8.18.0", False),
        ("usi:-:tp-link_archer_c7:*:*:*", "usi:-:tp-link_archer_c7:v5:firmware:3.15.3", True),
        # A qualifier of the pattern is a condition; other qualifiers are ignored.
        ("usi:-:-:-:fortios:7.4.3?hw=fortinet_fortigate_60f", "usi:-:-:-:fortios:7.4.3?hw=fortinet_fortigate_60f&arch=arm64", True),
        ("usi:-:-:-:fortios:7.4.3?hw=fortinet_fortigate_60f", "usi:-:-:-:fortios:7.4.3?hw=fortinet_fortigate_100f", False),
        ("usi:-:-:-:fortios:7.4.3", "usi:-:-:-:fortios:7.4.3?hw=fortinet_fortigate_100f", True),
    ],
)
def test_matches(pattern, identifier, expected):
    assert matches(normalize(parse_pattern(pattern)), normalize(parse(identifier))) is expected


def test_a_pattern_is_not_an_identifier():
    with pytest.raises(UsiError):
        parse("usi:deb:*:*:curl:1.0")
    assert parse_pattern("usi:deb:*:*:curl:1.0").is_pattern


def test_product_rules():
    with pytest.raises(UsiError):
        normalize(Usi("-", None, None, "Mozilla Firefox", "140.0"))
    with pytest.raises(UsiError):
        normalize(Usi("-", None, "v5", "firmware", "1.0"))
    assert normalize(Usi("-", "TP-Link_Archer_C7", "V5", "Firmware", "3.15.3")).identity == "usi:-:tp-link_archer_c7:v5:firmware:3.15.3"
