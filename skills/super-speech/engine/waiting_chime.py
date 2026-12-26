"""Play a soft chime when another app's sound holds speech back.

Someone who watches a film or listens to music cannot see that a reply is
waiting for quiet. The chime says so, as loud as the film is at that moment,
and once more if speech still waits. They pause the film or go on.

`WaitingChime` decides when to sound and `ChimePlayer` makes the sound. The
engine's own process plays it, so `other_audio` does not mistake it for another
app. It is no Speechicle and no speech, so it never enters the queue, History,
status, or the audible spans that other apps read.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any, NamedTuple, Protocol

from pauseable_audio import PauseableAudio

SAMPLE_RATE = 24_000
# The chime's loudest sample equals the other app's, within these limits. Films
# keep most of their energy below these notes, so an equal peak stands out.
SOFTEST_PEAK = 0.1
LOUDEST_PEAK = 0.6
# How often a wait chimes, and how long after the first time
CHIMES_PER_WAIT = 2
CHIME_AGAIN_S = 10.0
ATTACK_S = 0.012
FADE_OUT_S = 0.12
# A device that is slow to open or to take audio must not sound the chime much later
PLAY_LIMIT_S = 2.0


class Partial(NamedTuple):
    """One sine in a note: its pitch as a multiple of the note's, level, and decay."""

    ratio: float
    level: float
    decay_s: float


# Two rising notes, F5 and C6, short and wooden like a marimba's: start in
# seconds and pitch in Hz
NOTES = ((0.0, 698.46), (0.14, 1046.50))
PARTIALS = (Partial(1, 1.0, 0.11), Partial(4, 0.18, 0.03))
LENGTH_S = 0.5


def render_chime(peak: float) -> Any:
    """Return the chime as mono float32 samples at `SAMPLE_RATE`."""
    import numpy as np

    times = np.arange(int(LENGTH_S * SAMPLE_RATE)) / SAMPLE_RATE
    audio = np.zeros_like(times)
    for start, pitch in NOTES:
        since = np.maximum(times - start, 0.0)
        attack = np.sin(np.minimum(since / ATTACK_S, 1.0) * np.pi / 2) ** 2
        for ratio, level, decay_s in PARTIALS:
            audio += (
                level
                * attack
                * np.exp(-since / decay_s)
                * np.sin(2 * np.pi * pitch * ratio * since)
            )
    left = (LENGTH_S - times) / FADE_OUT_S
    audio *= np.sin(np.minimum(left, 1.0) * np.pi / 2) ** 2
    return (audio * peak / np.abs(audio).max()).astype(np.float32)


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

    def start(self, peak: float) -> None:
        self.stop()
        self._stopping.clear()
        self._thread = threading.Thread(
            target=self._play,
            args=(peak,),
            name="super-speech-waiting-chime",
            daemon=True,
        )
        self._thread.start()

    def cut(self) -> None:
        self._stopping.set()

    def stop(self) -> None:
        self.cut()
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def _play(self, peak: float) -> None:
        deadline = time.monotonic() + PLAY_LIMIT_S
        try:
            import sounddevice as sd

            playback = PauseableAudio(render_chime(peak), sd.CallbackStop)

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
                while not playback.done.wait(0.02):
                    late = time.monotonic() >= deadline
                    if late:
                        self._log("waiting chime given up: the device was too slow")
                    if late or self._stopping.is_set():
                        stream.abort()
                        break
            finally:
                stream.close()
        except Exception as error:
            # Speech matters more than the chime, so a broken device only costs the chime
            self._log(f"waiting chime failed: {error}")


class Player(Protocol):
    def start(self, peak: float) -> None: ...

    def cut(self) -> None: ...

    def stop(self) -> None: ...


class WaitingChime:
    """Sound at most `CHIMES_PER_WAIT` times in each wait.

    A wait lasts until speech starts or the queue empties, so a Speechicle that
    joins the queue, or takes over from a skipped one, does not start over.
    """

    def __init__(
        self,
        player: Player,
        *,
        enabled: Callable[[], bool],
        log: Callable[[str], None],
    ) -> None:
        self._player = player
        self._enabled = enabled
        self._log = log
        # When this wait chimed
        self._chimed: list[float] = []

    def held(self, name: str | None, loudness: float) -> None:
        """Sound if this wait is due for it; only another app's sound holds `name`."""
        now = time.monotonic()
        due = not self._chimed or (
            len(self._chimed) < CHIMES_PER_WAIT
            and now - self._chimed[-1] >= CHIME_AGAIN_S
        )
        if not due or not self._enabled():
            return
        self._chimed.append(now)
        peak = min(max(loudness, SOFTEST_PEAK), LOUDEST_PEAK)
        self._log(f"waiting chime for {name} at {peak:.2f}")
        self._player.start(peak)

    def hush(self) -> None:
        """Cut off a chime that is still sounding, for dictation or Pause."""
        self._player.cut()

    def stop(self) -> None:
        self._player.stop()

    def speech_starting(self) -> None:
        self._player.stop()
        self._chimed.clear()

    def queue_emptied(self) -> None:
        self._player.cut()
        self._chimed.clear()
