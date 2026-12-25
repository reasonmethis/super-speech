"""Make the three chimes to choose from, as WAV files and on one HTML page.

Run it from anywhere with numpy installed. The engine's own code renders every
chime, so each file is exactly what the engine would play.
"""

from __future__ import annotations

import base64
import io
import sys
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parents[1] / "skills" / "super-speech" / "engine"))

from waiting_chime import CHIME, SAMPLE_RATE, ChimeSound, Partial, render_chime

FILM_S = 5.0
CHIME_AT_S = 2.0
FILM_RMS_DBFS = -23.0

SOUNDS = [
    (
        "three-steps",
        "Three steps",
        "Three soft notes going up, like a small question. Super Speech uses this one unless you choose another.",
        CHIME,
    ),
    (
        "two-drops",
        "Two drops",
        "Two short wooden notes going up, like a marimba. The driest of the three.",
        ChimeSound(
            notes=((0.0, 698.46), (0.14, 1046.50)),
            partials=(Partial(1, 1.0, 0.11), Partial(4, 0.18, 0.03)),
            length_s=0.5,
        ),
    ),
    (
        "small-bell",
        "Small bell",
        "Two bell notes going down, like a quiet door chime. It rings the longest.",
        ChimeSound(
            notes=((0.0, 1318.51), (0.2, 987.77)),
            partials=(Partial(1, 1.0, 0.24), Partial(2.0, 0.3, 0.16), Partial(2.76, 0.14, 0.09)),
            length_s=0.8,
        ),
    ),
]


def shaped_noise(rng: np.random.Generator, count: int, low: float, high: float) -> np.ndarray:
    """Noise between two pitches, weaker the higher it goes, as most real sound is."""
    spectrum = np.fft.rfft(rng.standard_normal(count))
    pitch = np.fft.rfftfreq(count, 1 / SAMPLE_RATE)
    gain = np.where((pitch > low) & (pitch < high), 1 / np.maximum(pitch, 1), 0)
    noise = np.fft.irfft(spectrum * gain, count)
    return noise / np.sqrt(np.mean(noise**2))


def film() -> np.ndarray:
    """Stand in for a film: low rumble, held strings, and a voice-like murmur."""
    rng = np.random.default_rng(7)
    count = int(FILM_S * SAMPLE_RATE)
    times = np.arange(count) / SAMPLE_RATE
    rumble = shaped_noise(rng, count, 30, 400)
    strings = np.zeros(count)
    for pitch in (110.0, 164.81, 220.0, 261.63, 329.63):
        for harmonic in range(1, 9):
            vibrato = 0.004 * np.sin(2 * np.pi * 5.2 * times + pitch)
            strings += np.sin(2 * np.pi * pitch * harmonic * (times + vibrato / 40)) / harmonic**1.5
    strings /= np.sqrt(np.mean(strings**2))
    # A buzz at a speaking pitch, filtered to three vowel bands, in syllables
    glide = 125 + 18 * np.sin(2 * np.pi * 0.6 * times)
    buzz = 2 * ((np.cumsum(glide) / SAMPLE_RATE) % 1) - 1
    spectrum = np.fft.rfft(buzz)
    pitch = np.fft.rfftfreq(count, 1 / SAMPLE_RATE)
    vowel = sum(
        level * np.exp(-(((pitch - center) / width) ** 2))
        for center, width, level in ((550, 150, 1.0), (1400, 220, 0.6), (2500, 300, 0.35))
    )
    murmur = np.fft.irfft(spectrum * vowel, count)
    murmur *= np.clip(np.sin(2 * np.pi * 2.1 * times) + 0.45, 0, 1)
    murmur /= np.sqrt(np.mean(murmur**2))
    mix = 0.5 * rumble + 0.45 * strings + 1.0 * murmur
    fade = np.clip(np.minimum(times, FILM_S - times) / 0.3, 0, 1)
    mix *= fade / np.sqrt(np.mean(mix**2))
    return mix * 10 ** (FILM_RMS_DBFS / 20)


def over_film(chime: np.ndarray, background: np.ndarray) -> np.ndarray:
    mix = background.copy()
    start = int(CHIME_AT_S * SAMPLE_RATE)
    mix[start : start + len(chime)] += chime
    assert np.abs(mix).max() < 1, "the mix clips"
    return mix


def wav_bytes(audio: np.ndarray) -> bytes:
    target = io.BytesIO()
    with wave.open(target, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(SAMPLE_RATE)
        file.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return target.getvalue()


def data_url(audio: np.ndarray) -> str:
    return "data:audio/wav;base64," + base64.b64encode(wav_bytes(audio)).decode("ascii")


PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Choose the waiting chime</title>
<style>
  :root { color-scheme: light dark; --line: #8886; --accent: #4f5bd5; }
  body { max-width: 40rem; margin: 2rem auto; padding: 0 1rem; font: 16px/1.5 system-ui, sans-serif; }
  h1 { font-size: 1.3rem; line-height: 1.35; }
  section { margin: 1rem 0; padding: 1rem; border: 1px solid var(--line); border-radius: 10px; }
  h2 { margin: 0; font-size: 1.05rem; }
  p { margin: .3rem 0 .8rem; }
  button { margin: 0 .5rem .3rem 0; padding: .55rem 1rem; border: 1px solid var(--accent); border-radius: 8px; background: none; color: inherit; font: inherit; cursor: pointer; }
  button.playing { background: var(--accent); color: #fff; }
</style>
<h1>Your choice decides which chime Super Speech plays when a reply is ready but has to wait for another app's sound.</h1>
<p>Set the volume you use for a film. "Over a film" plays five seconds of made-up film sound, with the chime after two seconds. The page does not save a choice: just say the name of the one you want.</p>
__SECTIONS__
<script>
  let current = null;
  function stop() {
    if (!current) return;
    current.audio.pause();
    current.button.classList.remove("playing");
    current = null;
  }
  for (const button of document.querySelectorAll("button")) {
    const audio = new Audio(button.dataset.sound);
    audio.addEventListener("ended", stop);
    button.addEventListener("click", () => {
      stop();
      audio.currentTime = 0;
      const started = { audio, button };
      current = started;
      button.classList.add("playing");
      // Another click ends a sound that is still starting, which is no error
      audio.play().catch(() => {
        if (current === started) stop();
      });
    });
  }
</script>
</html>
"""


def band_level(audio: np.ndarray, low: float, high: float) -> float:
    spectrum = np.abs(np.fft.rfft(audio)) ** 2
    pitch = np.fft.rfftfreq(len(audio), 1 / SAMPLE_RATE)
    power = 2 * spectrum[(pitch >= low) & (pitch < high)].sum() / len(audio) ** 2
    return 10 * np.log10(power + 1e-20)


def main() -> None:
    background = film()
    start = int(CHIME_AT_S * SAMPLE_RATE)
    sections = []
    for name, title, text, sound in SOUNDS:
        chime = render_chime(sound)
        (HERE / f"{name}.wav").write_bytes(wav_bytes(chime))
        sections.append(
            f"<section>\n<h2>{title}</h2>\n<p>{text}</p>\n"
            f'<button type="button" data-sound="{data_url(chime)}">Alone</button>\n'
            f'<button type="button" data-sound="{data_url(over_film(chime, background))}">'
            "Over a film</button>\n</section>"
        )
        under = background[start : start + len(chime)]
        margins = [
            band_level(chime, pitch / 1.12, pitch * 1.12)
            - band_level(under, pitch / 1.12, pitch * 1.12)
            for _start, pitch in sound.notes
        ]
        print(
            f"{name}: {len(chime) / SAMPLE_RATE:.1f} s, RMS "
            f"{10 * np.log10(np.mean(chime**2)):.1f} dBFS, above the film near each note by "
            + ", ".join(f"{margin:.0f} dB" for margin in margins)
        )
    page = PAGE.replace("__SECTIONS__", "\n".join(sections))
    (HERE / "index.html").write_text(page, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
