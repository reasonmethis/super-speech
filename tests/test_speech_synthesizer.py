import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from engine_test_support import configure_runtime, load_engine, prepare_timeline
import speech_synthesizer
from speech_synthesizer import SpeechSynthesizer


def test_voice_families_share_the_sample_output_contract(monkeypatch):
    import sherpa_onnx

    kokoro = Mock()
    kokoro_samples = np.array([0.1, 0.2], dtype=np.float32)
    kokoro.create.return_value = (kokoro_samples, 24000)
    alba = Mock()
    alba.generate.return_value = SimpleNamespace(samples=[0.3, 0.4], sample_rate=22050)
    construct = Mock(return_value=alba)
    monkeypatch.setattr(sherpa_onnx, "OfflineTts", construct)
    synthesizer = SpeechSynthesizer(kokoro, Path("models"))
    samples, rate = synthesizer.create("Hello", voice="af_heart", speed=1, lang="en-us")
    assert samples is kokoro_samples
    assert rate == 24000
    construct.assert_not_called()
    for text in ("First", "Second"):
        samples, rate = synthesizer.create(text, voice="piper_alba", speed=1, lang="en-us")
        assert isinstance(samples, np.ndarray)
        assert samples.dtype == np.float32
        assert samples.ndim == 1
        np.testing.assert_allclose(samples, [0.3, 0.4])
        assert rate == 22050
    construct.assert_called_once()
    alba.generate.assert_called_with("Second", sid=0, speed=1)
    samples, rate = synthesizer.create("Again", voice="af_heart", speed=1, lang="en-us")
    assert samples is kokoro_samples
    assert rate == 24000


@pytest.mark.parametrize("voice", ["piper_alba", "phonon_default", "win_default"])
def test_optional_voices_round_trip_through_storage_and_commands(tmp_path, monkeypatch, voice):
    engine = load_engine(f"{voice}_storage")
    configure_runtime(engine, tmp_path)
    prepare_timeline(engine)
    monkeypatch.setattr(engine, "UNAVAILABLE_VOICES", {})
    item = engine.enqueue_text("Hello", voice, gap_ms=250)
    assert engine.voice_from_name(item.name) == voice
    request = engine.parse_cli_mutation({"type": "play", "id": engine.public_id_for_path(item), "voice": voice}, "a" * 24)
    assert request.voice == voice


def test_unavailable_voice_is_refused_with_its_reason(tmp_path, monkeypatch):
    voice = "phonon_default"
    engine = load_engine("unavailable_voice")
    configure_runtime(engine, tmp_path)
    prepare_timeline(engine)
    reason = f"{voice} cannot run on this machine"
    monkeypatch.setattr(engine, "UNAVAILABLE_VOICES", {voice: reason})
    with pytest.raises(ValueError, match=reason):
        engine.enqueue_text("Hello", voice)
    # The running engine knows its voices; the reason still wins over "unknown voice"
    monkeypatch.setattr(engine, "AVAILABLE_VOICES", {"af_heart"})
    with pytest.raises(ValueError, match=reason):
        engine.apply_enqueue_mutation(engine.EnqueueMutation(request_id="a" * 24, text="Hello", voice=voice, source=None, inbox=None))
    monkeypatch.setattr(speech_synthesizer, "UNAVAILABLE_VOICES", {voice: reason})
    with pytest.raises(RuntimeError, match=reason):
        SpeechSynthesizer(Mock(), Path("models")).create("Hello", voice=voice, speed=1, lang="en-us")


def test_phonon_loads_once_and_renders_samples(monkeypatch):
    calls = []
    phonon = Mock(sample_rate=24000)
    phonon.synth.return_value = np.array([0.1, 0.2], dtype=np.float32)

    def construct(model, **options):
        calls.append(("load", model, options))
        return phonon

    fake_ptts = SimpleNamespace(TTS=construct, set_num_threads=lambda count: calls.append(("threads", count)))
    monkeypatch.setitem(sys.modules, "ptts", fake_ptts)
    monkeypatch.setattr(speech_synthesizer, "UNAVAILABLE_VOICES", {})
    synthesizer = SpeechSynthesizer(Mock(), Path("models"))
    for text in ("First", "Second"):
        samples, rate = synthesizer.create(text, voice="phonon_default", speed=1, lang="en-us")
        np.testing.assert_allclose(samples, [0.1, 0.2])
        assert rate == 24000
    # The runtime sizes its thread pool at the first load, so the count must come first
    assert calls == [
        ("threads", 2),
        ("load", str(Path("models") / "phonon"), {"lang": "en", "quant": "q8"}),
    ]
    phonon.synth.assert_called_with("Second", voice="default")
    synthesizer.kokoro.create.assert_not_called()
    # Text with nothing to say becomes a short silence, not a failed Speechicle
    phonon.synth.side_effect = ValueError("nothing to synthesize: the text is empty")
    samples, rate = synthesizer.create("👍", voice="phonon_default", speed=1, lang="en-us")
    assert rate == 24000 and len(samples) == 2400 and not samples.any()
    phonon.synth.side_effect = ValueError("model failure")
    with pytest.raises(ValueError, match="model failure"):
        synthesizer.create("Hello", voice="phonon_default", speed=1, lang="en-us")


def test_setup_installs_phonon_beside_kokoro_and_alba(tmp_path, monkeypatch):
    engine = load_engine("phonon_setup")
    installed = []
    monkeypatch.setattr(engine, "install_verified_files", lambda root, artifacts, destination: installed.append((root, artifacts, destination)))
    monkeypatch.setattr(engine, "install_alba_model", lambda destination: installed.append(destination))
    engine.install_models(tmp_path / "kokoro")
    assert installed == [
        (engine.MODEL_RELEASE_ROOT, engine.MODEL_ARTIFACTS, tmp_path / "kokoro"),
        tmp_path / "piper-alba",
        (engine.PHONON_URL_ROOT, engine.PHONON_ARTIFACTS, tmp_path / "phonon"),
    ]


def test_verified_download_keeps_only_matching_files(tmp_path):
    engine = load_engine("verified_download")
    source = tmp_path / "source"
    source.mkdir()
    (source / "good.bin").write_bytes(b"good")
    (source / "bad.bin").write_bytes(b"tampered")
    good_hash = engine.file_hash(source / "good.bin")
    destination = tmp_path / "models"
    engine.install_verified_files(source.as_uri(), {"good.bin": good_hash}, destination)
    assert (destination / "good.bin").read_bytes() == b"good"
    with pytest.raises(RuntimeError, match="hash mismatch"):
        engine.install_verified_files(source.as_uri(), {"bad.bin": good_hash}, destination)
    assert sorted(path.name for path in destination.iterdir()) == ["good.bin"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows built-in speech")
def test_windows_voice_renders_samples_and_replaces_a_dead_helper():
    synthesizer = SpeechSynthesizer(Mock(), Path("models"))
    try:
        samples, rate = synthesizer.create("Hello there.", voice="win_default", speed=1, lang="en-us")
        assert rate == 22050
        assert samples.dtype == np.float32
        assert samples.ndim == 1
        assert len(samples) > rate // 4
        assert 0 < np.abs(samples).max() <= 1
        helper = synthesizer.windows.process
        synthesizer.create("Again.", voice="win_default", speed=1, lang="en-us")
        assert synthesizer.windows.process is helper
        helper.kill()
        helper.wait()
        with pytest.raises((RuntimeError, OSError)):
            synthesizer.create("Lost.", voice="win_default", speed=1, lang="en-us")
        samples, _ = synthesizer.create("Back.", voice="win_default", speed=1, lang="en-us")
        assert synthesizer.windows.process is not helper
        assert len(samples) > 0
    finally:
        if synthesizer.windows.process is not None:
            synthesizer.windows.process.kill()
    synthesizer.kokoro.create.assert_not_called()


def test_history_request_grows_one_authoritative_view(tmp_path, monkeypatch):
    engine = load_engine("history_loading")
    configure_runtime(engine, tmp_path)
    for number in range(1, 106):
        (engine.SPOKEN / f"{number:03d}-sp_{number:032x}-af_heart-say.txt").write_text(str(number))
    state = engine.State()
    first = engine.publish_status(state, force=True)
    assert len(first["history"]) == 50
    monkeypatch.setattr(engine, "_read_authoritative_status", lambda: engine.publish_status(state, force=True))
    more = engine.execute_control_request({"command": "history", "limit": 100})
    assert len(more["history"]) == 100
    assert more["history"][:50] == first["history"]
    assert more["timeline_revision"] > first["timeline_revision"]
    assert engine.publish_status(state, force=True)["history"] == more["history"]
    last = engine.execute_control_request({"command": "history", "limit": 150})
    assert len(last["history"]) == last["history_count"] == 105
    assert len(engine.execute_control_request({"command": "history", "limit": 50})["history"]) == 105
    for limit in (True, 0, 49, "100", 100.5, 1_000_001):
        with pytest.raises(ValueError):
            engine.execute_control_request({"command": "history", "limit": limit})
