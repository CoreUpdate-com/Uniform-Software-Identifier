"""Command line: ``usi parse | canon | match | to-purl | from-purl | to-cpe | sync | search | stats``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import registry as registry_module
from . import types as types_module
from .cpe import to_cpe23
from .ident import ANY, UsiError, matches, parse_pattern
from .purl import from_purl, to_purl
from .types import normalize


def _show(value):
    return "*" if value is ANY else value


def _describe(text: str) -> dict:
    usi = normalize(parse_pattern(text))
    rules = types_module.load().get(usi.type) if usi.type is not ANY else None
    return {
        "usi": str(usi),
        "identity": usi.identity,
        "pattern": usi.is_pattern,
        "level": "product" if usi.is_product else "observed",
        "type": _show(usi.type),
        "type_known": rules is not None,
        "namespace": _show(usi.namespace),
        "release": _show(usi.release),
        "name": _show(usi.name),
        "version": _show(usi.version),
        "qualifiers": dict(usi.qualifiers),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="usi", description="USI (Uniform Software Identifier) reference tool")
    parser.add_argument("--registry", type=Path, help="registry directory (default: the repository one)")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("parse", "show the fields of an identifier or pattern"),
        ("canon", "print the canonical form"),
        ("to-purl", "convert a package identifier to its Package URL"),
        ("from-purl", "convert a Package URL to its identifier"),
    ):
        sub.add_parser(name, help=help_text).add_argument("identifier")
    cpe = sub.add_parser("to-cpe", help="project to a CPE 2.3 formatted string (syntactic, lossy)")
    cpe.add_argument("identifier")
    cpe.add_argument("--part", choices=("a", "o", "h"), default="a", help="CPE part; the class of a product is a registry fact")
    match = sub.add_parser("match", help="tell whether an identifier matches a pattern (exit code 0 or 1)")
    match.add_argument("pattern")
    match.add_argument("identifier")
    sync = sub.add_parser("sync", help="read the public sources and update the dictionary (run it daily)")
    sync.add_argument("--db", type=Path, help="dictionary file (default: out/usi.sqlite)")
    sync.add_argument("--cache", type=Path, help="download cache (default: out/cache)")
    sync.add_argument("--only", help="comma-separated subset of: deb,rpm,apk,winget,nvd,gem,cargo,pypi,npm,golang; "
                                     "'names' only re-applies the reviewed files of registry/products/ (seconds)")
    sync.add_argument("--nvd-file", type=Path, help="use a local copy of the NVD CPE dictionary feed")
    search = sub.add_parser("search", help="propose identifiers for a name as an inventory reports it")
    search.add_argument("query", help="package name, application display name or MSI product code")
    search.add_argument("--version")
    search.add_argument("--os", dest="os_name", help="host system as os-release names it (Ubuntu, Debian, Rocky Linux...)")
    search.add_argument("--os-version")
    search.add_argument("--type", help="restrict the answer to one type: pypi, npm, gem, cargo, golang, deb, rpm, apk")
    search.add_argument("--limit", type=int, default=10)
    search.add_argument("--db", type=Path)
    search.add_argument("--json", action="store_true")
    cpes = sub.add_parser("cpe", help="list the NVD CPE names associated with an identifier")
    cpes.add_argument("identifier")
    cpes.add_argument("--db", type=Path)
    cpes.add_argument("--json", action="store_true")
    serve = sub.add_parser("serve", help="open the search site on this machine")
    serve.add_argument("--db", type=Path)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    scan = sub.add_parser("scan", help="list the identifiers of the software installed on this machine (Linux, Windows)")
    names = scan.add_mutually_exclusive_group()
    names.add_argument("--db", type=Path, help="name applications with a local copy of the dictionary")
    names.add_argument("--data", help="name applications with the static files of 'usi export' (folder or URL)")
    names.add_argument("--online", action="store_true", help="name applications with the public static files; only file numbers are asked, never names")
    scan.add_argument("--format", choices=("json", "cyclonedx"), default="json")
    scan.add_argument("-o", "--output", type=Path, help="write to this file instead of the screen")
    export = sub.add_parser("export", help="write the static site (search page + hashed JSON files) and the release files")
    export.add_argument("--db", type=Path)
    export.add_argument("--site", type=Path, default=Path("out/site"), help="folder of the static site (default: out/site)")
    export.add_argument("--release", type=Path, help="also write the flat release files (conversion table, products) here")
    stats = sub.add_parser("stats", help="show what the dictionary holds")
    stats.add_argument("--db", type=Path)
    args = parser.parse_args(argv)

    try:
        if args.command == "parse":
            print(json.dumps(_describe(args.identifier), indent=2))
        elif args.command == "canon":
            print(normalize(parse_pattern(args.identifier)))
        elif args.command == "to-cpe":
            print(to_cpe23(normalize(parse_pattern(args.identifier)), args.part))
        elif args.command == "to-purl":
            print(to_purl(parse_pattern(args.identifier), registry_module.load(args.registry)))
        elif args.command == "from-purl":
            print(from_purl(args.identifier, registry_module.load(args.registry)))
        elif args.command == "match":
            ok = matches(normalize(parse_pattern(args.pattern)), normalize(parse_pattern(args.identifier)))
            print("match" if ok else "no match")
            return 0 if ok else 1
        elif args.command == "sync":
            from .index import build

            only = tuple(args.only.split(",")) if args.only else build.ALL
            counts = build.sync(args.db or build.DEFAULT_DB, args.cache or build.DEFAULT_CACHE, only, args.nvd_file, args.registry)
            print(json.dumps({k: v for k, v in counts.items() if k != "package_by_namespace"}, indent=2))
        elif args.command == "search":
            from .index import build, search, store

            db = store.connect(args.db or build.DEFAULT_DB)
            results = search.search(db, registry_module.load(args.registry), args.query, args.version, args.os_name, args.os_version, args.limit, args.type)
            if args.json:
                print(json.dumps(results, indent=2))
            else:
                for item in results:
                    print(f"{item['basis']:<7} {item['usi'] or '-'}")
                    print(f"        {item['evidence']}")
                if not results:
                    print("no candidate")
        elif args.command == "cpe":
            from .index import build, store, suggest

            found = suggest.cpes(store.connect(args.db or build.DEFAULT_DB), args.identifier, limit=100000)
            if args.json:
                print(json.dumps(found, indent=2))
            else:
                shown = found["related"] or found
                if found["related"]:
                    print(f"{found['usi']} is a package: no CPE name of its own. Product of the same name: {shown['usi']}")
                for item in shown["products"]:
                    print(f"{item['cpe']}    ({item['names']} names, {item['deprecated_names']} deprecated)")
                if shown["names"]:
                    print(f"-- {shown['total']} CPE name(s) of {shown['usi']}")
                    for item in shown["names"]:
                        print(item["cpe"] + ("    deprecated" if item["deprecated"] else ""))
                if not shown["products"]:
                    print("no CPE name")
        elif args.command == "serve":
            from .index import build
            from .web import server

            server.serve(args.db or build.DEFAULT_DB, args.host, args.port)
        elif args.command == "scan":
            from . import scan as scan_module
            from .index.names import NameIndex

            index = exists = None
            if args.db:
                import sqlite3

                db = sqlite3.connect(f"file:{args.db.as_posix()}?mode=ro", uri=True)
                index = NameIndex(db)
                exists = lambda base: db.execute("SELECT 1 FROM product WHERE slug = ? AND namespace = ''", (base.rsplit(":", 1)[1],)).fetchone() is not None  # noqa: E731
            elif args.data or args.online:
                from .index.static import PUBLIC, StaticData

                data = StaticData(args.data or PUBLIC)
                index, exists = NameIndex(source=data), data.has_product
            text = scan_module.dumps(scan_module.scan(index, exists), args.format)
            if args.output:
                args.output.write_text(text, encoding="utf-8")
            else:
                sys.stdout.reconfigure(encoding="utf-8")
                print(text)
        elif args.command == "export":
            import sqlite3

            from .index import build, export
            from .web import server

            db = sqlite3.connect(f"file:{(args.db or build.DEFAULT_DB).as_posix()}?mode=ro", uri=True)
            manifest = export.export(db, args.site, registry_module.load(args.registry) if args.registry else registry_module.load(), server.page().decode("utf-8"))
            print(json.dumps(manifest["sizes"], indent=1))
            if args.release:
                for path in export.release_files(db, args.release):
                    print(path)
        elif args.command == "stats":
            from .index import build, store

            print(json.dumps(store.counts(store.connect(args.db or build.DEFAULT_DB)), indent=2))
    except UsiError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
