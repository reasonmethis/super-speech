"""Play one soft chime when another app's sound starts to hold speech back.

Someone who watches a film or listens to music cannot see that a reply is
waiting for quiet. The chime says so once, and they pause the film or go on.

`WaitingChime` decides when to sound and `ChimePlayer` makes the sound. The
engine's own process plays it, so `other_audio` does not mistake it for another
app. It is no Speechicle, so it never enters the queue, History, or status.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any, NamedTuple, Protocol

from pauseable_audio import PauseableAudio

SAMPLE_RATE = 24_000
# About -12 dBFS at the loudest sample, whatever the voice's level is. Films keep
# most of their energy below these notes, so they carry without being loud.
PEAK = 0.25
ATTACK_S = 0.012
FADE_OUT_S = 0.12
# A device that takes no audio must not keep the chime counted as audible, which
# would keep microphones muted
PLAY_LIMIT_S = 2.0
# One look at the microphones costs a few ms, and the wait loop runs 50 times a second
MICROPHONE_CHECK_S = 0.25
# A call ends for the microphone and for the other person's voice at about the same
# time. Waiting this long shows whether sound goes on that is worth a chime.
SETTLE_S = 0.5


class Partial(NamedTuple):
    """One sine in a note: its pitch as a multiple of the note's, level, and decay."""

    ratio: float
    level: float
    decay_s: float


class ChimeSound(NamedTuple):
    notes: tuple[tuple[float, float], ...]
    """Start time in seconds and pitch in Hz of each note."""
    partials: tuple[Partial, ...]
    length_s: float


# Three rising notes, G5 C6 E6
CHIME = ChimeSound(
    notes=((0.0, 783.99), (0.11, 1046.50), (0.22, 1318.51)),
    partials=(Partial(1, 1.0, 0.16), Partial(2, 0.22, 0.09), Partial(3, 0.05, 0.05)),
    length_s=0.6,
)


def render_chime(sound: ChimeSound = CHIME) -> Any:
    """Return the chime as mono float32 samples at `SAMPLE_RATE`."""
    import numpy as np

    times = np.arange(int(sound.length_s * SAMPLE_RATE)) / SAMPLE_RATE
    audio = np.zeros_like(times)
    for start, pitch in sound.notes:
        since = np.maximum(times - start, 0.0)
        attack = np.sin(np.minimum(since / ATTACK_S, 1.0) * np.pi / 2) ** 2
        for ratio, level, decay_s in sound.partials:
            audio += (
                level
                * attack
                * np.exp(-since / decay_s)
                * np.sin(2 * np.pi * pitch * ratio * since)
            )
    left = (sound.length_s - times) / FADE_OUT_S
    audio *= np.sin(np.minimum(left, 1.0) * np.pi / 2) ** 2
    return (audio * PEAK / np.abs(audio).max()).astype(np.float32)


class ChimePlayer:
    """Play the chime on its own thread, so the wait keeps obeying Pause and Skip.

    Audio streams must not be opened or closed on two threads at once, so the
    engine calls `stop`, which waits for that thread, before it starts speech.
    `cut` ends the sound without waiting, because a device can be slow to open.
    """

    def __init__(self, *, silent: bool, log: Callable[[str], None]) -> None:
        self._silent = silent
        self._log = log
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    def audible(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> None:
        self.stop()
        self._stopping.clear()
        self._thread = threading.Thread(
            target=self._play, name="super-speech-waiting-chime", daemon=True
        )
        self._thread.start()

    def cut(self) -> None:
        self._stopping.set()

    def stop(self) -> None:
        self.cut()
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def _play(self) -> None:
        try:
            import sounddevice as sd

            playback = PauseableAudio(render_chime(), sd.CallbackStop)

            def output_callback(outdata, frames, time_info, status):
                try:
                    playback.callback(outdata, frames, time_info, status)
                finally:
                    if self._silent:
                        outdata.fill(0)

            stream = sd.OutputStream(
                samplerate=SAMPLE_RATE,
                channels=playback.channels,
                dtype=playback.audio.dtype,
                blocksize=int(SAMPLE_RATE * 0.02),
                callback=output_callback,
                finished_callback=playback.mark_done,
            )
            try:
                if self._stopping.is_set():
                    return
                stream.start()
                deadline = time.monotonic() + PLAY_LIMIT_S
                while not playback.done.wait(0.02):
                    if self._stopping.is_set() or time.monotonic() >= deadline:
                        stream.abort()
                        break
            finally:
                stream.close()
        except Exception as error:
            # Speech matters more than the chime, so a broken device only costs the chime
            self._log(f"waiting chime failed: {error}")


class Player(Protocol):
    def start(self) -> None: ...

    def cut(self) -> None: ...

    def stop(self) -> None: ...

    def audible(self) -> bool: ...


class WaitingChime:
    """Sound at most once in each wait.

    A wait lasts until speech starts or the queue empties, so a Speechicle that
    joins the queue, or takes over from a skipped one, does not sound again.
    Neither does a later piece of a Speechicle whose wait already sounded.
    """

    def __init__(
        self,
        player: Player,
        *,
        enabled: Callable[[], bool],
        microphone_recording: Callable[[], bool],
        log: Callable[[str], None],
    ) -> None:
        self._player = player
        self._enabled = enabled
        self._microphone_recording = microphone_recording
        self._log = log
        self._wait_sounded = False
        # The Speechicle that ended the last wait that sounded
        self._sounded_name: str | None = None
        self._next_microphone_check = -float("inf")
        # Since when nothing but the other app's sound holds speech, or None if unsure
        self._clear_since: float | None = -float("inf")
        self._check_failed = False

    def held(self, name: str | None) -> None:
        """Sound unless this wait already did; only another app's sound holds `name`."""
        if self._wait_sounded or name == self._sounded_name or not self._enabled():
            return
        now = time.monotonic()
        if now < self._next_microphone_check:
            return
        self._next_microphone_check = now + MICROPHONE_CHECK_S
        if self._recording():
            self._clear_since = None
            return
        if self._clear_since is None:
            self._clear_since = now
        if now - self._clear_since < SETTLE_S:
            return
        self._wait_sounded = True
        self._log(f"waiting chime for {name}")
        self._player.start()

    def hush(self) -> None:
        """Stay silent for dictation or Pause, cutting off a chime that sounds."""
        self._clear_since = None
        self._player.cut()

    def stop(self) -> None:
        self._player.stop()

    def speech_starting(self, name: str) -> None:
        self._player.stop()
        if self._wait_sounded:
            self._wait_sounded = False
            self._sounded_name = name

    def queue_emptied(self) -> None:
        self._wait_sounded = False
        self._sounded_name = None

    def audible(self) -> bool:
        return self._player.audible()

    def _recording(self) -> bool:
        try:
            recording = self._microphone_recording()
        except OSError as error:
            # Unknown counts as recording: a missed chime is better than a recorded one
            if not self._check_failed:
                self._log(f"microphone check failed: {error}")
            self._check_failed = True
            return True
        self._check_failed = False
        return recording
