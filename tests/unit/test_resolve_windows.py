"""Windows name analysis. Every name here is a public product display name."""

import pytest

from usi.resolve import windows as w


@pytest.mark.parametrize(
    "name,version,key,qualifiers",
    [
        ("Mozilla Firefox (x64 fr)", "128.0", "mozilla firefox", {"arch": "x64", "lang": "fr"}),
        ("Mozilla Firefox (x86 en-GB)", "128.0", "mozilla firefox", {"arch": "x86", "lang": "en-gb"}),
        ("Mozilla Firefox (AArch64 en-US)", "128.0", "mozilla firefox", {"arch": "arm64", "lang": "en-us"}),
        ("Mozilla Firefox 4.0.1 (x86 fr)", "4.0.1", "mozilla firefox", {"arch": "x86", "lang": "fr"}),
        ("Mozilla Firefox ESR (x64 fr)", "102.9.0", "mozilla firefox esr", {"arch": "x64", "lang": "fr"}),
        ("Notepad++ (64-bit x64)", "8.9.1", "notepad++", {"arch": "x64"}),
        ("Notepad++ (32-bit x86)", "8.9.1", "notepad++", {"arch": "x86"}),
        ("Notepad++ 8.4.2 (x64)", "8.4.2", "notepad++", {"arch": "x64"}),
        ("7-Zip 26.02 (x64)", "26.02", "7-zip", {"arch": "x64"}),
        ("7-Zip 18.05 (x64 edition)", "18.05", "7-zip", {"arch": "x64"}),
        ("7-Zip 24.09", "24.09.00.0", "7-zip", {}),
        ("Google Chrome", "157.0.8103.78", "google chrome", {}),
        ("Google Chrome", "157.0.8103.78", "google chrome", {}),
        ("Git", "2.55.0.2", "git", {}),
        ("Node.js", "22.11.0", "node.js", {}),
        ("draw.io 26.0.4", "26.0.4", "draw.io", {}),
        ("HeidiSQL 12.8.0.6908 (All users)", "12.8.0.6908", "heidisql", {}),
        ("Microsoft 365 Apps for enterprise - fr-fr", "16.0.18129.20158", "microsoft 365 apps for enterprise", {"lang": "fr-fr"}),
        ("Adobe Acrobat Reader - Français", "24.2.20759", "adobe acrobat reader", {"lang": "fr"}),
        ("Adobe Acrobat (64-bit)", "24.2.20759", "adobe acrobat", {"arch": "x64"}),
        (
            "Microsoft Visual C++ 2015-2022 Redistributable (x64) - 14.44.35211",
            "14.44.35211.0",
            "microsoft visual c++ 2015-2022 redistributable",
            {"arch": "x64"},
        ),
        (
            "Microsoft Visual C++ 2010  x64 Redistributable - 10.0.40219",
            "10.0.40219",
            "microsoft visual c++ 2010 redistributable",
            {"arch": "x64"},
        ),
        ("Microsoft .NET Runtime - 9.0.19 (x64)", "72.76.56792", "microsoft .net runtime", {"arch": "x64"}),
        ("Eclipse Temurin JDK with Hotspot 11.0.30+7 (x64)", "11.0.30.7", "eclipse temurin jdk with hotspot", {"arch": "x64"}),
        ("OpenSSL 3.5.0 (64-bit)", "3.5.0", "openssl", {"arch": "x64"}),
        ("Intel(R) Trusted Connect Service Client x64", "1.0", "intel trusted connect service client", {"arch": "x64"}),
        ("GlobalMapper 20.1 (French) 64-bit", "20.1", "globalmapper", {"arch": "x64", "lang": "fr"}),
    ],
)
def test_name_key_and_qualifiers(name, version, key, qualifiers):
    result = w.analyze(name, version)
    assert result.cls == w.CLASS_APPLICATION
    assert (result.key, result.qualifiers) == (key, qualifiers)


def test_variants_of_one_product_share_a_key():
    names = [
        ("Notepad++ (64-bit x64)", "8.9.1"), ("Notepad++ (32-bit x86)", "8.9.1"),
        ("Notepad++ (x64)", "8.9.8.1"), ("Notepad++ 7.5.1 (x64)", "7.5.1"), ("Notepad++", "8.9.1"),
    ]
    assert {w.analyze(n, v).key for n, v in names} == {"notepad++"}


def test_products_that_differ_keep_distinct_keys():
    assert w.analyze("Mozilla Firefox ESR (x64 fr)", "140.5.0").key != w.analyze("Mozilla Firefox (x64 fr)", "140.0").key
    assert w.analyze("Microsoft Visual Studio Code Insiders (User)", "1.105.0").key == "microsoft visual studio code insiders"


def test_version_evidence():
    quoted = w.analyze("HeidiSQL 12.8.0.6908", "12.8.0.6908")
    assert quoted.name_version == "12.8.0.6908" and "version_in_name" in quoted.flags
    contradicted = w.analyze("Microsoft .NET Runtime - 9.0.19 (x64)", "72.76.56792")
    assert contradicted.name_version == "9.0.19" and "version_differs" in contradicted.flags
    prefix = w.analyze("7-Zip 26.02 (x64)", "26.02.00.0")
    assert prefix.name_version == "26.02" and "version_differs" not in prefix.flags


def test_scope_and_proofing_are_reported_not_kept():
    assert "scope:all users" in w.analyze("ShareX (All users)", "17.0.0").flags
    proof = w.analyze("Microsoft 365 Apps for enterprise - fr-fr.proof", "16.0.18129.20158")
    assert proof.key == "microsoft 365 apps for enterprise" and "proofing_component" in proof.flags


def test_cross_architecture_tools_keep_their_group():
    result = w.analyze("Microsoft Visual C++ Tools (x64_arm64)", "14.44.35211")
    assert "arch" not in result.qualifiers


@pytest.mark.parametrize(
    "name,version,cls",
    [
        ("KB5002586", "", w.CLASS_UPDATE),
        ("Security Update for Microsoft Office 2016 (KB5002859) 32-Bit Edition", "", w.CLASS_UPDATE),
        ("Hotfix 4212 for SQL Server 2022 (KB5065220) (64-bit)", "16.0.4212.1", w.CLASS_UPDATE),
        ("GDR 4237 pour SQL Server 2014 (Ko4019091)", "12.2.4237.0", w.CLASS_UPDATE),
        ("Windows Driver Package - Cypress (CYUSB3) USB  (08/21/2019 1.2.3.27)", "08/21/2019 1.2.3.27", w.CLASS_DRIVER),
        ("Microsoft.VCLibs.140.00", "14.0.33519.0", w.CLASS_APPX),
        ("SpotifyAB.SpotifyMusic", "1.250.438.0", w.CLASS_APPX),
        ("Microsoft.LanguageExperiencePackfr-FR", "26100.153.253.0", w.CLASS_APPX),
        ("crystalreports.dataaccess.driver.olap-4.0-ko-32", "14.2.7.3334", w.CLASS_COMPONENT),
        ("www.youtube.com-54E21B02", "1.0", w.CLASS_WEB),
        ("${{arpDisplayName}}", "1.0", w.CLASS_JUNK),
        ("LibreCAD (x64) !SCMREVISION! (x64)", "!SCMREVISION!", w.CLASS_JUNK),
        ("Broken\x07Name", "1.0", w.CLASS_JUNK),
        ("", "1.0", w.CLASS_JUNK),
        ("Node.js", "22.11.0", w.CLASS_APPLICATION),
        ("draw.io", "26.0.4", w.CLASS_APPLICATION),
        ("Realtek Audio Driver", "6.0.9549.1", w.CLASS_APPLICATION),
    ],
)
def test_classification(name, version, cls):
    assert w.analyze(name, version).cls == cls


def test_sanitize():
    assert w.sanitize("Google Chrome") == ("Google Chrome", [])
    assert w.sanitize("‎WhatsApp") == ("WhatsApp", [])
    assert w.sanitize("Ten&#039;Up")[0] == "Ten'Up"
    assert w.sanitize("Intel� Software Installer")[1] == ["mojibake"]
    assert w.sanitize("  Double   space ")[0] == "Double space"
