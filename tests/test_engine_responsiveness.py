"""The engine acts on commands at once instead of at its next poll."""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from engine_test_support import (
    buffered_piece,
    configure_runtime,
    load_engine,
    prepare_timeline,
    request_mutation,
    set_current,
    speechicle_id,
)
from speech_synthesizer import CancellableSession, RenderingCancelled

# Far longer than any of these steps takes, so waiting for a poll fails the test
SLOW_POLL_S = 30.0


def wait_until(condition, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.005)


def history_row(engine, number: int, text: str = "Hello") -> Path:
    path = engine.SPOKEN / f"{number:03d}-sp_{number:032x}-af_heart-say.txt"
    path.write_text(text, encoding="utf-8")
    return path


class RunningEngine:
    """The real player loop with a voice model and a speaker that a test controls."""

    def __init__(self, engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.engine = engine
        self.model_may_load = threading.Event()
        self.rendered: list[str] = []
        self.error: Exception | None = None
        configure_runtime(engine, tmp_path)
        engine.MODEL_PATH = engine.VOICES_PATH = tmp_path / "model"
        engine.MODEL_PATH.touch()
        engine.POLL_INTERVAL = SLOW_POLL_S
        monkeypatch.setitem(
            sys.modules,
            "sounddevice",
            SimpleNamespace(play=lambda *_args: None, wait=lambda: None),
        )
        monkeypatch.setattr(engine, "engine_is_running", lambda: True)
        monkeypatch.setattr(engine, "load_synthesizer", self.load_synthesizer)
        monkeypatch.setattr(engine, "warmup", lambda _kokoro: None)
        monkeypatch.setattr(engine, "play_one", lambda *_args, **_kwargs: "done")
        prepare_timeline(engine)
        self.thread = threading.Thread(target=self.run, daemon=True)

    def load_synthesizer(self):
        assert self.model_may_load.wait(10)
        return SimpleNamespace(create=self.create, cancel=lambda: None)

    def create(self, text: str, **_options):
        self.rendered.append(text)
        return np.ones(4, dtype=np.float32), 1000

    def run(self) -> None:
        try:
            self.engine.run_engine_loop()
        except Exception as error:
            self.error = error

    def status(self) -> dict:
        try:
            return json.loads(self.engine.STATUS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def __enter__(self) -> RunningEngine:
        self.thread.start()
        wait_until(lambda: self.status().get("state") == "idle")
        return self

    def __exit__(self, *_error: object) -> None:
        self.model_may_load.set()
        self.engine.INTERRUPT.touch()
        self.engine.player_wake.set()
        self.thread.join(10)
        assert not self.thread.is_alive()


def test_commands_are_answered_while_the_voice_model_loads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = load_engine("responsive_loading")
    with RunningEngine(engine, monkeypatch, tmp_path) as running:
        row = history_row(engine, 1)
        engine.timeline.invalidate_history()

        result = engine.wait_for_mutation_result(
            request_mutation(engine, "delete", id=speechicle_id(engine, row)), timeout=10
        )

        assert result["outcome"] == "committed"
        assert not running.model_may_load.is_set()


def test_a_model_that_cannot_load_stops_the_engine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = load_engine("responsive_load_failure")
    running = RunningEngine(engine, monkeypatch, tmp_path)

    def fail():
        raise OSError("model file is damaged")

    monkeypatch.setattr(engine, "load_synthesizer", fail)
    running.run()

    assert isinstance(running.error, RuntimeError)
    assert isinstance(running.error.__cause__, OSError)
    assert running.status()["state"] == "stopped"


def test_new_speech_starts_without_waiting_for_a_poll(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = load_engine("responsive_speak")
    with RunningEngine(engine, monkeypatch, tmp_path) as running:
        running.model_may_load.set()

        # The same steps as the `speak` command, which runs in another process
        engine.enqueue_text("New speech", "af_heart")
        engine.publish_ordered_marker(engine.CONTINUE)
        assert engine.execute_control_request({"command": "wake"}) == {}

        wait_until(lambda: running.status().get("history_count") == 1)
        assert running.rendered == ["New speech"]


def test_a_likely_play_is_prepared_while_the_worker_is_idle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = load_engine("responsive_prepare")
    with RunningEngine(engine, monkeypatch, tmp_path) as running:
        running.model_may_load.set()
        row = history_row(engine, 1, "First sentence. " + "More to say. " * 20)

        request = {"command": "prepare", "id": speechicle_id(engine, row)}
        assert engine.execute_control_request(request) == {}

        wait_until(lambda: running.rendered)
        assert running.rendered[0].startswith("First sentence.")
        assert len(running.rendered[0]) <= engine.FIRST_PIECE_CHARS
        assert running.status()["history_count"] == 0 or row.exists()

    with pytest.raises(ValueError):
        engine.execute_control_request({"command": "prepare", "id": "../escape"})


def rendering_state(engine, path: Path, *, piece: int, generation: int):
    st = engine.State()
    cancelled: list[bool] = []
    st.cancel_rendering = lambda: cancelled.append(True)
    st.rendering = engine.Rendering(path, piece, generation)
    return st, cancelled


def test_only_a_rendering_nobody_waits_for_is_cancelled(tmp_path: Path) -> None:
    engine = load_engine("responsive_cancel")
    configure_runtime(engine, tmp_path)
    row, other = history_row(engine, 1), history_row(engine, 2)

    st, cancelled = rendering_state(engine, row, piece=2, generation=5)
    st.claims[row.name] = 5
    engine.wake_worker(st)
    assert not cancelled, "claimed work must finish"

    st.claims.clear()
    set_current(engine, st, other)
    engine.wake_worker(st)
    assert cancelled == [True]

    # The user played the very row that was being prepared
    st, cancelled = rendering_state(engine, row, piece=1, generation=0)
    set_current(engine, st, row)
    engine.wake_worker(st)
    assert not cancelled


def test_a_cancelled_preparation_waits_for_the_next_idle_moment(tmp_path: Path) -> None:
    engine = load_engine("responsive_cancelled_preparation")
    configure_runtime(engine, tmp_path)
    prepare_timeline(engine)
    row = history_row(engine, 1)
    engine._prepare_id = speechicle_id(engine, row)
    st = engine.State()
    outcomes = [RenderingCancelled(), (np.ones(4, dtype=np.float32), 1000)]

    def create(_text: str, **_options):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    kokoro = SimpleNamespace(create=create)
    assert engine.prepare_requested_speech(kokoro, st)
    assert engine._prepare_id is not None
    # Real work that has just arrived goes first
    engine.worker_wake.set()
    assert engine.prepare_requested_speech(kokoro, st)
    assert len(outcomes) == 1
    engine.worker_wake.clear()
    assert engine.prepare_requested_speech(kokoro, st)
    assert engine._prepare_id is None
    assert not engine.prepare_requested_speech(kokoro, st)
    assert st.rendering is None


def test_cancelling_ends_a_run_in_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    class RunOptions:
        terminate = False

    monkeypatch.setitem(sys.modules, "onnxruntime", SimpleNamespace(RunOptions=RunOptions))
    started = threading.Event()

    def run(_outputs, inputs, options):
        if inputs == {}:
            raise ValueError("bad input")
        started.set()
        wait_until(lambda: options.terminate)
        raise RuntimeError("Exiting due to terminate flag being set to true.")

    session = CancellableSession(SimpleNamespace(run=run, get_inputs=lambda: ["tokens"]))
    assert session.get_inputs() == ["tokens"]
    session.cancel()  # nothing runs yet
    with pytest.raises(ValueError):
        session.run(None, {})

    canceller = threading.Thread(target=lambda: (started.wait(10), session.cancel()))
    canceller.start()
    with pytest.raises(RenderingCancelled):
        session.run(None, {"tokens": [1]})
    canceller.join()


@pytest.mark.parametrize(
    ("silence", "gap_ms", "expected"),
    [(5.0, None, 0.0), (0.05, None, 0.15), (0.5, 1500, 1.0)],
)
def test_silence_that_already_passed_counts_toward_the_gap(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    silence: float,
    gap_ms: int | None,
    expected: float,
) -> None:
    engine = load_engine(f"responsive_gap_{gap_ms}_{expected}")
    running = RunningEngine(engine, monkeypatch, tmp_path)
    paths = [
        engine.enqueue_text("One", "af_heart"),
        engine.enqueue_text("Two", "af_heart", gap_ms=gap_ms),
    ]
    waits: list[float] = []

    def deliver(_synthesizer, buf: queue.Queue, st) -> None:
        for path in paths:
            with st.lock:
                _, generation = engine._record_claim(st, path)
            buf.put(buffered_piece(engine, path, np.ones(4), generation=generation))
            engine.player_wake.set()
        st.stop.wait()

    def play(*_args, **_kwargs) -> str:
        engine._prev_audio_end = time.time() - silence
        return "done"

    def record_gap(seconds: float, *_args) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            engine.INTERRUPT.touch()

    running.model_may_load.set()
    monkeypatch.setattr(engine, "synth_worker", deliver)
    monkeypatch.setattr(engine, "play_one", play)
    monkeypatch.setattr(engine, "gap_wait", record_gap)
    running.run()

    assert waits[0] == 0.0
    assert waits[1] == pytest.approx(expected, abs=0.1)


def test_a_setting_that_changes_while_idle_is_published_at_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = load_engine("responsive_settings")
    engine.IDLE_STATUS_S = SLOW_POLL_S
    configure_runtime(engine, tmp_path)
    for number in range(1, 61):
        history_row(engine, number)
    with RunningEngine(engine, monkeypatch, tmp_path) as running:
        running.model_may_load.set()
        assert len(running.status()["history"]) == 50

        loaded = engine.execute_control_request({"command": "history", "limit": 100})
        assert len(loaded["history"]) == 60

        assert engine.execute_control_request({"command": "pause"})["state"] == "holding"
        wait_until(lambda: running.status().get("state") == "holding")
