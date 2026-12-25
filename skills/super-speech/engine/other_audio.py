"""Notice when other apps play sound, so speech can wait for quiet.

Windows keeps a level meter for each audio session, which is one app's sound
on one output device. Reading those meters while skipping the engine's own
process separates other apps' sound from Super Speech's. Capturing the mixed
speaker output could not, because Super Speech is part of that mix.
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from typing import Protocol

# Pauses between words and sentences are shorter, so they do not count as quiet
QUIET_S = 1.0
# Sparse samples can miss the sound on both sides of a pause and mistake it for
# quiet. One read costs about 2 ms of CPU, so sampling runs only while needed.
POLL_INTERVAL_S = 0.05
# Sound heard this recently is still playing, give or take a few samples
STILL_PLAYING_S = 0.2
# About -50 dBFS; a session below it counts as silent
SILENCE_PEAK = 0.003


class OtherAudio(Protocol):
    def playing(self) -> bool:
        """Return whether any other app is producing sound right now."""


class OtherAudioMonitor:
    """Remember when other apps last made sound, sampled on one thread.

    Sampling runs only while `active` is true, which the engine limits to when
    the setting is on and speech is queued, so an idle engine reads no meters.
    Quiet counts only from when sampling began, so speech that arrives while
    sampling was off waits for one full observed quiet period.
    """

    def __init__(
        self,
        other_audio: OtherAudio,
        *,
        active: Callable[[], bool],
        log: Callable[[str], None],
        poll_interval: float = POLL_INTERVAL_S,
    ) -> None:
        self._other_audio = other_audio
        self._active = active
        self._log = log
        self._poll_interval = poll_interval
        self._sampling_since: float | None = None
        # When the sound last heard began; pauses shorter than QUIET_S do not end it
        self._heard_since = -float("inf")
        self._last_heard = -float("inf")
        self._read_failed = False
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run,
            name="super-speech-other-audio",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def should_wait(self) -> bool:
        """Whether speech should wait because it has not been quiet for `QUIET_S`."""
        if not self._active():
            return False
        since = self._sampling_since
        if since is None:
            # The sampler has not noticed the queued speech yet
            return True
        return time.monotonic() - max(since, self._last_heard) < QUIET_S

    def sound_is_lasting(self) -> bool:
        """Whether another app is playing and has been for at least `QUIET_S`.

        `should_wait` is also true before the first quiet period has been seen and
        after sound has stopped, such as a short notification. This is false then.
        """
        return (
            time.monotonic() - self._last_heard < STILL_PLAYING_S
            and self._last_heard - self._heard_since >= QUIET_S
        )

    def _run(self) -> None:
        while not self._stopping.wait(self._poll_interval):
            self.sample()

    def sample(self) -> None:
        """Read the meters once, if anything needs to know."""
        if not self._active():
            self._sampling_since = None
            return
        if self._sampling_since is None:
            self._sampling_since = time.monotonic()
        try:
            playing = self._other_audio.playing()
        except OSError as error:
            # A failed read counts as quiet, so a broken meter never blocks speech
            if not self._read_failed:
                self._log(f"other audio check failed: {error}")
            self._read_failed = True
            return
        self._read_failed = False
        if playing:
            now = time.monotonic()
            if now - self._last_heard >= QUIET_S:
                self._heard_since = now
            self._last_heard = now


def system_other_audio(own_process_id: int) -> WindowsOtherAudio | None:
    """Return this platform's meter for other apps' sound, or None when unsupported."""
    if sys.platform == "win32":
        return WindowsOtherAudio(own_process_id)
    return None


class WindowsOtherAudio:
    """Read every active device's per-app audio sessions, except one process's."""

    def __init__(self, own_process_id: int) -> None:
        self._own_process_id = own_process_id
        self._com_threads = threading.local()

    def playing(self) -> bool:
        return self._any_session(windows_audio.E_RENDER, _session_playing)

    def recording(self) -> bool:
        """Return whether any other app is recording from a microphone right now."""
        return self._any_session(windows_audio.E_CAPTURE, _session_active)

    def _any_session(self, flow: int, matches: Callable[[int], bool]) -> bool:
        # Setting up COM costs most of a read, so each thread does it once and
        # keeps it; the threads that read last as long as the engine
        if not getattr(self._com_threads, "joined", False):
            windows_audio.join_com()
            self._com_threads.joined = True
        enumerator = windows_audio.create_device_enumerator()
        try:
            devices = windows_audio.active_devices(enumerator, flow)
            try:
                return any(self._device_matches(device, matches) for device in devices)
            finally:
                devices.close()
        finally:
            windows_audio.release(enumerator)

    def _device_matches(self, device: int, matches: Callable[[int], bool]) -> bool:
        manager = windows_audio.activate(device, _IID_IAUDIO_SESSION_MANAGER2)
        try:
            sessions = windows_audio.out_pointer(
                lambda out: windows_audio.call(manager, 5, windows_audio.PVOID)(out)
            )
            try:
                count = ctypes.c_int()
                windows_audio.call(sessions, 3, windows_audio.PVOID)(ctypes.byref(count))
                for index in range(count.value):
                    session = windows_audio.out_pointer(
                        lambda out: windows_audio.call(
                            sessions, 4, ctypes.c_int, windows_audio.PVOID
                        )(index, out)
                    )
                    try:
                        if not self._is_own(session) and matches(session):
                            return True
                    finally:
                        windows_audio.release(session)
                return False
            finally:
                windows_audio.release(sessions)
        finally:
            windows_audio.release(manager)

    def _is_own(self, session: int) -> bool:
        control = windows_audio.query_interface(session, _IID_IAUDIO_SESSION_CONTROL2)
        try:
            process_id = wintypes.DWORD()
            windows_audio.call(control, 14, windows_audio.PVOID)(ctypes.byref(process_id))
        finally:
            windows_audio.release(control)
        return process_id.value == self._own_process_id


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    import windows_audio

    _IID_IAUDIO_SESSION_MANAGER2 = windows_audio.GUID(
        "{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}"
    )
    _IID_IAUDIO_SESSION_CONTROL2 = windows_audio.GUID(
        "{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}"
    )
    _IID_IAUDIO_METER_INFORMATION = windows_audio.GUID(
        "{C02216F6-8C67-4B5B-9D00-D008E73E0064}"
    )
    _AUDIO_SESSION_STATE_ACTIVE = 1

    def _session_playing(session: int) -> bool:
        meter = windows_audio.query_interface(session, _IID_IAUDIO_METER_INFORMATION)
        try:
            peak = ctypes.c_float()
            windows_audio.call(meter, 3, windows_audio.PVOID)(ctypes.byref(peak))
            return peak.value > SILENCE_PEAK
        finally:
            windows_audio.release(meter)

    def _session_active(session: int) -> bool:
        state = ctypes.c_int()
        windows_audio.call(session, 3, windows_audio.PVOID)(ctypes.byref(state))
        return state.value == _AUDIO_SESSION_STATE_ACTIVE
