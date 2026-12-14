"""Dashboard server: REST API + static file hosting (standard library only).

    python dashboard/server.py                    # http://127.0.0.1:8777
    python dashboard/server.py --host 0.0.0.0     # reachable from other PCs
    python dashboard/server.py --db data/chm.db --port 8080

Routes
    GET /api/meta        /api/overview   /api/aspects   /api/trend
        /api/volume      /api/compare    /api/alerts    /api/products
        /api/evidence    /api/weekly     /api/health
    GET /                static assets from dashboard/static

Read-only: every request opens its own SQLite connection and never writes.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import sys
import threading
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
for _candidate in (
    os.environ.get("CHM_PYTHON_PATH"),
    HERE.parent / "chm_sentiment",
    HERE.parent,
    HERE.parent.parent / "chm_sentiment",
):
    if _candidate and Path(_candidate, "chm", "aggregate.py").is_file():
        sys.path.insert(0, str(_candidate))
        break
sys.path.insert(0, str(HERE))

from chm import config, db              # noqa: E402  (path set up above)

try:
    from . import service
except ImportError:                     # pragma: no cover - script mode
    import service

STATIC_DIR = HERE / "static"

log = logging.getLogger("dashboard")

# A coarse, cheap cache: the warehouse only changes when someone re-runs the
# pipeline, so identical queries within a short window can be replayed.
_CACHE: dict = {}
_CACHE_LOCK = threading.Lock()
CACHE_TTL = 60.0


def get_conn(db_path: "str | None" = None) -> sqlite3.Connection:
    conn = db.connect(db_path or config.DB_PATH)
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def resolve_db(args_db: "str | None") -> str:
    return str(args_db or config.DB_PATH)


# --------------------------------------------------------------------------
# request handling
# --------------------------------------------------------------------------
class DashboardHandler(SimpleHTTPRequestHandler):
    server_version = "CHMDashboard/1.0"
    db_path: str = ""

    # -- static files ------------------------------------------------------
    def translate_path(self, path: str) -> str:          # serve from static/
        cleaned = urlparse(path).path
        if cleaned == "/":
            cleaned = "/index.html"
        candidate = (STATIC_DIR / cleaned.lstrip("/")).resolve()
        if STATIC_DIR not in candidate.parents and candidate != STATIC_DIR:
            candidate = STATIC_DIR / "index.html"        # keep traversal out
        return str(candidate)

    def do_GET(self):                                    # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/"):
            self._handle_api(parsed)
        else:
            super().do_GET()

    def log_message(self, fmt, *args):                   # quieter access log
        log.info("%s %s", self.address_string(), fmt % args)

    # -- api ---------------------------------------------------------------
    def _handle_api(self, parsed) -> None:
        name = parsed.path[len("/api/"):].strip("/")
        params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        key = (name, tuple(sorted(params.items())), self.db_path)

        cached = _cache_get(key)
        if cached is not None:
            self._send_json(cached)
            return

        try:
            payload = self._dispatch(name, params)
        except KeyError:
            self._send_json({"error": f"unknown endpoint: {name}"}, status=404)
            return
        except Exception as exc:                          # pragma: no cover
            log.exception("api %s failed", name)
            self._send_json({"error": str(exc)}, status=500)
            return

        _cache_put(key, payload)
        self._send_json(payload)

    def _dispatch(self, name: str, p: dict):
        conn = get_conn(self.db_path)
        try:
            pid = p.get("product") or service.ALL
            if pid in ("", "null", "undefined"):
                pid = service.ALL
            start, end = p.get("start") or None, p.get("end") or None
            if not (start and end) and p.get("window"):
                start, end = service.window_from_preset(conn, p["window"])

            if name == "health":
                return {"status": "ok", "db": self.db_path}
            if name == "meta":
                return service.get_meta(conn, self.db_path)
            if name == "overview":
                return service.get_overview(conn, pid, start, end)
            if name == "aspects":
                return service.get_aspects(conn, pid, start, end)
            if name == "trend":
                wanted = [a for a in (p.get("aspects") or "").split(",") if a] or None
                return service.get_trend(conn, pid, start, end,
                                         p.get("gran") or "week", wanted)
            if name == "volume":
                return service.get_volume(conn, pid, start, end, p.get("gran") or "week")
            if name == "compare":
                return service.get_compare(conn, pid, int(p.get("days") or 30), end)
            if name == "alerts":
                return service.get_alerts(conn, pid, int(p.get("days") or 30))
            if name == "products":
                return service.get_products(conn, start, end, int(p.get("limit") or 60))
            if name == "evidence":
                return service.get_evidence(
                    conn, pid, start, end,
                    aspect=p.get("aspect") or None,
                    sentiment=p.get("sentiment") or None,
                    min_severity=int(p.get("min_severity") or 1),
                    q=p.get("q") or None,
                    limit=int(p.get("limit") or 20),
                    offset=int(p.get("offset") or 0),
                )
            if name == "weekly":
                return service.get_weekly(conn, pid, start, end, int(p.get("days") or 7))
            raise KeyError(name)
        finally:
            conn.close()

    def _send_json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=_json_default).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def _json_default(obj):
    if isinstance(obj, (sqlite3.Row,)):
        return dict(obj)
    return str(obj)


def _cache_get(key):
    import time
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
        if hit:
            _CACHE.pop(key, None)
    return None


def _cache_put(key, payload):
    import time
    with _CACHE_LOCK:
        if len(_CACHE) > 256:
            _CACHE.clear()
        _CACHE[key] = (time.time(), payload)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="0.0.0.0", help="bind address (default 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8777)
    parser.add_argument("--db", default=None, help="SQLite path (default chm/data/chm.db)")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")

    db_path = resolve_db(args.db)
    if not Path(db_path).exists():
        print(f"[dashboard] database not found: {db_path}", file=sys.stderr)
        return 2

    handler = type("BoundHandler", (DashboardHandler,), {"db_path": db_path})
    httpd = ThreadingHTTPServer((args.host, args.port), handler)
    httpd.daemon_threads = True

    shown_host = args.host
    if args.host in ("0.0.0.0", "::", ""):
        shown_host = _lan_ip() or "127.0.0.1"
    url = f"http://{shown_host}:{args.port}/"
    print(f"[dashboard] db      : {db_path}")
    print(f"[dashboard] local   : http://127.0.0.1:{args.port}/")
    if args.host in ("0.0.0.0", "::", ""):
        print(f"[dashboard] network : {url}   <- share this URL with teammates")
    print("[dashboard] Ctrl+C to stop")
    if not args.no_browser:
        threading.Thread(target=lambda: webbrowser.open(f"http://127.0.0.1:{args.port}/"),
                         daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[dashboard] stopped")
    finally:
        httpd.server_close()
    return 0


def _lan_ip() -> str:
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


if __name__ == "__main__":
    sys.exit(main())
