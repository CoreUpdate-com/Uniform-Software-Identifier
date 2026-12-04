"""Linux resolver. Every string here is a public distribution package version."""

import pytest

from usi import registry as registry_module
from usi.ident import parse
from usi.resolve import linux


@pytest.fixture(scope="module")
def registry():
    return registry_module.load()


def resolve(registry, name, version, os_name="", os_version=""):
    return linux.resolve(registry, name, version, os_name, os_version)


@pytest.mark.parametrize(
    "name,version,os_name,os_version,expected",
    [
        ("curl", "8.18.0-1ubuntu2.8", "Ubuntu", "26.04", "usi:deb:ubuntu:26.04:curl:8.18.0-1ubuntu2.8"),
        ("curl", "7.76.1-35.el9_7.3", "Red Hat Enterprise Linux", "9", "usi:rpm:rhel:9:curl:7.76.1-35.el9_7.3"),
        ("openssl", "1:3.5.5-4.el9_8", "Rocky Linux", "9", "usi:rpm:rocky:9:openssl:1:3.5.5-4.el9_8"),
        ("libssl3t64", "3.5.7-1~deb13u3", "Debian", "13", "usi:deb:debian:13:libssl3t64:3.5.7-1~deb13u3"),
        # No distro marker in the version: only the host OS can tell.
        ("libxau6", "1:1.0.11-1", "Debian", "13", "usi:deb:debian:13:libxau6:1:1.0.11-1"),
        ("libxau6", "1:1.0.11-1", "Ubuntu", "24.04", "usi:deb:ubuntu:24.04:libxau6:1:1.0.11-1"),
        # An explicit zero epoch is the same version.
        ("ImageMagick", "0:6.9.13.25-1.el8", "Rocky Linux", "8", "usi:rpm:rocky:8:ImageMagick:6.9.13.25-1.el8"),
        # VERSION_ID is reduced to the namespace granularity.
        ("curl", "8.5.0-2ubuntu10.6", "Ubuntu", "24.04.3", "usi:deb:ubuntu:24.04:curl:8.5.0-2ubuntu10.6"),
        ("curl", "7.88.1-10+deb12u15", "Debian", "12.8", "usi:deb:debian:12:curl:7.88.1-10+deb12u15"),
    ],
)
def test_host_os_gives_the_local_form(registry, name, version, os_name, os_version, expected):
    result = resolve(registry, name, version, os_name, os_version)
    assert (result.cls, result.basis, result.candidates) == (linux.CLASS_PACKAGE, "os", [expected])


@pytest.mark.parametrize(
    "name,version,os_name,os_version,expected",
    [
        ("docker-ce", "5:29.9.3-1~ubuntu.26.04~resolute", "Ubuntu", "26.04",
         "usi:deb:ubuntu:26.04:docker-ce:5:29.9.3-1~ubuntu.26.04~resolute?origin=docker"),
        ("containerd.io", "1.7.27-1", "Debian", "12", "usi:deb:debian:12:containerd.io:1.7.27-1?origin=docker"),
        ("nodejs", "20.20.2-1nodesource1", "Ubuntu", "22.04", "usi:deb:ubuntu:22.04:nodejs:20.20.2-1nodesource1?origin=nodesource"),
        ("apache2", "2.4.63-1+ubuntu20.04.1+deb.sury.org+2", "Ubuntu", "20.04",
         "usi:deb:ubuntu:20.04:apache2:2.4.63-1+ubuntu20.04.1+deb.sury.org+2?origin=sury"),
        ("libpq5", "17.2-1.pgdg120+1", "Debian", "12", "usi:deb:debian:12:libpq5:17.2-1.pgdg120+1?origin=pgdg"),
        ("ceph", "19.2.3-pve4", "Debian", "13", "usi:deb:debian:13:ceph:19.2.3-pve4?origin=proxmox"),
        ("gd-last", "2.3.0-2.el7.remi", "CentOS Linux", "7", "usi:rpm:centos:7:gd-last:2.3.0-2.el7.remi?origin=remi"),
        ("mongodb-org", "7.0.32-1.el9", "Rocky Linux", "10", "usi:rpm:rocky:10:mongodb-org:7.0.32-1.el9?origin=mongodb"),
    ],
)
def test_third_party_origin_is_a_qualifier_not_identity(registry, name, version, os_name, os_version, expected):
    result = resolve(registry, name, version, os_name, os_version)
    assert result.candidates == [expected]
    assert result.origin == expected.split("origin=")[1]
    assert "?" not in parse(expected).identity
    assert "dist_tag_mismatch" not in result.flags


def test_distribution_package_has_no_origin(registry):
    result = resolve(registry, "nodejs", "18.19.1+dfsg-6ubuntu5", "Ubuntu", "24.04")
    assert result.origin is None
    assert result.candidates == ["usi:deb:ubuntu:24.04:nodejs:18.19.1+dfsg-6ubuntu5"]


def test_ubuntu_sync_of_a_debian_update_stays_ubuntu(registry):
    result = resolve(registry, "libxfont2", "1:2.0.6-1+deb13u1build0.24.04.2", "Ubuntu", "24.04")
    assert result.candidates == ["usi:deb:ubuntu:24.04:libxfont2:1:2.0.6-1+deb13u1build0.24.04.2"]
    assert result.flags == []


def test_flags(registry):
    assert "pocket:esm" in resolve(registry, "catdoc", "1:0.95-5ubuntu0.24.04.1~esm1", "Ubuntu", "24.04").flags
    assert "pocket:backports" in resolve(registry, "chrony", "4.8-4~bpo13+2", "Debian", "13").flags
    assert "dist_tag_mismatch" in resolve(registry, "leapp", "0.15.1-1.el8", "Red Hat Enterprise Linux", "9").flags


def test_gpg_pubkey_is_not_software(registry):
    result = resolve(registry, "gpg-pubkey", "3ad1f33f-5a4cef4c", "Rocky Linux", "8")
    assert (result.cls, result.candidates) == (linux.CLASS_PUBKEY, [])


@pytest.mark.parametrize(
    "name,version,expected",
    [
        ("dnf", "4.14.0-31.el9.rocky.0.1", ["usi:rpm:rocky:9:dnf:4.14.0-31.el9.rocky.0.1"]),
        ("dnf", "4.14.0-25.el9.alma.1", ["usi:rpm:almalinux:9:dnf:4.14.0-25.el9.alma.1"]),
        ("glibc", "2.34-283.0.1.el9_8", ["usi:rpm:ol:9:glibc:2.34-283.0.1.el9_8"]),
        ("abrt", "2.1.11-48.el7.centos", ["usi:rpm:centos:7:abrt:2.1.11-48.el7.centos"]),
        # Modular streams write the dist tag as "module+el8".
        (
            "perl-Mozilla-CA",
            "20160104-7.0.1.module+el8.3.0+21136+b437fca9",
            ["usi:rpm:ol:8:perl-Mozilla-CA:20160104-7.0.1.module+el8.3.0+21136+b437fca9"],
        ),
        ("fstrm", "0.6.1-2.amzn2023.0.2", ["usi:rpm:amzn:2023:fstrm:0.6.1-2.amzn2023.0.2"]),
        ("curl", "7.88.1-10+deb12u15", ["usi:deb:debian:12:curl:7.88.1-10+deb12u15"]),
        ("curl", "7.58.0-2ubuntu3.24~18.04.1", ["usi:deb:ubuntu:18.04:curl:7.58.0-2ubuntu3.24~18.04.1"]),
        # A backport names the release it runs on last.
        (
            "libreoffice-common",
            "4:26.2.5.2-0ubuntu0.26.04.1~bpo24.04.1",
            ["usi:deb:ubuntu:24.04:libreoffice-common:4:26.2.5.2-0ubuntu0.26.04.1~bpo24.04.1"],
        ),
    ],
)
def test_without_host_os_the_namespace_is_inferred_from_markers(registry, name, version, expected):
    result = resolve(registry, name, version, "Linux", "")
    assert (result.basis, result.candidates) == ("pattern", expected)


def test_unmodified_el_package_without_host_os_yields_every_candidate(registry):
    result = resolve(registry, "curl", "7.76.1-35.el9_7.3")
    assert result.basis == "pattern"
    assert [c.split(":")[2] for c in result.candidates] == ["almalinux", "centos", "ol", "rhel", "rocky"]
    assert {c.split(":")[3] for c in result.candidates} == {"9"}
    assert "el_family_ambiguous" in result.flags


@pytest.mark.parametrize("name,version", [("powermgmt-base", "1.33"), ("libxau6", "1:1.0.11-1"), ("curl", "8.5.0-2ubuntu10.6")])
def test_without_host_os_or_markers_there_is_no_guess(registry, name, version):
    result = resolve(registry, name, version)
    assert (result.basis, result.candidates) == ("none", [])


def test_empty_fields(registry):
    assert resolve(registry, "curl", "", "Ubuntu", "24.04").cls == linux.CLASS_INVALID
