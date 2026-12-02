"""``V3TurboVieNeuTTS.infer_batch_items``: one voice per item, batched together.

Runs without CUDA/torch: the model is built with ``__new__`` and the engines are fakes that
encode the voice into the waveform, so a mixed-up row shows up as a wrong sample value.
"""
import numpy as np
import pytest

import vieneu.v3turbo as v3

SR = 48_000


def _ref(voice_id: float, frames: int):
    return np.full(192, voice_id, dtype=np.float32), np.zeros((frames, 16), dtype=np.int64)


class FakeBatchEngine:
    use_fused = False

    def __init__(self):
        self.calls = []   # list of (reqs, kwargs)

    def generate_batch(self, reqs, **kw):
        self.calls.append((reqs, kw))
        # sample value = voice id (speaker_emb[0]); length = phoneme length
        return [np.full(len(r["phonemes"]), float(r["speaker_emb"][0]), dtype=np.float32) for r in reqs]


class FakeSingleEngine:
    def __init__(self):
        self.calls = []
        self.device = type("D", (), {"type": "cpu"})()

    def infer(self, phonemes, speaker_emb, ref_codes, use_ref_codes, **kw):
        self.calls.append((phonemes, float(speaker_emb[0])))
        return np.full(len(phonemes), float(speaker_emb[0]), dtype=np.float32)


class FakeWatermarker:
    def apply_watermark(self, wav, sample_rate):
        return wav + 1000.0


@pytest.fixture(autouse=True)
def _plain_text(monkeypatch):
    """Chunks split on '|', phonemes = text, join = concatenate: no G2P/audio deps involved."""
    monkeypatch.setattr(v3, "phonemize_text_with_emotions", lambda c: c)
    monkeypatch.setattr(
        v3, "normalize_to_chunks_v3_with_gaps",
        lambda t, max_chars=256: ([c for c in t.split("|") if c], [None] * len([c for c in t.split("|") if c])),
    )
    monkeypatch.setattr(v3, "max_expected_frames", lambda ph: 50)
    monkeypatch.setattr(v3, "gaps_to_silence", lambda gaps: None)
    monkeypatch.setattr(
        v3, "join_audio_chunks",
        lambda wavs, sr, silence_ps=None: np.concatenate(wavs).astype(np.float32),
    )


def _tts(backend="pytorch", max_batch_size=8):
    tts = v3.V3TurboVieNeuTTS.__new__(v3.V3TurboVieNeuTTS)
    tts.sample_rate = SR
    tts.backend = backend
    tts.max_batch_size = max_batch_size
    tts.babble_retries = 0
    tts.engine = FakeSingleEngine()
    tts._batch_engine = FakeBatchEngine() if backend == "pytorch" else None
    tts.watermarker = FakeWatermarker()
    emb_a, codes_a = _ref(1.0, 10)
    emb_b, codes_b = _ref(2.0, 90)
    tts._preset_voices = {
        "A": {"speaker_emb": emb_a, "codes": codes_a},
        "B": {"speaker_emb": emb_b, "codes": codes_b},
    }
    tts._voice_aliases = {}
    tts._default_voice = "A"
    tts._ref_cache = {}
    clone = _ref(3.0, 40)
    tts.enrolled = []

    def enroll(ref_audio, denoise, use_ref_codes):
        tts.enrolled.append(str(ref_audio))
        return clone

    tts._enroll_reference = enroll
    return tts


def _items():
    return [
        {"text": "aaaa|aa", "voice": "A", "apply_watermark": False},
        {"text": "bbbbbb", "voice": "B", "apply_watermark": False},
        {"text": "cc|ccc|c", "ref_audio": "/tmp/clone.wav", "apply_watermark": True},
        {"text": "aaa", "voice": "A", "apply_watermark": False},
    ]


def test_each_request_carries_its_own_voice():
    tts = _tts()
    tts.infer_batch_items(_items())
    reqs = [r for call, _ in tts._batch_engine.calls for r in call]
    assert len(reqs) == 7
    want = {"a": (1.0, 10), "b": (2.0, 90), "c": (3.0, 40)}
    for r in reqs:
        spk, frames = want[r["phonemes"][0]]
        assert float(r["speaker_emb"][0]) == spk
        assert r["ref_codes"].shape[0] == frames
        assert r["use_ref_codes"] is True


def test_output_order_matches_input_and_watermark_per_item():
    tts = _tts()
    out = tts.infer_batch_items(_items())
    assert len(out) == 4
    np.testing.assert_array_equal(out[0], np.full(6, 1.0))       # A, no watermark
    np.testing.assert_array_equal(out[1], np.full(6, 2.0))       # B, no watermark
    np.testing.assert_array_equal(out[2], np.full(6, 1003.0))    # clone C, watermarked
    np.testing.assert_array_equal(out[3], np.full(3, 1.0))


def test_voice_resolved_once_per_key_and_clone_enrolled_once():
    tts = _tts()
    items = _items() + [{"text": "c", "ref_audio": "/tmp/clone.wav", "apply_watermark": True}]
    tts.infer_batch_items(items)
    assert tts.enrolled == ["/tmp/clone.wav"]


def test_groups_sorted_by_real_prompt_length():
    """Long-reference voice B (90 frames) sorts after the short ones even with a short text."""
    tts = _tts()
    items = [
        {"text": "b", "voice": "B", "apply_watermark": False},          # 90 + 1
        {"text": "aaaaaaaaaa", "voice": "A", "apply_watermark": False},  # 10 + 10
        {"text": "cc", "ref_audio": "x.wav", "apply_watermark": False},  # 40 + 2
    ]
    tts.infer_batch_items(items, batch_size=2)
    groups = [[r["phonemes"] for r in call] for call, _ in tts._batch_engine.calls]
    assert groups == [["aaaaaaaaaa", "cc"], ["b"]]


def test_sampling_shared_by_the_batch():
    tts = _tts()
    tts.infer_batch_items(_items(), temperature=0.5, top_k=10, top_p=0.9)
    for _, kw in tts._batch_engine.calls:
        assert (kw["temperature"], kw["top_k"], kw["top_p"]) == (0.5, 10, 0.9)


def test_cpu_path_sequential_and_ordered():
    tts = _tts(backend="onnx")
    out = tts.infer_batch_items(_items())
    assert [c[0] for c in tts.engine.calls] == ["aaaa", "aa", "bbbbbb", "cc", "ccc", "c", "aaa"]
    assert [c[1] for c in tts.engine.calls] == [1.0, 1.0, 2.0, 3.0, 3.0, 3.0, 1.0]
    np.testing.assert_array_equal(out[1], np.full(6, 2.0))
    np.testing.assert_array_equal(out[2], np.full(6, 1003.0))


def test_batch_size_one_runs_items_one_by_one():
    tts = _tts()
    out = tts.infer_batch_items(_items(), batch_size=1)
    assert tts._batch_engine.calls == []   # no fused graph here -> single-sequence engine
    assert [c[1] for c in tts.engine.calls] == [1.0, 1.0, 2.0, 3.0, 3.0, 3.0, 1.0]
    np.testing.assert_array_equal(out[2], np.full(6, 1003.0))


def test_empty_items_and_empty_text():
    tts = _tts()
    assert tts.infer_batch_items([]) == []
    out = tts.infer_batch_items([{"text": "", "voice": "A"}, {"text": "aa", "voice": "B", "apply_watermark": False}])
    assert out[0].size == 0
    np.testing.assert_array_equal(out[1], np.full(2, 2.0))


def test_unknown_voice_raises_before_synthesis():
    tts = _tts()
    with pytest.raises(ValueError):
        tts.infer_batch_items([{"text": "aa", "voice": "A"}, {"text": "bb", "voice": "nope"}])
    assert tts._batch_engine.calls == []
