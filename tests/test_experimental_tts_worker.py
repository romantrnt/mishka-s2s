"""CPU checks of the native Vox adapter; these do not establish GPU inference."""
import contextlib
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest


spec = importlib.util.spec_from_file_location(
    "experimental_tts_worker", Path(__file__).resolve().parents[1] / "scripts/experimental_tts_worker.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class Tensor:
    def __init__(self, values):
        self.values = np.asarray(values, dtype=np.float32)

    def detach(self):
        return self

    cpu = float = detach

    def numpy(self):
        return self.values


def setup_stream(increments, **limits):
    calls = []
    advanced = []
    def generate_streaming(**kwargs):
        calls.append(kwargs)
        for index, values in enumerate(increments):
            advanced.append(index)
            yield Tensor(values)
    torch = SimpleNamespace(
        manual_seed=lambda seed: calls.append({"manual_seed": seed}),
        cuda=SimpleNamespace(synchronize=lambda: None),
        inference_mode=contextlib.nullcontext,
        autocast=lambda **kwargs: contextlib.nullcontext(), bfloat16="bfloat16")
    model = SimpleNamespace(tts_model=SimpleNamespace(generate_streaming=generate_streaming))
    config = {"route": "voxcpm765", "sample_rate": 4, "reference_audio": "/private/reference.wav",
              "limits": {"max_audio_seconds": 10, **limits}}
    return config, model, torch, calls, advanced


def test_native_worker_emits_first_increment_before_requesting_next_and_keeps_exact_pcm():
    config, model, torch, calls, advanced = setup_stream([[1, 2, 3, 4, 5], [6, 7, 8]])
    stream = worker.synthesize_stream(config, model, np, torch, "Привет")
    first = next(stream)
    assert advanced == [0], "the first frame must not materialize the remaining generator"
    frames = [first, *stream]
    assert [size for _, size, _ in frames] == [4, 1, 3]
    assert np.frombuffer(b"".join(raw for raw, _, _ in frames), dtype="<f4").tolist() == list(range(1, 9))
    assert all(elapsed >= 0 for _, _, elapsed in frames)
    assert calls == [{"manual_seed": 42}, {"target_text": "Привет",
        "reference_wav_path": "/private/reference.wav", "max_len": 300,
        "inference_timesteps": 10, "cfg_value": 2.0, "retry_badcase": False,
        "seed": 42, "streaming_prefix_len": 4}]


@pytest.mark.parametrize("increments,limits", [([[float("nan")]], {}),
    ([[0, 0], [0]], {}), ([], {}), ([[1, 2, 3], [4, 5]], {"max_audio_seconds": 1})])
def test_native_worker_rejects_nonfinite_silent_empty_or_oversized_total(increments, limits):
    config, model, torch, _, _ = setup_stream(increments, **limits)
    with pytest.raises(ValueError):
        list(worker.synthesize_stream(config, model, np, torch, "text"))


def test_native_worker_preserves_silent_frames_inside_nonzero_audio():
    config, model, torch, _, _ = setup_stream([[], [0, 0], [1, 0]])
    frames = list(worker.synthesize_stream(config, model, np, torch, "text"))
    assert np.frombuffer(b"".join(raw for raw, _, _ in frames), dtype="<f4").tolist() == [0, 0, 1, 0]


def mark_compiled(model):
    def step():
        pass
    step._torchdynamo_orig_callable = step
    model.tts_model.base_lm = SimpleNamespace(forward_step=step)
    model.tts_model.residual_lm = SimpleNamespace(forward_step=step)
    model.tts_model.feat_encoder = SimpleNamespace(_orig_mod=object())
    model.tts_model.feat_decoder = SimpleNamespace(estimator=SimpleNamespace(_orig_mod=object()))


def test_native_warmup_consumes_compiled_reference_route_with_serving_settings():
    config, model, torch, calls, advanced = setup_stream([[0, 0], [1, 0], [0, 1]])
    mark_compiled(model)
    worker.warm_native_model(config, model, np, torch)
    assert advanced == [0, 1, 2]
    assert calls == [{"manual_seed": 42}, {
        "target_text": "Hello, this is the first test sentence.",
        "reference_wav_path": "/private/reference.wav", "max_len": 10,
        "inference_timesteps": 10, "cfg_value": 2.0, "retry_badcase": False,
        "seed": 42, "streaming_prefix_len": 4}]


def test_native_warmup_refuses_upstream_silent_optimization_failure():
    config, model, torch, calls, _ = setup_stream([[1]])
    mark_compiled(model)
    model.tts_model.feat_decoder.estimator = SimpleNamespace()
    with pytest.raises(RuntimeError, match="optimization unavailable"):
        worker.warm_native_model(config, model, np, torch)
    assert calls == []


@pytest.mark.parametrize("increments", [[], [[0, 0]], [[float("nan")]]])
def test_native_warmup_refuses_empty_silent_or_nonfinite_output(increments):
    config, model, torch, _, _ = setup_stream(increments)
    mark_compiled(model)
    with pytest.raises(ValueError):
        worker.warm_native_model(config, model, np, torch)


def test_vox_loader_uses_effective_cuda_optimization_and_warms_after_lora(tmp_path, monkeypatch):
    config, model, torch, calls, advanced = setup_stream([[1, 0]])
    mark_compiled(model)
    model.tts_model.eval = lambda: None
    order = []
    model.load_lora = lambda path: (order.append("verify_lora") or (["lora.one"], []))
    model.set_lora_enabled = lambda enabled: order.append(("enable_lora", enabled))
    def empty_cache():
        assert advanced == [0], "cleanup must follow complete native warmup"
        order.append("empty_cache")
    torch.cuda.empty_cache = empty_cache
    source = tmp_path / "source"
    source.mkdir()
    factory_calls = []
    def from_pretrained(path, **kwargs):
        factory_calls.append((path, kwargs))
        return model
    module = SimpleNamespace(__file__=str(source / "__init__.py"),
        VoxCPM=SimpleNamespace(from_pretrained=from_pretrained))
    torch.cuda.is_available = lambda: True
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(__version__="5.3.0"))
    monkeypatch.setitem(sys.modules, "voxcpm", module)
    @contextlib.contextmanager
    def safe_open(*args, **kwargs):
        yield SimpleNamespace(keys=lambda: ["lora.one"])
    monkeypatch.setitem(sys.modules, "safetensors", SimpleNamespace(safe_open=safe_open))
    config.update(files=[], source_root=str(source), model_root="/private/model", adapter_root="/private/adapter")
    original_path = sys.path[:]
    try:
        result = worker.load_model(config)
    finally:
        sys.path[:] = original_path
    assert result[0] is model and result[-1] == 1
    assert factory_calls == [("/private/model", {"load_denoiser": False,
        "local_files_only": True, "optimize": True, "device": "cuda",
        "lora_weights_path": "/private/adapter"})]
    assert order == ["verify_lora", ("enable_lora", True), "empty_cache"]
    assert advanced == [0] and calls[-1]["inference_timesteps"] == 10


def test_cache_release_waits_for_complete_stream_and_preserves_repeated_pcm():
    config, model, torch, _, advanced = setup_stream([[1, 2, 3, 4, 5], [6, 7]])
    mark_compiled(model)
    resident = model.tts_model.feat_decoder.estimator
    releases = []
    torch.cuda.empty_cache = lambda: releases.append(tuple(advanced))
    first = worker.synthesize_stream(config, model, np, torch, "first")
    assert next(first)[1] == 4 and releases == []
    assert next(first)[1] == 1 and releases == [], "no cleanup between native frames"
    tail = list(first)
    assert releases == [(0, 1)]
    second = list(worker.synthesize_stream(config, model, np, torch, "second"))
    assert len(releases) == 2 and model.tts_model.feat_decoder.estimator is resident
    assert np.frombuffer(tail[0][0], dtype="<f4").tolist() == [6, 7]
    assert np.frombuffer(b"".join(frame[0] for frame in second), dtype="<f4").tolist() == list(range(1, 8))


def test_full_vox_request_releases_cache_after_valid_complete_pcm():
    config, model, torch, _, _ = setup_stream([])
    events = []
    def generate(**kwargs):
        events.append("generate")
        return Tensor([1, 2])
    model.tts_model.generate = generate
    torch.cuda.empty_cache = lambda: events.append("empty_cache")
    raw, samples, _ = worker.synthesize(config, model, np, torch, "text")
    assert events == ["generate", "empty_cache"]
    assert samples == 2 and np.frombuffer(raw, dtype="<f4").tolist() == [1, 2]


def test_optional_cache_api_guard_keeps_real_cleanup_failures_visible():
    worker.release_cuda_cache(SimpleNamespace(cuda=SimpleNamespace()))
    worker.release_cuda_cache(SimpleNamespace(cuda=SimpleNamespace(empty_cache=None)))
    def fail():
        raise RuntimeError("CUDA failure")
    with pytest.raises(RuntimeError, match="CUDA failure"):
        worker.release_cuda_cache(SimpleNamespace(cuda=SimpleNamespace(empty_cache=fail)))


def test_ready_cuda_allocator_metadata_is_bounded_and_optional():
    cuda = SimpleNamespace(memory_allocated=lambda: 2 * 1024 ** 3,
        memory_reserved=lambda: 3 * 1024 ** 3)
    assert worker.cuda_memory_metadata(SimpleNamespace(cuda=cuda)) == {
        "cuda_memory_allocated_mib": 2048, "cuda_memory_reserved_mib": 3072}
    cuda.memory_allocated = lambda: True
    cuda.memory_reserved = lambda: 2 ** 61
    assert worker.cuda_memory_metadata(SimpleNamespace(cuda=cuda)) == {}
    assert worker.cuda_memory_metadata(SimpleNamespace()) == {}


def test_native_worker_aborts_stream_early_when_cancelled():
    config, model, torch, _, advanced = setup_stream([[1, 2], [3, 4], [5, 6], [7, 8]])
    mark_compiled(model)
    releases = []
    torch.cuda.empty_cache = lambda: releases.append(tuple(advanced))
    cancel_flag = False
    stream = worker.synthesize_stream(
        config, model, np, torch, "Привет", is_cancelled=lambda: cancel_flag
    )
    first = next(stream)
    assert np.frombuffer(first[0], dtype="<f4").tolist() == [1, 2]
    assert advanced == [0]
    cancel_flag = True
    assert list(stream) == []
    assert advanced == [0], "cancelled stream must stop without advancing remaining steps"
    assert releases == [(0,)]


@pytest.mark.parametrize("mode", ["A", "B"])
@pytest.mark.parametrize("prompt_text,expected_text", [
    ("Привет, я Мишка.", "Привет, я Мишка. "),
    ("Привет, я Мишка", "Привет, я Мишка. "),
    ("Привет, я Мишка?  ", "Привет, я Мишка? "),
], ids=["period", "no-punctuation", "question-whitespace"])
def test_shtorm_ru_supports_mode_a_and_b_with_normalize_false_and_optional_adapter(tmp_path, monkeypatch, mode, prompt_text, expected_text):
    config, model, torch, calls, advanced = setup_stream([[0.5, 0.25], [0.1]])
    mark_compiled(model)
    model.tts_model.eval = lambda: None
    cache_calls = []
    model.tts_model.build_prompt_cache = lambda **kwargs: (cache_calls.append(kwargs) or {"cache": True, **kwargs})
    model.tts_model.generate_with_prompt_cache_streaming = lambda **kwargs: (
        calls.append({"cached_stream": kwargs}),
        iter([Tensor([0.5, 0.25])]),
    )[1]
    model.tts_model.generate_with_prompt_cache = lambda **kwargs: (calls.append({"cached": kwargs}) or Tensor([0.2, -0.2]))
    model.tts_model.generate = lambda **kwargs: (calls.append({"gen": kwargs}) or Tensor([0.2, -0.2]))
    source = tmp_path / "source"
    source.mkdir()
    factory_calls = []
    module = SimpleNamespace(
        __file__=str(source / "__init__.py"),
        VoxCPM=SimpleNamespace(from_pretrained=lambda path, **kwargs: (factory_calls.append((path, kwargs)) or model)),
    )
    torch.cuda.is_available = lambda: True
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(__version__="5.3.0"))
    monkeypatch.setitem(sys.modules, "voxcpm", module)
    config.update(
        route="shtorm_ru",
        files=[],
        source_root=str(source),
        model_root="/private/shtorm",
        adapter_root=None,
    )
    if mode == "B":
        config.update(prompt_wav="/private/prompt.wav", prompt_text=prompt_text)
    original_path = sys.path[:]
    try:
        loaded_model, _, _, _, loaded_count = worker.load_model(config)
    finally:
        sys.path[:] = original_path
    assert loaded_count is None
    assert "lora_weights_path" not in factory_calls[0][1]
    expected_prompt = (
        {"prompt_wav_path": "/private/prompt.wav", "prompt_text": expected_text, "reference_wav_path": "/private/reference.wav"}
        if mode == "B"
        else {"reference_wav_path": "/private/reference.wav"}
    )
    assert cache_calls[0] == expected_prompt
    if mode == "B":
        assert cache_calls[1] == {"reference_wav_path": "/private/reference.wav"}
        assert loaded_model._mishka_prompt_cache["prompt_text"] == expected_text
        assert config["prompt_text"] == prompt_text
    else:
        assert len(cache_calls) == 1
    # Warmup call uses normalize=False and matching prompt kwargs.
    assert calls[1]["normalize"] is False
    for k, v in expected_prompt.items():
        assert calls[1][k] == v

    target_text = "Я вним+ательно слу+шаю."
    list(worker.synthesize_stream(config, loaded_model, np, torch, target_text))
    assert calls[-1]["cached_stream"]["target_text"] == target_text
    assert calls[-1]["cached_stream"]["normalize"] is False
    if mode == "B":
        assert calls[-1]["cached_stream"]["prompt_cache"]["prompt_text"] == expected_text

    worker.synthesize(config, loaded_model, np, torch, target_text)
    assert calls[-1]["cached"]["target_text"] == target_text
    assert calls[-1]["cached"]["normalize"] is False
    if mode == "B":
        assert calls[-1]["cached"]["prompt_cache"]["prompt_text"] == expected_text

    list(worker.synthesize_stream(config, loaded_model, np, torch, "Да!"))
    assert "prompt_text" not in calls[-1]["cached_stream"]["prompt_cache"]

    loaded_model._mishka_prompt_cache = None
    loaded_model._mishka_short_prompt_cache = None
    worker.synthesize(config, loaded_model, np, torch, "В парке б+елки")
    assert calls[-1]["gen"]["target_text"] == "В парке б+елки"
    assert calls[-1]["gen"]["normalize"] is False
    for k, v in expected_prompt.items():
        assert calls[-1]["gen"][k] == v

    list(worker.synthesize_stream(config, loaded_model, np, torch, "В парке б+елки"))
    assert calls[-1]["normalize"] is False
    for k, v in expected_prompt.items():
        assert calls[-1][k] == v


def test_shtorm_ru_uses_ref_only_for_ultra_short_utterances():
    cfg = {"prompt_wav": "/p.wav", "prompt_text": "пример текста", "reference_audio": "/r.wav"}
    assert worker._vox_prompt_kwargs(cfg, "Да!") == {"reference_wav_path": "/r.wav"}
    assert worker._vox_prompt_kwargs(cfg, "Хорошо, давай поиграем!") == {
        "prompt_wav_path": "/p.wav", "prompt_text": "пример текста. ", "reference_wav_path": "/r.wav",
    }
    model = SimpleNamespace(_mishka_prompt_cache="MODE_B", _mishka_short_prompt_cache="MODE_A")
    assert worker._select_prompt_cache(cfg, model, "Да!") == "MODE_A"
    assert worker._select_prompt_cache(cfg, model, "Хорош+о, дав+ай поигр+аем!") == "MODE_B"


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("cached", [False, True])
def test_short_continuation_uses_exact_paired_cache_or_kwargs(native, cached):
    config, model, torch, calls, _ = setup_stream([[.25, -.25]])
    config.update(route="shtorm_ru", conditioning_mode="continuation_only",
                  prompt_wav="/private/prompt.wav", prompt_text="Публичная фраза")
    paired_cache = {"kind": "paired"}
    model._mishka_prompt_cache = paired_cache if cached else None
    model._mishka_short_prompt_cache = {"kind": "reference_only"}
    model.tts_model.generate = lambda **kwargs: (calls.append(kwargs) or Tensor([.25, -.25]))
    model.tts_model.generate_with_prompt_cache = lambda **kwargs: (calls.append(kwargs) or Tensor([.25, -.25]))
    model.tts_model.generate_with_prompt_cache_streaming = lambda **kwargs: (
        calls.append(kwargs) or iter([Tensor([.25, -.25])]))
    if native:
        list(worker.synthesize_stream(config, model, np, torch, "Прив+ет!"))
    else:
        worker.synthesize(config, model, np, torch, "Прив+ет!")
    generated = calls[-1]
    assert generated["target_text"] == "Прив+ет!"
    if cached:
        assert generated["prompt_cache"] is paired_cache
    else:
        assert generated["prompt_wav_path"] == "/private/prompt.wav"
        assert generated["prompt_text"] == "Публичная фраза. "
    assert "reference_wav_path" not in generated


def test_shtorm_ru_omits_normalize_when_underlying_tts_model_forbids_it():
    class StrictVoxCPM2:
        def _generate(self, target_text, reference_wav_path="", max_len=300,
                      inference_timesteps=10, cfg_value=2.0, retry_badcase=False,
                      streaming=False, streaming_prefix_len=4, seed=None):
            yield Tensor([0.25, -0.25])
        def generate(self, *args, **kwargs):
            return next(self._generate(*args, streaming=False, **kwargs))
        def generate_streaming(self, *args, **kwargs):
            return self._generate(*args, streaming=True, **kwargs)
    model = SimpleNamespace(tts_model=StrictVoxCPM2())
    torch = SimpleNamespace(
        manual_seed=lambda seed: None,
        cuda=SimpleNamespace(synchronize=lambda: None),
        inference_mode=contextlib.nullcontext,
        autocast=lambda **kwargs: contextlib.nullcontext(), bfloat16="bfloat16",
    )
    cfg = {"route": "shtorm_ru", "sample_rate": 4, "reference_audio": "/r.wav", "limits": {"max_audio_seconds": 5}}
    raw, samples, _ = worker.synthesize(cfg, model, np, torch, "молод+ец")
    assert samples == 2 and raw
    frames = list(worker.synthesize_stream(cfg, model, np, torch, "молод+ец"))
    assert len(frames) == 1
