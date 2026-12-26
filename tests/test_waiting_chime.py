from __future__ import annotations

import json
import queue
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import other_audio
import waiting_chime
from engine_test_support import (
    CallbackStop,
    configure_runtime,
    load_engine,
    request_mutation,
    speechicle_id,
)
from other_audio import OtherAudioMonitor
from waiting_chime import SAMPLE_RATE, ChimePlayer, WaitingChime, render_chime


class Desk:
    """An engine at a user's desk, on a clock that moves only when the engine sleeps.

    `film` says how loud another app is at a given second, `dictating` and `paused`
    what the user does, and `actions` are done at theirs. `chimes` and `spoken`
    collect when the engine made each sound, and `chime_peaks` how loud it chimed.
    """

    TICK = 0.05
    PIECE_S = 3.0

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.now = 0.0
        self.film: Callable[[float], float] = lambda _now: 0.0
        self.dictating: Callable[[float], bool] = lambda _now: False
        self.paused: Callable[[float], bool] = lambda _now: False
        self.chimes: list[float] = []
        self.chime_peaks: list[float] = []
        self.cuts: list[float] = []
        self.stops: list[float] = []
        self.spoken: list[tuple[str, float]] = []
        self.actions: list[tuple[float, Callable[[], None]]] = []

        engine = load_engine(f"super_speech_engine_chime_{tmp_path.name}")
        configure_runtime(engine, tmp_path)
        engine.SIGNAL_TICK = self.TICK
        engine.WAIT_FOR_QUIET.touch()
        clock = SimpleNamespace(
            **{**vars(time), "monotonic": lambda: self.now, "sleep": self.sleep}
        )
        engine.time = clock
        monkeypatch.setattr(other_audio, "time", clock)
        monkeypatch.setattr(waiting_chime, "time", clock)
        engine.user_is_dictating = lambda: self.dictating(self.now)
        engine.playback_control = engine.LivePlaybackControl(
            lambda: self.paused(self.now)
        )
        self.monitor = OtherAudioMonitor(
            SimpleNamespace(peak=lambda: self.film(self.now)),
            active=engine._should_watch_other_audio,
            log=engine.log,
        )
        engine.other_audio_monitor = self.monitor
        self.chime = WaitingChime(
            SimpleNamespace(
                start=self.sound_chime,
                cut=lambda: self.cuts.append(self.now),
                stop=lambda: self.stops.append(self.now),
            ),
            enabled=lambda: not engine.WAITING_CHIME_OFF.exists(),
            log=engine.log,
        )
        engine.waiting_chime = self.chime
        self.engine = engine
        self.state = engine.State()

    def sound_chime(self, peak: float) -> None:
        self.chimes.append(self.now)
        self.chime_peaks.append(peak)

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.monitor.sample()
        while self.actions and self.actions[0][0] <= self.now:
            self.actions.pop(0)[1]()

    def queue(self, number: int) -> Path:
        path = self.engine.QUEUE / f"{number:03}-sp_{number:032x}-af_heart-say.txt"
        path.write_text(f"Text {number}", encoding="utf-8")
        self.engine._record_claim(self.state, path)
        return path

    def say(self, path: Path, pieces: int = 1) -> str:
        """Do what the engine loop does for one Speechicle."""
        outcome = None
        if not self.engine.was_started_by_hand(self.state, path.name):
            outcome = self.engine.gap_wait(0.0, queue.Queue(), self.state)
        if outcome is None:
            assert self.engine.start_current_playback(
                self.state, path.name, path.read_text(encoding="utf-8")
            )
            for piece in range(pieces):
                outcome = self.play_piece(path, later=piece > 0)
        self.engine.finish_chunk_playback(path, outcome, True, self.state)
        return outcome

    def play_piece(self, path: Path, *, later: bool) -> str:
        desk = self

        class Stream:
            active = False

            def __init__(self, *, callback, finished_callback, **_settings) -> None:
                self.callback = callback
                self.finished_callback = finished_callback

            def start(self) -> None:
                assert desk.stops[-1:] == [desk.now], "the chime could overlap speech"
                desk.spoken.append((path.name, desk.now))
                for _ in range(int(desk.PIECE_S / desk.TICK)):
                    desk.sleep(desk.TICK)
                with pytest.raises(CallbackStop):
                    self.callback(np.empty((8, 1), dtype=np.float32), 8, None, None)
                self.finished_callback()

            def close(self) -> None:
                pass

        return self.engine.play_one(
            SimpleNamespace(CallbackStop=CallbackStop, OutputStream=Stream),
            path,
            np.ones(4, dtype=np.float32),
            1000,
            "piece",
            queue.Queue(),
            self.state,
            hold_for_quiet=later,
        )


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Desk:
    return Desk(monkeypatch, tmp_path)


def test_a_film_that_holds_speech_is_announced_and_once_more_ten_seconds_later(
    desk: Desk,
) -> None:
    desk.film = lambda now: now < 40

    assert desk.say(desk.queue(1)) == "done"

    [first, second] = desk.chimes
    assert 1.0 <= first <= 1.2
    assert 10.0 <= second - first <= 10.1
    [(_name, spoken)] = desk.spoken
    assert 40.9 <= spoken <= 41.1


@pytest.mark.parametrize(("film", "chime"), [(0.01, 0.1), (0.4, 0.4), (1.0, 0.6)])
def test_the_chime_is_as_loud_as_the_film_within_limits(
    desk: Desk, film: float, chime: float
) -> None:
    # Every other read falls between two words, where the film is almost silent
    desk.film = lambda now: film if round(now / desk.TICK) % 2 else 0.004
    desk.actions = [(5.0, desk.engine.SKIP.touch)]

    desk.say(desk.queue(1))

    assert desk.chime_peaks == [chime]


@pytest.mark.parametrize(("before", "after"), [(0.2, 0.5), (0.5, 0.2)])
def test_the_second_chime_follows_a_film_that_changed(
    desk: Desk, before: float, after: float
) -> None:
    desk.film = lambda now: 0.0 if now > 15 else after if now > 9 else before

    desk.say(desk.queue(1))

    assert desk.chime_peaks == [before, after]


def test_a_silent_room_makes_speech_wait_without_a_chime(desk: Desk) -> None:
    desk.say(desk.queue(1))

    [(_name, spoken)] = desk.spoken
    assert spoken >= 1.0
    assert desk.chimes == []


def test_a_notification_sound_holds_speech_without_a_chime(desk: Desk) -> None:
    desk.film = lambda now: 0.4 < now < 1.2

    desk.say(desk.queue(1))

    assert 2.0 < desk.spoken[0][1] < 2.4
    assert desk.chimes == []


def test_two_short_sounds_far_apart_are_not_one_lasting_sound(desk: Desk) -> None:
    # Dictation keeps speech waiting, so the second sound falls into the same wait
    desk.dictating = lambda now: now < 5.2
    desk.film = lambda now: 0.3 < now < 0.8 or 5.0 < now < 5.5

    desk.say(desk.queue(1))

    assert desk.spoken[0][1] > 6.0
    assert desk.chimes == []


def test_short_pauses_in_the_film_do_not_repeat_the_chime(desk: Desk) -> None:
    # Two seconds of talk, then 0.8 seconds of silence, over and over
    desk.film = lambda now: now < 10 and now % 2.8 < 2.0

    desk.say(desk.queue(1))

    assert len(desk.chimes) == 1
    assert desk.spoken[0][1] > 9


def test_a_text_that_takes_over_from_a_skipped_one_does_not_chime_again(
    desk: Desk,
) -> None:
    first, second = desk.queue(1), desk.queue(2)
    desk.film = lambda now: now < 10
    desk.actions = [(5.0, desk.engine.SKIP.touch)]

    assert desk.say(first) == "skip"
    desk.say(second)

    assert len(desk.chimes) == 1
    assert [name for name, _at in desk.spoken] == [second.name]


def test_deleting_the_held_text_leaves_the_next_waiting_without_another_chime(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(desk.engine, "engine_is_running", lambda: True)
    first, second = desk.queue(1), desk.queue(2)
    desk.film = lambda now: now < 10

    def delete() -> None:
        request_mutation(desk.engine, "archive", id=speechicle_id(desk.engine, first))

    desk.actions = [(5.0, delete)]
    desk.say(first)
    desk.say(second)

    assert [name for name, _ in desk.spoken] == [second.name]
    assert desk.spoken[0][1] > 10
    assert (desk.engine.SPOKEN / first.name).exists()
    assert len(desk.chimes) == 1


def test_a_new_wait_after_speech_chimes_again(desk: Desk) -> None:
    first, second = desk.queue(1), desk.queue(2)
    desk.film = lambda now: now < 10 or 12 < now < 20

    desk.say(first)
    desk.say(second)

    assert len(desk.chimes) == 2


def test_a_new_wait_after_the_queue_emptied_chimes_again(desk: Desk) -> None:
    desk.film = lambda now: now < 14
    desk.actions = [(5.0, desk.engine.SKIP.touch)]

    assert desk.say(desk.queue(1)) == "skip"
    assert not desk.engine._speech_is_queued()
    desk.chime.queue_emptied()
    assert desk.cuts == [desk.now]
    desk.say(desk.queue(2))

    assert len(desk.chimes) == 2


def test_speech_waits_two_hours_for_a_film_to_end_with_two_chimes(desk: Desk) -> None:
    desk.engine.SIGNAL_TICK = 0.5
    film_ends = 2 * 60 * 60
    desk.film = lambda now: now < film_ends

    assert desk.say(desk.queue(1)) == "done"

    assert len(desk.chimes) == 2
    [(_name, spoken)] = desk.spoken
    assert film_ends < spoken <= film_ends + 2


def test_dictations_during_one_long_wait_do_not_add_up_to_the_limit(desk: Desk) -> None:
    desk.engine.DICTATION_WAIT_MAX_S = 5.0
    desk.dictating = lambda now: 2 < now < 5 or 8 < now < 11 or 27 < now < 31
    desk.film = lambda now: now < 28

    desk.say(desk.queue(1))

    assert desk.spoken[0][1] >= 31


def test_a_dictation_mark_that_never_lapses_does_not_end_the_wait_for_a_film(
    desk: Desk,
) -> None:
    desk.engine.DICTATION_WAIT_MAX_S = 5.0
    desk.dictating = lambda _now: True
    desk.film = lambda now: now < 20

    desk.say(desk.queue(1))

    assert desk.spoken[0][1] > 20
    assert desk.chimes == []


def test_a_film_that_starts_between_two_pieces_is_announced_once(desk: Desk) -> None:
    path = desk.queue(1)
    desk.film = lambda now: 2 < now < 12

    desk.say(path, pieces=3)

    assert len(desk.spoken) == 3
    assert len(desk.chimes) == 1
    assert desk.spoken[0][1] < desk.chimes[0] < desk.spoken[1][1]


def test_a_held_text_that_is_double_clicked_is_read_whole_and_the_next_one_waits(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(desk.engine, "engine_is_running", lambda: True)
    first, second = desk.queue(1), desk.queue(2)
    desk.film = lambda now: now < 40

    def double_click() -> None:
        request_mutation(
            desk.engine,
            "play",
            id=speechicle_id(desk.engine, first),
            voice=None,
            restart=True,
        )

    desk.actions = [(5.0, double_click)]

    assert desk.say(first) == "select"
    assert desk.spoken == []
    assert desk.say(first, pieces=3) == "done"

    assert [name for name, _at in desk.spoken] == [first.name] * 3
    assert desk.spoken[-1][1] < 5 + 3 * desk.PIECE_S
    assert len(desk.chimes) == 1

    assert desk.say(second) == "done"

    assert desk.spoken[-1][0] == second.name
    assert desk.spoken[-1][1] > 40


def test_a_text_started_by_hand_still_waits_for_dictation_between_pieces(desk: Desk) -> None:
    path = desk.queue(1)
    desk.engine.replace_current_projection(
        desk.state, path.name, "Text 1", started_by_hand=True
    )
    desk.film = lambda now: now < 40
    desk.dictating = lambda now: 1 < now < 10

    desk.say(path, pieces=2)

    [(_name, first), (_same_name, second)] = desk.spoken
    assert first == 0
    assert 10 <= second <= 10.2


def test_dictation_alone_makes_no_sound(desk: Desk) -> None:
    desk.dictating = lambda now: now < 10

    desk.say(desk.queue(1))

    assert desk.spoken[0][1] >= 10
    assert desk.chimes == []


def test_a_film_still_playing_when_dictation_ends_is_announced_then(
    desk: Desk,
) -> None:
    desk.dictating = lambda now: now < 10
    desk.film = lambda now: now < 15

    desk.say(desk.queue(1))

    [chime] = desk.chimes
    assert 10.0 <= chime <= 10.2


@pytest.mark.parametrize("block", ["dictating", "paused"])
@pytest.mark.parametrize("ends_after_film", [0.3, 0.8])
def test_a_film_that_stopped_before_the_block_ended_is_not_announced(
    desk: Desk, block: str, ends_after_film: float
) -> None:
    desk.film = lambda now: now < 10
    setattr(desk, block, lambda now: now < 10 + ends_after_film)

    desk.say(desk.queue(1))

    assert desk.chimes == []


def test_dictation_that_starts_cuts_the_chime_off(desk: Desk) -> None:
    desk.film = lambda now: now < 10
    desk.dictating = lambda now: bool(desk.chimes) and now < 5

    desk.say(desk.queue(1))

    assert len(desk.chimes) == 1
    assert desk.cuts[0] - desk.chimes[0] <= 2 * desk.TICK


def test_paused_speech_chimes_only_once_resumed(desk: Desk) -> None:
    desk.paused = lambda now: now < 10
    desk.film = lambda now: now < 15

    desk.say(desk.queue(1))

    [chime] = desk.chimes
    assert 10.0 <= chime <= 10.2


@pytest.mark.parametrize("later_piece", [False, True])
def test_quiet_while_paused_does_not_end_the_wait(
    desk: Desk, later_piece: bool
) -> None:
    # The film falls silent for a while during the pause, then plays on past Resume
    desk.film = lambda now: 2 < now < 10 or 13 < now < 30
    desk.paused = lambda now: 8 < now < 20
    path = desk.queue(1)
    if not later_piece:
        desk.now = 3.0

    desk.say(path, pieces=2 if later_piece else 1)

    assert desk.spoken[-1][1] > 30


def test_resume_in_a_quiet_room_speaks_at_once(desk: Desk) -> None:
    desk.film = lambda now: now < 5
    desk.paused = lambda now: 3 < now < 20

    desk.say(desk.queue(1))

    assert 20 <= desk.spoken[0][1] <= 20.2


def test_the_setting_turns_the_chime_off(desk: Desk) -> None:
    desk.engine.WAITING_CHIME_OFF.touch()
    desk.film = lambda now: now < 10

    desk.say(desk.queue(1))

    assert desk.spoken[0][1] >= 10
    assert desk.chimes == []


def test_the_chime_is_short_starts_and_ends_softly_and_stays_below_its_peak() -> None:
    peak = 0.5
    audio = render_chime(peak)

    assert audio.dtype == np.float32
    assert 0.4 <= len(audio) / SAMPLE_RATE <= 0.7
    assert abs(float(np.abs(audio).max()) - peak) < 0.001
    # The first and last two milliseconds are nearly silent, so neither clicks
    edge = SAMPLE_RATE // 500
    assert np.abs(audio[:edge]).max() < peak / 10
    assert np.abs(audio[-edge:]).max() < peak / 100


class FakeDevice:
    """Stand in for sounddevice, pulling blocks on a thread as a real device does."""

    CallbackStop = CallbackStop

    def __init__(self, *, takes_audio: bool = True) -> None:
        self.takes_audio = takes_audio
        self.blocks: list[np.ndarray] = []
        self.events: list[str] = []
        device = self

        class OutputStream:
            def __init__(self, *, callback, finished_callback, blocksize, **_settings):
                self.callback = callback
                self.finished_callback = finished_callback
                self.blocksize = blocksize
                self.aborted = threading.Event()

            def start(self) -> None:
                device.events.append("start")
                if device.takes_audio:
                    threading.Thread(target=self.pull, daemon=True).start()

            def pull(self) -> None:
                while not self.aborted.wait(0.001):
                    block = np.empty((self.blocksize, 1), dtype=np.float32)
                    try:
                        self.callback(block, self.blocksize, None, None)
                    except CallbackStop:
                        return self.finished_callback()
                    finally:
                        device.blocks.append(block)

            def abort(self) -> None:
                device.events.append("abort")
                self.aborted.set()

            def close(self) -> None:
                device.events.append("close")

        self.OutputStream = OutputStream


def wait_until(done: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not done():
        assert time.monotonic() < deadline, "this never happened"
        time.sleep(0.005)


def wait_until_closed(device: FakeDevice) -> None:
    wait_until(lambda: device.events[-1:] == ["close"])


@pytest.mark.parametrize("silent", [False, True])
def test_the_player_plays_the_whole_chime_and_closes_its_stream(
    monkeypatch: pytest.MonkeyPatch, silent: bool
) -> None:
    device = FakeDevice()
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    player = ChimePlayer(silent=silent, log=pytest.fail)

    player.start(0.5)
    wait_until_closed(device)

    assert device.events == ["start", "close"]
    played = np.concatenate(device.blocks)[:, 0]
    expected = render_chime(0.5)
    np.testing.assert_array_equal(
        played[: len(expected)], np.zeros_like(expected) if silent else expected
    )


def test_stopping_the_player_closes_its_stream_before_speech_opens_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = FakeDevice(takes_audio=False)
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    player = ChimePlayer(silent=False, log=pytest.fail)
    player.start(0.5)
    wait_until(lambda: bool(device.events))

    player.stop()

    assert device.events == ["start", "abort", "close"]


def test_a_chime_cut_while_its_device_opens_never_sounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = FakeDevice()
    opening, may_open = threading.Event(), threading.Event()
    open_stream = device.OutputStream

    def open_slowly(**settings):
        opening.set()
        assert may_open.wait(5)
        return open_stream(**settings)

    device.OutputStream = open_slowly
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    player = ChimePlayer(silent=False, log=pytest.fail)
    player.start(0.5)
    assert opening.wait(5)

    player.cut()
    may_open.set()
    wait_until_closed(device)

    assert device.events == ["close"]


def test_the_player_gives_up_on_a_device_that_takes_no_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(waiting_chime, "PLAY_LIMIT_S", 0.05)
    device = FakeDevice(takes_audio=False)
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    messages: list[str] = []
    player = ChimePlayer(silent=False, log=messages.append)

    player.start(0.5)
    wait_until_closed(device)

    assert device.events == ["start", "abort", "close"]
    assert messages == ["waiting chime given up: the device was too slow"]


def test_a_broken_device_costs_only_the_chime(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_device(**_settings):
        raise RuntimeError("no audio device")

    monkeypatch.setitem(
        sys.modules,
        "sounddevice",
        SimpleNamespace(CallbackStop=CallbackStop, OutputStream=no_device),
    )
    messages: list[str] = []
    player = ChimePlayer(silent=False, log=messages.append)

    player.start(0.5)
    wait_until(lambda: bool(messages))

    assert messages == ["waiting chime failed: no audio device"]


def test_status_says_the_same_before_and_during_the_chime(desk: Desk) -> None:
    desk.film = lambda now: now < 5
    statuses: list[tuple[int, dict]] = []

    def read_status() -> None:
        desk.engine.publish_status(desk.state, force=True)
        status = json.loads(desk.engine.STATUS.read_text(encoding="utf-8"))
        del status["updated_at"]
        statuses.append((len(desk.chimes), status))

    desk.actions = [(0.8, read_status), (1.5, read_status)]
    desk.say(desk.queue(1))

    [(chimes_before, before), (chimes_during, during)] = statuses
    assert (chimes_before, chimes_during) == (0, 1)
    assert before["waiting_for_quiet"] is True
    assert during == before


@pytest.mark.parametrize("queued", [False, True])
def test_the_engine_loop_ends_the_wait_only_when_no_speech_is_queued(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, queued: bool
) -> None:
    engine = load_engine(f"super_speech_engine_chime_loop_{queued}")
    configure_runtime(engine, tmp_path)
    engine.MODEL_PATH = engine.VOICES_PATH = tmp_path / "model"
    engine.MODEL_PATH.touch()
    monkeypatch.setitem(
        sys.modules,
        "sounddevice",
        SimpleNamespace(play=lambda *_args: None, wait=lambda: None),
    )
    voices = SimpleNamespace(from_session=lambda *_args: voices, get_voices=list)
    monkeypatch.setitem(sys.modules, "kokoro_onnx", SimpleNamespace(Kokoro=voices))
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(
            SessionOptions=lambda: SimpleNamespace(add_session_config_entry=lambda *_a: None),
            InferenceSession=lambda *_a, **_k: None,
        ),
    )
    monkeypatch.setattr(engine, "warmup", lambda _kokoro: None)
    # The queued speech is still being prepared, so the loop has nothing to play
    monkeypatch.setattr(engine, "synth_worker", lambda *_args: None)
    if queued:
        path = engine.QUEUE / f"001-sp_{1:032x}-af_heart-say.txt"
        path.write_text("Still being prepared", encoding="utf-8")
    emptied: list[bool] = []
    engine.waiting_chime = SimpleNamespace(queue_emptied=lambda: emptied.append(True))
    heartbeat = engine.heartbeat
    idle_passes: list[bool] = []

    def interrupt_the_second_idle_pass(**options: bool) -> None:
        heartbeat(**options)
        idle_passes.append(True)
        if len(idle_passes) == 2:
            engine.INTERRUPT.touch()

    monkeypatch.setattr(engine, "heartbeat", interrupt_the_second_idle_pass)

    engine.run_engine_loop()

    assert len(idle_passes) == 2
    assert bool(emptied) is not queued


def test_the_running_engine_stops_the_chime_on_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = load_engine("super_speech_engine_chime_serve")
    configure_runtime(engine, tmp_path)
    stopped: list[bool] = []
    player = SimpleNamespace(
        cut=lambda: None,
        stop=lambda: stopped.append(engine.waiting_chime is not None),
    )
    monkeypatch.setattr(engine, "SILENT", True)
    silent: list[bool] = []

    def make_player(**settings):
        silent.append(settings["silent"])
        return player

    monkeypatch.setattr(engine, "ChimePlayer", make_player)
    monkeypatch.setattr(engine, "system_capture_devices", lambda: None)
    monkeypatch.setattr(
        engine,
        "system_other_audio",
        lambda _pid: SimpleNamespace(peak=lambda: 0.0),
    )

    monkeypatch.setattr(engine, "run_engine_loop", lambda *_args: None)

    engine.serve()

    assert silent == [True]
    assert stopped == [True]
    assert engine.waiting_chime is None


class FakeCoreAudio:
    """Two apps as Windows reports them: a film player and one that always listens.

    It answers the calls `other_audio` makes, and the ones that would show the
    second app's open microphone.
    """

    E_RENDER, E_CAPTURE = 0, 1
    PVOID = None

    def __init__(self, film: Callable[[], bool]) -> None:
        self.film = film

    def join_com(self) -> None: ...

    def release(self, _pointer: object) -> None: ...

    def create_device_enumerator(self) -> str:
        return "enumerator"

    def active_devices(self, _enumerator: object, flow: int):
        yield ("device", flow)

    def activate(self, device: tuple[str, int], _iid: object) -> tuple[str, int]:
        return ("manager", device[1])

    def query_interface(self, session: tuple[str, int], _iid: object) -> tuple[str, int]:
        return ("control or meter", session[1])

    def out_pointer(self, invoke: Callable[[list], object]) -> object:
        result: list[object] = []
        invoke(result)
        return result[0]

    def call(self, pointer: tuple[str, int], slot: int, *_types: object):
        kind, flow = pointer

        def method(*args) -> None:
            if (kind, slot) == ("manager", 5):
                args[0].append(("sessions", flow))
            elif (kind, slot) == ("sessions", 3):
                args[0]._obj.value = 1  # One app on this device
            elif (kind, slot) == ("sessions", 4):
                args[1].append(("session", flow))
            elif (kind, slot) == ("control or meter", 14):
                args[0]._obj.value = 0  # Not the engine's process
            elif (kind, slot) == ("control or meter", 3):
                loud = flow == self.E_CAPTURE or self.film()
                args[0]._obj.value = 0.5 if loud else 0.0
            elif (kind, slot) == ("session", 3):
                args[0]._obj.value = 1  # Active, so an open microphone records
            else:
                raise AssertionError(f"unexpected call to {kind} slot {slot}")

        return method


@pytest.mark.skipif(sys.platform != "win32", reason="reads Windows audio meters")
def test_a_film_chimes_once_beside_an_open_microphone_and_counts_as_no_speech(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = load_engine("super_speech_engine_chime_open_microphone")
    configure_runtime(engine, tmp_path)
    engine.WAIT_FOR_QUIET.touch()
    path = engine.QUEUE / f"001-sp_{1:032x}-af_heart-say.txt"
    path.write_text("Held", encoding="utf-8")
    film_ends = time.monotonic() + 2.5
    monkeypatch.setattr(
        other_audio, "windows_audio", FakeCoreAudio(lambda: time.monotonic() < film_ends)
    )
    monkeypatch.setattr(engine, "system_capture_devices", lambda: None)
    # The chime stays on this device for two seconds, long enough to be noticed
    device = FakeDevice(takes_audio=False)
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    outcomes: list[str | None] = []

    def hold_the_speechicle(*_args: object) -> None:
        outcomes.append(engine.gap_wait(0.0, queue.Queue(), engine.State()))

    monkeypatch.setattr(engine, "run_engine_loop", hold_the_speechicle)

    engine.serve()

    assert outcomes == [None]
    assert device.events == ["start", "abort", "close"]
    assert not engine.AUDIBLE_SPANS.exists()
