from __future__ import annotations

import json
import os
import secrets
import socket
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from control_http import ControlHttpServer

CONTROL_ENDPOINT_FILENAME = "control.json"
CONTROL_PROTOCOL_VERSION = 1

ControlHandler = Callable[[dict[str, object]], object]
PlaybackState = Literal["idle", "paused", "playing"]


class PauseablePlayback(Protocol):
    def set_paused(self, paused: bool) -> bool: ...


class LivePlaybackControl:
    """Apply desktop controls to live audio before persisting their markers."""

    def __init__(self, read_persisted_pause: Callable[[], bool]) -> None:
        self._read_persisted_pause = read_persisted_pause
        self._lock = threading.Lock()
        self._playback: PauseablePlayback | None = None
        self._command: tuple[object, bool] | None = None
        self._clear_owner: str | None = None
        self._silenced_playback: PauseablePlayback | None = None

    def pause_requested(self) -> bool:
        with self._lock:
            return self._pause_intent()

    def user_paused(self) -> bool:
        """Report the user's pause setting, excluding Clear's temporary audio silence."""
        with self._lock:
            return self._user_pause_intent()

    def audible(self) -> bool:
        """Report whether a live stream is allowed to produce sound right now."""
        with self._lock:
            return self._playback is not None and not self._pause_intent()

    def begin_command(self, paused: bool) -> tuple[object, PlaybackState]:
        """Apply a command and return its ownership token and live audio state."""
        with self._lock:
            if self._clear_blocks_playback():
                raise RuntimeError("playback cannot change while Clear is finishing")
            token = object()
            self._command = (token, paused)
            return token, self._set_playback_paused(paused)

    def end_command(self, token: object) -> None:
        """Return control to the marker if this command still owns playback."""
        with self._lock:
            if self._command is None or self._command[0] is not token:
                return
            self._command = None
            self._set_playback_paused(self._pause_intent())

    def start_clearing(self, request_id: str) -> None:
        """Keep live audio silent until the Clear transaction settles."""
        with self._lock:
            if self._clear_owner not in {None, request_id}:
                raise RuntimeError("another Clear request is already in progress")
            self._clear_owner = request_id
            self._set_playback_paused(True)

    def finish_clearing(self, request_id: str, *, hold_active: bool) -> None:
        """Finish Clear, optionally keeping its old stream silent until detach."""
        with self._lock:
            if self._clear_owner != request_id:
                return
            self._clear_owner = None
            self._silenced_playback = self._playback if hold_active else None
            self._set_playback_paused(self._pause_intent())

    def attach(self, playback: PauseablePlayback) -> bool:
        """Expose one audio stream to live controls and apply current intent."""
        with self._lock:
            self._playback = playback
            paused = self._pause_intent()
            playback.set_paused(paused)
            return paused

    def detach(self, playback: PauseablePlayback) -> None:
        with self._lock:
            if self._playback is playback:
                self._playback = None
                if self._silenced_playback is playback:
                    self._silenced_playback = None

    def _pause_intent(self) -> bool:
        if self._clear_blocks_playback():
            return True
        return self._user_pause_intent()

    def _user_pause_intent(self) -> bool:
        if self._command is not None:
            return self._command[1]
        return self._read_persisted_pause()

    def _clear_blocks_playback(self) -> bool:
        return self._clear_owner is not None or (
            self._playback is not None and self._silenced_playback is self._playback
        )

    def _set_playback_paused(self, paused: bool) -> PlaybackState:
        if self._playback is None:
            return "idle"
        self._playback.set_paused(paused)
        return "paused" if paused else "playing"


def send_control_request(base: Path, payload: dict[str, object]) -> None:
    """Send one request to the running engine without waiting for its work.

    Raises OSError when nothing listens and ValueError when the endpoint file or
    the answer is not usable.
    """
    endpoint = json.loads((base / CONTROL_ENDPOINT_FILENAME).read_text(encoding="utf-8"))
    if not isinstance(endpoint, dict) or type(endpoint.get("port")) is not int:
        raise ValueError("invalid engine control endpoint")
    body = json.dumps(payload).encode("utf-8")
    # A bare socket, because loading an HTTP client would take longer than the request
    with socket.create_connection(("127.0.0.1", endpoint["port"]), timeout=1) as connection:
        connection.sendall(
            b"POST /v1/control HTTP/1.0\r\n"
            + f"Authorization: Bearer {endpoint.get('token')}\r\n".encode()
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        with connection.makefile("rb") as answer:
            status_line = answer.readline().split()
    if status_line[1:2] != [b"200"]:
        raise ValueError("engine refused the control request")


class EngineControlServer:
    """Expose one authenticated control endpoint for the running engine."""

    def __init__(
        self,
        base: Path,
        engine_pid: int,
        control_handler: ControlHandler,
    ) -> None:
        self.endpoint_path = base / CONTROL_ENDPOINT_FILENAME
        self.engine_pid = engine_pid
        self.control_handler = control_handler
        self._server: ControlHttpServer | None = None

    def start(self) -> None:
        if self._server is not None:
            raise RuntimeError("engine control server is already running")
        # Only the engine process serves requests, so agent commands skip this import
        from control_http import ControlHttpServer, ControlRequestHandler

        token = secrets.token_hex(32)
        server = ControlHttpServer(("127.0.0.1", 0), ControlRequestHandler)
        server.token = token
        server.control_handler = self.control_handler
        threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.02},
            name="super-speech-control",
            daemon=True,
        ).start()
        try:
            self._publish_endpoint(server.server_port, token)
        except Exception:
            server.shutdown()
            server.server_close()
            raise
        self._server = server

    def stop(self) -> None:
        server = self._server
        if server is None:
            return
        self._remove_owned_endpoint(server.token)
        server.shutdown()
        server.server_close()
        self._server = None

    def _publish_endpoint(self, port: int, token: str) -> None:
        self.endpoint_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": CONTROL_PROTOCOL_VERSION,
            "engine_pid": self.engine_pid,
            "port": port,
            "token": token,
        }
        temporary = self.endpoint_path.with_name(
            f".{self.endpoint_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            temporary.write_text(
                json.dumps(payload, separators=(",", ":")),
                encoding="utf-8",
            )
            if os.name != "nt":
                temporary.chmod(0o600)
            os.replace(temporary, self.endpoint_path)
        finally:
            temporary.unlink(missing_ok=True)

    def _remove_owned_endpoint(self, token: str) -> None:
        try:
            payload = json.loads(self.endpoint_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return
        if isinstance(payload, dict) and payload.get("token") == token:
            self.endpoint_path.unlink(missing_ok=True)
