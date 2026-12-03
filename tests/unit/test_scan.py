"""usi scan: what a machine records, read without the machine (sample files and values)."""

from usi import scan
from usi.index.names import NameIndex

STATUS = """Package: curl
Status: install ok installed
Architecture: amd64
Version: 8.5.0-2ubuntu10.6
Description: command line tool
 for transferring data

Package: removed-thing
Status: deinstall ok config-files
Version: 1.0

Package: libc6
Status: install ok installed
Architecture: amd64
Source: glibc
Version: 2.39-0ubuntu8.4
"""

APK = """C:Q1abc=
P:musl
V:1.2.5-r10
A:x86_64

P:curl
V:8.14.1-r4
A:x86_64
"""


def test_linux_package_databases():
    assert scan.dpkg_status(STATUS) == [("curl", "8.5.0-2ubuntu10.6", "amd64"), ("libc6", "2.39-0ubuntu8.4", "amd64")]
    assert scan.apk_installed(APK) == [("musl", "1.2.5-r10", "x86_64"), ("curl", "8.14.1-r4", "x86_64")]
    assert scan.os_release('NAME="Ubuntu"\nVERSION_ID="24.04"\nID=ubuntu\n') == {"NAME": "Ubuntu", "VERSION_ID": "24.04", "ID": "ubuntu"}


def test_windows_system_names():
    eleven = {"CurrentMajorVersionNumber": 10, "CurrentBuildNumber": "26100", "UBR": 2033, "DisplayVersion": "24H2", "ProductName": "Windows 10 Pro"}
    assert scan.windows_products(eleven) == (["windows_11_24h2", "windows_11"], "10.0.26100.2033")
    ten = {"CurrentMajorVersionNumber": 10, "CurrentBuildNumber": "17763", "UBR": 1, "ReleaseId": "1809", "ProductName": "Windows 10 Enterprise LTSC"}
    assert scan.windows_products(ten) == (["windows_10_1809", "windows_10"], "10.0.17763.1")
    server = {"CurrentMajorVersionNumber": 10, "CurrentBuildNumber": "20348", "UBR": 2700, "InstallationType": "Server",
              "ProductName": "Windows Server 2022 Datacenter", "DisplayVersion": "21H2"}
    assert scan.windows_products(server)[0] == ["windows_server_2022_21h2", "windows_server_2022"]
    assert scan.windows_products({"CurrentVersion": "6.1", "CurrentBuildNumber": "7601"}) == (["windows_7"], "6.1.7601")


class Names:
    """What the static files would answer."""

    def names(self, key):
        return {"notepadplusplus": ["notepad++"], "7zip": ["7-zip"]}.get(key)

    def owners(self):
        return set()


def test_an_application_is_named_from_its_display_name():
    index = NameIndex(source=Names())
    assert scan.application(index, "Notepad++ (64-bit x64)", "8.9.9.1")["usi"] == "usi:-:-:-:notepad++:8.9.9.1?arch=x64"
    assert scan.application(index, "7-Zip 26.06 (x64)", "26.06")["usi"] == "usi:-:-:-:7-zip:26.06?arch=x64"
    unknown = scan.application(index, "Some In-House Tool", "1.0")
    assert unknown["usi"] is None and unknown["status"] == scan.UNRESOLVED
    # Without a dictionary nothing is guessed, and nothing is asked over the network.
    assert scan.application(None, "Notepad++", "8.9.9.1")["status"] == scan.UNRESOLVED
    assert scan.application(None, "Security Update for Windows (KB5044284)", "")["usi"] == "usi:patch:microsoft:-:KB5044284"


def test_cyclonedx_keeps_the_identifier_and_the_purl():
    result = {"date": "2026-12-03T00:00:00+00:00", "items": [
        {"usi": "usi:deb:ubuntu:24.04:curl:8.5.0-2ubuntu10.6", "status": "complete", "source": "dpkg", "name": "curl", "version": "8.5.0-2ubuntu10.6"},
        {"usi": None, "status": "unresolved", "source": "windows-uninstall", "name": "x", "version": "1"},
    ]}
    bom = scan.cyclonedx(result)
    assert bom["specVersion"] == "1.6" and len(bom["components"]) == 1
    component = bom["components"][0]
    assert component["purl"] == "pkg:deb/ubuntu/curl@8.5.0-2ubuntu10.6?distro=ubuntu-24.04"
    assert {"name": "usi", "value": "usi:deb:ubuntu:24.04:curl:8.5.0-2ubuntu10.6"} in component["properties"]


def test_every_command_of_the_tool_runs(capsys):
    from usi import cli

    assert cli.main(["from-purl", "pkg:deb/debian/curl@7.88.1-10+deb12u15?distro=debian-12"]) == 0
    assert capsys.readouterr().out.strip() == "usi:deb:debian:12:curl:7.88.1-10+deb12u15"
    assert cli.main(["to-purl", "usi:deb:debian:12:curl:7.88.1-10+deb12u15"]) == 0
