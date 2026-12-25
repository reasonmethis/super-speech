"""The engine acts on commands at once instead of at its next poll."""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
import zipfile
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
        configure_runtime(engine, tmp_path)
        engine.MODEL_PATH = engine.VOICES_PATH = tmp_path / "model"
        with zipfile.ZipFile(engine.MODEL_PATH, "w") as voices:
            voices.writestr("af_heart.npy", b"")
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
        self.engine.run_engine_loop()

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

        row = history_row(engine, 2)
        unknown_voice = request_mutation(
            engine, "play", id=speechicle_id(engine, row), voice="af_unknown"
        )
        result = engine.wait_for_mutation_result(unknown_voice, timeout=10)
        assert result["outcome"] == "rejected"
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

    assert running.status()["state"] == "stopped"
    assert "model file is damaged" in engine.LOG.read_text(encoding="utf-8")


def test_a_model_load_that_never_ends_stops_the_engine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = load_engine("responsive_load_timeout")
    running = RunningEngine(engine, monkeypatch, tmp_path)
    monkeypatch.setattr(engine, "MODEL_LOAD_TIMEOUT_S", -1)
    running.run()

    assert running.status()["state"] == "stopped"
    assert "did not load" in engine.LOG.read_text(encoding="utf-8")
    running.model_may_load.set()


def test_a_row_whose_text_could_be_read_later_is_a_change(tmp_path: Path) -> None:
    engine = load_engine("responsive_recovered_text")
    row = {"id": "1", "voice": "af_heart", "text": ""}

    unread = engine.timeline_fingerprint(None, [], 1, [row])

    assert engine.timeline_fingerprint(None, [], 1, [{**row, "text": "Hello"}]) != unread


def test_restarting_a_held_row_keeps_its_new_rendering(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = load_engine("responsive_held_restart")
    configure_runtime(engine, tmp_path)
    monkeypatch.setattr(engine, "engine_is_running", lambda: True)
    prepare_timeline(engine)
    held = engine.QUEUE / history_row(engine, 1).name
    (engine.SPOKEN / held.name).replace(held)
    state = engine.State()
    engine.replace_current_projection(state, held.name, "Reply 1", started_by_hand=False)
    engine._record_claim(state, held)
    claimed_again = []

    def claim_at_once(st) -> None:
        if held.name not in st.claims:
            claimed_again.append(engine._record_claim(st, held)[1])

    monkeypatch.setattr(engine, "wake_worker", claim_at_once)
    request_mutation(engine, "play", id=speechicle_id(engine, held), restart=True)

    assert engine.gap_wait(60, queue.Queue(), state) == "select"
    assert state.claims == {held.name: claimed_again[0]}
    assert len(claimed_again) == 1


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


def test_only_a_rendering_nobody_waits_for_is_cancelled(tmp_path: Path) -> None:
    engine = load_engine("responsive_cancel")
    configure_runtime(engine, tmp_path)
    prepare_timeline(engine)
    path = engine.enqueue_text("A long reply", "af_heart")
    st = engine.State()
    cancelled: list[bool] = []
    st.cancel_rendering = lambda: cancelled.append(True)
    with st.lock:
        st.rendering = (path.name, engine._record_claim(st, path)[1])

    engine.wake_worker(st)
    assert not cancelled, "claimed work must finish"

    assert engine.finish_chunk_playback(path, "skip", True, st)
    assert cancelled == [True]


def test_a_worker_that_fails_stops_the_engine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = load_engine("responsive_worker_failure")
    running = RunningEngine(engine, monkeypatch, tmp_path)
    running.model_may_load.set()

    def fail(*_args) -> None:
        raise PermissionError("the folder cannot be read")

    monkeypatch.setattr(engine, "synth_worker", fail)
    running.run()

    assert running.status()["state"] == "stopped"
    assert "the folder cannot be read" in engine.LOG.read_text(encoding="utf-8")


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
