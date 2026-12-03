"""A Package URL converts to the same identifier as the installed system gives."""

import pytest

from usi import registry
from usi.purl import from_purl


@pytest.mark.parametrize(
    "purl,expected",
    [
        ("pkg:deb/ubuntu/curl@1.0?distro=ubuntu-24.04.3", "usi:deb:ubuntu:24.04:curl:1.0"),  # point release reduced
        ("pkg:rpm/redhat/bind@1.0?distro=rhel-9.4", "usi:rpm:rhel:9:bind:1.0"),
        ("pkg:rpm/redhat/bind@1.0?distro=redhat-8", "usi:rpm:rhel:8:bind:1.0"),  # Package URL vendor -> os-release ID
        ("pkg:deb/debian/curl@7.50.3-1?distro=jessie", "usi:deb:debian:8:curl:7.50.3-1"),  # codename
        ("pkg:deb/ubuntu/curl@1.0?distro=ubuntu", "usi:deb:ubuntu:*:curl:1.0"),  # release unknown: a pattern
        ("pkg:deb/foo/x@1?distro=foo-1.2.3", "usi:deb:foo:1.2.3:x:1"),  # unknown distribution: verbatim
    ],
)
def test_from_purl_is_canonical(purl, expected):
    assert str(from_purl(purl, registry.load())) == expected
