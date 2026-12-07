"""usi serve: /api/stats gives what the page needs to warn about an old dictionary."""

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

from usi.index import store
from usi.web import server


def test_stats_lists_sources(tmp_path):
    path = tmp_path / "usi.sqlite"
    db = store.connect(path)
    store.set_meta(db, "last_sync", "2026-12-06T12:00:00")
    store.set_meta(db, "source:nvd", json.dumps({"ok": "2026-12-06", "seconds": 12}))
    store.set_meta(db, "source:winget", json.dumps({"ok": "2026-12-01", "failed": "2026-12-06", "error": "HTTP 403"}))
    db.commit()
    db.close()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(path))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_port}/api/stats") as response:
            stats = json.load(response)
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert stats["last_sync"] == "2026-12-06T12:00:00"
    # Only the dates: no error text, no durations.
    assert stats["sources"] == {"nvd": {"ok": "2026-12-06"}, "winget": {"ok": "2026-12-01", "failed": "2026-12-06"}}
