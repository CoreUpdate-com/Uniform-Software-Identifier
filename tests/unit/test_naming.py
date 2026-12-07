"""One simple name per product. The cases mirror how NVD really lists these products."""

from usi.index import naming


def pair(active=0, deprecated=0, versions=(), tsw=None):
    p = naming.Pair()
    p.active, p.deprecated, p.versions = active, deprecated, set(versions)
    if active:
        p.tsw[tsw or ""] = active
    return p


V8 = [f"8.{i}" for i in range(40)]
PAIRS = {
    # One program under three vendors.
    ("a", "notepad-plus-plus", "notepad++"): pair(293, versions=V8),
    ("a", "don_ho", "notepad++"): pair(73, versions=V8[:20]),
    ("a", "notepad_plus_plus", "notepad++"): pair(15, versions=V8[:5]),
    ("a", "haxx", "curl"): pair(228, versions=V8),
    ("a", "curl_project", "curl"): pair(8, versions=["0.1", "0.2"]),
    ("a", "curl", "curl"): pair(deprecated=2),
    # One name, different programs.
    ("a", "git-scm", "git"): pair(992, versions=[f"2.{i}.0" for i in range(50)]),
    ("a", "jenkins", "git"): pair(196, versions=[f"4.{i}.0" for i in range(12)], tsw="jenkins"),
    ("a", "git_project", "git"): pair(7, versions=["1.0"]),
    ("a", "python", "python"): pair(570, versions=["3.11.1", "3.12.0"]),
    ("a", "microsoft", "python"): pair(349, versions=["2019.1", "2020.5", "2021.2"], tsw="visual_studio_code"),
    ("a", "google", "chrome"): pair(9827, versions=["131.0"]),
    ("a", "browserless", "chrome"): pair(74, versions=["1.40", "1.41", "1.42"]),
    ("a", "microsoft", "office"): pair(108, versions=["2016", "2019"]),
    ("a", "cybozu", "office"): pair(29, versions=["10.0", "10.1", "10.2"]),
    ("a", "synology", "office"): pair(25, versions=["3.1", "3.2", "3.3"]),
    # A generic word, even with a single vendor.
    ("a", "bitwarden", "server"): pair(236, versions=["1.0"]),
    # Deprecated into another product string.
    ("a", "igor_sysoev", "nginx"): pair(deprecated=383),
    ("a", "f5", "nginx"): pair(582, versions=["1.27.3"]),
    ("o", "cisco", "ios"): pair(6487, versions=["15.7"]),
    ("o", "apple", "iphone_os"): pair(900, versions=["17.0"]),
    ("h", "tp-link", "archer_c7"): pair(4, versions=["v5"]),
    ("o", "tp-link", "archer_c7_firmware"): pair(9, versions=["3.15.3"]),
}
EDGES = {
    (("a", "curl", "curl"), ("a", "haxx", "curl")),
    (("a", "igor_sysoev", "nginx"), ("a", "f5", "nginx")),
}
OVERRIDES = {"cisco:ios": "cisco_ios", "apple:iphone_os": "ios"}
NAMES = naming.assign(PAIRS, EDGES, OVERRIDES, {"server", "agent"})


def slug(vendor, product, part="a"):
    return NAMES[(part, vendor, product)][1]


def test_one_program_under_several_vendors_gets_one_plain_name():
    assert {slug(v, "notepad++") for v in ("notepad-plus-plus", "don_ho", "notepad_plus_plus")} == {"notepad++"}
    assert {slug(v, "curl") for v in ("haxx", "curl_project", "curl")} == {"curl"}
    assert slug("igor_sysoev", "nginx") == slug("f5", "nginx") == "nginx"


def test_different_programs_sharing_a_name_stay_apart():
    assert slug("git-scm", "git") == slug("git_project", "git") == "git"
    assert slug("jenkins", "git") == "jenkins_git"
    assert (slug("python", "python"), slug("microsoft", "python")) == ("python", "microsoft_python")
    assert (slug("google", "chrome"), slug("browserless", "chrome")) == ("chrome", "browserless_chrome")


def test_no_plain_name_without_a_clear_owner():
    assert {slug(v, "office") for v in ("microsoft", "cybozu", "synology")} == {"microsoft_office", "cybozu_office", "synology_office"}
    assert slug("bitwarden", "server") == "bitwarden_server"


def test_reviewed_decisions_and_hardware():
    assert (slug("cisco", "ios", "o"), slug("apple", "iphone_os", "o")) == ("cisco_ios", "ios")
    assert NAMES[("h", "tp-link", "archer_c7")][:2] == ("tp-link_archer_c7", "hardware")
    assert NAMES[("o", "tp-link", "archer_c7_firmware")][:2] == ("tp-link_archer_c7", "firmware")


def test_every_pair_gets_a_name_and_a_reason():
    assert set(NAMES) == set(PAIRS)
    assert all(basis for _, _, basis in NAMES.values())


def test_compact_keeps_plus_and_sharp_apart():
    assert naming.compact("Notepad++") == "notepadplusplus" != naming.compact("Notepad")
    assert naming.compact("C#") == "csharp"
    assert naming.trivial("notepad-plus-plus", "notepad++") and naming.trivial("curl_project", "curl")
    assert not naming.trivial("haxx", "curl")
