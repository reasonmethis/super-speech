"""Render every voice family into samples for the same buffered audio player."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
from collections import OrderedDict
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np
    import onnxruntime
    import ptts
    import sherpa_onnx
    from kokoro_onnx import Kokoro
    from numpy.typing import NDArray

ALBA_VOICE = "piper_alba"
ALBA_DIRECTORY = "piper-alba"
ALBA_ARCHIVE_ROOT = "vits-piper-en_GB-alba-medium"
ALBA_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
    f"{ALBA_ARCHIVE_ROOT}.tar.bz2"
)
ALBA_SHA256 = "fcd45962906933eec4431d3688f7d74aaac8713c87c6717f91fd3b23463aa1a1"

CHOTU_DIRECTORY = "chotu"
CHOTU_MODEL = "chotu_tts_v0_3_fp32.onnx"
# Gradium's Phonon 31m with its stock voice, the voice WhisperPilot speaks with
PHONON_VOICE = "phonon_default"
PHONON_DIRECTORY = "phonon"
# The Windows x64 runtime is built for x86-64-v3 processors and would end the
# whole engine on an older one, so such a machine refuses the voice instead.
# Windows reports only AVX2 of that level's features; processors with AVX2
# also have the others (FMA, F16C), short of a VM that hides them selectively
PF_AVX2_INSTRUCTIONS_AVAILABLE = 40
# Only x64 Python on Windows loads that build. sysconfig reports it without
# the slow WMI query platform.machine() makes
PHONON_VOICE_AVAILABLE = (
    sysconfig.get_platform() != "win-amd64"
    or bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(PF_AVX2_INSTRUCTIONS_AVAILABLE))
)
# Two threads render faster than all eight cores of the test machine at half
# the CPU: each step is limited by memory, not computation
PHONON_THREADS = 2
# Across four short sentences the default voice measured 2.3 LU below af_heart
PHONON_GAIN = 10 ** (2.3 / 20)
PHONON_SHELF_HZ = 1500
PHONON_SHELF_DB = 5
PHONON_PEAK_LIMIT = 0.89  # Leave 1 dB of headroom for peaks between samples

# About eleven minutes of speech
RENDERED_AUDIO_BYTES = 64 * 1024 * 1024

# The default voice from Control Panel's Text to Speech dialog, rendered by System.Speech
WINDOWS_VOICE = "win_default"
WINDOWS_VOICE_AVAILABLE = sys.platform == "win32"
WINDOWS_SAMPLE_RATE = 22050

# Voices this machine cannot render, each with the reason given when one is requested
UNAVAILABLE_VOICES: dict[str, str] = {}
if not WINDOWS_VOICE_AVAILABLE:
    UNAVAILABLE_VOICES[WINDOWS_VOICE] = (
        f"{WINDOWS_VOICE} uses Windows' built-in speech and works only on Windows"
    )
if not PHONON_VOICE_AVAILABLE:
    UNAVAILABLE_VOICES[PHONON_VOICE] = f"{PHONON_VOICE} needs a processor with AVX2 on Windows"
# Reads one base64 UTF-8 line per request and answers with one base64 line of
# 16-bit mono PCM. Any error ends the helper, so a failed request never looks
# like silence.
WINDOWS_HELPER_SCRIPT = f"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo({WINDOWS_SAMPLE_RATE}, 'Sixteen', 'Mono')
while ($null -ne ($line = [Console]::In.ReadLine())) {{
    $stream = New-Object System.IO.MemoryStream
    $synth.SetOutputToAudioStream($stream, $format)
    $synth.Speak([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line)))
    $synth.SetOutputToNull()
    [Console]::Out.WriteLine([Convert]::ToBase64String($stream.ToArray()))
}}
"""


def install_alba_model(destination: Path) -> None:
    """Install the pinned Piper bundle, including its phonemizer data and notices."""
    # Every agent command loads this module, and only setup downloads
    import urllib.request

    marker = destination / "archive.sha256"
    if marker.is_file() and marker.read_text() == ALBA_SHA256:
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        archive = Path(temporary) / "alba.tar.bz2"
        with urllib.request.urlopen(ALBA_URL, timeout=60) as response, archive.open("wb") as output:
            shutil.copyfileobj(response, output)
        with archive.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        if digest != ALBA_SHA256:
            raise RuntimeError("Alba model download failed its SHA-256 check")
        with tarfile.open(archive) as bundle:
            bundle.extractall(temporary, filter="data")
        shutil.copytree(Path(temporary) / ALBA_ARCHIVE_ROOT, destination, dirs_exist_ok=True)
        # Write completion only after all model and phonemizer files are in place
        marker.write_text(ALBA_SHA256)


class WindowsSpeech:
    """Keep one hidden PowerShell process so each piece skips its startup cost."""

    def __init__(self) -> None:
        self.process: subprocess.Popen[str] | None = None

    def generate(self, text: str) -> tuple[NDArray[np.float32], int]:
        import numpy as np

        if self.process is None:
            # Windows PowerShell 5.1 ships with Windows and includes System.Speech
            system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
            self.process = subprocess.Popen(
                [
                    str(system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    WINDOWS_HELPER_SCRIPT,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                # The packaged engine cannot pass its own stderr on (WinError 50)
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="ascii",
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        process = self.process
        assert process.stdin is not None and process.stdout is not None
        try:
            process.stdin.write(base64.b64encode(text.encode()).decode() + "\n")
            process.stdin.flush()
            line = process.stdout.readline()
            if not line:
                raise RuntimeError("Windows speech helper exited")
            pcm = np.frombuffer(base64.b64decode(line.rstrip("\n"), validate=True), dtype="<i2")
        except Exception:
            # Start a fresh helper so a partial or stray reply cannot answer the next piece
            self.process = None
            process.kill()
            process.wait()
            raise
        return pcm.astype(np.float32) / 32768, WINDOWS_SAMPLE_RATE


class Chotu:
    """Render a complete player piece in one ONNX call with fresh decoder state."""

    def __init__(self, directory: Path):
        import numpy as np
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        self.session = CancellableSession(ort.InferenceSession(
            str(directory / CHOTU_MODEL), options, providers=["CPUExecutionProvider"]
        ))
        self.vocab = json.loads((directory / "vocab.json").read_text("utf-8"))
        self.voice_paths = {
            f"chotu_{path.stem}": path
            for path in (directory / "voices").glob("*.bin")
        }
        # The streaming graph expects attention caches, positions and vocoder
        # history. Each independent piece starts at zero, even after a voice change
        self.initial_state = {
            item.name: np.zeros(item.shape, dtype=np.int64 if item.type == "tensor(int64)" else np.float32)
            for item in self.session.get_inputs()
            if item.name not in {"voice_vec", "phoneme_chunk", "commit_len"}
        }

    def generate(self, phonemes: str, voice: str) -> tuple[NDArray[np.float32], int]:
        import numpy as np
        from kokoro_onnx.trim import trim

        # Chotu uses Misaki symbols for diphthongs and affricates. For example,
        # eSpeak's "aɪ" in "time" is a single "I" token in the training vocabulary
        for sound, symbol in (
            ("aɪ", "I"), ("aʊ", "W"), ("eɪ", "A"), ("ɔɪ", "Y"), ("oʊ", "O"),
            ("əʊ", "Q"), ("tʃ", "ʧ"), ("dʒ", "ʤ"), ("ɚ", "əɹ"), ("ɾ", "T"),
        ):
            phonemes = phonemes.replace(sound, symbol)
        if voice.startswith("chotu_a"):
            phonemes = phonemes.replace("ɜːɹ", "ɜɹ").replace("ɜː", "ɜɹ").replace("ː", "")
        ids = [self.vocab[c] for c in phonemes if c in self.vocab]
        if not ids:
            return np.empty(0, dtype=np.float32), 24000
        # Zero marks both sentence boundaries. Commit every token since there
        # is no following window that needs lookahead from this piece
        tokens = np.array([[0, *ids, 0]], dtype=np.int64)
        audio, = self.session.run([self.session.get_outputs()[0].name], {
            **self.initial_state,
            "phoneme_chunk": tokens,
            # Each speaker file holds 224 little-endian floats for one batch row
            "voice_vec": np.fromfile(self.voice_paths[voice], dtype="<f4").reshape(1, 224),
            "commit_len": np.array([tokens.shape[1]], dtype=np.int64),
        })
        # Remove the model's boundary pauses before the player adds its own gap
        samples, _ = trim(audio.reshape(-1))
        return samples, 24000


def _phonon_high_shelf(samples: NDArray[np.float32], rate: int) -> NDArray[np.float32]:
    """Lift speech presence with the same Q=0.5 high shelf as FFmpeg's highshelf."""
    import numpy as np

    if not samples.size:
        return samples
    # At Q=0.5 the shelf factors into two identical first-order shelves.
    # Each gets half the dB boost. Prewarp the midpoint for the bilinear transform.
    boost = 10 ** (PHONON_SHELF_DB / 40)
    corner = np.tan(np.pi * PHONON_SHELF_HZ / rate) * np.sqrt(boost)
    pole = (1 - corner) / (1 + corner)
    first = (boost + corner) / (1 + corner)
    # The impulse starts at 'first', then decays geometrically to give unity DC gain.
    # After 32 samples at 24 kHz the tail is below -120 dB. Combine both stages
    # once so NumPy can filter the piece without a Python loop over audio frames.
    tail = (1 - first) * (1 - pole) * pole ** np.arange(32)
    stage = np.r_[first, tail]
    kernel = np.convolve(stage, stage).astype(np.float32)
    return np.convolve(samples, kernel)[:len(samples)]


class RenderingCancelled(Exception):
    """Another thread ended this rendering because nobody waits for it any more."""


class CancellableSession:
    """An ONNX session whose current run another thread can end within milliseconds."""

    def __init__(self, session: onnxruntime.InferenceSession) -> None:
        self._session = session
        self._run_options: onnxruntime.RunOptions | None = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)

    def run(self, output_names: list[str] | None, inputs: dict[str, Any]) -> list[Any]:
        import onnxruntime as ort

        options = ort.RunOptions()
        self._run_options = options
        try:
            return self._session.run(output_names, inputs, options)
        except Exception as error:
            if options.terminate:
                raise RenderingCancelled from error
            raise
        finally:
            self._run_options = None

    def cancel(self) -> None:
        options = self._run_options
        if options is not None:
            options.terminate = True


class RenderedAudio:
    """Keep recently rendered pieces, so replaying and reordering need no new synthesis."""

    def __init__(self, max_bytes: int = RENDERED_AUDIO_BYTES) -> None:
        self.max_bytes = max_bytes
        self._bytes = 0
        self._pieces: OrderedDict[tuple[str, str], tuple[NDArray[np.float32], int]] = OrderedDict()

    def get(self, voice: str, text: str) -> tuple[NDArray[np.float32], int] | None:
        piece = self._pieces.get((voice, text))
        if piece is not None:
            self._pieces.move_to_end((voice, text))
        return piece

    def add(self, voice: str, text: str, audio: NDArray[np.float32], sample_rate: int) -> None:
        previous = self._pieces.pop((voice, text), None)
        if previous is not None:
            self._bytes -= previous[0].nbytes
        self._pieces[voice, text] = (audio, sample_rate)
        self._bytes += audio.nbytes
        while self._bytes > self.max_bytes:
            _, (dropped, _) = self._pieces.popitem(last=False)
            self._bytes -= dropped.nbytes


class SpeechSynthesizer:
    """Keep model choice separate from splitting, buffering, and sample-accurate pause."""

    def __init__(self, kokoro: Kokoro, models: Path):
        self.rendered = RenderedAudio()
        self.kokoro = kokoro
        self.models = models
        self.alba: sherpa_onnx.OfflineTts | None = None
        self.phonon: ptts.TTS | None = None
        self.chotu: Chotu | None = None
        self.windows = WindowsSpeech()

    def cancel(self) -> None:
        """End a Kokoro or Chotu rendering early; the other voices finish theirs."""
        for session in (self.kokoro.sess, self.chotu and self.chotu.session):
            if isinstance(session, CancellableSession):
                session.cancel()

    def create(
        self, text: str, *, voice: str, speed: float, lang: str
    ) -> tuple[NDArray[np.float32], int]:
        """Return the audio for one piece, rendering it only if it is not kept yet.

        The engine always asks for the same speed and language.
        """
        if voice == WINDOWS_VOICE:
            # The user can pick another Windows voice at any time
            return self.render(text, voice=voice, speed=speed, lang=lang)
        kept = self.rendered.get(voice, text)
        if kept is not None:
            return kept
        audio, sample_rate = self.render(text, voice=voice, speed=speed, lang=lang)
        # Silence takes no room, so the size limit would never drop it
        if audio.size:
            self.rendered.add(voice, text, audio, sample_rate)
        return audio, sample_rate

    def render(
        self, text: str, *, voice: str, speed: float, lang: str
    ) -> tuple[NDArray[np.float32], int]:
        # Speech already stored with such a voice reaches here only when
        # Kokoro's voices could not be listed, which turns off the engine's
        # fallback to the default voice. Loading Phonon without AVX2 would
        # end the whole engine, so refuse here too
        if voice in UNAVAILABLE_VOICES:
            raise RuntimeError(UNAVAILABLE_VOICES[voice])
        if voice == WINDOWS_VOICE:
            # The engine always requests speed 1.0, which is the Windows default rate
            return self.windows.generate(text)
        if voice == PHONON_VOICE:
            return self.create_phonon(text)
        if voice.startswith("chotu_"):
            if self.chotu is None:
                self.chotu = Chotu(self.models / CHOTU_DIRECTORY)
            accent = "en-gb" if voice.startswith("chotu_b") else "en-us"
            return self.chotu.generate(self.kokoro.tokenizer.phonemize(text, accent), voice)
        if voice != ALBA_VOICE:
            return self.kokoro.create(text, voice=voice, speed=speed, lang=lang)
        if self.alba is None:
            import sherpa_onnx as so

            directory = self.models / ALBA_DIRECTORY
            # Load Alba on first use; cap its CPU work independently of Kokoro
            self.alba = so.OfflineTts(so.OfflineTtsConfig(
                model=so.OfflineTtsModelConfig(
                    vits=so.OfflineTtsVitsModelConfig(
                        model=str(directory / "en_GB-alba-medium.onnx"),
                        tokens=str(directory / "tokens.txt"),
                        data_dir=str(directory / "espeak-ng-data"),
                    ),
                    num_threads=2,
                    provider="cpu",
                ),
            ))
        audio = self.alba.generate(text, sid=0, speed=speed)
        import numpy as np

        # Convert sherpa's Python list to the float32 array used by the audio player
        return np.asarray(audio.samples, dtype=np.float32), audio.sample_rate

    def create_phonon(self, text: str) -> tuple[NDArray[np.float32], int]:
        import numpy as np

        if self.phonon is None:
            import ptts

            # Before loading: the first load sizes the thread pool for good.
            # Phonon has no speed control; the engine always requests 1.0
            ptts.set_num_threads(PHONON_THREADS)
            self.phonon = ptts.TTS(str(self.models / PHONON_DIRECTORY), lang="en", quant="q8")
        rate = self.phonon.sample_rate
        try:
            samples = self.phonon.synth(text, voice="default")
        except ValueError as error:
            # Phonon finds nothing to say in a piece of only emoji or symbols.
            # Play no audio for that piece rather than failing the Speechicle.
            # The message text is ptts 0.4.1's; recheck it when the pin changes
            if "nothing to synthesize" not in str(error):
                raise
            return np.zeros(0, dtype=np.float32), rate

        samples = _phonon_high_shelf(samples, rate)
        # Reduce gain for the entire piece together so loud peaks keep their shape
        peak = float(np.abs(samples).max(initial=0))
        gain = min(PHONON_GAIN, PHONON_PEAK_LIMIT / peak) if peak else PHONON_GAIN
        return samples * gain, rate
