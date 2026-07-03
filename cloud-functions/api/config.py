from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler

from voiceover_core import public_config


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(public_config()).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
