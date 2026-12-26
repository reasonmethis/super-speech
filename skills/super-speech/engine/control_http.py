"""Receive the engine's authenticated control requests over loopback HTTP."""

from __future__ import annotations

import hmac
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_control import ControlHandler

MAX_REQUEST_BYTES = 16 * 1024 * 1024


class ControlHttpServer(ThreadingHTTPServer):
    daemon_threads = True

    token: str
    control_handler: ControlHandler


class ControlRequestHandler(BaseHTTPRequestHandler):
    server: ControlHttpServer

    def do_POST(self) -> None:
        if self.path != "/v1/control":
            self._send(404, {"error": "unknown engine control endpoint"})
            return
        supplied_token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if not hmac.compare_digest(supplied_token, self.server.token):
            self._send(401, {"error": "invalid engine control token"})
            return
        try:
            content_length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            content_length = 0
        if content_length <= 0 or content_length > MAX_REQUEST_BYTES:
            self._send(400, {"error": "invalid engine control request size"})
            return
        try:
            payload = json.loads(self.rfile.read(content_length))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send(400, {"error": "invalid engine control JSON"})
            return
        if not isinstance(payload, dict):
            self._send(400, {"error": "invalid engine control request"})
            return
        try:
            result = self.server.control_handler(payload)
        except ValueError as error:
            self._send(400, {"error": str(error)})
            return
        except RuntimeError as error:
            self._send(409, {"error": str(error)})
            return
        self._send(200, {"result": result})

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def _send(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
