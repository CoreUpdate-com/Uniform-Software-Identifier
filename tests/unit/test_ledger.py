"""The names ledger: a name once given stays, whatever the automatic rules say later."""

import gzip
import io
import json
import sqlite3
import tarfile
import urllib.error

import pytest

from usi.cli import main
from usi.index import build, export, guard, ledger, sources, store


def test_a_known_pair_keeps_its_name_when_the_rules_change_their_mind():
    known = {"a:acme:tool": (None, "acme_tool")}
    final, report = ledger.stabilise({("a", "acme", "tool"): (None, "tool", "holds most of the names")}, known, set())
    assert final[("a", "acme", "tool")][:2] == (None, "acme_tool")
    assert report == {"new": {}, "changed": {}, "created": set()}


def test_a_new_pair_joins_the_known_pairs_the_rules_group_it_with():
    known = {"a:acme:tool": (None, "acme_tool")}
    computed = {("a", "acme", "tool"): (None, "tool", "x"), ("a", "acme_project", "tool"): (None, "tool", "vendor is the product's own name")}
    final, report = ledger.stabilise(computed, known, set())
    assert final[("a", "acme_project", "tool")][:2] == (None, "acme_tool")
    assert report["new"] == {"a:acme_project:tool": (None, "acme_tool")}
    assert report["created"] == set()  # joining a known product creates no name


def test_a_new_product_never_takes_a_held_or_retired_name():
    known = {"a:acme:tool": (None, "tool")}
    computed = {("a", "acme", "tool"): (None, "acme_tool", "x"), ("a", "other", "tool"): (None, "tool", "holds most of the names"),
                ("a", "third", "gadget"): (None, "gadget", "only one product has this name")}
    final, _ = ledger.stabilise(computed, known, {"gadget"})
    assert final[("a", "acme", "tool")][:2] == (None, "tool")
    assert final[("a", "other", "tool")][:2] == (None, "other_tool")
    assert final[("a", "third", "gadget")][:2] == (None, "third_gadget")


def test_a_reviewed_decision_or_an_nvd_deprecation_moves_a_pair_and_leaves_a_redirect(tmp_path):
    db = store.connect(tmp_path / "usi.sqlite")
    ledger.write(db, "cpe", {"a:ethereal:ethereal": (None, "ethereal"), "a:old:thing": (None, "old_thing")}, {}, "2026-12-01")
    computed = {("a", "ethereal", "ethereal"): (None, "wireshark", "reviewed decision: another name of this product"),
                ("a", "old", "thing"): (None, "thing", ledger.FOLLOWS_NVD)}
    final, report = ledger.stabilise(computed, ledger.load(db, "cpe"), set())
    assert final[("a", "ethereal", "ethereal")][:2] == (None, "wireshark")
    assert ledger.write(db, "cpe", report["new"], report["changed"], "2026-12-05") == 2
    assert ledger.redirects(db) == {"ethereal": "wireshark", "old_thing": "thing"}


def test_the_ledger_survives_a_rebuild_through_its_file(tmp_path):
    db = store.connect(tmp_path / "a.sqlite")
    ledger.write(db, "cpe", {"a:acme:tool": (None, "acme_tool"), "o:dell:x_firmware": ("dell_x", "firmware")}, {}, "2026-12-01")
    ledger.write(db, "winget", {"Acme.Tool": (None, "acme_tool")}, {}, "2026-12-01")
    ledger.rename(db, "acme_tool", "tool", "2026-12-02", "reviewed")
    path = ledger.dump(db, tmp_path / "names.tsv.gz")
    fresh = store.connect(tmp_path / "b.sqlite")
    assert ledger.restore(fresh, path) == 4
    assert ledger.load(fresh, "cpe") == ledger.load(db, "cpe") and ledger.redirects(fresh) == {"acme_tool": "tool"}
    with pytest.raises(RuntimeError):
        ledger.restore(fresh, path)


def _feed(path, names):
    """An NVD CPE dictionary feed holding these (cpe name, title) pairs."""
    products = [{"cpe": {"cpeName": n, "deprecated": False, "titles": [{"title": t, "lang": "en"}]}} for n, t in names]
    data = json.dumps({"products": products}).encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("nvdcpe-2.0-chunks/nvdcpe-2.0-1.json")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    return path


def _redirects(db):
    """Redirects made by the run, without the reviewed renames of registry/products/renamed.yaml (always applied)."""
    reviewed = {entry["from"] for entry in build.renamed()}
    return {old: new for old, new in ledger.redirects(db).items() if old not in reviewed}


def _cpe(vendor, product, version):
    return (f"cpe:2.3:a:{vendor}:{product}:{version}:*:*:*:*:*:*:*", f"{vendor} {product} {version}")


def test_identifiers_do_not_change_from_one_day_to_the_next(tmp_path):
    """Day 1: no vendor holds 80 % of "zorbatool": both are prefixed. Day 2: acme now
    holds most of the names, the rules give it the plain name; the ledger keeps acme_zorbatool."""
    day1 = [_cpe("acme", "zorbatool", v) for v in ("1.0", "1.1", "1.2")] + [_cpe("other", "zorbatool", "9.0")]
    day2 = day1 + [_cpe("acme", "zorbatool", v) for v in ("2.0", "2.1", "2.2", "2.3", "2.4")] + [_cpe("third", "zorbagadget", "1.0")]
    db_path = tmp_path / "usi.sqlite"
    build.sync(db_path, tmp_path / "cache", only=("nvd",), nvd_file=_feed(tmp_path / "d1.tar.gz", day1), log=lambda *_: None)
    db = sqlite3.connect(db_path)
    assert db.execute("SELECT usi FROM cpe WHERE name LIKE '%:acme:zorbatool:1.0:%'").fetchone() == ("usi:-:-:-:acme_zorbatool:1.0",)
    db.close()
    counts = build.sync(db_path, tmp_path / "cache", only=("nvd",), nvd_file=_feed(tmp_path / "d2.tar.gz", day2), log=lambda *_: None)
    assert counts["failed_today"] == []
    db = sqlite3.connect(db_path)
    usis = dict(db.execute("SELECT name, usi FROM cpe"))
    assert usis["cpe:2.3:a:acme:zorbatool:1.0:*:*:*:*:*:*:*"] == "usi:-:-:-:acme_zorbatool:1.0"
    assert usis["cpe:2.3:a:acme:zorbatool:2.4:*:*:*:*:*:*:*"] == "usi:-:-:-:acme_zorbatool:2.4"
    assert usis["cpe:2.3:a:third:zorbagadget:1.0:*:*:*:*:*:*:*"] == "usi:-:-:-:zorbagadget:1.0"
    assert json.loads(dict(db.execute("SELECT key, value FROM meta"))["names_today"])["nvd"] == {"pairs": 1, "created": 1, "changed": 0, "redirects": 0}
    db.close()


def test_a_much_smaller_nvd_feed_is_not_read(tmp_path):
    full = [_cpe("acme", "zorbatool", f"1.{n}") for n in range(20)]
    db_path = tmp_path / "usi.sqlite"
    build.sync(db_path, tmp_path / "cache", only=("nvd",), nvd_file=_feed(tmp_path / "d1.tar.gz", full), log=lambda *_: None)
    counts = build.sync(db_path, tmp_path / "cache", only=("nvd",), nvd_file=_feed(tmp_path / "d2.tar.gz", full[:5]), log=lambda *_: None)
    assert counts["failed_today"] == ["nvd"]
    assert "error" in counts["sources"]["nvd"] and counts["cpe"] == 20


def test_too_many_new_names_skip_nvd_like_a_failed_source(tmp_path):
    db_path = tmp_path / "usi.sqlite"
    first = [_cpe("acme", "zorbatool", "1.0")]
    build.sync(db_path, tmp_path / "cache", only=("nvd",), nvd_file=_feed(tmp_path / "d1.tar.gz", first), log=lambda *_: None)
    more = first + [_cpe(f"vendor{n}", f"tool{n}", "1.0") for n in range(5)]
    counts = build.sync(db_path, tmp_path / "cache", only=("nvd",), nvd_file=_feed(tmp_path / "d2.tar.gz", more), log=lambda *_: None,
                        max_new_names=3)
    # The run goes on; NVD is a failed source for today and yesterday's names stay.
    assert counts["failed_today"] == ["nvd"] and counts["sources"]["nvd"]["error"].startswith("NamesBrake")
    assert counts["cpe"] == 1
    # A person who checked the change lets it through with a higher limit.
    counts = build.sync(db_path, tmp_path / "cache", only=("nvd",), nvd_file=_feed(tmp_path / "d3.tar.gz", more), log=lambda *_: None,
                        max_new_names=10)
    assert counts["failed_today"] == [] and counts["cpe"] == 6


def test_the_brake_counts_new_names_and_names_moved_by_nvd():
    guard.check_new_names(2, 1, 100, limit=3, log=lambda *_: None)
    with pytest.raises(guard.NamesBrake):
        guard.check_new_names(2, 2, 100, limit=3, log=lambda *_: None)
    with pytest.raises(guard.NamesBrake):
        guard.check_new_names(guard.NEW_NAMES_LIMIT + 1, 0, 10**6)


def test_winget_packages_keep_their_name(tmp_path):
    db_path = tmp_path / "usi.sqlite"
    db = store.connect(db_path)
    db.execute("INSERT INTO winget VALUES ('Zorba.Widget', '1.0', 'Zorba Widget', '2026-12-01', '2026-12-01')")
    db.commit()
    build._link_names(db, lambda *_: None, "2026-12-01")
    assert ledger.load(db, "winget") == {"Zorba.Widget": (None, "zorba_widget")}
    # The display name changes with a new version: the product keeps its name.
    db.execute("INSERT INTO winget VALUES ('Zorba.Widget', '2.0', 'Zorba Widget Pro', '2026-12-02', '2026-12-02')")
    build._link_names(db, lambda *_: None, "2026-12-02")
    assert db.execute("SELECT slug FROM product_alias WHERE kind = 'winget' AND key = 'Zorba.Widget'").fetchone() == ("zorba_widget",)
    db.close()


def test_export_reads_pairs_with_their_part_and_the_redirects(tmp_path):
    db = store.connect(tmp_path / "usi.sqlite")
    ledger.write(db, "cpe", {"a:cisco:ios": (None, "cisco_ios_app"), "o:cisco:ios": (None, "ios")}, {}, "2026-12-01")
    db.execute("INSERT INTO redirect VALUES ('old_ios', 'ios', '2026-12-02', 'test')")
    db.commit()
    export.export(db, tmp_path / "site", log=lambda *_: None)
    data = tmp_path / "site" / "data" / "v1"
    manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))

    def lookup(key):
        path = data / "pair" / (export.shard(key, manifest["tables"]["pair"]) + ".json.gz")
        return json.loads(gzip.decompress(path.read_bytes())).get(key)

    assert lookup("o:cisco:ios") == ["ios", None] and lookup("a:cisco:ios") == ["cisco_ios_app", None]
    assert lookup("cisco:ios") == ["cisco_ios_app", None]  # the application first
    assert json.loads(gzip.decompress((data / "renamed.json.gz").read_bytes()))[0]["to"] == "ios"
    assert manifest["schema"] == str(store.SCHEMA_VERSION)


def test_a_server_refusing_access_is_a_failure_not_a_missing_file(tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise urllib.error.HTTPError("https://example.invalid/x", 403, "Forbidden", {}, None)

    monkeypatch.setattr(sources.urllib.request, "urlopen", refuse)
    monkeypatch.setattr(sources.time, "sleep", lambda *_: None)
    with pytest.raises(RuntimeError):
        sources.download("https://example.invalid/x", tmp_path)
    sources.reset()
    assert sources.fetch("https://example.invalid/y", tmp_path) is None
    assert sources.FETCHED["skipped"] == ["https://example.invalid/y"]


def test_a_source_that_skips_most_of_its_indexes_failed(tmp_path, monkeypatch):
    def half(config, cache, log):
        sources.FETCHED["skipped"].append("https://example.invalid/a")
        return iter(())

    monkeypatch.setattr(sources, "apk_packages", half)
    counts = build.sync(tmp_path / "usi.sqlite", tmp_path / "cache", only=("apk",), log=lambda *_: None)
    assert counts["failed_today"] == ["apk"] and counts["sources"]["apk"]["failed"]
    assert "apk" in guard.stale(store.connect(tmp_path / "usi.sqlite"), "2099-01-01")


def test_verify_finds_a_dictionary_older_than_the_published_one(tmp_path, capsys):
    db_path = tmp_path / "usi.sqlite"
    store.connect(db_path).close()
    stats = tmp_path / "stats.json"
    stats.write_text(json.dumps({"cpe": 10, "package": 0}), encoding="utf-8")
    assert main(["verify", "--db", str(db_path), "--stats", str(stats)]) == 1
    stats.write_text(json.dumps({"cpe": 0}), encoding="utf-8")
    assert main(["verify", "--db", str(db_path), "--stats", str(stats)]) == 0


def test_commands_that_read_the_dictionary_do_not_create_an_empty_one(tmp_path, capsys):
    assert main(["stats", "--db", str(tmp_path / "none.sqlite")]) == 2
    assert not (tmp_path / "none.sqlite").exists()


def test_go_versions_become_module_names_once(tmp_path):
    db_path = tmp_path / "usi.sqlite"
    db = store.connect(db_path)
    db.executemany("INSERT INTO package VALUES ('golang', 'github.com/acme', '', 'tool', ?, NULL, NULL, NULL, NULL, ?, ?)",
                   [("v1.0.0", "2026-12-01", "2026-12-01"), ("v1.1.0", "2026-12-02", "2026-12-03")])
    db.execute("INSERT INTO package VALUES ('cargo', '', '', 'serde', '1.0.0', NULL, NULL, NULL, NULL, '2026-12-01', '2026-12-01')")
    db.commit()
    db.close()
    counts = build.sync(db_path, tmp_path / "cache", only=(), log=lambda *_: None)
    assert counts["failed_today"] == [] and counts["package"] == 1
    db = sqlite3.connect(db_path)
    assert db.execute("SELECT type, namespace, name, first_seen, last_seen FROM pkgname").fetchall() == [
        ("golang", "github.com/acme", "tool", "2026-12-01", "2026-12-03")]
    db.close()


def test_go_index_gives_names_and_saves_its_cursor(tmp_path, monkeypatch):
    from usi.index import registries

    entries = [(f"github.com/acme/tool{n % 3}", f"v1.{n}.0", f"2026-12-0{1 + n // 10}T00:00:00Z") for n in range(30)]
    monkeypatch.setattr(registries, "go_index", lambda config, since, pages, log: iter(entries))
    monkeypatch.setitem(build.__dict__, "_go_names_only", lambda db, log: None)
    db_path = tmp_path / "usi.sqlite"
    build.sync(db_path, tmp_path / "cache", only=("golang",), log=lambda *_: None)
    db = sqlite3.connect(db_path)
    assert db.execute("SELECT count(*) FROM pkgname WHERE type = 'golang'").fetchone() == (3,)
    assert db.execute("SELECT count(*) FROM package").fetchone() == (0,)
    assert db.execute("SELECT value FROM meta WHERE key = 'go_since'").fetchone() == ("2026-12-03T00:00:00Z",)
    db.close()


def test_verify_does_not_change_the_dictionary(tmp_path):
    import hashlib

    db_path = tmp_path / "old.sqlite"
    raw = sqlite3.connect(db_path)
    raw.execute("CREATE TABLE package (type TEXT)")  # a dictionary of the first layout: no ledger tables, no meta
    raw.commit()
    raw.close()
    before = hashlib.sha256(db_path.read_bytes()).hexdigest()
    assert main(["verify", "--db", str(db_path)]) == 0
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before


def _os(vendor, product, version):
    return (f"cpe:2.3:o:{vendor}:{product}:{version}:*:*:*:*:*:*:*", f"{vendor} {product} {version}")


def test_the_firmware_of_a_model_takes_the_model_form_and_its_plain_name_is_retired(tmp_path):
    """Before the rule needed the hardware in NVD, "o:abb:fw_firmware" got the plain name fw_firmware."""
    db_path = tmp_path / "usi.sqlite"
    db = store.connect(db_path)
    ledger.write(db, "cpe", {"o:abb:fw_firmware": (None, "fw_firmware"), "o:abb:zld_firmware": (None, "zld"),
                             "o:dell:x_firmware": ("dell_x", "firmware")}, {}, "2026-12-01")
    db.commit()
    db.close()
    feed = [_os("abb", "fw_firmware", "1.0"), _os("dell", "x_firmware", "2.0"), _cpe("other", "tool", "1.0")]
    build.sync(db_path, tmp_path / "cache", only=("nvd",), nvd_file=_feed(tmp_path / "d1.tar.gz", feed), log=lambda *_: None)
    db = store.connect(db_path)
    names = ledger.load(db, "cpe")
    assert names["o:abb:fw_firmware"] == ("abb_fw", "firmware")
    assert names["o:dell:x_firmware"] == ("dell_x", "firmware")
    # Absent from today's feed: kept as it was.
    assert names["o:abb:zld_firmware"] == (None, "zld")
    assert ledger.retired(db) == {"fw_firmware"} and _redirects(db) == {}
    assert dict(db.execute("SELECT name, usi FROM cpe WHERE vendor = 'abb'")) == {
        "cpe:2.3:o:abb:fw_firmware:1.0:*:*:*:*:*:*:*": "usi:-:abb_fw:-:firmware:1.0"}
    db.close()
    # The move happens once; a firmware written as an application is a firmware too.
    day2 = feed + [_cpe("zz", "fw_firmware", "3.0")]
    counts = build.sync(db_path, tmp_path / "cache", only=("nvd",), nvd_file=_feed(tmp_path / "d2.tar.gz", day2), log=lambda *_: None)
    db = store.connect(db_path)
    assert ledger.load(db, "cpe")["a:zz:fw_firmware"] == ("zz_fw", "firmware")
    assert json.loads(dict(db.execute("SELECT key, value FROM meta"))["names_today"])["nvd"]["changed"] == 0
    assert counts["failed_today"] == []
    # The ledger file keeps the retired names: a restored dictionary does not give them again.
    restored = store.connect(tmp_path / "new.sqlite")
    ledger.restore(restored, ledger.dump(db, tmp_path / "names.tsv.gz"))
    assert ledger.retired(restored) == {"fw_firmware"}
    db.close()
    restored.close()


def test_a_device_takes_the_model_form_and_gives_up_its_plain_name(tmp_path):
    """Before December 2026 a device had a plain name ("h:acme:box" held acme_box, the program acme_box.2)."""
    db_path = tmp_path / "usi.sqlite"
    db = store.connect(db_path)
    ledger.write(db, "cpe", {"h:acme:box": (None, "acme_box"), "a:acme:box": (None, "acme_box.2"),
                             "h:veeam:one": (None, "veeam_one"), "a:veeam:one": (None, "veeam_one.2")}, {}, "2026-12-01")
    db.commit()
    db.close()
    feed = [("cpe:2.3:h:acme:box:-:*:*:*:*:*:*:*", "Acme Box"), _cpe("acme", "box", "1.0"),
            ("cpe:2.3:h:veeam:one:-:*:*:*:*:*:*:*", "Veeam ONE appliance"), _cpe("veeam", "one", "12.0"), _cpe("other", "tool", "1.0")]
    build.sync(db_path, tmp_path / "cache", only=("nvd",), nvd_file=_feed(tmp_path / "d1.tar.gz", feed), log=lambda *_: None)
    db = store.connect(db_path)
    names = ledger.load(db, "cpe")
    assert names["h:acme:box"] == ("acme_box", "hardware")
    # Without a decision the program keeps its name, and the device's plain name is retired.
    assert names["a:acme:box"] == (None, "acme_box.2")
    assert "acme_box" in ledger.retired(db) and "acme_box" not in ledger.redirects(db)
    # With a decision (registry/products/review.yaml) the program takes the plain name in the same run.
    assert names["h:veeam:one"] == ("veeam_one", "hardware") and names["a:veeam:one"] == (None, "veeam_one")
    assert "veeam_one" not in ledger.retired(db) and ledger.redirects(db)["veeam_one.2"] == "veeam_one"
    assert dict(db.execute("SELECT product, usi FROM cpe WHERE part = 'h'"))["box"] == "usi:-:acme_box:-:hardware"
    db.close()
    # The retired name is never given again by the rules.
    build.sync(db_path, tmp_path / "cache", only=("nvd",), nvd_file=_feed(tmp_path / "d2.tar.gz", feed + [_cpe("zz", "acme_box", "1.0")]),
               log=lambda *_: None)
    db = store.connect(db_path)
    assert ledger.load(db, "cpe")["a:zz:acme_box"] == (None, "zz_acme_box")
    db.close()


def test_the_names_review_applies_with_redirects(tmp_path):
    """registry/products/review.yaml: a plugin gives its name back, a product spelled twice is merged,
    a version written in the product field becomes the version."""
    db_path = tmp_path / "usi.sqlite"
    db = store.connect(db_path)
    ledger.write(db, "cpe", {"a:jenkins:google_calendar": (None, "google_calendar"), "a:google:calendar": (None, "google_calendar.2"),
                             "a:docker:desktop": (None, "docker_desktop.2"), "a:docker:docker_desktop": (None, "docker_desktop")}, {}, "2026-12-01")
    db.commit()
    db.close()
    feed = [_cpe("jenkins", "google_calendar", "1.0"), _cpe("google", "calendar", "2.0"), _cpe("docker", "desktop", "4.30.0"),
            _cpe("docker", "docker_desktop", "4.1.0"), _cpe("siteminder_federation", "12.0", "-"), _cpe("ca", "siteminder_federation", "12.52"),
            _cpe("cisco", "rv082_dual_wan_vpn_router_firmware", "4.0")]
    build.sync(db_path, tmp_path / "cache", only=("nvd",), nvd_file=_feed(tmp_path / "d1.tar.gz", feed), log=lambda *_: None)
    db = store.connect(db_path)
    names = ledger.load(db, "cpe")
    assert names["a:jenkins:google_calendar"] == (None, "jenkins_google_calendar")
    assert names["a:google:calendar"] == (None, "google_calendar")
    assert names["a:docker:desktop"] == names["a:docker:docker_desktop"] == (None, "docker_desktop")
    # Old names lead to the new ones; a name another product took is not a redirect.
    assert {"google_calendar.2": "google_calendar", "docker_desktop.2": "docker_desktop"}.items() <= ledger.redirects(db).items()
    usi = dict(db.execute("SELECT vendor || ':' || product, usi FROM cpe"))
    assert usi["siteminder_federation:12.0"] == "usi:-:-:-:siteminder_federation:12.0"
    assert usi["cisco:rv082_dual_wan_vpn_router_firmware"] == "usi:-:cisco_rv082_dual_wan_vpn_router:-:firmware:4.0"
    db.close()


def test_winget_packages_follow_their_nvd_product_and_leave_device_names(tmp_path):
    """A package on the name of an NVD product follows it; a package linked to a device is linked again."""
    db = store.connect(tmp_path / "usi.sqlite")
    ledger.write(db, "cpe", {"a:acme:tool": (None, "acme_tool.2"), "h:acme:q8": ("acme_q8", "hardware")}, {}, "2026-12-01")
    ledger.write(db, "winget", {"Acme.Tool": (None, "acme_tool.2"), "Other.Q8": (None, "acme_q8")}, {}, "2026-12-01")
    # A reviewed decision moves the NVD product: the package does not keep its old name in place.
    ledger.write(db, "cpe", {}, {"a:acme:tool": ((None, "acme_tool.2"), (None, "acme_tool"), "reviewed decision")}, "2026-12-08")
    assert ledger.redirects(db) == {"acme_tool.2": "acme_tool"}
    build._follow_redirects(db, "winget")
    assert ledger.load(db, "winget")["Acme.Tool"] == (None, "acme_tool")
    db.execute("INSERT INTO winget (package_id, version, name, first_seen, last_seen) VALUES ('Other.Q8', '1.0', 'Other Q8', '2026-12-08', '2026-12-08')")
    build._link_names(db, lambda *_: None, "2026-12-08")
    assert ledger.load(db, "winget")["Other.Q8"] == (None, "other_q8")
    assert "acme_q8" in ledger.retired(db)
    db.close()


def test_winget_packages_without_a_latin_name_take_their_identifier(tmp_path):
    """Display names in another script gave "360" or "unnamed" to unrelated programs: each takes its identifier."""
    db = store.connect(tmp_path / "usi.sqlite")
    ledger.write(db, "winget", {"360.360SE": (None, "360"), "360.360CleanMaster": (None, "360"), "Sharkdp.fd": (None, "fd")}, {}, "2026-12-01")
    for package_id, display in (("360.360SE", "360安全浏览器"), ("360.360CleanMaster", "360清理大师"), ("Sharkdp.fd", "fd"),
                                ("Alibaba.Qianwen", "通义千问"), ("360.NamiAI", "纳米AI")):
        db.execute("INSERT INTO winget (package_id, version, name, first_seen, last_seen) VALUES (?, '1.0', ?, '2026-12-09', '2026-12-09')",
                   (package_id, display))
    build._link_names(db, lambda *_: None, "2026-12-09")
    names = {key: slug for key, (_, slug) in ledger.load(db, "winget").items()}
    assert names == {"360.360SE": "360se", "360.360CleanMaster": "360cleanmaster", "Sharkdp.fd": "fd", "Alibaba.Qianwen": "qianwen",
                     "360.NamiAI": "namiai"}
    # "360" named seven things: no redirect, and it is never given again.
    assert "360" in ledger.retired(db) and "360" not in ledger.redirects(db)
    db.close()
