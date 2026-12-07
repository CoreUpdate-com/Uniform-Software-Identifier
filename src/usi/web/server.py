"""A small search site over the dictionary: ``usi serve``.

Standard library only. It listens on the local machine by default; put a real
web server in front of it before exposing it.
"""

from __future__ import annotations

import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..ident import UsiError
from ..index import guard, suggest

PAGE = Path(__file__).with_name("page.html")
MAX_QUERY = 200
# page.html holds the content of the page only (title, style, markup, script),
# so that the same file can be published as is on a host that adds the skeleton.
SKELETON = (
    '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
    "<style>body{margin:0}img{max-width:100%}[hidden]{display:none!important}</style>\n</head>\n<body>\n{{PAGE}}\n</body>\n</html>\n"
)


def page() -> bytes:
    return SKELETON.replace("{{PAGE}}", PAGE.read_text(encoding="utf-8")).encode("utf-8")


def make_handler(db_path: Path):
    class Handler(BaseHTTPRequestHandler):
        server_version = "usi"

        def log_message(self, *args) -> None:  # keep the console quiet
            pass

        def send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def json(self, payload, status: int = 200) -> None:
            self.send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self) -> None:
            url = urlparse(self.path)
            params = {key: values[0][:MAX_QUERY] for key, values in parse_qs(url.query).items()}
            if url.path in ("/", "/index.html"):
                self.send(200, page(), "text/html; charset=utf-8")
                return
            if not url.path.startswith("/api/"):
                self.json({"error": "not found"}, 404)
                return
            db = sqlite3.connect(db_path)
            try:
                if url.path == "/api/search":
                    self.json(suggest.suggest(db, params.get("q", "")))
                elif url.path == "/api/versions":
                    self.json(suggest.versions(db, params.get("base", "")))
                elif url.path == "/api/build":
                    self.json({"usi": suggest.build(params.get("base", ""), params.get("version", ""), params.get("namespace", ""), params.get("release", ""))})
                elif url.path == "/api/related":
                    self.json(suggest.relations(db, params.get("usi", "")))
                elif url.path == "/api/cpe":
                    self.json(suggest.cpes(db, params.get("usi", "")))
                elif url.path == "/api/stats":
                    meta = dict(db.execute("SELECT key, value FROM meta"))
                    counts = [db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in ("product", "package", "pkgname", "cpe")]
                    summary = "{:,} products, {:,} package versions, {:,} module names, {:,} CPE names".format(*counts)
                    sources = {name: {k: v for k, v in status.items() if k in ("ok", "failed")} for name, status in guard.source_status(db).items()}
                    self.json({"last_sync": meta.get("last_sync"), "summary": summary, "sources": sources})
                else:
                    self.json({"error": "not found"}, 404)
            except UsiError as exc:
                self.json({"error": str(exc)}, 200 if url.path == "/api/build" else 400)
            finally:
                db.close()

    return Handler


def serve(db_path: Path, host: str = "127.0.0.1", port: int = 8765) -> None:
    server = ThreadingHTTPServer((host, port), make_handler(db_path))
    print(f"USI search on http://{host}:{port}/  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
