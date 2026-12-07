"""The search page and the Python reference give the same answers (spec/vectors/page.json).

Python is checked here directly. The page is checked by running its own code
(the static backend of src/usi/web/page.html) under Node, on the static files
"usi export" writes from the same small dictionary. Without Node the page part
is skipped (the CI has it).
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from usi import registry as registry_module
from usi.ident import UsiError
from usi.index import build, export, ledger, store, suggest

ROOT = Path(__file__).resolve().parents[2]
VECTORS = json.loads((ROOT / "spec" / "vectors" / "page.json").read_text(encoding="utf-8"))["cases"]
DAY = "2026-12-03"


@pytest.fixture(scope="module")
def dictionary(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("page")
    db = store.connect(tmp / "usi.sqlite")
    db.executemany("INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) VALUES (?, '', ?, ?, ?, ?, ?)", [
        ("firefox", "a", "mozilla firefox", "mozilla", "firefox", 3), ("firefox_esr", "a", "mozilla firefox esr", "mozilla", "firefox_esr", 1),
        ("curl", "a", "haxx curl", "haxx", "curl", 1), ("ios", "o", "cisco ios", "cisco", "ios", 1),
        ("7-zip", "a", "7-zip 7-zip", "7-zip", "7-zip", 2), ("advanced_ip_scanner", "a", "famatech advanced ip scanner", "famatech", "advanced_ip_scanner", 1)])
    db.execute("INSERT INTO product (slug, namespace, class, label, vendor, cpe_product, names) "
               "VALUES ('firmware', 'dell_latitude_7440', 'o', 'dell latitude 7440 firmware', 'dell', 'latitude_7440_firmware', 2), "
               "('hardware', 'dell_latitude_7440', 'h', 'dell latitude 7440', 'dell', 'latitude_7440', 1)")
    # "a:cisco:ios" and "o:cisco:ios": two products under one vendor:product.
    ledger.write(db, "cpe", {"a:mozilla:firefox": (None, "firefox"), "a:haxx:curl": (None, "curl"), "o:cisco:ios": (None, "ios"),
                             "a:cisco:ios": (None, "cisco_ios_xe_app")}, {}, DAY)
    db.executemany("INSERT INTO product_alias (kind, key, slug, namespace, basis) VALUES (?, ?, ?, '', 'test')", [
        ("cpe", "mozilla:firefox", "firefox"), ("cpe", "haxx:curl", "curl"), ("cpe", "cisco:ios", "ios")])
    db.execute("INSERT INTO redirect VALUES ('old_curl_name', 'curl', ?, 'test')", (DAY,))
    db.executemany("INSERT INTO cpe VALUES (?, 'a', ?, ?, 0, NULL, ?, 'auto', ?, ?)", [
        ("cpe:2.3:a:mozilla:firefox:140.0:*:*:*:*:*:*:*", "mozilla", "firefox", "usi:-:-:-:firefox:140.0", DAY, DAY),
        ("cpe:2.3:a:haxx:curl:8.5.0:*:*:*:*:*:*:*", "haxx", "curl", "usi:-:-:-:curl:8.5.0", DAY, DAY)])
    db.execute("INSERT INTO patch VALUES ('microsoft', 'KB5044284', 'Windows 11 Version 24H2 for x64-based Systems', '10.0.26100.2033', "
               "'KB5043080', '2024-Oct', 'firefox', 'x64')")
    db.execute("INSERT INTO branch VALUES ('firefox_esr', 'firefox', 'ESR', 'Extended Support Release')")
    build._labels(db, lambda *_: None)
    db.commit()
    registry = registry_module.load()
    export.export(db, tmp / "site", registry=registry, page="", log=lambda *_: None)
    yield db, registry, tmp / "site"
    db.close()


def python_answer(db, registry, case):
    if "build" in case:
        try:
            return {"usi": suggest.build(*case["build"])}
        except UsiError:
            return {"error": True}
    items = suggest.suggest(db, case["input"], registry=registry)
    if case.get("top"):  # words: the first answers, in order
        return {"bases": [item["base"] for item in items[: case["top"]]]}
    first = items[0] if items else {}
    return {"error": True} if first.get("error") else {"base": first.get("base"), "version": first.get("version"), "how": first.get("how")}


@pytest.mark.parametrize("case", VECTORS, ids=[str(c.get("input") or c.get("build")) for c in VECTORS])
def test_python(dictionary, case):
    db, registry, _ = dictionary
    assert python_answer(db, registry, case) == case["expect"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node is not installed")
def test_page(dictionary):
    _, _, site = dictionary
    result = subprocess.run(["node", str(ROOT / "tools" / "page_vectors.mjs"), str(ROOT / "src" / "usi" / "web" / "page.html"), str(site),
                             str(ROOT / "spec" / "vectors" / "page.json")], capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    answers = json.loads(result.stdout)
    wrong = [(c.get("input") or c.get("build"), c["expect"], got) for c, got in zip(VECTORS, answers) if got != c["expect"]]
    assert not wrong, "\n".join(f"{what}: expected {expect}, page gave {got}" for what, expect, got in wrong)
