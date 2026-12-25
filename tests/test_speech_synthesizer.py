import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from engine_test_support import configure_runtime, load_engine, prepare_timeline
import speech_synthesizer
from speech_synthesizer import SpeechSynthesizer


def test_replay_reuses_only_matching_samples_and_evicts_by_bytes(monkeypatch):
    monkeypatch.setattr(speech_synthesizer, "REPLAY_BYTES", 16)
    kokoro = Mock()
    kokoro.create.side_effect = lambda text, **_: (
        np.ones(len(text), dtype=np.float32), 24000
    )
    synth = SpeechSynthesizer(kokoro, Path("models"))

    def render(text, voice="af_heart", speed=1, lang="en-us"):
        return synth.create(text, voice=voice, speed=speed, lang=lang)

    first, _ = render("AB")
    render("CD")
    assert render("AB")[0] is first
    render("EF")
    assert render("AB")[0] is first
    render("Too large")
    assert render("AB")[0] is first
    render("CD")
    assert kokoro.create.call_count == 5
    render("CD", voice="af_bella")
    render("CD", voice="af_bella", speed=2)
    render("CD", voice="af_bella", speed=2, lang="en-gb")
    assert kokoro.create.call_count == 8


def test_replay_follows_changes_to_the_windows_default_voice(monkeypatch):
    monkeypatch.setattr(speech_synthesizer, "UNAVAILABLE_VOICES", {})
    synth = SpeechSynthesizer(Mock(), Path("models"))
    synth.windows.generate = Mock(side_effect=[
        (np.zeros(1, dtype=np.float32), 24000),
        (np.ones(1, dtype=np.float32), 24000),
    ])
    options = dict(voice=speech_synthesizer.WINDOWS_VOICE, speed=1, lang="en-us")
    assert synth.create("Hello", **options)[0].item() == 0
    assert synth.create("Hello", **options)[0].item() == 1


def test_replay_never_caches_failure_or_empty_audio():
    kokoro = Mock()
    kokoro.create.side_effect = [
        RuntimeError("busy"),
        (np.zeros(0, dtype=np.float32), 24000),
        (np.ones(100, dtype=np.float32)[:3], 22050),
    ]
    synth = SpeechSynthesizer(kokoro, Path("models"))
    options = dict(voice="af_heart", speed=1, lang="en-us")
    with pytest.raises(RuntimeError, match="busy"):
        synth.create("Hello", **options)
    assert not synth.create("Hello", **options)[0].size
    samples, rate = synth.create("Hello", **options)
    assert samples.base is None
    assert synth.create("Hello", **options)[0] is samples
    assert rate == 22050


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
def test_non_kokoro_voices_round_trip_through_storage_and_commands(tmp_path, monkeypatch, voice):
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


def test_phonon_limits_gain_across_the_whole_piece(monkeypatch):
    monkeypatch.setattr(speech_synthesizer, "UNAVAILABLE_VOICES", {})
    synthesizer = SpeechSynthesizer(Mock(), Path("models"))
    synthesizer.phonon = Mock(sample_rate=24000)
    quiet = np.array([-0.08, 0, 0.04], dtype=np.float32)
    synthesizer.phonon.synth.return_value = quiet
    reference, _ = synthesizer.create_phonon("Hello")
    synthesizer.phonon.synth.return_value = quiet * 10
    samples, _ = synthesizer.create_phonon("Hello")
    np.testing.assert_allclose(samples, reference * (0.89 / np.abs(reference).max()), rtol=1e-6)


def test_phonon_shelf_response():
    # The spectrum of a unit impulse gives the filter gain at each frequency
    impulse = np.zeros(24000, dtype=np.float32)
    impulse[0] = 1
    filtered = speech_synthesizer._phonon_high_shelf(impulse, 24000)
    assert filtered.shape == impulse.shape
    gain_db = 20 * np.log10(np.abs(np.fft.rfft(filtered)))
    np.testing.assert_allclose(gain_db[[0, 1500, 12000]], [0, 2.5, 5], atol=0.001)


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
        # FFmpeg reference for volume=2.3dB,highshelf=f=1500:g=5
        np.testing.assert_allclose(samples, [0.21059234, 0.38761336], atol=1e-6)
        assert samples.dtype == np.float32
        assert rate == 24000
    # The runtime sizes its thread pool at the first load, so the count must come first
    assert calls == [
        ("threads", 2),
        ("load", str(Path("models") / "phonon"), {"lang": "en", "quant": "q8"}),
    ]
    phonon.synth.assert_called_with("Second", voice="default")
    synthesizer.kokoro.create.assert_not_called()
    # Text with nothing to say plays no audio instead of failing the Speechicle
    phonon.synth.side_effect = ValueError("nothing to synthesize: the text is empty")
    samples, rate = synthesizer.create("👍", voice="phonon_default", speed=1, lang="en-us")
    assert rate == 24000 and len(samples) == 0
    phonon.synth.side_effect = ValueError("model failure")
    with pytest.raises(ValueError, match="model failure"):
        synthesizer.create("Hello", voice="phonon_default", speed=1, lang="en-us")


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

@pytest.mark.parametrize(("voice", "accent"), [
    ("chotu_af_heart", "en-us"),
    ("chotu_bm_lewis", "en-gb"),
])
def test_chotu_uses_voice_accent_and_reuses_session(monkeypatch, voice, accent):
    kokoro = Mock()
    kokoro.tokenizer.phonemize.return_value = "həlˈoʊ"
    model = Mock()
    model.return_value.generate.return_value = np.ones(2, dtype=np.float32), 24000
    monkeypatch.setattr(speech_synthesizer, "Chotu", model)
    synth = SpeechSynthesizer(kokoro, Path("models"))
    for text in ("First", "Hello"):
        synth.create(text, voice=voice, speed=1, lang="en-us")
    model.assert_called_once_with(Path("models/chotu"))
    assert model.return_value.generate.call_count == 2
    kokoro.tokenizer.phonemize.assert_called_with("Hello", accent)
    model.return_value.generate.assert_called_with("həlˈoʊ", voice)
    kokoro.create.assert_not_called()


def test_chotu_commits_sentence_boundaries_and_voice_vector(tmp_path):
    model = speech_synthesizer.Chotu.__new__(speech_synthesizer.Chotu)
    model.vocab = {"I": 25, "ʧ": 133}
    model.voice_paths = {"chotu_af_heart": tmp_path / "af_heart.bin"}
    vector = np.arange(224, dtype="<f4").reshape(1, 224)
    vector.tofile(model.voice_paths["chotu_af_heart"])
    model.initial_state = {}
    model.session = Mock()
    model.session.get_outputs.return_value = [SimpleNamespace(name="audio")]
    model.session.run.return_value = [np.full((1, 4800), 0.25, dtype=np.float32)]
    samples, rate = model.generate("aɪtʃ", "chotu_af_heart")
    inputs = model.session.run.call_args.args[1]
    np.testing.assert_array_equal(inputs["phoneme_chunk"], [[0, 25, 133, 0]])
    np.testing.assert_array_equal(inputs["commit_len"], [4])
    np.testing.assert_array_equal(inputs["voice_vec"], vector)
    assert samples.shape == (4800,)
    assert rate == 24000


def test_chotu_staged_model_renders_speech():
    from kokoro_onnx import Tokenizer

    models = Path(__file__).parents[1] / "app" / "build-resources" / "models"
    directory = models / speech_synthesizer.CHOTU_DIRECTORY
    if not directory.exists():
        pytest.skip("Run app/scripts/stage_models.py to test the real Chotu model")
    engine = load_engine("chotu_staged_engine")
    for name, digest in engine.CHOTU_ARTIFACTS.items():
        assert engine.file_hash(directory / name) == digest
    synth = SpeechSynthesizer(SimpleNamespace(tokenizer=Tokenizer()), models)
    samples, rate = synth.create("Hello there.", voice="chotu_af_heart", speed=1, lang="en-us")
    assert rate == 24000
    assert samples.ndim == 1 and samples.dtype == np.float32
    assert np.isfinite(samples).all()
    assert np.max(np.abs(samples)) > 0.01
