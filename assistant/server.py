"""Minimal self-serve web page for the assistant (standard library only).

    python -m assistant.server            # http://127.0.0.1:8765
    GET /                 -> the page
    GET /api/ask?q=...    -> JSON answer record (same as `python -m assistant --json`)
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .catalog import Window
from .engine import ask, connect, make_router

PAGE = (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")


class App:
    def __init__(self, router_mode=None):
        self.con = connect()
        self.window = Window.load(self.con)
        self.router = make_router(router_mode)
        self.lock = threading.Lock()  # one DuckDB connection, serialised

    def answer(self, question: str) -> dict:
        with self.lock:
            cur = self.con.cursor()
            try:
                return ask(question, cur, router=self.router, window=self.window).to_dict()
            finally:
                cur.close()


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/":
                self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            elif url.path == "/api/ask":
                q = (parse_qs(url.query).get("q") or [""])[0][:500]
                body = json.dumps(app.answer(q), default=str).encode("utf-8")
                self._send(200, body, "application/json")
            elif url.path == "/api/health":
                body = json.dumps({"ok": True, "router": app.router.name,
                                   "window": [app.window.first.isoformat(), app.window.last.isoformat()]})
                self._send(200, body.encode("utf-8"), "application/json")
            else:
                self._send(404, b"not found", "text/plain")

        def log_message(self, fmt, *args):  # quieter console
            pass

    return Handler


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m assistant.server")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--router", default=None, choices=["rules", "llm", "auto"])
    args = p.parse_args(argv)
    app = App(args.router)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(app))
    print(f"Serving on http://{args.host}:{args.port}  (router: {app.router.name})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
