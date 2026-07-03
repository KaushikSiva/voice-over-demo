from __future__ import annotations

import json
import urllib.parse
from http.server import BaseHTTPRequestHandler

from voiceover_core import ClientError, build_render_response, public_config


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path.rstrip("/")
        if path == "/api/config":
            self.send_json(public_config(), 200)
            return
        self.send_json({"error": "Not found.", "path": path}, 404)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path.rstrip("/")
        if path != "/api/render":
            self.send_json({"error": "Not found.", "path": path}, 404)
            return

        try:
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8") if content_length else "{}"
            payload = json.loads(body or "{}")
            if not isinstance(payload, dict):
                raise ClientError("Expected a JSON object.")

            self.send_json(build_render_response(payload), 200)
        except ClientError as exc:
            self.send_json({"error": str(exc)}, exc.status)
        except json.JSONDecodeError:
            self.send_json({"error": "Invalid JSON body."}, 400)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 500)

    def send_json(self, payload, status):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
