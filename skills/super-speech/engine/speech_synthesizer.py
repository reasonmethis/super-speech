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
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np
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
CHOTU_MODEL = "chotu_tts_v0_3_int8_mm.onnx"
CHOTU_URL_ROOT = (
    "https://huggingface.co/KingNish/Chotu-TTS-v0.3/resolve/"
    "cb381cebf3b28d32156789dd3f43fe87f6c2c764"
)
CHOTU_ARTIFACTS = {
    CHOTU_MODEL: "77ce2894585d9bf7b53cf64314e48957fcd03536ef4614fd1fe9fb14c3f58874",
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
    f"chotu_{Path(name).stem}": name for name in CHOTU_ARTIFACTS if name.startswith("voices/")
}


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
        self.session = ort.InferenceSession(
            str(directory / CHOTU_MODEL), options, providers=["CPUExecutionProvider"]
        )
        self.vocab = json.loads((directory / "vocab.json").read_text("utf-8"))
        self.voices = {
            voice: np.fromfile(directory / name, dtype="<f4").reshape(1, 224)
            for voice, name in CHOTU_VOICES.items()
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
            "voice_vec": self.voices[voice],
            "commit_len": np.array([tokens.shape[1]], dtype=np.int64),
        })
        # Remove the model's boundary pauses before the player adds its own gap
        samples, _ = trim(audio.reshape(-1), top_db=45)
        return samples, 24000


class SpeechSynthesizer:
    """Keep model choice separate from splitting, buffering, and sample-accurate pause."""

    def __init__(self, kokoro: Kokoro, models: Path):
        self.kokoro = kokoro
        self.models = models
        self.alba: sherpa_onnx.OfflineTts | None = None
        self.phonon: ptts.TTS | None = None
        self.chotu: Chotu | None = None
        self.windows = WindowsSpeech()

    def create(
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
        if voice in CHOTU_VOICES:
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
            return self.phonon.synth(text, voice="default"), rate
        except ValueError as error:
            # Phonon finds nothing to say in a piece of only emoji or symbols.
            # Play no audio for that piece rather than failing the Speechicle.
            # The message text is ptts 0.4.1's; recheck it when the pin changes
            if "nothing to synthesize" not in str(error):
                raise
            return np.zeros(0, dtype=np.float32), rate
