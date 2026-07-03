from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from voiceover_core import public_config
    IMPORT_ERROR = None
except Exception as exc:
    public_config = None
    IMPORT_ERROR = repr(exc)


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if IMPORT_ERROR or public_config is None:
            body = json.dumps({"error": f"Function import failed: {IMPORT_ERROR}"}).encode("utf-8")
            self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        body = json.dumps(public_config()).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
