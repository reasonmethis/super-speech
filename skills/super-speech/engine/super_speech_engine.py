#!/usr/bin/env python3
"""Local Super Speech engine and command-line interface.

One stored reply is a Speechicle. Older CLI options and internal names call it
a chunk. A piece is a smaller, sentence-sized part used only for synthesis and
playback.

A background worker prepares pieces in order and puts their audio in a bounded
buffer. The main thread plays that audio through sounddevice while checking
control signals about every 20 ms. A long Speechicle can start after its first
piece is ready instead of waiting for every piece to be synthesized.

Pieces in one Speechicle are prepared and played in order. If the next piece is
not ready, playback waits at that sentence boundary. The configured gap applies
only before the first piece.

The engine owns every playback and timeline command. Headless callers use the
CLI. The desktop uses the running engine's authenticated local control endpoint
so it does not start a Python process for each click. Both paths call the same
command functions. The first Speechicle in Queue is Current. Signal files in
BASE are the engine's private process protocol:
  PAUSE      - pause immediately; keep the current sample position until removed
  STOP       - finish Current, or exit immediately while waiting for quiet
  INTERRUPT  - stop playback immediately and exit
  SKIP       - stop Current and its remaining pieces, archive it,
               continue with next
  CONTINUE   - cancel a graceful stop because new speech was queued
  MUTATION.*.json - enqueue, play, move, archive, delete, or clear the timeline
                    in one durable FIFO stream
  WARMUP     - synthesize a throwaway phrase to pay the first-inference cost

Env:
  SUPER_SPEECH_HOME        - override the runtime home directory
  SUPER_SPEECH_MODEL_DIR   - override the read-only Kokoro model directory
  SUPER_SPEECH_SILENT      - opt-in: preserve timing without making sound
  SUPER_SPEECH_SPLIT_CHARS - internal synthesis-piece target size; 0 disables splitting
"""
import argparse
from collections import OrderedDict
import hashlib
import json
import math
import os
import queue
import re
import secrets
import subprocess
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, NamedTuple, assert_never

from engine_control import EngineControlServer, LivePlaybackControl, PlaybackState
from file_lock import InterprocessFileLock
from inbox_listener import listen_inbox
from audibility import AudibilityListener, AudibilityWatcher, AudibleSpanFile
from microphone_mute import MicrophoneGuard, system_capture_devices
from other_audio import OtherAudioMonitor, system_other_audio

from mutation_protocol import (
    ArchiveMutation,
    ClearMutation,
    DeleteMutation,
    EnqueueMutation,
    MoveMutation,
    MutationRequest,
    PlayMutation,
    mutation_payload,
    parse_cli_mutation,
    parse_durable_mutation,
    validate_request_id,
)
from pauseable_audio import PauseableAudio
from waiting_chime import ChimePlayer, WaitingChime
from speechicle_identity import (
    VOICE_PATTERN,
    SpeechicleFilename,
    is_public_id,
)
from super_speech_version import __version__ as ENGINE_VERSION
from speech_synthesizer import (
    ALBA_DIRECTORY,
    ALBA_VOICE,
    CHOTU_DIRECTORY,
    CHOTU_MODEL,
    PHONON_DIRECTORY,
    PHONON_VOICE,
    UNAVAILABLE_VOICES,
    WINDOWS_VOICE,
    SpeechSynthesizer,
    install_alba_model,
)
from timeline_storage import (
    MutationOutcomeUnconfirmed,
    TimelinePaths,
    TimelineStorage,
    normalize_inbox_path,
    normalize_source_label,
    replace_path_with_confirmation,
    stored_inbox_path_is_valid,
)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_USER_HOME = Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))
BASE = Path(os.environ.get("SUPER_SPEECH_HOME") or (_USER_HOME / ".super-speech"))
TIMELINE_PATHS = TimelinePaths(BASE)
QUEUE = TIMELINE_PATHS.queue
SPOKEN = TIMELINE_PATHS.history
FAILED = TIMELINE_PATHS.failed
LOG = BASE / "log.txt"

STOP = BASE / "STOP"
PAUSE = BASE / "PAUSE"
INTERRUPT = BASE / "INTERRUPT"
SKIP = BASE / "SKIP"
CONTINUE = BASE / "CONTINUE"
MUTATION = BASE / "MUTATION.json"
WARMUP = BASE / "WARMUP"
# The desktop app creates this file when the user enables microphone muting
MUTE_MICROPHONE = BASE / "MUTE_MICROPHONE"
MICROPHONE_MUTE_RECORD = BASE / "microphone-mute.json"
# The desktop app creates this file when the user wants speech to wait for
# other apps to go quiet (see other_audio.py)
WAIT_FOR_QUIET = BASE / "WAIT_FOR_QUIET"
# The desktop app creates this file when the user turns off the chime that says
# speech is waiting (see waiting_chime.py); the chime is on without it
WAITING_CHIME_OFF = BASE / "WAITING_CHIME_OFF"
# A local dictation app keeps this touched while the user dictates and removes it
# when the take ends (see `user_is_dictating`)
DICTATING = BASE / "dictating.alive"
# When speech was audible, for local apps that must ignore it (see audibility.py)
AUDIBLE_SPANS = BASE / "audible-spans.json"
HEARTBEAT = BASE / "engine.alive"
STATUS = BASE / "status.json"
STATUS_FAILURE = BASE / "status.failed"
STORAGE_READY = BASE / "storage-ready.json"
INSTANCE_LOCK = BASE / "engine.lock"
PLAYBACK_COMMAND_LOCK = BASE / "playback-command.lock"
PLAYBACK_COMMAND_SEQUENCE = BASE / "playback-command-sequence.json"


def default_model_directory() -> Path:
    """Return the bundled model directory or the headless runtime location."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent.parent / "models" / "kokoro"
    return BASE / "models" / "kokoro"


MODEL_DIR = Path(os.environ.get("SUPER_SPEECH_MODEL_DIR") or default_model_directory())
MODEL_PATH = MODEL_DIR / "kokoro-v1.0.onnx"
VOICES_PATH = MODEL_DIR / "voices-v1.0.bin"

MODEL_RELEASE_ROOT = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
    "model-files-v1.0"
)
MODEL_ARTIFACTS = {
    "kokoro-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
CHOTU_URL_ROOT = (
    "https://huggingface.co/KingNish/Chotu-TTS-v0.3/resolve/"
    "cb381cebf3b28d32156789dd3f43fe87f6c2c764"
)
CHOTU_ARTIFACTS = {
    CHOTU_MODEL: "6b58e02fed437fca06aa0d98881608af10d6367e9b412aac77c6e65ff6009f4f",
    "vocab.json": "5a648d3e7d4e2a961671c5e01b1a183341fd73859d160ad5b4d6efb9e4624835",
    "voices/af_bella.bin": "d9345e7ccf291d86bfcebed7d1dd451123e6acb72c7a6129fe6462517624009a",
    "voices/af_heart.bin": "6452ae6529f835d0331f427150f55c84f8e3f643959ae864bafb1134aeac33fb",
    "voices/af_nicole.bin": "f9ffe877a441a8d59dc2f4064085c426384f659281c2a2db7bfc6d9170b8e4f9",
    "voices/am_adam.bin": "f0c61ed8b50da5e1c90000ddf8b7919c3beca3c572cdfa0245617a7fa28d4183",
    "voices/am_fenrir.bin": "f6716398b1b00b1e66c16b42eee0f04ba1eb721db8cd8c4f8e338266b654708d",
    "voices/am_michael.bin": "c1a4ede452168785d34c320407cdc4ab71b7f958b8626a01e094dc90b07965b6",
    "voices/bf_emma.bin": "c3b192c8b6682f9e0919d0f239f2d56e35eb3f5ad9070df96dd3e5e7da5b7780",
    "voices/bm_lewis.bin": "4c0286be891b2c6841965e2fe2911f2d66820ae391225236085147cab1e4ea14",
}
CHOTU_VOICES = {
    f"chotu_{Path(name).stem}" for name in CHOTU_ARTIFACTS if name.startswith("voices/")
}
PHONON_URL_ROOT = (
    "https://huggingface.co/gradium/phonon-31m-en/resolve/"
    "541f5752bc3c79583068bb205bfda5eb39aaa08a"
)
PHONON_ARTIFACTS = {
    "config.json": "b5d0f88353638370d94035b7d73d7d6577c0554d78f8d7ecfd40490aae39ae85",
    "tokenizer.json": "691a00068fa7b989f2f3e5ae5daa2d1a5bb319f2d5360deafcfb19a8bb6e7936",
    "model.q8.gguf": "a7d9aad2cd6dc66473f24a08bc6d2939030ef4d751ef82349361fbef3272dbae",
    "default-voice.safetensors": "f739e8c4c76ee7f92e7c94a82002748c8cd22e99582ac49f7b9b94cd63786e18",
}

DEFAULT_VOICE = "af_bella"
AVAILABLE_VOICES: set[str] = set()  # populated in main() once kokoro loads
POLL_INTERVAL = 0.2   # idle poll cadence
SIGNAL_TICK = 0.02    # match the output block for responsive playback controls
CHUNK_GAP_S = 0.2     # silence before each chunk (natural rhythm); override per-file with -gMMM-
# A dictation app that dies cannot remove its file, so a file left untouched
# this long counts as removed
DICTATION_STALE_S = 2.0
# A dictation signal that never lapses must not hold speech forever
DICTATION_WAIT_MAX_S = 600.0
BUFFER_MAX = 8        # pieces of pre-rendered audio the worker may bank ahead
HISTORY_LIMIT = 50    # recent spoken entries published to desktop clients
history_limit = HISTORY_LIMIT
SPLIT_CHARS = int(os.environ.get("SUPER_SPEECH_SPLIT_CHARS", "250"))

SILENT = bool(os.environ.get("SUPER_SPEECH_SILENT"))

STATUS_VERSION = 23
STARTUP_TIMEOUT = 120.0

timeline = TimelineStorage(TIMELINE_PATHS, DEFAULT_VOICE)
playback_control = LivePlaybackControl(lambda: PAUSE.exists())
# Set while serving on a platform that can tell when other apps make sound
other_audio_monitor: OtherAudioMonitor | None = None
waiting_chime: WaitingChime | None = None
_playback_marker_executor: ThreadPoolExecutor | None = None
_control_server: EngineControlServer | None = None


class _WakeableQueue(queue.Queue):
    """A bounded queue whose blocking get wakes immediately on control events."""

    def __init__(self, maxsize: int = 0) -> None:
        super().__init__(maxsize)
        self._woken = False

    def wake(self) -> None:
        with self.not_empty:
            self._woken = True
            self.not_empty.notify_all()

    def get_or_wake(self, timeout: float):
        with self.not_empty:
            if not self._qsize() and not self._woken:
                self.not_empty.wait(timeout)
            self._woken = False
            if not self._qsize():
                raise queue.Empty
            item = self._get()
            self.not_full.notify()
            return item


class _AudioCache:
    """Bounded LRU cache of rendered piece audio for instant replay."""

    def __init__(self, max_bytes: int = 64 * 1024 * 1024) -> None:
        self._max_bytes = max_bytes
        self._total_bytes = 0
        self._entries: OrderedDict[tuple[str, str], tuple[object, int, int]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, voice: str, text: str) -> tuple[object, int] | None:
        key = (voice, text)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries.move_to_end(key)
            return entry[0], entry[1]

    def put(self, voice: str, text: str, audio: object, sample_rate: int) -> None:
        size = int(getattr(audio, "nbytes", 0))
        if size <= 0 or size > self._max_bytes:
            return
        key = (voice, text)
        with self._lock:
            existing = self._entries.pop(key, None)
            if existing is not None:
                self._total_bytes -= existing[2]
            while self._entries and self._total_bytes + size > self._max_bytes:
                _, evicted = self._entries.popitem(last=False)
                self._total_bytes -= evicted[2]
            self._entries[key] = (audio, sample_rate, size)
            self._total_bytes += size


_runtime_lock = threading.Lock()
_active_buf: _WakeableQueue | None = None
_active_play_wake: threading.Event | None = None
_active_state: "State | None" = None
_history_refresh_requested = False
_history_refresh_events: list[threading.Event] = []
_last_published_status: dict[str, object] | None = None
_last_published_status_path: Path | None = None
_last_pushed_event_key: tuple[object, ...] | None = None
_gap_wakeup = threading.Event()
_synth_wakeup = threading.Event()
_mutation_wait_lock = threading.Lock()
_mutation_wait_events: dict[str, threading.Event] = {}
_mutation_wait_results: dict[str, dict[str, object]] = {}
_last_prune_monotonic = 0.0
_REAL_SLEEP = time.sleep


def _wake_main_loop() -> None:
    with _runtime_lock:
        buf = _active_buf
        play_wake = _active_play_wake
    if buf is not None:
        buf.wake()
    if play_wake is not None:
        play_wake.set()
    _gap_wakeup.set()


def _wake_synth_worker() -> None:
    _synth_wakeup.set()


def _poke_running_engine() -> None:
    """Best-effort loopback nudge so a running engine wakes without waiting for poll."""
    try:
        endpoint = json.loads((BASE / "control.json").read_text(encoding="utf-8"))
        port = endpoint.get("port")
        token = endpoint.get("token")
        if not isinstance(port, int) or not isinstance(token, str):
            return
        import socket

        body = b'{"command":"wake"}'
        request = (
            f"POST /v1/control HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Authorization: Bearer {token}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii") + body
        with socket.create_connection(("127.0.0.1", port), timeout=0.2) as sock:
            sock.settimeout(0.2)
            sock.sendall(request)
            sock.recv(256)
    except Exception:
        return


def _flush_history_refresh(st: "State") -> None:
    global _history_refresh_requested
    with _runtime_lock:
        if not _history_refresh_requested:
            return
        _history_refresh_requested = False
        events = list(_history_refresh_events)
        _history_refresh_events.clear()
    try:
        publish_status(st, force=True)
    finally:
        for event in events:
            event.set()


def _persist_playback_command(command_token: object, paused: bool) -> None:
    try:
        if paused:
            publish_ordered_marker(PAUSE)
        else:
            resume()
    finally:
        playback_control.end_command(command_token)


def _report_playback_persistence(future: Future[None]) -> None:
    try:
        future.result()
    except Exception as error:
        log(f"could not persist live playback command: {error}")


def _schedule_playback_persistence(command_token: object, paused: bool) -> None:
    executor = _playback_marker_executor
    if executor is None:
        _persist_playback_command(command_token, paused)
        return
    try:
        future = executor.submit(
            _persist_playback_command,
            command_token,
            paused,
        )
    except RuntimeError:
        playback_control.end_command(command_token)
        raise
    future.add_done_callback(_report_playback_persistence)


class EngineInstanceLock(InterprocessFileLock):
    """Hold the process lock that makes the engine single-instance."""

    def __init__(self) -> None:
        super().__init__(INSTANCE_LOCK)


@contextmanager
def playback_command_lock(timeout: float = 10.0):
    """Serialize publication and acceptance of ordered playback commands."""
    lock = InterprocessFileLock(PLAYBACK_COMMAND_LOCK)
    deadline = time.monotonic() + timeout
    try:
        while not lock.acquire():
            if time.monotonic() >= deadline:
                raise RuntimeError("timed out waiting for the playback command lock")
            time.sleep(0.01)
        yield
    finally:
        lock.release()


def engine_is_running() -> bool:
    """Return whether another process currently owns the engine lock."""
    probe = EngineInstanceLock()
    if not probe.acquire():
        return True
    probe.release()
    return False


def process_exists(process_id: object) -> bool:
    if not isinstance(process_id, int) or process_id <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        open_process.restype = ctypes.c_void_p
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_int
        handle = open_process(0x1000, False, process_id)
        if not handle:
            return False
        close_handle(handle)
        return True
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def engine_command(*arguments: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, *arguments]
    return [sys.executable, str(Path(__file__).resolve()), *arguments]


def start_engine() -> None:
    """Start the same engine executable detached and wait for its process lock."""
    if engine_is_running():
        if wait_for_engine_status(timeout=STARTUP_TIMEOUT):
            return
        if engine_is_running():
            try:
                stored_status = json.loads(STATUS.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                stored_status = {}
            version = stored_status.get("version")
            status_pid = stored_status.get("engine_pid")
            if (
                version is not None
                and version != STATUS_VERSION
                and process_exists(status_pid)
            ):
                raise RuntimeError(
                    f"running engine uses unsupported protocol version {version}; "
                    "interrupt it and retry"
                )
            raise RuntimeError(
                f"engine lock is held but startup did not finish; inspect {LOG}"
            )
    if not MODEL_PATH.is_file() or not VOICES_PATH.is_file():
        raise RuntimeError(
            f"missing Kokoro models at {MODEL_DIR}; run 'super-speech-engine setup'"
        )

    BASE.mkdir(parents=True, exist_ok=True)
    # Wait until this child finishes startup cleanup so a new PLAY is not cleared as stale
    with LOG.open("a", encoding="utf-8") as engine_log:
        options: dict[str, object] = {
            "cwd": str(BASE),
            "stdin": subprocess.DEVNULL,
            "stdout": engine_log,
            "stderr": engine_log,
        }
        if os.name == "nt":
            options["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP
                | subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NO_WINDOW
            )
        else:
            options["start_new_session"] = True
        process = subprocess.Popen(engine_command("serve"), **options)

    if wait_for_engine_status(process.pid, process, timeout=STARTUP_TIMEOUT):
        return
    raise RuntimeError(f"engine failed to start; inspect {LOG}")


def wait_for_queue_acceptance(timeout: float = 15.0) -> bool:
    """Return whether a live engine consumed the new-work notification."""
    deadline = time.monotonic() + timeout
    last_error: RuntimeError | None = None
    sleep_s = 0.005
    while True:
        try:
            start_engine()
        except RuntimeError as error:
            last_error = error
        running = engine_is_running()
        if not CONTINUE.exists() and running:
            return True
        if time.monotonic() >= deadline:
            break
        time.sleep(sleep_s)
        sleep_s = min(0.05, sleep_s * 2)
    if last_error is not None:
        log(f"speech remains queued after engine startup failure: {last_error}")
    return False


def wait_for_engine_status(
    expected_pid: int | None = None,
    process: subprocess.Popen | None = None,
    *,
    timeout: float = 5.0,
) -> bool:
    """Wait until the lock owner finishes storage preparation."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        running = engine_is_running()
        if running:
            try:
                status = json.loads(STATUS.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                status = {}
            updated_at = status.get("updated_at")
            pid_matches = expected_pid is None or status.get("engine_pid") == expected_pid
            owner_is_live = expected_pid is not None or process_exists(
                status.get("engine_pid")
            )
            if (
                _snapshot_is_valid(status)
                and pid_matches
                and owner_is_live
                and isinstance(updated_at, (int, float))
                and storage_is_ready(status.get("engine_pid"))
            ):
                return True
        elif expected_pid is None and process is None:
            return False
        if process is not None and process.poll() is not None:
            if engine_is_running():
                expected_pid = None
                process = None
                continue
            break
        time.sleep(0.05)
    return False


def storage_is_ready(engine_pid: object) -> bool:
    if not isinstance(engine_pid, int) or engine_pid <= 0:
        return False
    try:
        payload = json.loads(STORAGE_READY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return payload == {"engine_pid": engine_pid}


def publish_startup_json(
    target: Path,
    payload: dict[str, object],
    label: str,
    timeout: float = 5.0,
) -> None:
    """Retry a startup JSON write for a few seconds after an OS error."""
    started = time.monotonic()
    first_error: OSError | None = None
    while True:
        temporary = target.with_name(
            f"{target.name}.{os.getpid()}.{time.time_ns()}.tmp"
        )
        try:
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            os.replace(temporary, target)
            if first_error is not None:
                log(
                    f"{label} publication recovered after "
                    f"{time.monotonic() - started:.1f} seconds"
                )
            return
        except OSError as error:
            if first_error is None:
                first_error = error
                log(f"{label} publication waiting: {type(error).__name__}: {error}")
            if time.monotonic() - started >= timeout:
                raise
            heartbeat(force=True)
            time.sleep(0.05)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def publish_storage_ready() -> None:
    publish_startup_json(
        STORAGE_READY,
        {"engine_pid": os.getpid()},
        "storage-ready marker",
    )


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def install_models(destination: Path = MODEL_DIR) -> None:
    """Download and verify Kokoro, then the other voices' models beside it."""
    install_verified_files(MODEL_RELEASE_ROOT, MODEL_ARTIFACTS, destination)
    install_alba_model(destination.parent / ALBA_DIRECTORY)
    install_verified_files(CHOTU_URL_ROOT, CHOTU_ARTIFACTS, destination.parent / CHOTU_DIRECTORY)
    install_verified_files(PHONON_URL_ROOT, PHONON_ARTIFACTS, destination.parent / PHONON_DIRECTORY)


def install_verified_files(url_root: str, artifacts: dict[str, str], destination: Path) -> None:
    """Download each named file once and keep it only if its SHA-256 matches."""
    import urllib.request

    destination.mkdir(parents=True, exist_ok=True)
    for name, expected_hash in artifacts.items():
        target = destination / name
        if target.is_file() and file_hash(target) == expected_hash:
            print(f"verified {target}")
            continue

        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(f"{target.suffix}.partial")
        partial.unlink(missing_ok=True)
        try:
            with urllib.request.urlopen(f"{url_root}/{name}", timeout=60) as response:
                with partial.open("wb") as output:
                    while block := response.read(1024 * 1024):
                        output.write(block)
            actual_hash = file_hash(partial)
            if actual_hash != expected_hash:
                raise RuntimeError(
                    f"hash mismatch for {name}: expected {expected_hash}, got {actual_hash}"
                )
            os.replace(partial, target)
        except Exception:
            partial.unlink(missing_ok=True)
            raise
        print(f"installed {target}")


def public_id_for_path(path: Path) -> str:
    return timeline.public_id(path)


def _speechicle_status_item(path: Path, text: str) -> dict[str, object]:
    speechicle_id = public_id_for_path(path)
    item: dict[str, object] = {
        "id": speechicle_id,
        "text": text,
        "voice": voice_from_name(path.name),
    }
    metadata = timeline.metadata(speechicle_id)
    if metadata.source is not None:
        item["source"] = metadata.source
    if metadata.inbox is not None:
        item["inbox"] = metadata.inbox
    return item


def queue_files_in_order() -> list[Path]:
    return timeline.queue_files()


def enqueue_text(
    text: str,
    voice: str,
    gap_ms: int | None = None,
    source: str | None = None,
    inbox: str | None = None,
) -> Path:
    """Atomically append one Speechicle to Queue."""
    text = text.strip()
    if not text:
        raise ValueError("speech text cannot be empty")
    if not VOICE_PATTERN.fullmatch(voice):
        raise ValueError(f"invalid speech voice: {voice}")
    require_available_voice(voice)
    if gap_ms is not None and not 0 <= gap_ms <= 1500:
        raise ValueError("gap must be between 0 and 1500 milliseconds")
    return timeline.reserve(
        voice,
        gap_ms,
        text,
        normalize_source_label(source),
        normalize_inbox_path(inbox),
    )


def _normalize_cli_voice(voice: str) -> str:
    # Shell commands copied from Markdown can retain escaped underscores
    return voice.replace(r"\_", "_")


def history_snapshot() -> tuple[int, list[dict[str, object]]]:
    return timeline.history_snapshot(history_limit)


def prepare_timeline_storage(instance_lock: EngineInstanceLock) -> None:
    recovered = timeline.prepare(instance_lock)
    if recovered is not None:
        log(f"recovered pending timeline {recovered} transaction")


def _archive_many(paths: list[Path]) -> bool:
    return timeline.archive_many(paths)


def archive(path: Path) -> bool:
    return _archive_many([path])


def archive_failed(path: Path) -> bool:
    try:
        timeline.archive_failed(path)
        return True
    except (OSError, RuntimeError) as error:
        log(f"archive_failed error {path.name}: {error}")
        return False


def log(msg: str, *, stderr: bool = False) -> None:
    now = time.time()
    line = f"{time.strftime('%H:%M:%S', time.localtime(now))}.{int((now % 1) * 1000):03d} {msg}\n"
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
    print(line, end="", file=sys.stderr if stderr else sys.stdout, flush=True)


_last_hb = 0.0


def heartbeat(force: bool = False) -> None:
    """Publish cheap liveness while the engine may be busy synthesizing."""
    global _last_hb
    now = time.time()
    if force or now - _last_hb >= 1.0:
        try:
            HEARTBEAT.touch()
        except Exception:
            pass
        _last_hb = now


def require_available_voice(voice: str) -> None:
    """Refuse a voice this machine cannot render, or one the loaded engine lacks."""
    if voice in UNAVAILABLE_VOICES:
        raise ValueError(UNAVAILABLE_VOICES[voice])
    # Empty outside the engine process, or when Kokoro's voices could not be listed
    if AVAILABLE_VOICES and voice not in AVAILABLE_VOICES:
        raise ValueError(f"unknown speech voice: {voice}")


def voice_from_name(name: str) -> str:
    try:
        voice = SpeechicleFilename.parse(name).voice
    except ValueError as error:
        raise RuntimeError(f"speech filename is not canonical: {name}") from error
    if AVAILABLE_VOICES and voice not in AVAILABLE_VOICES:
        log(f"unknown voice {voice!r} in {name}; falling back to {DEFAULT_VOICE}")
        return DEFAULT_VOICE
    return voice


def gap_from_name(name: str) -> float | None:
    """Return the canonical per-Speechicle gap in seconds, if present."""
    try:
        gap_ms = SpeechicleFilename.parse(name).gap_ms
    except ValueError as error:
        raise RuntimeError(f"speech filename is not canonical: {name}") from error
    return gap_ms / 1000.0 if gap_ms is not None else None


_SENT_RE = re.compile(r"(?<=[.!?…])\s+")


FIRST_PIECE_CHARS = 120  # first-piece target; one long sentence may exceed it


class SpeechPiece(NamedTuple):
    text: str
    start: int
    end: int


def split_text_pieces(text: str, target: int) -> list[SpeechPiece]:
    """Pack sentences while retaining each piece's range in the source text."""
    if target <= 0:
        return [SpeechPiece(text, 0, len(text))]

    sentences: list[SpeechPiece] = []
    cursor = 0
    for separator in [*_SENT_RE.finditer(text), None]:
        boundary = separator.start() if separator is not None else len(text)
        raw = text[cursor:boundary]
        leading = len(raw) - len(raw.lstrip())
        trailing = len(raw.rstrip())
        if trailing > leading:
            start = cursor + leading
            end = cursor + trailing
            sentences.append(SpeechPiece(text[start:end], start, end))
        cursor = separator.end() if separator is not None else len(text)
    if not sentences:
        return [SpeechPiece(text, 0, len(text))]

    pieces: list[SpeechPiece] = []
    current: list[SpeechPiece] = []
    current_length = 0
    for sentence in sentences:
        cap = min(FIRST_PIECE_CHARS, target) if not pieces else target
        joined_length = current_length + (1 if current else 0) + len(sentence.text)
        if current and joined_length > cap:
            pieces.append(
                SpeechPiece(
                    " ".join(item.text for item in current),
                    current[0].start,
                    current[-1].end,
                )
            )
            current = [sentence]
            current_length = len(sentence.text)
        else:
            current.append(sentence)
            current_length = joined_length
    pieces.append(
        SpeechPiece(
            " ".join(item.text for item in current),
            current[0].start,
            current[-1].end,
        )
    )
    return pieces


def split_text(text: str, target: int) -> list[str]:
    """Return the exact strings synthesized for each internal speech piece."""
    return [piece.text for piece in split_text_pieces(text, target)]


def consume(signal: Path) -> bool:
    if not signal.exists():
        return False
    try:
        signal.unlink()
    except OSError:
        pass
    return True


def consume_control(signal: Path) -> bool:
    """Consume a control only when it belongs to this engine process.

    Empty files remain valid for compatibility with older clients. New clients
    include the lock owner's PID so a delayed command cannot affect its successor.
    """
    try:
        payload = signal.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except OSError:
        return False
    if payload:
        try:
            target_pid = json.loads(payload).get("engine_pid")
        except (AttributeError, ValueError):
            target_pid = None
        if target_pid != os.getpid():
            signal.unlink(missing_ok=True)
            log(f"ignored stale {signal.name} for engine {target_pid}")
            return False
    signal.unlink(missing_ok=True)
    return True


@dataclass(frozen=True)
class OrderedMarker:
    sequence: int
    engine_pid: int | None


def _mutation_artifact_sequence(path: Path) -> int | None:
    parts = path.name.split(".")
    if (
        len(parts) != 4
        or parts[0] != MUTATION.stem
        or parts[-1] not in {"json", "claim"}
    ):
        raise ValueError("invalid mutation filename")
    order_token = parts[1]
    if order_token.isdigit():
        return None
    match = re.fullmatch(r"s(\d{20,})", order_token)
    if match is None or int(match.group(1)) <= 0:
        raise ValueError("invalid mutation command sequence in filename")
    return int(match.group(1))


def _read_marker_unlocked(signal: Path) -> OrderedMarker | None:
    for attempt in range(3):
        try:
            text = signal.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as error:
            if attempt < 2:
                time.sleep(0.01)
                continue
            raise RuntimeError(f"{signal.name} marker is unavailable") from error
        break
    if text == "":
        return OrderedMarker(0, None)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{signal.name} marker is invalid") from error
    if not isinstance(payload, dict):
        raise RuntimeError(f"{signal.name} marker is invalid")
    keys = set(payload)
    target_pid = payload.get("engine_pid")
    if "engine_pid" in payload and (
        not isinstance(target_pid, int)
        or isinstance(target_pid, bool)
        or target_pid <= 0
    ):
        raise RuntimeError(f"{signal.name} marker has an invalid engine PID")
    if keys == {"engine_pid"}:
        return OrderedMarker(0, target_pid)
    if keys not in ({"command_sequence"}, {"command_sequence", "engine_pid"}):
        raise RuntimeError(f"{signal.name} marker is invalid")
    sequence = payload.get("command_sequence")
    if (
        not isinstance(sequence, int)
        or isinstance(sequence, bool)
        or sequence <= 0
    ):
        raise RuntimeError(f"{signal.name} marker has an invalid command sequence")
    return OrderedMarker(sequence, target_pid)


def _recover_command_sequence_unlocked() -> int:
    recovered = 0
    for signal in (PAUSE, STOP, CONTINUE):
        marker = _read_marker_unlocked(signal)
        if marker is not None:
            recovered = max(recovered, marker.sequence)
    for pattern in (f"{MUTATION.stem}.*.json", f"{MUTATION.stem}.*.claim"):
        for artifact in BASE.glob(pattern):
            try:
                sequence = _mutation_artifact_sequence(artifact)
            except ValueError as error:
                raise RuntimeError(
                    "could not recover playback command sequence"
                ) from error
            if sequence is not None:
                recovered = max(recovered, sequence)
    return recovered


def _read_command_sequence_unlocked() -> int:
    try:
        payload = json.loads(PLAYBACK_COMMAND_SEQUENCE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _recover_command_sequence_unlocked()
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError("playback command sequence is unavailable") from error
    if (
        not isinstance(payload, dict)
        or payload.get("version") != 1
        or not isinstance(payload.get("last_sequence"), int)
        or isinstance(payload.get("last_sequence"), bool)
        or payload["last_sequence"] < 0
    ):
        raise RuntimeError("playback command sequence is invalid")
    return payload["last_sequence"]


def _replace_json_file(
    temporary: Path,
    target: Path,
    payload: dict[str, object],
    error_message: str,
) -> None:
    """Confirm a complete JSON replacement, allowing short-lived Windows reader locks."""
    last_error: OSError | None = None
    # Allow about five seconds for readers or scanners to release the destination
    for _ in range(250):
        try:
            os.replace(temporary, target)
            return
        except OSError as error:
            last_error = error
            try:
                stored = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
            else:
                if stored == payload:
                    return
            time.sleep(0.02)
    raise RuntimeError(error_message) from last_error


def _allocate_command_sequence_unlocked() -> int:
    sequence = _read_command_sequence_unlocked() + 1
    payload: dict[str, object] = {"version": 1, "last_sequence": sequence}
    temporary = PLAYBACK_COMMAND_SEQUENCE.with_name(
        f".{PLAYBACK_COMMAND_SEQUENCE.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        temporary.write_text(
            json.dumps(payload, separators=(",", ":")),
            encoding="utf-8",
        )
        _replace_json_file(
            temporary,
            PLAYBACK_COMMAND_SEQUENCE,
            payload,
            "could not advance playback command sequence",
        )
    finally:
        temporary.unlink(missing_ok=True)
    return sequence


def _ordered_marker_sequence_unlocked(signal: Path) -> int | None:
    marker = _read_marker_unlocked(signal)
    if marker is None:
        return None
    target_pid = marker.engine_pid
    if target_pid is not None and target_pid != os.getpid():
        signal.unlink(missing_ok=True)
        log(f"ignored stale {signal.name} for engine {target_pid}")
        return None
    return marker.sequence


def _publish_ordered_marker_unlocked(
    signal: Path,
    *,
    engine_pid: int | None = None,
) -> int:
    sequence = _allocate_command_sequence_unlocked()
    payload: dict[str, object] = {"command_sequence": sequence}
    if engine_pid is not None:
        payload["engine_pid"] = engine_pid
    temporary = signal.with_name(
        f".{signal.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        temporary.write_text(
            json.dumps(payload, separators=(",", ":")),
            encoding="utf-8",
        )
        _replace_json_file(
            temporary,
            signal,
            payload,
            f"could not publish {signal.name}",
        )
    finally:
        temporary.unlink(missing_ok=True)
    return sequence


def publish_ordered_marker(
    signal: Path,
    *,
    engine_pid: int | None = None,
) -> int:
    with playback_command_lock():
        return _publish_ordered_marker_unlocked(signal, engine_pid=engine_pid)


def remove_ordered_marker(signal: Path) -> int:
    """Publish an ordered removal, used by Resume."""
    with playback_command_lock():
        sequence = _allocate_command_sequence_unlocked()
        signal.unlink(missing_ok=True)
        return sequence


def mutation_result_path(request_id: str) -> Path:
    validate_request_id(request_id)
    return BASE / f"MUTATION_RESULT.{request_id}.json"


def _publish_mutation_unlocked(request: MutationRequest) -> None:
    sequence = _allocate_command_sequence_unlocked()
    request_path = MUTATION.with_name(
        f"{MUTATION.stem}.s{sequence:020d}.{request.request_id}.json"
    )
    temp_path = request_path.with_name(
        f"{request_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    payload = mutation_payload(request)
    payload["command_sequence"] = sequence
    try:
        temp_path.write_text(
            json.dumps(payload, separators=(",", ":")),
            encoding="utf-8",
        )
        _replace_json_file(
            temp_path,
            request_path,
            payload,
            "could not publish timeline mutation",
        )
    finally:
        temp_path.unlink(missing_ok=True)


def request_mutation(request: MutationRequest) -> str:
    """Publish one mutation to the engine's durable FIFO stream."""
    if not engine_is_running():
        raise RuntimeError("engine is not running")

    BASE.mkdir(parents=True, exist_ok=True)
    with playback_command_lock():
        _publish_mutation_unlocked(request)
    return request.request_id


def build_mutation_request(mutation_type: str, **fields: object) -> MutationRequest:
    payload = {
        "request_id": secrets.token_hex(12),
        "type": mutation_type,
        **fields,
    }
    return parse_durable_mutation(payload)


def claim_next_mutation_request() -> Path | None:
    """Claim the oldest pending mutation so later requests stay unclaimed."""
    prefix = f"{MUTATION.stem}."
    try:
        with os.scandir(BASE) as entries:
            pending = sorted(
                Path(entry.path)
                for entry in entries
                if entry.name.startswith(prefix) and entry.name.endswith(".json")
            )
    except OSError:
        return None
    for request in pending:
        claim = request.with_suffix(".claim")
        try:
            replace_path_with_confirmation(
                request,
                claim,
                f"mutation claim {request.name}",
                missing_source_is_rejection=True,
            )
        except FileNotFoundError:
            continue
        except OSError as error:
            log(f"could not claim mutation {request.name}: {error}")
            return None
        return claim
    return None


def read_mutation_claim(claimed: Path) -> MutationRequest:
    try:
        payload = json.loads(claimed.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"could not read mutation: {error}") from error
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid mutation JSON: {error}") from error
    request = parse_durable_mutation(payload)
    filename_sequence = _mutation_artifact_sequence(claimed)
    if filename_sequence != request.command_sequence:
        raise ValueError("mutation command sequence does not match its filename")
    return request


def request_id_from_claim_path(claimed: Path) -> str | None:
    parts = claimed.name.split(".")
    if len(parts) != 4 or parts[0] != MUTATION.stem or parts[-1] != "claim":
        return None
    try:
        return validate_request_id(parts[-2])
    except ValueError:
        return None


def _mutation_result_payload(
    request_id: str,
    outcome: str,
    snapshot: dict[str, object],
    *,
    result_id: str | None = None,
    error: str | None = None,
    snapshot_validated: bool = False,
) -> dict[str, object]:
    if outcome not in {"committed", "rejected", "unconfirmed"}:
        raise ValueError("invalid mutation outcome")
    if not snapshot_validated and not _snapshot_is_valid(snapshot):
        raise ValueError("invalid mutation snapshot")
    if outcome == "committed" and error is not None:
        raise ValueError("committed mutation cannot contain an error")
    if outcome != "committed" and not error:
        raise ValueError("non-committed mutation requires an error")
    if outcome != "committed" and result_id is not None:
        raise ValueError("non-committed mutation cannot contain a result ID")
    payload: dict[str, object] = {
        "outcome": outcome,
        "request_id": request_id,
        "snapshot": snapshot,
    }
    if result_id is not None:
        if not is_public_id(result_id):
            raise ValueError("invalid mutation result ID")
        payload["result_id"] = result_id
    if error is not None:
        payload["error"] = error
    return payload


def publish_mutation_result(
    request_id: str,
    outcome: str,
    snapshot: dict[str, object],
    *,
    result_id: str | None = None,
    error: str | None = None,
) -> bool:
    payload = _mutation_result_payload(
        request_id,
        outcome,
        snapshot,
        result_id=result_id,
        error=error,
        snapshot_validated=(snapshot is _last_published_status),
    )
    target = mutation_result_path(request_id)
    last_error: OSError | None = None
    for _ in range(5):
        temporary = target.with_name(
            f"{target.name}.{os.getpid()}.{time.time_ns()}.tmp"
        )
        try:
            temporary.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(temporary, target)
            with _mutation_wait_lock:
                wait_event = _mutation_wait_events.get(request_id)
                if wait_event is not None:
                    _mutation_wait_results[request_id] = payload
                    wait_event.set()
            return True
        except OSError as error:
            last_error = error
            time.sleep(0.02)
        finally:
            temporary.unlink(missing_ok=True)
    log(f"could not publish mutation result: {last_error}")
    return False


def retire_claim(claimed: Path, result_published: bool) -> None:
    """Remove a settled claim or retain it for restart recovery."""
    if result_published:
        try:
            claimed.unlink(missing_ok=True)
        except OSError as error:
            log(f"could not remove settled mutation {claimed.name}: {error}")
        return


def cancel_unclaimed_mutation(request_id: str) -> bool:
    """Cancel a request only while the engine has not claimed it."""
    for _ in range(5):
        for request in BASE.glob(f"{MUTATION.stem}.*.{request_id}.json"):
            cancelled = request.with_suffix(".cancel")
            try:
                replace_path_with_confirmation(
                    request,
                    cancelled,
                    f"mutation cancellation {request.name}",
                    missing_source_is_rejection=True,
                )
            except FileNotFoundError:
                continue
            except (OSError, MutationOutcomeUnconfirmed):
                continue
            cancelled.unlink(missing_ok=True)
            return True
        time.sleep(0.02)
    return False


def mutation_is_unclaimed(request_id: str) -> bool:
    return any(BASE.glob(f"{MUTATION.stem}.*.{request_id}.json"))


def mutation_is_claimed(request_id: str) -> bool:
    return any(BASE.glob(f"{MUTATION.stem}.*.{request_id}.claim"))


def wait_for_mutation_payload(
    request_id: str, timeout: float
) -> dict[str, object] | None:
    target = mutation_result_path(request_id)
    payload = wait_for_json_payload(target, time.monotonic() + timeout)
    if payload is not None:
        return payload
    grace_period = min(max(timeout, 0.1), 5.0)
    unclaimed_deadline = time.monotonic() + grace_period
    while mutation_is_unclaimed(request_id) and time.monotonic() < unclaimed_deadline:
        if cancel_unclaimed_mutation(request_id):
            return None
        time.sleep(0.05)
    settlement_deadline = time.monotonic() + grace_period
    while mutation_is_claimed(request_id) and time.monotonic() < settlement_deadline:
        if not engine_is_running():
            try:
                start_engine()
            except RuntimeError:
                break
        payload = wait_for_json_payload(target, time.monotonic() + 1.0)
        if payload is not None:
            return payload
    return wait_for_json_payload(target, time.monotonic() + 0.1)


def wait_for_json_payload(target: Path, deadline: float) -> dict[str, object] | None:
    """Read one atomic result, tolerating short Windows file locks."""
    sleep_s = 0.005
    while time.monotonic() < deadline:
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except OSError:
            time.sleep(sleep_s)
            sleep_s = min(0.05, sleep_s * 2)
            continue
        except json.JSONDecodeError as error:
            target.unlink(missing_ok=True)
            raise RuntimeError(f"invalid engine result: {error}") from error
        try:
            target.unlink(missing_ok=True)
        except OSError as error:
            log(
                f"could not remove result {target.name}: {error}",
                stderr=True,
            )
        if not isinstance(payload, dict):
            raise RuntimeError("invalid engine result: expected an object")
        return payload
    return None


def _source_label_is_valid(value: object) -> bool:
    try:
        return normalize_source_label(value) == value
    except ValueError:
        return False


def _status_item_is_valid(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    return (
        is_public_id(value.get("id"))
        and "filename" not in value
        and isinstance(value.get("text"), str)
        and isinstance(value.get("voice"), str)
        and _source_label_is_valid(value.get("source"))
        and stored_inbox_path_is_valid(value.get("inbox"))
    )


def _current_status_item_is_valid(value: object) -> bool:
    if not _status_item_is_valid(value):
        return False
    assert isinstance(value, dict)
    piece = value.get("piece")
    piece_count = value.get("piece_count")
    elapsed = value.get("elapsed_seconds")
    if (
        not isinstance(piece, int)
        or isinstance(piece, bool)
        or not isinstance(piece_count, int)
        or isinstance(piece_count, bool)
        or piece < 0
        or piece_count < 1
        or piece > piece_count
        or not isinstance(elapsed, (int, float))
        or isinstance(elapsed, bool)
    ):
        return False
    start = value.get("piece_start")
    end = value.get("piece_end")
    if piece == 0:
        return start is None and end is None
    return (
        isinstance(start, int)
        and not isinstance(start, bool)
        and isinstance(end, int)
        and not isinstance(end, bool)
        and 0 <= start < end <= len(value["text"])
    )


def _snapshot_is_valid(snapshot: object) -> bool:
    if not isinstance(snapshot, dict):
        return False
    current = snapshot.get("current")
    queue_items = snapshot.get("queue")
    history_items = snapshot.get("history")
    queue_count = snapshot.get("queue_count")
    history_count = snapshot.get("history_count")
    timeline_revision = snapshot.get("timeline_revision")
    updated_at = snapshot.get("updated_at")
    engine_pid = snapshot.get("engine_pid")
    state = snapshot.get("state")
    if not (
        snapshot.get("version") == STATUS_VERSION
        and state
        in {
            "idle",
            "holding",
            "loading",
            "paused",
            "playing",
            "setup_required",
            "stopped",
        }
        and isinstance(timeline_revision, int)
        and not isinstance(timeline_revision, bool)
        and timeline_revision >= 0
        and isinstance(updated_at, (int, float))
        and not isinstance(updated_at, bool)
        and (
            engine_pid is None
            or (isinstance(engine_pid, int) and not isinstance(engine_pid, bool))
        )
        and (current is None or _current_status_item_is_valid(current))
        and isinstance(queue_items, list)
        and all(_status_item_is_valid(item) for item in queue_items)
        and isinstance(queue_count, int)
        and not isinstance(queue_count, bool)
        and queue_count == len(queue_items)
        and isinstance(history_items, list)
        and all(_status_item_is_valid(item) for item in history_items)
        and isinstance(history_count, int)
        and not isinstance(history_count, bool)
        and history_count >= len(history_items)
        and (current is not None or not queue_items)
        and (state not in {"playing", "paused"} or current is not None)
        and (state not in {"idle", "holding"} or current is None)
        # Optional and only ever true, matching the app's check
        and (
            "waiting_for_quiet" not in snapshot
            or (snapshot["waiting_for_quiet"] is True and current is not None)
        )
    ):
        return False
    active_ids = {item["id"] for item in queue_items}
    if isinstance(current, dict):
        active_ids.add(current["id"])
    history_ids = {item["id"] for item in history_items}
    return (
        len(active_ids) == len(queue_items) + (1 if current is not None else 0)
        and len(history_ids) == len(history_items)
        and active_ids.isdisjoint(history_ids)
    )


def _status_payload(
    *,
    timeline_revision: int,
    state: str,
    updated_at: float,
    engine_pid: int | None,
    current: dict[str, object] | None,
    queue_items: list[dict[str, object]],
    history_count: int,
    history_items: list[dict[str, object]],
    waiting_for_quiet: bool = False,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "version": STATUS_VERSION,
        "timeline_revision": timeline_revision,
        "state": state,
        "updated_at": updated_at,
        "engine_pid": engine_pid,
        "current": current,
        "queue_count": len(queue_items),
        "queue": queue_items,
        "history_count": history_count,
        "history": history_items,
    }
    # Optional, so status readers that predate it still accept the snapshot
    if waiting_for_quiet:
        payload["waiting_for_quiet"] = True
    if not _snapshot_is_valid(payload):
        raise ValueError("invalid engine status payload")
    return payload


def wait_for_mutation_result(
    request_id: str, timeout: float = 60.0
) -> dict[str, object]:
    payload: dict[str, object] | None = None
    with _mutation_wait_lock:
        wait_event = _mutation_wait_events.get(request_id)
    if wait_event is not None:
        if wait_event.wait(timeout):
            with _mutation_wait_lock:
                payload = _mutation_wait_results.pop(request_id, None)
            if payload is not None:
                try:
                    mutation_result_path(request_id).unlink(missing_ok=True)
                except OSError as error:
                    log(
                        f"could not remove result {mutation_result_path(request_id).name}: {error}",
                        stderr=True,
                    )
    if payload is None:
        payload = wait_for_mutation_payload(request_id, timeout)
    if payload is None:
        if mutation_is_claimed(request_id) or mutation_is_unclaimed(request_id):
            raise MutationOutcomeUnconfirmed("mutation result was unconfirmed")
        raise RuntimeError("engine did not publish a mutation result")
    if payload.get("request_id") != request_id:
        raise RuntimeError("engine returned a result for another mutation")
    if payload.get("outcome") not in {"committed", "rejected", "unconfirmed"}:
        raise RuntimeError("engine returned an invalid mutation outcome")
    snapshot = payload.get("snapshot")
    if snapshot is not _last_published_status and not _snapshot_is_valid(snapshot):
        raise RuntimeError("engine returned an invalid mutation snapshot")
    result_id = payload.get("result_id")
    if result_id is not None and not is_public_id(result_id):
        raise RuntimeError("engine returned an invalid mutation result ID")
    error = payload.get("error")
    if error is not None and not isinstance(error, str):
        raise RuntimeError("engine returned an invalid mutation error")
    return payload


def execute_mutation_request(request: MutationRequest) -> dict[str, object]:
    """Submit one parsed desktop mutation and return its authoritative result."""
    previous_snapshot = _read_authoritative_status()
    in_process = _active_state is not None
    if in_process:
        with _mutation_wait_lock:
            _mutation_wait_events[request.request_id] = threading.Event()
    try:
        request_mutation(request)
        if in_process:
            _wake_main_loop()
        else:
            _poke_running_engine()
        return wait_for_mutation_result(request.request_id)
    except MutationOutcomeUnconfirmed as error:
        try:
            snapshot = _read_authoritative_status()
        except RuntimeError:
            snapshot = previous_snapshot
        return _mutation_result_payload(
            request.request_id,
            "unconfirmed",
            snapshot,
            error=str(error),
        )
    finally:
        if in_process:
            with _mutation_wait_lock:
                _mutation_wait_events.pop(request.request_id, None)
                _mutation_wait_results.pop(request.request_id, None)


def execute_mutation(payload: object) -> dict[str, object]:
    """Parse and submit one desktop mutation."""
    request = parse_cli_mutation(payload, secrets.token_hex(12))
    return execute_mutation_request(request)


RuntimePlaybackState = Literal["holding", "idle", "paused", "playing"]


def playback_state_for_boundary(
    has_current: bool, paused: bool
) -> RuntimePlaybackState:
    if has_current:
        return "paused" if paused else "playing"
    return "holding" if paused else "idle"


def playback_control_ack(
    paused: bool, audio_state: PlaybackState
) -> dict[str, object]:
    """Return a compact acknowledgement of the applied live audio state."""
    has_current = _read_authoritative_status().get("current") is not None
    return {
        "version": 1,
        "engine_pid": os.getpid(),
        "state": playback_state_for_boundary(has_current, paused),
        "updated_at": time.time(),
        "audio_state": audio_state,
    }


def execute_control_request(payload: dict[str, object]) -> object:
    """Apply one request received by the running engine control server."""
    global history_limit, _history_refresh_requested
    command = payload.get("command")
    if command == "version" and set(payload) == {"command"}:
        return ENGINE_VERSION
    if command == "wake" and set(payload) == {"command"}:
        _wake_main_loop()
        _wake_synth_worker()
        return {"ok": True}
    if command == "history" and set(payload) == {"command", "limit"}:
        limit = payload["limit"]
        if type(limit) is not int or not HISTORY_LIMIT <= limit <= 1_000_000:
            raise ValueError("invalid History limit")
        # Grow the engine's one History view, so polling and mutations retain loaded rows
        history_limit = max(history_limit, limit)
        refresh_event: threading.Event | None = None
        with _runtime_lock:
            if _active_state is not None:
                refresh_event = threading.Event()
                _history_refresh_requested = True
                _history_refresh_events.append(refresh_event)
        if refresh_event is not None:
            _wake_main_loop()
            refresh_event.wait(30.0)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            snapshot = _read_authoritative_status()
            if len(snapshot["history"]) >= min(limit, snapshot["history_count"]):
                return snapshot
            time.sleep(0.01)
        raise RuntimeError("History did not finish loading")
    if command in ("pause", "resume") and set(payload) == {"command"}:
        paused = command == "pause"
        command_token, audio_state = playback_control.begin_command(paused)
        _schedule_playback_persistence(command_token, paused)
        _wake_main_loop()
        return playback_control_ack(paused, audio_state)
    if command == "mutate" and set(payload) == {"command", "mutation"}:
        request = parse_cli_mutation(payload["mutation"], secrets.token_hex(12))
        if not isinstance(request, ClearMutation):
            return execute_mutation_request(request)
        playback_control.start_clearing(request.request_id)
        try:
            return execute_mutation_request(request)
        finally:
            playback_control.finish_clearing(
                request.request_id,
                hold_active=False,
            )
    raise ValueError("invalid engine control request")


def _read_authoritative_status(timeout: float = 1.0) -> dict[str, object]:
    """Read the latest complete status without consuming its shared file."""
    with _runtime_lock:
        if (
            _active_state is not None
            and _last_published_status is not None
            and _last_published_status_path == STATUS
        ):
            return _last_published_status
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            snapshot = json.loads(STATUS.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            time.sleep(0.05)
            continue
        if (
            _snapshot_is_valid(snapshot)
            and not _contains_private_status_field(snapshot)
        ):
            assert isinstance(snapshot, dict)
            return snapshot
        time.sleep(0.05)
    raise RuntimeError("engine status is unavailable")


def _maybe_prune_mutation_results() -> None:
    global _last_prune_monotonic
    now = time.monotonic()
    if now - _last_prune_monotonic < 30.0:
        return
    _last_prune_monotonic = now
    prune_mutation_results()


def prune_mutation_results(max_age: float = 300.0) -> None:
    cutoff = time.time() - max_age
    for result in BASE.glob("MUTATION_RESULT.*.json"):
        try:
            request_id = result.name.removeprefix("MUTATION_RESULT.").removesuffix(
                ".json"
            )
            if (
                result.stat().st_mtime < cutoff
                and not mutation_is_claimed(request_id)
                and not mutation_is_unclaimed(request_id)
            ):
                result.unlink()
        except FileNotFoundError:
            continue
        except OSError as error:
            log(f"could not prune mutation result {result.name}: {error}")


def warmup(kokoro) -> None:
    """Attempt a throwaway synthesis to pay the one-time
    first-inference cost up front, so the first Speechicle renders fast."""
    heartbeat(force=True)
    t0 = time.time()
    try:
        kokoro.create("Hi.", voice=DEFAULT_VOICE, speed=1.0, lang="en-us")
        log(f"warmup (discarded) synth={time.time()-t0:.1f}s")
    except Exception as e:
        log(f"warmup error: {e}")


@dataclass(frozen=True)
class ActivePiece:
    piece: int
    start: int
    end: int

    def __post_init__(self) -> None:
        if self.piece <= 0 or self.start < 0 or self.end <= self.start:
            raise ValueError("invalid active piece progress")


@dataclass(frozen=True)
class CurrentProjection:
    """Cached playback details for the Speechicle at the playback boundary.

    `active_piece` is empty until the first piece starts. It then keeps the most
    recent piece while the engine waits for the next one. `started_by_hand`
    remembers, for as long as this Speechicle is Current, that an explicit Play
    command started it. It then begins without a gap, and no piece of it waits
    for other apps to go quiet.
    """

    filename: str
    text: str
    piece_count: int = field(init=False)
    active_piece: ActivePiece | None = None
    started_by_hand: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "piece_count", _piece_count(self.text))
        if self.active_piece is None:
            return
        if self.active_piece.piece > self.piece_count:
            raise ValueError("active piece exceeds piece count")
        if self.active_piece.end > len(self.text):
            raise ValueError("active piece exceeds Current text")


class BufferedPiece(NamedTuple):
    """One synthesized piece waiting for the player.

    `claim_generation` identifies the synthesis attempt that made the piece.
    The engine records only the current generation for each Speechicle. Removing
    or replacing that record cancels older work, so the player drops pieces whose
    generation no longer matches.
    """

    path: Path
    audio: object
    sample_rate: int
    is_first_piece: bool
    is_last_piece: bool
    piece_number: int
    speechicle_text: str
    piece_start: int
    piece_end: int
    claim_generation: int


def _current_status_item(
    path: Path,
    projection: CurrentProjection,
    elapsed_seconds: float = 0.0,
) -> dict[str, object]:
    """Build Current status fields shared by live and stopped snapshots."""
    active_piece = projection.active_piece
    item = _speechicle_status_item(path, projection.text)
    item.update({
        "piece": active_piece.piece if active_piece is not None else 0,
        "piece_count": projection.piece_count,
        "piece_start": active_piece.start if active_piece is not None else None,
        "piece_end": active_piece.end if active_piece is not None else None,
        "elapsed_seconds": elapsed_seconds,
    })
    return item


class State:
    """Shared coordination between the main (consumer) and worker (producer)."""

    def __init__(
        self,
        timeline_revision: int = 0,
        timeline_fingerprint: str | None = None,
        *,
        audio_cache: _AudioCache | None = None,
        needs_warmup: bool = False,
    ) -> None:
        self.lock = threading.RLock()
        # Filename to generation for work being synthesized, buffered, or played
        self.claims: dict[str, int] = {}
        self.next_claim_generation = 0
        # Active playback-boundary item, including synthesis and inter-item gaps
        self.current_projection: CurrentProjection | None = None
        self.read_failures: dict[str, float] = {}
        self.stop = threading.Event()    # tell the worker to exit
        self.saw_stop = False            # graceful Stop; a newer accepted command may cancel it
        self.waiting_for_quiet = False   # Current is held for dictation or other apps
        self.timeline_revision = timeline_revision
        self.timeline_fingerprint = timeline_fingerprint
        self.audio_cache = audio_cache
        self.needs_warmup = needs_warmup


def _piece_count(text: str) -> int:
    return len(split_text(text, SPLIT_CHARS))


def replace_current_projection(
    st: State,
    filename: str,
    text: str,
    *,
    started_by_hand: bool = False,
) -> None:
    """Replace Current after an authoritative timeline transition."""
    with st.lock:
        st.current_projection = CurrentProjection(
            filename,
            text,
            started_by_hand=started_by_hand,
        )


def start_current_playback(
    st: State,
    filename: str,
    text: str,
) -> bool:
    """Refresh Current for its first buffered piece without replacing another row."""
    with st.lock:
        if st.current_projection is not None and st.current_projection.filename != filename:
            return False
        st.current_projection = CurrentProjection(
            filename,
            text,
            started_by_hand=(
                st.current_projection.started_by_hand if st.current_projection is not None else False
            ),
        )
        return True


def update_current_piece(
    st: State,
    expected_filename: str,
    piece: int,
    piece_start: int,
    piece_end: int,
) -> bool:
    """Advance progress only while the buffered piece still owns Current."""
    with st.lock:
        current = st.current_projection
        if current is None or current.filename != expected_filename:
            return False
        st.current_projection = replace(
            current,
            active_piece=ActivePiece(piece, piece_start, piece_end),
        )
        return True


def was_started_by_hand(st: State, filename: str | None) -> bool:
    """Whether this Speechicle is Current because of an explicit Play command."""
    with st.lock:
        current = st.current_projection
        return (
            current is not None
            and current.filename == filename
            and current.started_by_hand
        )


def clear_current_playback(st: State, expected_filename: str | None) -> bool:
    """Clear Current only if it still matches the observed filename."""
    with st.lock:
        current_filename = st.current_projection.filename if st.current_projection is not None else None
        if current_filename != expected_filename:
            return False
        st.current_projection = None
        return True


def _command_allowed_by_graceful_stop_unlocked(
    command_sequence: int | None,
    st: State,
) -> bool:
    """Return whether no graceful Stop is newer than this command."""
    stop_sequence = _ordered_marker_sequence_unlocked(STOP)
    if stop_sequence is None:
        return not st.saw_stop
    return command_sequence is not None and stop_sequence < command_sequence


def command_allowed_by_graceful_stop(
    command_sequence: int | None,
    st: State,
) -> bool:
    if not st.saw_stop and not STOP.exists():
        return True
    with playback_command_lock():
        return _command_allowed_by_graceful_stop_unlocked(command_sequence, st)


def _remove_marker_before_unlocked(
    signal: Path,
    command_sequence: int | None,
) -> bool:
    marker_sequence = _ordered_marker_sequence_unlocked(signal)
    if (
        marker_sequence is None
        or command_sequence is None
        or marker_sequence >= command_sequence
    ):
        return False
    signal.unlink(missing_ok=True)
    return True


def finalize_accepted_command(
    command_sequence: int | None,
    st: State,
    *,
    resume: bool = False,
) -> None:
    """Remove only markers older than one successfully committed command."""
    if not STOP.exists() and (not resume or not PAUSE.exists()):
        return
    try:
        with playback_command_lock():
            if _remove_marker_before_unlocked(STOP, command_sequence):
                st.saw_stop = False
            if resume:
                _remove_marker_before_unlocked(PAUSE, command_sequence)
    except (OSError, RuntimeError) as error:
        raise MutationOutcomeUnconfirmed(
            "mutation committed but playback marker cleanup failed"
        ) from error


def ordered_marker_requested(signal: Path) -> bool:
    if not signal.exists():
        return False
    with playback_command_lock():
        return _ordered_marker_sequence_unlocked(signal) is not None


def consume_ordered_marker(signal: Path) -> bool:
    if not signal.exists():
        return False
    with playback_command_lock():
        if _ordered_marker_sequence_unlocked(signal) is None:
            return False
        signal.unlink(missing_ok=True)
        return True


def consume_continue(st: State) -> bool:
    """Consume new-work notice and cancel only an older graceful Stop."""
    if not CONTINUE.exists():
        return False
    with playback_command_lock():
        sequence = _ordered_marker_sequence_unlocked(CONTINUE)
        if sequence is None:
            return False
        accepted = _command_allowed_by_graceful_stop_unlocked(sequence, st)
        if accepted and _remove_marker_before_unlocked(STOP, sequence):
            st.saw_stop = False
        CONTINUE.unlink(missing_ok=True)
        return accepted


_last_status_write_monotonic = 0.0
_last_status_updated_at = 0.0
_status_failure_started: float | None = None


def _fingerprint_row(item: dict[str, object]) -> dict[str, object]:
    return {key: item.get(key) for key in ("id", "voice", "source", "inbox")}


def timeline_fingerprint(
    current: dict[str, object] | None,
    queue_items: list[dict[str, object]],
    history_count: int,
    history_items: list[dict[str, object]],
) -> str:
    """Hash the ordered row metadata and History count shown to the user."""
    ordered_rows = {
        "current": _fingerprint_row(current) if current is not None else None,
        "queue": [_fingerprint_row(item) for item in queue_items],
        "history_count": history_count,
        "history": [_fingerprint_row(item) for item in history_items],
    }
    encoded = json.dumps(ordered_rows, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _advance_timeline_revision(st: State, fingerprint: str) -> int:
    """Update the one revision counter owned by status publication."""
    with st.lock:
        if st.timeline_fingerprint != fingerprint:
            if st.timeline_fingerprint is not None:
                st.timeline_revision += 1
            st.timeline_fingerprint = fingerprint
        return st.timeline_revision


def fingerprint_from_status(status: object) -> str | None:
    """Rebuild the persisted fingerprint from one valid status snapshot."""
    if not _snapshot_is_valid(status):
        return None
    assert isinstance(status, dict)
    return timeline_fingerprint(
        status["current"],
        status["queue"],
        status["history_count"],
        status["history"],
    )


def load_timeline_revision_seed() -> tuple[int, str | None]:
    """Load the last valid revision before the engine replaces its status file."""
    try:
        stored_status = json.loads(STATUS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0, None
    fingerprint = fingerprint_from_status(stored_status)
    if fingerprint is None:
        return 0, None
    assert isinstance(stored_status, dict)
    return stored_status["timeline_revision"], fingerprint


def publish_startup_status(timeline_revision: int) -> dict[str, object]:
    """Publish liveness before storage preparation reads the timeline."""
    previous: dict[str, object] | None = None
    try:
        candidate = json.loads(STATUS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    else:
        if (
            fingerprint_from_status(candidate) is not None
            and not _contains_private_status_field(candidate)
        ):
            assert isinstance(candidate, dict)
            previous = candidate

    payload = _status_payload(
        timeline_revision=timeline_revision,
        state="loading",
        updated_at=time.time(),
        engine_pid=os.getpid(),
        current=(
            previous.get("current") if previous is not None else None
        ),
        queue_items=(
            previous.get("queue", []) if previous is not None else []
        ),
        history_count=(
            previous.get("history_count", 0) if previous is not None else 0
        ),
        history_items=(
            previous.get("history", []) if previous is not None else []
        ),
    )
    publish_startup_json(STATUS, payload, "startup status")
    heartbeat(force=True)
    return payload


LifecycleState = Literal["loading", "setup_required", "stopped"]


def publish_status(
    st: State,
    *,
    lifecycle_state: LifecycleState | None = None,
    playback: PauseableAudio | None = None,
    sample_rate: int | None = None,
    force: bool = False,
) -> dict[str, object] | None:
    """Publish an atomic runtime snapshot for the desktop controller."""
    global _last_status_write_monotonic, _last_status_updated_at
    global _status_failure_started
    monotonic_now = time.monotonic()
    if not force and monotonic_now - _last_status_write_monotonic < 0.25:
        return None
    updated_at = max(
        time.time(),
        math.nextafter(_last_status_updated_at, math.inf),
    )

    with st.lock:
        try:
            ordered_queue = queue_files_in_order()
        except RuntimeError as error:
            log(str(error))
            return None
        current_path = ordered_queue[0] if ordered_queue else None
        if not st.stop.is_set():
            if current_path is None:
                st.current_projection = None
            elif (
                st.current_projection is None
                or st.current_projection.filename != current_path.name
            ):
                try:
                    text = timeline.read_speech_text(current_path)
                except OSError:
                    text = ""
                st.current_projection = CurrentProjection(current_path.name, text)
        current_projection = st.current_projection
    queue_files = ordered_queue[1:]
    queue_items = []
    for path in queue_files:
        try:
            text = timeline.read_speech_text(path)
        except OSError:
            text = ""
        queue_items.append(_speechicle_status_item(path, text))

    current = None
    if current_path is not None:
        is_playing_path = (
            current_projection is not None
            and current_path.name == current_projection.filename
        )
        if not is_playing_path:
            try:
                current_text = timeline.read_speech_text(current_path)
            except OSError:
                current_text = ""
            status_projection = CurrentProjection(
                current_path.name,
                current_text,
            )
        else:
            status_projection = current_projection
        current = _current_status_item(
            current_path,
            status_projection,
            (
                playback.position / sample_rate
                if is_playing_path and playback is not None and sample_rate
                else 0.0
            ),
        )

    has_current = current is not None
    if lifecycle_state is None:
        pause_requested = playback_control.user_paused()
        state = playback_state_for_boundary(has_current, pause_requested)
    else:
        state = lifecycle_state
    try:
        history_count, history_items = history_snapshot()
    except RuntimeError as error:
        log(str(error))
        return None
    fingerprint = timeline_fingerprint(
        current,
        queue_items,
        history_count,
        history_items,
    )
    timeline_revision = _advance_timeline_revision(st, fingerprint)

    payload = _status_payload(
        timeline_revision=timeline_revision,
        state=state,
        updated_at=updated_at,
        engine_pid=os.getpid(),
        current=current,
        queue_items=queue_items,
        history_count=history_count,
        history_items=history_items,
        waiting_for_quiet=st.waiting_for_quiet and current is not None,
    )
    temp_path = STATUS.with_name(
        f"{STATUS.name}.{os.getpid()}.{time.time_ns()}.tmp"
    )
    payload_json = json.dumps(payload, ensure_ascii=False)
    try:
        temp_path.write_text(payload_json, encoding="utf-8")
        _replace_json_file(temp_path, STATUS, payload, "could not publish engine status")
        STATUS_FAILURE.unlink(missing_ok=True)
        _last_status_write_monotonic = monotonic_now
        _last_status_updated_at = updated_at
        with _runtime_lock:
            global _last_published_status, _last_published_status_path, _last_pushed_event_key
            _last_published_status = payload
            _last_published_status_path = STATUS
            current_item = payload.get("current")
            event_key = (
                payload.get("timeline_revision"),
                payload.get("state"),
                payload.get("waiting_for_quiet"),
                payload.get("queue_count"),
                payload.get("history_count"),
                len(payload.get("history", [])) if isinstance(payload.get("history"), list) else 0,
                current_item.get("id") if isinstance(current_item, dict) else None,
                current_item.get("piece") if isinstance(current_item, dict) else None,
                current_item.get("piece_start") if isinstance(current_item, dict) else None,
                current_item.get("piece_end") if isinstance(current_item, dict) else None,
            )
            should_push = event_key != _last_pushed_event_key
            if should_push:
                _last_pushed_event_key = event_key
        if _control_server is not None and should_push:
            _control_server.publish_event(payload_json)
        if _status_failure_started is not None:
            log(
                "status publication recovered after "
                f"{monotonic_now - _status_failure_started:.1f} seconds"
            )
        _status_failure_started = None
        return payload
    except (OSError, RuntimeError) as error:
        if _status_failure_started is None:
            _status_failure_started = monotonic_now
            log(f"status publication failed: {type(error).__name__}: {error}")
        if time.monotonic() - _status_failure_started >= 5.0:
            try:
                STATUS_FAILURE.touch()
            except OSError as marker_error:
                log(f"could not publish status failure marker: {marker_error}")
            st.stop.set()
            log("stopping after status publication failed for 5 seconds")
        try:
            temp_path.unlink()
        except OSError:
            pass
    return None


def _discard_buffer(buf: "queue.Queue[BufferedPiece]") -> int:
    discarded = 0
    while True:
        try:
            buf.get_nowait()
            discarded += 1
        except queue.Empty:
            return discarded


def _reset_waiting_buffer(
    buf: "queue.Queue[BufferedPiece]",
    st: State,
    current_name: str,
) -> int:
    """Drop rendered Waiting audio while preserving captured Current pieces."""
    with st.lock:
        current_generation = st.claims.get(current_name)
        kept: list[BufferedPiece] = []
        discarded = 0
        while True:
            try:
                entry = buf.get_nowait()
            except queue.Empty:
                break
            if entry.path.name == current_name:
                kept.append(entry)
            else:
                discarded += 1
        for entry in kept:
            buf.put_nowait(entry)
        st.claims = (
            {current_name: current_generation}
            if current_generation is not None
            else {}
        )
        return discarded


def apply_play_mutation(
    buf: "queue.Queue[BufferedPiece]",
    st: State,
    request: PlayMutation,
) -> Literal["select"] | None:
    """Select one ID while excluding worker claims from the transaction."""
    with st.lock:
        chunk_id = request.id
        requested_voice = request.voice
        if requested_voice is not None:
            require_available_voice(requested_voice)
        try:
            selection = timeline.select(chunk_id, requested_voice, request.restart)
        except MutationOutcomeUnconfirmed:
            raise
        except (OSError, RuntimeError) as error:
            raise RuntimeError(f"could not select {chunk_id}") from error
        if not selection.restart_playback:
            log(f"PLAY current {chunk_id}; accepted")
            return None
        target = selection.target

        try:
            selected_text = target.read_text(encoding="utf-8").strip()
        except OSError:
            selected_text = ""
        if not target.exists():
            raise MutationOutcomeUnconfirmed("play command result was unconfirmed")
        discarded = _discard_buffer(buf)
        st.claims.clear()
        replace_current_projection(
            st,
            target.name,
            selected_text,
            started_by_hand=True,
        )
        st.saw_stop = False
        if public_id_for_path(target) != chunk_id:
            raise MutationOutcomeUnconfirmed("play changed the stable Speechicle ID")
        if selection.origin != "history":
            log(
                f"PLAY selected {target.name}; archived {selection.moved_count} older Speechicle(s); "
                f"discarded {discarded} banked piece(s)"
            )
        else:
            log(
                f"PLAY History {chunk_id} as {target.name}; "
                f"promoted {selection.moved_count} item(s); "
                f"discarded {discarded} banked piece(s)"
            )
        return "select"


def apply_enqueue_mutation(request: EnqueueMutation) -> Path:
    """Append text through the same Queue path used by the public CLI."""
    return enqueue_text(
        request.text,
        request.voice,
        source=request.source,
        inbox=request.inbox,
    )


def do_clear(buf: "queue.Queue[BufferedPiece]", st: State) -> bool:
    """Stop and archive Current plus every Waiting row as one transaction."""
    with st.lock:
        if st.stop.is_set():
            return False
        discarded = _discard_buffer(buf)
        try:
            ordered = queue_files_in_order()
        except RuntimeError as error:
            st.claims.clear()
            st.stop.set()
            log(f"clear stopped because the saved queue order is unavailable: {error}")
            return False
        try:
            archived = _archive_many(ordered)
        except MutationOutcomeUnconfirmed as error:
            st.claims.clear()
            st.stop.set()
            log(f"clear result is unconfirmed; stopping: {error}")
            return False
        except (OSError, RuntimeError) as error:
            st.claims.clear()
            st.stop.set()
            log(f"clear could not recover the timeline; stopping: {error}")
            return False
        if not archived:
            st.claims.clear()
            st.stop.set()
            log("clear could not archive the timeline; stopping")
            return False
        st.claims.clear()
        current_name = st.current_projection.filename if st.current_projection is not None else None
        clear_current_playback(st, current_name)
    log(f"clear; archived {len(ordered)} row(s), dropped {discarded} piece(s)")
    return True


def apply_delete_mutation(request: DeleteMutation) -> None:
    """Delete one History row without disturbing the active queue."""
    history_item = timeline.delete_history(request.id)
    if history_item is None:
        log(f"QUEUE delete {request.id}; already absent")
        return
    log(f"QUEUE delete {history_item.name}")


def apply_history_move_mutation(request: MoveMutation) -> None:
    """Move one History row within the saved visible order."""
    source = timeline.reorder_history(request.id, request.before_id, history_limit)
    log(
        f"QUEUE move History {source.name} before "
        f"{request.before_id or 'visible end'}"
    )


def _finish_waiting_mutation(
    buf: "queue.Queue[BufferedPiece]",
    st: State,
    current_name: str,
) -> int:
    try:
        return _reset_waiting_buffer(buf, st, current_name)
    except (OSError, RuntimeError) as error:
        raise MutationOutcomeUnconfirmed(
            "Waiting mutation committed but its audio buffer reset was unconfirmed"
        ) from error


def apply_archive_mutation(
    buf: "queue.Queue[BufferedPiece]",
    st: State,
    request: ArchiveMutation,
) -> Literal["select"] | None:
    """Move a Waiting row or Current held for quiet to History."""
    ordered, source = timeline.waiting_source(
        request.id, include_current=st.waiting_for_quiet
    )
    current_name = ordered[0].name
    if not archive(source):
        raise RuntimeError(f"could not archive Waiting Speechicle: {request.id}")
    if source == ordered[0]:
        invalidate_claim(st, current_name)
        clear_current_playback(st, current_name)
        return "select"
    discarded = _finish_waiting_mutation(buf, st, current_name)
    log(f"QUEUE archive {source.name}; discarded {discarded} banked piece(s)")
    return None


def apply_waiting_move_mutation(
    buf: "queue.Queue[BufferedPiece]",
    st: State,
    request: MoveMutation,
) -> bool:
    """Move one Waiting row without changing Current."""
    current_path, source = timeline.reorder_waiting(request.id, request.before_id)
    if request.before_id == request.id:
        return False
    discarded = _finish_waiting_mutation(buf, st, current_path.name)
    log(
        f"QUEUE move {source.name} before {request.before_id or 'end'}; "
        f"discarded {discarded} banked piece(s)"
    )
    return True


def _publish_mutation_outcome(
    claimed: Path,
    st: State,
    request_id: str,
    outcome: str,
    *,
    result_id: str | None = None,
    error: str | None = None,
    lifecycle_state: LifecycleState | None = None,
) -> bool:
    """Publish the authoritative status before its matching mutation result."""
    if lifecycle_state is None and outcome == "unconfirmed" and st.stop.is_set():
        lifecycle_state = "stopped"
    snapshot = publish_status(
        st,
        lifecycle_state=lifecycle_state,
        force=True,
    )
    if snapshot is None:
        st.stop.set()
        log(f"could not publish status before mutation result {request_id}")
        return False
    published = publish_mutation_result(
        request_id,
        outcome,
        snapshot,
        result_id=result_id,
        error=error,
    )
    retire_claim(claimed, published)
    if not published:
        st.stop.set()
    return published


MutationEffect = Literal["queue_changed", "select", "clear"]


def process_mutation_requests(
    buf: "queue.Queue[BufferedPiece]",
    st: State,
    held_chunk_name: str | None = None,
) -> MutationEffect | None:
    """Apply claimable mutations in order and return their playback effect.

    Replacing Current returns `select`; Clear returns `clear`. The
    later of those commands replaces the earlier result. With neither, a Queue
    change returns `queue_changed`; no relevant change returns `None`.
    """
    _maybe_prune_mutation_results()
    effect: MutationEffect | None = None
    while not st.stop.is_set():
        try:
            claimed = claim_next_mutation_request()
        except MutationOutcomeUnconfirmed as error:
            st.stop.set()
            log(f"mutation claim outcome is unconfirmed: {error}")
            break
        if claimed is None:
            break
        request_id = request_id_from_claim_path(claimed)
        try:
            request = read_mutation_claim(claimed)
        except ValueError as error:
            log(f"invalid mutation request: {error}")
            if request_id is None:
                claimed.unlink(missing_ok=True)
                continue
            _publish_mutation_outcome(
                claimed,
                st,
                request_id,
                "rejected",
                error=str(error),
            )
            continue
        if request_id is None:
            log(f"invalid mutation filename: {claimed.name}")
            claimed.unlink(missing_ok=True)
            continue
        if request.request_id != request_id:
            _publish_mutation_outcome(
                claimed,
                st,
                request_id,
                "rejected",
                error="request ID does not match its mutation filename",
            )
            continue
        if not command_allowed_by_graceful_stop(request.command_sequence, st):
            _publish_mutation_outcome(
                claimed,
                st,
                request.request_id,
                "rejected",
                error="engine stopped before mutation was applied",
            )
            continue

        mutation_subject = (
            request.request_id
            if isinstance(request, (ClearMutation, EnqueueMutation))
            else request.id
        )
        result_id: str | None = None
        try:
            if isinstance(request, EnqueueMutation):
                queued = apply_enqueue_mutation(request)
                result_id = public_id_for_path(queued)
                effect = effect or "queue_changed"
            elif isinstance(request, PlayMutation):
                play_effect = apply_play_mutation(buf, st, request)
                effect = play_effect or effect
                result_id = request.id
            elif isinstance(request, ClearMutation):
                clear_committed = False
                playback_control.start_clearing(request.request_id)
                try:
                    if not do_clear(buf, st):
                        raise MutationOutcomeUnconfirmed(
                            "clear result was unconfirmed"
                        )
                    clear_committed = True
                finally:
                    playback_control.finish_clearing(
                        request.request_id,
                        hold_active=clear_committed
                    )
                effect = "clear"
            elif isinstance(request, MoveMutation):
                if request.section == "history":
                    apply_history_move_mutation(request)
                else:
                    queue_changed = apply_waiting_move_mutation(buf, st, request)
                    if queue_changed:
                        effect = effect or "queue_changed"
            elif isinstance(request, ArchiveMutation):
                archive_effect = apply_archive_mutation(buf, st, request)
                effect = archive_effect or effect or "queue_changed"
            elif isinstance(request, DeleteMutation):
                apply_delete_mutation(request)
            else:
                assert_never(request)
            if effect in {"select", "clear"}:
                st.waiting_for_quiet = False
            finalize_accepted_command(
                request.command_sequence,
                st,
                resume=isinstance(request, (PlayMutation, ClearMutation)),
            )
        except MutationOutcomeUnconfirmed as error:
            st.stop.set()
            log(
                f"MUTATION {request.type} outcome is unconfirmed for "
                f"{mutation_subject}: {error}"
            )
            _publish_mutation_outcome(
                claimed,
                st,
                request.request_id,
                "unconfirmed",
                error=str(error),
            )
            break
        except (OSError, RuntimeError, ValueError) as error:
            log(f"MUTATION {request.type} rejected for {mutation_subject}: {error}")
            _publish_mutation_outcome(
                claimed,
                st,
                request.request_id,
                "rejected",
                error=str(error),
            )
        else:
            if not _publish_mutation_outcome(
                claimed,
                st,
                request.request_id,
                "committed",
                result_id=result_id,
            ):
                break
    if effect in {"select", "clear"} and held_chunk_name is not None:
        invalidate_claim(st, held_chunk_name)
    if effect in {"select", "queue_changed"}:
        _wake_synth_worker()
    return effect


def reject_pending_requests(reason: str, st: State) -> None:
    """Give every published mutation a terminal result before the engine exits."""
    while not st.stop.is_set():
        try:
            claimed = claim_next_mutation_request()
        except MutationOutcomeUnconfirmed as error:
            st.stop.set()
            log(f"mutation claim outcome is unconfirmed: {error}")
            return
        if claimed is None:
            return
        request_id = request_id_from_claim_path(claimed)
        if request_id is None:
            claimed.unlink(missing_ok=True)
            continue
        try:
            request = read_mutation_claim(claimed)
        except ValueError as error:
            rejection = str(error)
        else:
            rejection = (
                reason
                if request.request_id == request_id
                else "request ID does not match its mutation filename"
            )
        if not _publish_mutation_outcome(
            claimed,
            st,
            request_id,
            "rejected",
            error=rejection,
            lifecycle_state="stopped",
        ):
            return


def _claimed(st: State, name: str, generation: int | None = None) -> bool:
    with st.lock:
        return (
            name in st.claims
            and (generation is None or st.claims[name] == generation)
        )


def invalidate_claim(st: State, name: str) -> None:
    """Make every buffered or in-flight piece from the current claim stale."""
    with st.lock:
        st.claims.pop(name, None)


def buffered_piece_is_stale(st: State, name: str, generation: int) -> bool:
    return not _claimed(st, name, generation)


def release_preplay_chunk(st: State, name: str, generation: int) -> None:
    """Release one exact worker claim before its first audio piece."""
    with st.lock:
        if st.claims.get(name) != generation:
            return
        st.claims.pop(name)
        clear_current_playback(st, name)


def _record_claim(st: State, path: Path) -> tuple[Path, int]:
    st.next_claim_generation += 1
    generation = st.next_claim_generation
    st.claims[path.name] = generation
    return path, generation


def claim_next_queued_chunk_with_generation(st: State) -> tuple[Path, int] | None:
    with st.lock:
        try:
            candidates = queue_files_in_order()
        except RuntimeError as error:
            log(str(error))
            return None
        if st.saw_stop:
            current_path = candidates[0] if candidates else None
            if current_path is not None and current_path.name not in st.claims:
                return _record_claim(st, current_path)
            return None
        for path in candidates:
            if path.name in st.claims:
                continue
            return _record_claim(st, path)
    return None


def synth_worker(kokoro, buf: "queue.Queue[BufferedPiece]", st: State) -> None:
    """Synthesize claimed Speechicles into a bounded queue of playback pieces."""
    while not st.stop.is_set():
        if consume(WARMUP):
            warmup(kokoro)
            st.needs_warmup = False
        claim = claim_next_queued_chunk_with_generation(st)
        if claim is None:
            if st.needs_warmup:
                inner = getattr(kokoro, "kokoro", None)
                if isinstance(inner, _LazyKokoro) and not inner.is_ready():
                    heartbeat()
                    _synth_wakeup.wait(0.05)
                    _synth_wakeup.clear()
                    continue
                st.needs_warmup = False
                warmup(kokoro)
                continue
            heartbeat()
            _synth_wakeup.wait(POLL_INTERVAL)
            _synth_wakeup.clear()
            continue
        st.needs_warmup = False
        nxt, generation = claim
        try:
            text = nxt.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as error:
            log(f"read error {nxt.name}: {error}")
            with st.lock:
                if st.claims.get(nxt.name) != generation:
                    continue
                st.claims.pop(nxt.name)
                started = st.read_failures.setdefault(nxt.name, time.monotonic())
                deadline = 0.5 if st.saw_stop else 5.0
                if time.monotonic() - started >= deadline:
                    clear_current_playback(st, nxt.name)
                    st.stop.set()
                    log(f"stopping after a persistent read failure for {nxt.name}")
            time.sleep(0.05)
            continue
        with st.lock:
            st.read_failures.pop(nxt.name, None)
        if not text:
            log(f"empty {nxt.name}, archiving")
            if archive(nxt):
                release_preplay_chunk(st, nxt.name, generation)
            else:
                st.stop.set()
            continue
        voice = voice_from_name(nxt.name)
        pieces = split_text_pieces(text, SPLIT_CHARS)
        delivered_any = False
        for idx, piece in enumerate(pieces):
            terminal_failure = False
            if st.stop.is_set() or not _claimed(st, nxt.name, generation):
                break
            heartbeat(force=True)
            t0 = time.time()
            cached_audio = (
                st.audio_cache.get(voice, piece.text)
                if st.audio_cache is not None
                else None
            )
            if cached_audio is not None:
                audio, sr = cached_audio
                log(
                    f"synth (cached) {nxt.name}[{idx+1}/{len(pieces)}] voice={voice} "
                    f"chars={len(piece.text)} audio={len(audio)/sr:.1f}s"
                )
            else:
                try:
                    audio, sr = kokoro.create(
                        piece.text, voice=voice, speed=1.0, lang="en-us"
                    )
                except Exception as e:
                    if not _claimed(st, nxt.name, generation):
                        log(f"ignored stale synth error {nxt.name}[{idx}]: {e}")
                        break
                    log(f"synth error {nxt.name}[{idx}] (voice={voice}): {e}")
                    if not delivered_any:
                        with st.lock:
                            if (
                                st.claims.get(nxt.name) != generation
                                or st.stop.is_set()
                            ):
                                log(f"ignored stale synth error {nxt.name}[{idx}]")
                                break
                            if archive_failed(nxt):
                                release_preplay_chunk(st, nxt.name, generation)
                            else:
                                st.stop.set()
                        break
                    # An empty last piece tells the player to finish after earlier audio
                    audio = audio[:0]
                    terminal_failure = True
                else:
                    if st.audio_cache is not None:
                        st.audio_cache.put(voice, piece.text, audio, sr)
                    log(
                        f"synth {nxt.name}[{idx+1}/{len(pieces)}] voice={voice} "
                        f"chars={len(piece.text)} synth={time.time()-t0:.1f}s audio={len(audio)/sr:.1f}s"
                    )
            entry = BufferedPiece(
                path=nxt,
                audio=audio,
                sample_rate=sr,
                is_first_piece=idx == 0,
                is_last_piece=terminal_failure or idx == len(pieces) - 1,
                piece_number=idx + 1,
                speechicle_text=text,
                piece_start=piece.start,
                piece_end=piece.end,
                claim_generation=generation,
            )
            while not st.stop.is_set():
                with st.lock:
                    if st.claims.get(nxt.name) != generation:
                        break
                    try:
                        buf.put_nowait(entry)
                    except queue.Full:
                        pass
                    else:
                        delivered_any = True
                        break
                heartbeat()
                time.sleep(SIGNAL_TICK)
            if terminal_failure:
                break


def gap_wait(
    seconds: float,
    buf: "queue.Queue[BufferedPiece]",
    st: State,
) -> str | None:
    """Wait before a Speechicle without counting time spent paused.

    The wait lasts `seconds`, then continues while the user is dictating and,
    while the user's setting asks for it, until other apps have been quiet for
    a moment.
    """
    try:
        ordered_queue = queue_files_in_order()
    except RuntimeError as error:
        log(str(error))
        st.stop.set()
        return "fatal"
    held_chunk_name = ordered_queue[0].name if ordered_queue else None
    remaining = seconds
    waited: dict[str, float] = {}
    holding: str | None = None
    last_tick = time.monotonic()
    try:
        while remaining > 0 or (
            holding := _hold_for_quiet(st, held_chunk_name, waited)
        ) is not None:
            if st.stop.is_set():
                return "fatal"
            consume_continue(st)
            if consume_control(INTERRUPT):
                reject_pending_requests("engine interrupted before command was applied", st)
                return "interrupt"
            mutation_effect = process_mutation_requests(buf, st, held_chunk_name)
            if mutation_effect in {"select", "clear"}:
                return mutation_effect
            if mutation_effect == "queue_changed" and (
                held_chunk_name is None or not _claimed(st, held_chunk_name)
            ):
                return "queue_changed"
            if consume_ordered_marker(STOP):
                reject_pending_requests("engine stopped before command was applied", st)
                return "stop"
            if st.stop.is_set():
                return "fatal"
            if consume_control(SKIP):
                return "skip"
            now = time.monotonic()
            if not playback_control.pause_requested():
                if holding is not None:
                    waited[holding] = waited.get(holding, 0.0) + now - last_tick
                else:
                    remaining -= now - last_tick
            _flush_history_refresh(st)
            publish_status(st)
            last_tick = now
            if time.sleep is not _REAL_SLEEP:
                time.sleep(SIGNAL_TICK)
            else:
                _gap_wakeup.wait(SIGNAL_TICK)
                _gap_wakeup.clear()
        return None
    finally:
        if st.waiting_for_quiet:
            st.waiting_for_quiet = False
            publish_status(st, force=True)


def user_is_dictating() -> bool:
    """Whether `DICTATING` exists and was touched under `DICTATION_STALE_S` ago."""
    try:
        return time.time() - DICTATING.stat().st_mtime < DICTATION_STALE_S
    except OSError:
        return False


def _hold_for_quiet(
    st: State, held_chunk_name: str | None, waited: dict[str, float]
) -> str | None:
    """Return what the next Speechicle should keep waiting for, the user to
    finish dictating, other apps to go quiet, or, while paused, Resume. Return
    None to speak.

    `waited` holds the unpaused seconds spent on each reason. Only one unbroken
    dictation has a limit. A Speechicle started with Play waits for dictation only."""
    dictation = "the user to finish dictating"
    dictating = user_is_dictating()
    if not dictating:
        waited.pop(dictation, None)
    if dictating and waited.get(dictation, 0.0) < DICTATION_WAIT_MAX_S:
        reason = dictation
    elif (
        other_audio_monitor is not None
        and not was_started_by_hand(st, held_chunk_name)
        and other_audio_monitor.should_wait()
    ):
        reason = "other apps to be quiet"
    elif st.waiting_for_quiet and playback_control.pause_requested():
        # Sound may return before Resume, so only a check made after it ends the wait
        reason = "Resume"
    else:
        reason = None
    if reason is not None:
        _sound_waiting_chime(held_chunk_name)
        if reason not in waited:
            waited[reason] = 0.0
            log(f"WAIT_FOR_QUIET {held_chunk_name}: waiting for {reason}")
        if not st.waiting_for_quiet:
            st.waiting_for_quiet = True
            publish_status(st, force=True)
        return reason
    if st.waiting_for_quiet:
        log(f"WAIT_FOR_QUIET {held_chunk_name}: speaking")
    return None


def _sound_waiting_chime(held_chunk_name: str | None) -> None:
    """Let the chime sound if only another app's sound keeps speech waiting."""
    if waiting_chime is None or other_audio_monitor is None:
        return
    if user_is_dictating() or playback_control.pause_requested():
        waiting_chime.hush()
    elif other_audio_monitor.sound_is_lasting():
        waiting_chime.held(held_chunk_name, other_audio_monitor.loudness())


_prev_audio_end: float | None = None


def play_one(
    sd,
    path: Path,
    audio,
    sr,
    kind: str,
    buf: "queue.Queue[BufferedPiece]",
    st: State,
    *,
    hold_for_quiet: bool = False,
) -> str:
    """Play one rendered piece while honoring pause and control signals.

    With `hold_for_quiet`, the piece first waits, as `gap_wait` does before a
    Speechicle, until the user stops dictating and other apps are quiet.
    Pieces after a Speechicle's first need this because either may start in
    the gap between them.
    """
    global _prev_audio_end
    if st.stop.is_set():
        return "fatal"
    if len(audio) == 0:
        return "done"
    playback = PauseableAudio(audio, sd.CallbackStop)
    play_wake = threading.Event()

    def on_playback_done() -> None:
        playback.mark_done()
        play_wake.set()

    def output_callback(outdata, frames, time_info, status):
        try:
            playback.callback(outdata, frames, time_info, status)
        finally:
            # Mute only the device output, so silent tests exercise real audio data
            if SILENT:
                outdata.fill(0)

    stream = None
    t0 = 0.0
    waited: dict[str, float] = {}
    holding: str | None = None
    last_tick = time.monotonic()
    last_position = playback.position
    last_progress = last_tick
    stalled = False
    with _runtime_lock:
        global _active_play_wake
        previous_play_wake = _active_play_wake
        _active_play_wake = play_wake
    try:
        while True:
            if stream is None and hold_for_quiet:
                holding = _hold_for_quiet(st, path.name, waited)
            if stream is None and holding is None:
                # The status published below must not still say the piece waits
                st.waiting_for_quiet = False
                if waiting_chime is not None:
                    waiting_chime.speech_starting()
                playback_control.attach(playback)
                t0 = time.time()
                stream = sd.OutputStream(
                    samplerate=sr,
                    channels=playback.channels,
                    dtype=audio.dtype,
                    blocksize=max(64, int(sr * 0.02)),
                    callback=output_callback,
                    finished_callback=on_playback_done,
                )
                stream.start()
                publish_status(
                    st,
                    playback=playback,
                    sample_rate=sr,
                    force=True,
                )
                if _prev_audio_end is not None:
                    log(f"boundary kind={kind} silence={(t0 - _prev_audio_end)*1000:.0f}ms before {path.name}")
                last_progress = time.monotonic()
            if stream is None and time.sleep is not _REAL_SLEEP:
                time.sleep(SIGNAL_TICK)
            else:
                play_wake.wait(SIGNAL_TICK)
                play_wake.clear()
            if stream is not None and playback.done.is_set():
                break
            if st.stop.is_set():
                return "fatal"
            paused = playback_control.pause_requested()
            playback_state_changed = playback.set_paused(paused)
            if consume_control(INTERRUPT):
                reject_pending_requests(
                    "engine interrupted before command was applied", st
                )
                return "interrupt" if stream is not None else "interrupt_while_held"
            consume_continue(st)
            mutation_effect = process_mutation_requests(buf, st)
            if mutation_effect in {"select", "clear"}:
                return mutation_effect
            _flush_history_refresh(st)
            if playback_state_changed:
                log(f"{'PAUSE' if paused else 'RESUME'} {path.name}")
                publish_status(
                    st,
                    playback=playback,
                    sample_rate=sr,
                    force=True,
                )
            if not st.saw_stop and ordered_marker_requested(STOP):
                st.saw_stop = True
            if st.saw_stop:
                reject_pending_requests("engine is stopping", st)
                if stream is None and consume_ordered_marker(STOP):
                    return "stop"
            if st.stop.is_set():
                return "fatal"
            if consume_control(SKIP):
                return "skip"

            position = playback.position
            now = time.monotonic()
            if stream is None:
                # Like `gap_wait`, time spent paused does not count toward the limit
                if not paused:
                    waited[holding] = waited.get(holding, 0.0) + now - last_tick
                last_tick = now
            elif playback.paused or position != last_position:
                last_position = position
                last_progress = now
            elif now - last_progress >= 2.0:
                stalled = True
                break

            publish_status(
                st,
                playback=playback,
                sample_rate=sr,
            )
            heartbeat()
    finally:
        with _runtime_lock:
            _active_play_wake = previous_play_wake
        if stream is not None:
            if stream.active:
                stream.abort()
            stream.close()
        playback_control.detach(playback)
        if st.waiting_for_quiet:
            st.waiting_for_quiet = False
            publish_status(st, force=True)

    if stalled:
        log(f"PLAYBACK_STALL {path.name}: no audio progress for 2s; cutting")

    wall = time.time() - t0
    dur = len(audio) / float(sr)
    _prev_audio_end = time.time()
    lag = wall - playback.paused_seconds - dur
    log(
        f"played {path.name} wall={wall:.1f}s audio={dur:.1f}s"
        + (f" UNDERRUN +{lag:.1f}s" if lag > 0.5 else "")
    )
    return "done"


def finish_chunk_playback(path: Path, outcome: str, last: bool, st: State) -> bool:
    """Settle a Speechicle after a piece finishes or playback stops early.

    Return `False` when normal playback should continue with another piece.
    Return `True` after every final, skipped, interrupted, or failed outcome.
    """
    if outcome == "done" and not last:
        return False
    if outcome == "select":
        # Play has already replaced the claims and Current. Restarting this very
        # Speechicle keeps its filename, so clearing by filename would undo that
        return True
    # A Speechicle still waiting for quiet stays queued, so the next engine reads it
    keeps_file = outcome in {"clear", "fatal", "interrupt_while_held", "stop"}
    released = keeps_file or archive(path)
    with st.lock:
        if released:
            st.claims.pop(path.name, None)
        else:
            st.stop.set()
            log(
                f"could not archive {path.name}; stopping so it can be retried"
            )
        clear_current_playback(st, path.name)
    return True


def settle_stale_mutation_claims(st: State) -> None:
    """Report crash-interrupted claims without guessing whether they committed."""
    for claimed in sorted(BASE.glob(f"{MUTATION.stem}.*.claim")):
        request_id = request_id_from_claim_path(claimed)
        if request_id is None:
            claimed.unlink(missing_ok=True)
            continue
        if mutation_result_path(request_id).exists():
            claimed.unlink(missing_ok=True)
            continue
        _publish_mutation_outcome(
            claimed,
            st,
            request_id,
            "unconfirmed",
            error="engine restarted while mutation result was unconfirmed",
        )


class _LazyKokoro:
    """Load Kokoro in the background so the engine becomes interactive immediately."""

    def __init__(self, loader) -> None:
        self._ready = threading.Event()
        self._kokoro: object | None = None
        self._error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._run,
            args=(loader,),
            name="super-speech-kokoro-loader",
            daemon=True,
        )
        self._thread.start()

    def _run(self, loader) -> None:
        try:
            self._kokoro = loader()
        except BaseException as error:
            self._error = error
            log(f"kokoro background load failed: {error}")
        finally:
            self._ready.set()

    def is_ready(self) -> bool:
        return self._ready.is_set()

    def _wait(self):
        self._ready.wait()
        if self._error is not None:
            raise self._error
        return self._kokoro

    @property
    def tokenizer(self):
        return self._wait().tokenizer

    def get_voices(self):
        return self._wait().get_voices()

    def create(self, *args, **kwargs):
        return self._wait().create(*args, **kwargs)


def _load_kokoro_session():
    log("loading kokoro model...")
    from kokoro_onnx import Kokoro

    # Cap ONNX below the detected CPU count; audio runs concurrently
    try:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, (os.cpu_count() or 4) - 2)
        session = ort.InferenceSession(str(MODEL_PATH), sess_options=opts)
        log(f"synth capped at {opts.intra_op_num_threads} intra-op threads")
        kokoro = Kokoro.from_session(session, str(VOICES_PATH))
    except Exception as e:
        log(f"capped session failed ({e}); using default Kokoro init")
        kokoro = Kokoro(str(MODEL_PATH), str(VOICES_PATH))

    if hasattr(kokoro, "get_voice_style"):
        _orig_get_voice_style = kokoro.get_voice_style
        _voice_style_cache: dict[str, object] = {}

        def _cached_get_voice_style(name: str):
            style = _voice_style_cache.get(name)
            if style is None:
                style = _orig_get_voice_style(name)
                _voice_style_cache[name] = style
            return style

        kokoro.get_voice_style = _cached_get_voice_style

    global AVAILABLE_VOICES
    try:
        AVAILABLE_VOICES = (
            set(kokoro.get_voices()) | {ALBA_VOICE, PHONON_VOICE, WINDOWS_VOICE, *CHOTU_VOICES}
        ) - UNAVAILABLE_VOICES.keys()
    except Exception as e:
        log(f"could not enumerate voices: {e}; voice validation disabled")
        AVAILABLE_VOICES = set()
    log(
        f"kokoro loaded; {len(AVAILABLE_VOICES)} voices available; buffered drainer "
        f"(buffer<={BUFFER_MAX}, gap={CHUNK_GAP_S}s, split={SPLIT_CHARS}c"
        f"{', SILENT' if SILENT else ''})"
    )
    return kokoro


def run_engine_loop(
    timeline_revision: int = 0,
    timeline_fingerprint_seed: str | None = None,
) -> None:
    global _active_buf, _active_state, _history_refresh_requested
    QUEUE.mkdir(parents=True, exist_ok=True)
    SPOKEN.mkdir(parents=True, exist_ok=True)
    st = State(
        timeline_revision,
        timeline_fingerprint_seed,
        audio_cache=_AudioCache(),
        needs_warmup=True,
    )
    publish_status(st, lifecycle_state="loading", force=True)
    settle_stale_mutation_claims(st)
    if not MODEL_PATH.exists() or not VOICES_PATH.exists():
        publish_status(st, lifecycle_state="setup_required", force=True)
        sys.stderr.write(f"missing kokoro files at {MODEL_DIR}\n")
        sys.exit(1)

    import numpy as np
    import sounddevice as sd

    audio_warmup_thread: threading.Thread | None = None
    if not SILENT:
        def _warm_audio_device() -> None:
            try:
                sd.play(np.zeros(int(0.1 * 24000), dtype=np.float32), 24000)
                sd.wait()
            except Exception as error:
                log(f"audio device warmup error: {error}")

        audio_warmup_thread = threading.Thread(
            target=_warm_audio_device,
            name="super-speech-audio-warmup",
            daemon=True,
        )
        audio_warmup_thread.start()

    kokoro = (
        _load_kokoro_session()
        if MODEL_PATH.stat().st_size < 1024
        else _LazyKokoro(_load_kokoro_session)
    )
    consume(WARMUP)

    buf: _WakeableQueue = _WakeableQueue(maxsize=BUFFER_MAX)
    with _runtime_lock:
        _active_buf = buf
        _active_state = st
    synthesizer = SpeechSynthesizer(kokoro, MODEL_DIR.parent)
    worker = threading.Thread(target=synth_worker, args=(synthesizer, buf, st), daemon=True)
    worker.start()
    publish_status(st, force=True)

    session_first = True
    try:
        while True:
            if st.stop.is_set():
                log("engine stopping after a storage failure")
                return
            if consume_continue(st):
                _wake_synth_worker()
            if consume_control(INTERRUPT):
                reject_pending_requests(
                    "engine interrupted before command was applied", st
                )
                log("INTERRUPT (idle); exiting")
                return
            process_mutation_requests(buf, st)
            _flush_history_refresh(st)
            if st.stop.is_set():
                log("engine stopping after a storage failure")
                return
            with st.lock:
                playing = st.current_projection.filename if st.current_projection is not None else None
            if not playing and (st.saw_stop or consume_ordered_marker(STOP)):
                reject_pending_requests(
                    "engine stopped before command was applied", st
                )
                log("STOP (idle); exiting")
                return
            if playing and not st.saw_stop and ordered_marker_requested(STOP):
                st.saw_stop = True
            if st.saw_stop:
                reject_pending_requests("engine is stopping", st)
            if st.stop.is_set():
                log("engine stopping after a storage failure")
                return
            if consume_control(SKIP):
                with st.lock:
                    current_name = st.current_projection.filename if st.current_projection is not None else None
                current_path = QUEUE / current_name if current_name else None
                if current_path is not None and current_path.exists():
                    finish_chunk_playback(current_path, "skip", True, st)
                    publish_status(st, force=True)
                    log(f"SKIP before playback {current_path.name}")
                    continue
                log("SKIP ignored (no Current)")

            # Reflect immediate pause/resume state changes when idle or holding
            expected_state = playback_state_for_boundary(
                playing is not None,
                playback_control.user_paused(),
            )
            last_state = (
                _last_published_status.get("state")
                if _last_published_status is not None
                else None
            )
            if last_state != expected_state:
                publish_status(st, force=True)

            try:
                buffered = buf.get_or_wake(POLL_INTERVAL)
            except queue.Empty:
                queued = _speech_is_queued()
                if waiting_chime is not None and not queued:
                    waiting_chime.queue_emptied()
                heartbeat()
                if (
                    queued
                    or playing is not None
                    or time.monotonic() - _last_status_write_monotonic >= 5.0
                ):
                    publish_status(st)
                continue

            if st.stop.is_set():
                log("engine stopping before another buffered chunk starts")
                return

            # Drop pieces invalidated while the worker was handing them off
            if buffered_piece_is_stale(
                st,
                buffered.path.name,
                buffered.claim_generation,
            ):
                continue

            mutation_effect = process_mutation_requests(buf, st, buffered.path.name)
            _flush_history_refresh(st)
            if mutation_effect is not None and (
                mutation_effect != "queue_changed"
                or buffered_piece_is_stale(
                    st,
                    buffered.path.name,
                    buffered.claim_generation,
                )
            ):
                continue

            if buffered.is_first_piece and not was_started_by_hand(
                st, buffered.path.name
            ):
                # The first Speechicle has no gap but may still wait for quiet
                g = 0.0 if session_first else gap_from_name(buffered.path.name)
                outcome = gap_wait(g if g is not None else CHUNK_GAP_S, buf, st)
                if outcome == "interrupt":
                    log("INTERRUPT (gap); exiting")
                    return
                if outcome == "fatal":
                    log("engine stopping during the inter-chunk gap")
                    return
                if outcome == "select":
                    invalidate_claim(st, buffered.path.name)
                    continue
                if outcome == "stop":
                    invalidate_claim(st, buffered.path.name)
                    log("STOP (gap); exiting")
                    return
                if outcome in {"clear", "queue_changed"}:
                    continue
                if outcome == "skip":
                    finish_chunk_playback(buffered.path, "skip", True, st)
                    continue
            if st.stop.is_set():
                log("engine stopping before another chunk starts")
                return
            session_first = False

            if audio_warmup_thread is not None:
                audio_warmup_thread.join(timeout=2.0)
                audio_warmup_thread = None

            if buffered.is_first_piece:
                if not start_current_playback(
                    st,
                    buffered.path.name,
                    buffered.speechicle_text,
                ):
                    invalidate_claim(st, buffered.path.name)
                    continue
            if not update_current_piece(
                st,
                buffered.path.name,
                buffered.piece_number,
                buffered.piece_start,
                buffered.piece_end,
            ):
                invalidate_claim(st, buffered.path.name)
                continue
            if buffered.is_first_piece:
                log(f"play {buffered.path.name}")
            publish_status(st, force=True)
            outcome = play_one(
                sd,
                buffered.path,
                buffered.audio,
                buffered.sample_rate,
                "speechicle" if buffered.is_first_piece else "piece",
                buf,
                st,
                # The first piece's quiet wait happens in `gap_wait`
                hold_for_quiet=not buffered.is_first_piece,
            )

            finished = finish_chunk_playback(
                buffered.path,
                outcome,
                buffered.is_last_piece,
                st,
            )
            if st.stop.is_set():
                log("engine stopping after a storage failure")
                return
            if finished:
                publish_status(st, force=True)

            if outcome in {"interrupt", "interrupt_while_held"}:
                log("exiting on interrupt")
                return
            if outcome == "stop":
                log("exiting on stop while waiting for quiet")
                return
            if st.saw_stop and (buffered.is_last_piece or outcome == "skip"):
                if consume_continue(st):
                    log("STOP canceled by newly queued speech")
                else:
                    consume_ordered_marker(STOP)
                    log("exiting on stop")
                    return

    except KeyboardInterrupt:
        log("KeyboardInterrupt; exiting")
    finally:
        st.stop.set()
        _wake_synth_worker()
        with _runtime_lock:
            _active_buf = None
            _active_state = None
            _history_refresh_requested = False
            pending_events = list(_history_refresh_events)
            _history_refresh_events.clear()
        for event in pending_events:
            event.set()
        with st.lock:
            current_name = st.current_projection.filename if st.current_projection is not None else None
            clear_current_playback(st, current_name)
        publish_status(st, lifecycle_state="stopped", force=True)
        try:
            HEARTBEAT.unlink()
        except OSError:
            pass


def clear_transient_signals() -> None:
    with playback_command_lock():
        for signal in (STOP, CONTINUE):
            signal.unlink(missing_ok=True)
    for signal in (INTERRUPT, SKIP, WARMUP):
        signal.unlink(missing_ok=True)
    for temporary in BASE.glob(f"{MUTATION.stem}.*.tmp"):
        temporary.unlink(missing_ok=True)

    # Protocol 12 has one mutation stream, so no protocol 11 request may survive
    for pattern in (
        "CLEAR",
        "PLAY.json",
        "PLAY.*.json",
        "PLAY.*.tmp",
        "PLAY.*.claim",
        "PLAY_ACK.*.json",
        "QUEUE_COMMAND.json",
        "QUEUE_COMMAND.*.json",
        "QUEUE_COMMAND.*.tmp",
        "QUEUE_COMMAND.*.claim",
        "QUEUE_ACK.*.json",
    ):
        for artifact in BASE.glob(pattern):
            artifact.unlink(missing_ok=True)
    prune_mutation_results()


def _should_watch_other_audio() -> bool:
    """Whether the setting is on and speech is queued, checked many times a second."""
    return WAIT_FOR_QUIET.exists() and _speech_is_queued()


def _speech_is_queued() -> bool:
    try:
        with os.scandir(QUEUE) as entries:
            return next(entries, None) is not None
    except OSError:
        return False


def serve() -> None:
    """Run the single engine process until a stop command or interruption."""
    global _playback_marker_executor, other_audio_monitor, waiting_chime, _control_server
    instance_lock = EngineInstanceLock()
    if not instance_lock.acquire():
        return
    control_server: EngineControlServer | None = None
    playback_marker_executor = ThreadPoolExecutor(
        max_workers=1,
        thread_name_prefix="super-speech-playback-marker",
    )
    _playback_marker_executor = playback_marker_executor
    audibility_watcher: AudibilityWatcher | None = None
    try:
        audibility_listeners: list[AudibilityListener] = [
            AudibleSpanFile(AUDIBLE_SPANS, log)
        ]
        capture_devices = system_capture_devices()
        if capture_devices is not None:
            audibility_listeners.append(
                MicrophoneGuard(
                    capture_devices,
                    MICROPHONE_MUTE_RECORD,
                    enabled=MUTE_MICROPHONE.exists,
                    log=log,
                )
            )
        audibility_watcher = AudibilityWatcher(
            playback_control.audible, audibility_listeners
        )
        audibility_watcher.start()
        other_audio = system_other_audio(os.getpid())
        if other_audio is not None:
            other_audio_monitor = OtherAudioMonitor(
                other_audio, active=_should_watch_other_audio, log=log
            )
            other_audio_monitor.start()
            waiting_chime = WaitingChime(
                ChimePlayer(silent=SILENT, log=log),
                enabled=lambda: not WAITING_CHIME_OFF.exists(),
                log=log,
            )
        STORAGE_READY.unlink(missing_ok=True)
        clear_transient_signals()
        timeline_revision, timeline_fingerprint_seed = load_timeline_revision_seed()
        publish_startup_status(timeline_revision)
        prepare_timeline_storage(instance_lock)
        control_server = EngineControlServer(
            BASE,
            os.getpid(),
            execute_control_request,
        )
        control_server.start()
        _control_server = control_server
        publish_storage_ready()
        run_engine_loop(timeline_revision, timeline_fingerprint_seed)
    finally:
        _control_server = None
        if control_server is not None:
            control_server.stop()
        if waiting_chime is not None:
            waiting_chime.stop()
            waiting_chime = None
        if audibility_watcher is not None:
            audibility_watcher.stop()
        if other_audio_monitor is not None:
            other_audio_monitor.stop()
            other_audio_monitor = None
        playback_marker_executor.shutdown(wait=True)
        _playback_marker_executor = None
        STORAGE_READY.unlink(missing_ok=True)
        instance_lock.release()


def send_control(signal: Path) -> None:
    if not engine_is_running():
        raise RuntimeError("engine is not running")
    try:
        engine_pid = json.loads(STATUS.read_text(encoding="utf-8")).get("engine_pid")
    except (OSError, ValueError) as error:
        raise RuntimeError("engine status is unavailable") from error
    if not process_exists(engine_pid):
        raise RuntimeError("engine process is not running")
    if signal == STOP:
        publish_ordered_marker(signal, engine_pid=engine_pid)
        _poke_running_engine()
        return
    temp_path = signal.with_name(f"{signal.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        temp_path.write_text(json.dumps({"engine_pid": engine_pid}), encoding="utf-8")
        os.replace(temp_path, signal)
    finally:
        temp_path.unlink(missing_ok=True)
    _poke_running_engine()


def resume() -> None:
    remove_ordered_marker(PAUSE)


def _contains_private_status_field(value: object) -> bool:
    if isinstance(value, dict):
        return "filename" in value or any(
            _contains_private_status_field(item) for item in value.values()
        )
    if isinstance(value, list):
        return any(_contains_private_status_field(item) for item in value)
    return False


def _stopped_status_payload() -> dict[str, object]:
    ordered_queue = queue_files_in_order()
    queue_items = []
    for path in ordered_queue:
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        queue_items.append(_speechicle_status_item(path, text))
    current = None
    if queue_items:
        boundary = queue_items.pop(0)
        current_path = ordered_queue[0]
        projection = CurrentProjection(
            current_path.name,
            str(boundary["text"]),
        )
        current = _current_status_item(current_path, projection)
    history_count, history_items = history_snapshot()
    return _status_payload(
        timeline_revision=0,
        state="stopped",
        updated_at=0,
        engine_pid=None,
        current=current,
        queue_items=queue_items,
        history_count=history_count,
        history_items=history_items,
    )


def print_status() -> None:
    status_error: OSError | None = None
    for _ in range(5):
        try:
            stored_status = json.loads(STATUS.read_text(encoding="utf-8"))
        except OSError as error:
            status_error = error
            time.sleep(0.02)
        except json.JSONDecodeError:
            break
        else:
            status_error = None
            if (
                _snapshot_is_valid(stored_status)
                and not _contains_private_status_field(stored_status)
            ):
                assert isinstance(stored_status, dict)
                if (
                    engine_is_running()
                    and process_exists(stored_status.get("engine_pid"))
                ):
                    print(json.dumps(stored_status, ensure_ascii=False))
                    return
            break
    if STATUS.exists() and status_error is not None:
        raise RuntimeError(f"could not read engine status: {status_error}")
    instance_lock = EngineInstanceLock()
    if not instance_lock.acquire():
        if wait_for_engine_status():
            try:
                running_status = json.loads(STATUS.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise RuntimeError("engine status is unavailable") from error
            if _snapshot_is_valid(running_status):
                print(json.dumps(running_status, ensure_ascii=False))
                return
        raise RuntimeError("engine is starting and status is unavailable")
    try:
        prepare_timeline_storage(instance_lock)
        print(json.dumps(_stopped_status_payload(), ensure_ascii=False))
    finally:
        instance_lock.release()


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="super-speech-engine")
    parser.add_argument("--version", action="version", version=ENGINE_VERSION)
    commands = parser.add_subparsers(
        dest="command", required=True, metavar="command"
    )

    commands.add_parser("serve", help="run the speech engine")
    speak = commands.add_parser(
        "speak", help="start the engine and queue one Speechicle"
    )
    speak.add_argument("text", help="text to speak")
    speak.add_argument(
        "--voice",
        default="af_heart",
        type=_normalize_cli_voice,
        help="voice ID, for example af_heart, chotu_af_heart, piper_alba, phonon_default, or win_default",
    )
    speak.add_argument("--gap-ms", type=int, help="pre-speech gap from 0 to 1500 ms")
    speak.add_argument("--source", help="short agent or session label")
    speak.add_argument("--inbox", help="file that receives replies from the user")
    listen = commands.add_parser(
        "listen-inbox", help="print messages appended to an agent inbox"
    )
    listen.add_argument("inbox", help="inbox file to create and follow")
    listen.add_argument(
        "--from-end",
        action="store_true",
        help="ignore messages already present when listening starts",
    )
    setup = commands.add_parser("setup", help="download verified Kokoro, Alba, Chotu, and Phonon models")
    setup.add_argument("--model-dir", type=Path, default=MODEL_DIR)
    commands.add_parser("status", help="print the current runtime status")
    commands.add_parser("pause", help="pause at the current audio sample")
    commands.add_parser("resume", help="resume from the current audio sample")
    play = commands.add_parser(
        "play", help="play a Speechicle from Current, Waiting, or History by ID"
    )
    play.add_argument("speechicle_id", help="Speechicle ID from status output")
    play.add_argument(
        "--voice",
        type=_normalize_cli_voice,
        help="play the same text with another voice",
    )
    move = commands.add_parser(
        "move", help="move a Waiting Speechicle before another ID"
    )
    move.add_argument("speechicle_id", help="Waiting Speechicle ID from status output")
    move.add_argument(
        "before_id",
        nargs="?",
        help="Waiting Speechicle ID to insert before; omit to move to the end",
    )
    move_history = commands.add_parser(
        "move-history", help="reorder one recent History Speechicle"
    )
    move_history.add_argument(
        "speechicle_id", help="History Speechicle ID from status output"
    )
    move_history.add_argument(
        "before_id",
        nargs="?",
        help="History Speechicle ID to insert before; omit to move it last on screen",
    )
    archive_command = commands.add_parser(
        "archive", help="move a Waiting row or Current held for quiet to History"
    )
    archive_command.add_argument(
        "speechicle_id", help="Speechicle ID from status output"
    )
    delete_command = commands.add_parser(
        "delete", help="permanently delete one History Speechicle"
    )
    delete_command.add_argument(
        "speechicle_id", help="History Speechicle ID from status output"
    )
    mutate = commands.add_parser("mutate")
    mutate.add_argument("mutation_json", help=argparse.SUPPRESS)
    commands.add_parser("skip", help="skip the current Speechicle")
    commands.add_parser("clear", help="move Current and Waiting speech to History")
    commands.add_parser("stop", help="finish Current and stop, or stop now if waiting for quiet")
    commands.add_parser("interrupt", help="stop playback and the engine immediately")

    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            serve()
        elif args.command == "speak":
            start_engine()
            queued = enqueue_text(
                args.text,
                args.voice,
                args.gap_ms,
                args.source,
                args.inbox,
            )
            publish_ordered_marker(CONTINUE)
            _poke_running_engine()
            if not wait_for_queue_acceptance():
                sys.stderr.write(
                    "speech remains queued; playback will begin when the engine is ready\n"
                )
            print(public_id_for_path(queued))
        elif args.command == "listen-inbox":
            listen_inbox(args.inbox, from_end=args.from_end)
        elif args.command == "setup":
            install_models(args.model_dir)
        elif args.command == "status":
            print_status()
        elif args.command == "pause":
            BASE.mkdir(parents=True, exist_ok=True)
            publish_ordered_marker(PAUSE)
            _poke_running_engine()
        elif args.command == "resume":
            resume()
            _poke_running_engine()
        elif args.command in {
            "play",
            "move",
            "move-history",
            "archive",
            "delete",
            "clear",
        }:
            start_engine()
            if args.command == "play":
                request = build_mutation_request(
                    "play", id=args.speechicle_id, voice=args.voice
                )
            elif args.command in {"move", "move-history"}:
                request = build_mutation_request(
                    "move",
                    section="history" if args.command == "move-history" else "waiting",
                    id=args.speechicle_id,
                    before_id=args.before_id,
                )
            elif args.command == "clear":
                request = build_mutation_request("clear")
            else:
                request = build_mutation_request(
                    args.command,
                    id=args.speechicle_id,
                )
            request_id = request_mutation(request)
            _poke_running_engine()
            print(
                json.dumps(
                    wait_for_mutation_result(request_id),
                    ensure_ascii=False,
                )
            )
        elif args.command == "mutate":
            try:
                mutation_payload = json.loads(args.mutation_json)
            except json.JSONDecodeError as error:
                raise ValueError(f"invalid mutation JSON: {error}") from error
            start_engine()
            result = execute_mutation(mutation_payload)
            print(json.dumps(result, ensure_ascii=False))
        else:
            signal = {
                "skip": SKIP,
                "stop": STOP,
                "interrupt": INTERRUPT,
            }[args.command]
            send_control(signal)
    except (RuntimeError, ValueError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
