#!/usr/bin/env python3
"""Private stdio worker; run only by ExperimentalTTSProvider in its own venv.

No listening socket, downloads, adapter switching, shell commands or fallback.
The stdout protocol is JSON header + bounded little-endian float32 PCM frames.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.foundation.conditioning_recipe import (
    identity_fields, use_short_reference,
    request_recipe_identity, separated_prompt_text, validate_recipe,
)

MAX_INIT_BYTES = 512 * 1024
MAX_COMMAND_BYTES = 16 * 1024
_VOX_ROUTES = {"voxcpm765", "vox555", "shtorm_ru"}
ROUTES = {"qwen765"} | _VOX_ROUTES


def _vox_prompt_kwargs(config, text=None):
    if config.get("prompt_wav") and config.get("prompt_text"):
        if config.get("reference_audio") and use_short_reference(config, text):
            return {"reference_wav_path": config["reference_audio"]}
        kwargs = {
            "prompt_wav_path": config["prompt_wav"],
            "prompt_text": separated_prompt_text(config["prompt_text"]),
        }
        if config.get("reference_audio") and config.get("conditioning_mode") != "continuation_only":
            kwargs["reference_wav_path"] = config["reference_audio"]
        return kwargs
    return {"reference_wav_path": config["reference_audio"]}


def _select_prompt_cache(config, model, text):
    if use_short_reference(config, text):
        short_cache = getattr(model, "_mishka_short_prompt_cache", None)
        if short_cache is not None:
            return short_cache
    return getattr(model, "_mishka_prompt_cache", None)


def _supports_kwarg(method, underlying_name, kwarg):
    import inspect
    owner = getattr(method, "__self__", None)
    target = getattr(owner, underlying_name, None) if owner is not None else None
    fn = target if callable(target) else method
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return kwarg in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _vox_extra_kwargs(config, method=None, *, underlying_name="_generate"):
    if config.get("route") != "shtorm_ru":
        return {}
    if method is not None and not _supports_kwarg(method, underlying_name, "normalize"):
        return {}
    return {"normalize": False}

def read_command(maximum):
    line = sys.stdin.buffer.readline(maximum + 1)
    if not line:
        return None
    if len(line) > maximum or not line.endswith(b"\n"):
        raise ValueError("command size")
    value = json.loads(line)
    if not isinstance(value, dict):
        raise ValueError("command schema")
    return value


def send(protocol, header, pcm=None):
    line = json.dumps(header, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(line) > 8192:
        raise ValueError("header size")
    protocol.write(line)
    if pcm is not None:
        protocol.write(pcm)
    protocol.flush()


def release_cuda_cache(torch):
    """Return only unused allocator blocks; retain model and live graph pools.

    Call at a completed warmup/request boundary, never between native frames.
    An actual CUDA cleanup failure remains a visible worker failure.
    """
    empty_cache = getattr(getattr(torch, "cuda", None), "empty_cache", None)
    if callable(empty_cache):
        empty_cache()


def cuda_memory_metadata(torch):
    """Optional bounded allocator readings, excluding driver/other processes."""
    values = {}
    for label, method in (("allocated", "memory_allocated"), ("reserved", "memory_reserved")):
        reader = getattr(getattr(torch, "cuda", None), method, None)
        if not callable(reader):
            continue
        try:
            size = reader()
        except Exception:
            continue
        if type(size) is int and 0 <= size <= 2 ** 60:
            values[f"cuda_memory_{label}_mib"] = size // (1024 * 1024)
    return values


def warm_native_model(config, model, np, torch):
    """Compile/capture the serving context before the parent admits a job.

    VoxCPM's constructor already warms full generation. Native serving adds
    reference conditioning and autocast; warm that exact path as well, using
    a fixed Russian greeting and up to 24 patches without private request text.
    """
    tts = model.tts_model
    if (not hasattr(tts.base_lm.forward_step, "_torchdynamo_orig_callable")
            or not hasattr(tts.residual_lm.forward_step, "_torchdynamo_orig_callable")
            or not hasattr(tts.feat_encoder, "_orig_mod")
            or not hasattr(tts.feat_decoder.estimator, "_orig_mod")):
        raise RuntimeError("Vox optimization unavailable")
    torch.manual_seed(42)
    np.random.seed(42)
    nonzero = False
    with torch.inference_mode(), torch.autocast(device_type="cuda", dtype=torch.bfloat16):
        extra = _vox_extra_kwargs(config, tts.generate_streaming)
        for generated in tts.generate_streaming(
            target_text="Привет! Я Мишка, рад тебя слышать.",
            **_vox_prompt_kwargs(config), max_len=24,
            inference_timesteps=10, cfg_value=2.0, retry_badcase=False,
            seed=42, streaming_prefix_len=4, **extra,
        ):
            audio = np.asarray(generated.detach().cpu().float().numpy(), dtype=np.float32)
            if not np.isfinite(audio).all():
                raise ValueError("invalid warmup PCM")
            nonzero = nonzero or bool(np.any(audio))
    torch.cuda.synchronize()
    if not nonzero:
        raise ValueError("empty warmup PCM")


def load_model(config):
    # Recheck on every worker start; the parent may have validated hours ago.
    # File descriptors are not accepted from untrusted network requests.
    for entry in config["files"]:
        path = Path(entry["absolute_path"])
        if not path.is_file() or path.stat().st_size != entry["bytes"]:
            raise ValueError("asset unavailable")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != entry["sha256"]:
                raise ValueError("asset identity")
    root = Path(config["source_root"]).resolve(strict=True)
    sys.path.insert(0, str(root))
    import numpy as np
    import torch
    import transformers
    expected_transformers = "4.57.3" if config["route"] == "qwen765" else "5.3.0"
    if transformers.__version__ != expected_transformers:
        raise ValueError("runtime profile mismatch")
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA required")
    module = importlib.import_module("qwen_tts" if config["route"] == "qwen765" else "voxcpm")
    if not Path(module.__file__).resolve().is_relative_to(root):
        raise ValueError("source package mismatch")
    loaded_count = None
    if config["route"] == "qwen765":
        model = module.Qwen3TTSModel.from_pretrained(
            config["model_root"], device_map="cuda:0", dtype=torch.bfloat16,
            attn_implementation="sdpa", local_files_only=True,
        )
        model.model.eval()
    else:
        adapter_root = config.get("adapter_root")
        from_pretrained_kwargs = {
            "load_denoiser": False, "local_files_only": True,
            # Upstream optimize() checks the literal device string "cuda";
            # "cuda:0" silently disables compilation despite optimize=True.
            "optimize": True, "device": "cuda",
        }
        if adapter_root:
            from_pretrained_kwargs["lora_weights_path"] = adapter_root
        model = module.VoxCPM.from_pretrained(config["model_root"], **from_pretrained_kwargs)
        if adapter_root:
            # from_pretrained logs loaded/skipped but does not expose them. Repeat
            # the same adapter load to enforce the real return-value contract used
            # in the saved generate_comparison.py, before admitting any request.
            loaded, skipped = model.load_lora(adapter_root)
            from safetensors import safe_open
            with safe_open(str(Path(adapter_root) / "lora_weights.safetensors"),
                           framework="pt", device="cpu") as stream:
                expected_keys = set(stream.keys())
            if not loaded or skipped or set(loaded) != expected_keys:
                raise RuntimeError("incomplete LoRA load")
            model.set_lora_enabled(True)
            loaded_count = len(loaded)
        model.tts_model.eval()
        warm_native_model(config, model, np, torch)
        build_cache = getattr(model.tts_model, "build_prompt_cache", None)
        if callable(build_cache):
            model._mishka_prompt_cache = build_cache(**_vox_prompt_kwargs(config))
            if config.get("prompt_wav") and config.get("prompt_text") and config.get("reference_audio"):
                model._mishka_short_prompt_cache = build_cache(reference_wav_path=config["reference_audio"])
    torch.cuda.synchronize()
    if config["route"] != "qwen765":
        release_cuda_cache(torch)
    return model, np, torch, transformers, loaded_count


def synthesize(config, model, np, torch, text):
    torch.manual_seed(42)
    np.random.seed(42)
    torch.cuda.synchronize()
    started = time.perf_counter()
    with torch.inference_mode():
        if config["route"] == "qwen765":
            wavs, rate = model.generate_custom_voice(
                text=text, language="Russian", speaker="mishka",
                max_new_tokens=300, do_sample=False,
            )
            if len(wavs) != 1 or rate != config["sample_rate"]:
                raise ValueError("Qwen output contract")
            audio = np.asarray(wavs[0], dtype=np.float32)
        else:
            # Keep the trained-model settings and verified conditioning recipe.
            prompt_cache = _select_prompt_cache(config, model, text)
            with torch.autocast(device_type="cuda", dtype=torch.bfloat16):
                cached_fn = getattr(model.tts_model, "generate_with_prompt_cache", None)
                if prompt_cache is not None and callable(cached_fn):
                    extra = _vox_extra_kwargs(config, cached_fn, underlying_name="_generate_with_prompt_cache")
                    generated = cached_fn(
                        target_text=text, prompt_cache=prompt_cache,
                        max_len=300, inference_timesteps=10, cfg_value=2.0,
                        retry_badcase=False, seed=42, **extra,
                    )
                else:
                    extra = _vox_extra_kwargs(config, model.tts_model.generate)
                    generated = model.tts_model.generate(
                        target_text=text, **_vox_prompt_kwargs(config, text=text),
                        max_len=300, inference_timesteps=10, cfg_value=2.0,
                        retry_badcase=False, seed=42, **extra,
                    )
                if isinstance(generated, tuple):
                    generated = generated[0]
            audio = generated.detach().cpu().float().numpy()
    torch.cuda.synchronize()
    inference_ms = (time.perf_counter() - started) * 1000
    audio = np.asarray(audio, dtype=np.float32).reshape(-1)
    maximum = int(config["sample_rate"] * config["limits"]["max_audio_seconds"])
    if not 0 < audio.size <= maximum or not np.isfinite(audio).all() or not np.any(audio):
        raise ValueError("invalid or oversized PCM")
    raw = audio.astype("<f4", copy=False).tobytes()
    if config["route"] != "qwen765":
        release_cuda_cache(torch)
    return raw, int(audio.size), inference_ms


def synthesize_stream(config, model, np, torch, text, is_cancelled=None):
    """Yield Vox's incremental VAE output, never cumulative or padded audio."""
    if config["route"] not in _VOX_ROUTES:
        raise ValueError("native streaming unsupported")
    torch.manual_seed(42)
    np.random.seed(42)
    torch.cuda.synchronize()
    started = time.perf_counter()
    maximum = int(config["sample_rate"] * config["limits"]["max_audio_seconds"])
    frame_limit = config["sample_rate"]  # At most one second per binary frame.
    total = 0
    nonzero = False
    cancelled = False
    prompt_cache = _select_prompt_cache(config, model, text)
    with torch.inference_mode(), torch.autocast(device_type="cuda", dtype=torch.bfloat16):
        cached_fn = getattr(model.tts_model, "generate_with_prompt_cache_streaming", None)
        if prompt_cache is not None and callable(cached_fn):
            extra = _vox_extra_kwargs(config, cached_fn, underlying_name="_generate_with_prompt_cache")
            increments = cached_fn(
                target_text=text, prompt_cache=prompt_cache,
                max_len=300, inference_timesteps=10, cfg_value=2.0,
                retry_badcase=False, seed=42, streaming_prefix_len=4, **extra,
            )
        else:
            extra = _vox_extra_kwargs(config, model.tts_model.generate_streaming)
            increments = model.tts_model.generate_streaming(
                target_text=text, **_vox_prompt_kwargs(config, text=text),
                max_len=300, inference_timesteps=10, cfg_value=2.0,
                retry_badcase=False, seed=42, streaming_prefix_len=4, **extra,
            )
        it = iter(increments)
        try:
            while True:
                if is_cancelled is not None and is_cancelled():
                    cancelled = True
                    break
                try:
                    generated = next(it)
                except StopIteration:
                    break
                if isinstance(generated, tuple):
                    generated = generated[0]
                audio = np.asarray(generated.detach().cpu().float().numpy(), dtype=np.float32).reshape(-1)
                if not audio.size:
                    continue
                total += int(audio.size)
                if total > maximum or not np.isfinite(audio).all():
                    raise ValueError("invalid or oversized PCM")
                nonzero = nonzero or bool(np.any(audio))
                torch.cuda.synchronize()
                elapsed = (time.perf_counter() - started) * 1000
                for offset in range(0, int(audio.size), frame_limit):
                    frame = audio[offset:offset + frame_limit]
                    yield frame.astype("<f4", copy=False).tobytes(), int(frame.size), elapsed
        finally:
            close_gen = getattr(increments, "close", None)
            if callable(close_gen):
                close_gen()
    if cancelled:
        torch.cuda.synchronize()
        release_cuda_cache(torch)
        return
    if not total or not nonzero:
        raise ValueError("invalid PCM")
    release_cuda_cache(torch)


def _start_command_reader(cmd_queue, cancelled_requests, cancel_lock):
    """Read stdin commands concurrently so cancel requests abort active streams promptly."""
    def _reader():
        try:
            while True:
                try:
                    cmd = read_command(MAX_COMMAND_BYTES)
                except Exception as exc:
                    cmd_queue.put(exc)
                    return
                if cmd is None:
                    cmd_queue.put(None)
                    return
                if cmd.get("op") == "cancel" and isinstance(cmd.get("request_id"), str):
                    with cancel_lock:
                        cancelled_requests.add(cmd["request_id"])
                    continue
                cmd_queue.put(cmd)
        except Exception as exc:
            cmd_queue.put(exc)

    thread = threading.Thread(target=_reader, name="mishka-worker-stdin", daemon=True)
    thread.start()


def _arm_parent_death_signal():
    """Ensure the Linux kernel terminates this GPU worker if the parent stand dies."""
    if not sys.platform.startswith("linux"):
        return
    try:
        import ctypes
        import signal
        initial_ppid = os.getppid()
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        PR_SET_PDEATHSIG = 1
        libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM)
        if os.getppid() != initial_ppid or os.getppid() <= 1:
            raise SystemExit(0)
    except SystemExit:
        raise
    except Exception:
        pass


def main():
    _arm_parent_death_signal()
    # Keep even native-library writes to fd 1 out of the binary protocol.
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    config = None
    try:
        first = read_command(MAX_INIT_BYTES)
        if first is None or first.get("op") != "init":
            raise ValueError("init required")
        config = first["config"]
        if config["route"] not in ROUTES:
            raise ValueError("unknown route")
        validate_recipe(config)
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        model, np, torch, transformers, loaded_count = load_model(config)
        send(protocol, {"op": "ready", "route": config["route"],
            **{key: config[key] for key in identity_fields(config)},
            "torch_version": torch.__version__, "transformers_version": transformers.__version__,
            "lora_loaded_tensors": loaded_count,
            "native_streaming": config["route"] in _VOX_ROUTES,
            "cooperative_cancel": True,
            **cuda_memory_metadata(torch)})
        cmd_queue: queue.Queue = queue.Queue()
        cancelled_requests: set[str] = set()
        cancel_lock = threading.Lock()
        _start_command_reader(cmd_queue, cancelled_requests, cancel_lock)

        def is_cancelled(rid: str) -> bool:
            with cancel_lock:
                return rid in cancelled_requests

        while True:
            command = cmd_queue.get()
            if isinstance(command, Exception):
                raise command
            if command is None:
                return
            text = command.get("text")
            request_id = command.get("request_id")
            if (command.get("op") not in {"synthesize", "synthesize_stream"} or not isinstance(request_id, str)
                    or len(request_id) != 32 or any(c not in "0123456789abcdef" for c in request_id)
                    or not isinstance(text, str) or not text.strip()
                    or len(text) > config["limits"]["max_text_chars"]
                    or len(text.encode("utf-8")) > 8192):
                raise ValueError("invalid synthesis command")
            if command["op"] == "synthesize_stream":
                identity = {"route": config["route"], "request_id": request_id,
                            **{key: config[key] for key in identity_fields(config)},
                            **request_recipe_identity(config, text)}
                frames = total = 0
                first_ms = None
                elapsed = 0.0
                for raw, size, elapsed in synthesize_stream(
                    config, model, np, torch, text, is_cancelled=lambda rid=request_id: is_cancelled(rid)
                ):
                    if first_ms is None:
                        first_ms = elapsed
                    send(protocol, {"op": "audio_chunk", **identity, "index": frames,
                        "samples": size, "format": "f32le", "inference_ms": elapsed}, raw)
                    frames += 1
                    total += size
                if is_cancelled(request_id):
                    with cancel_lock:
                        cancelled_requests.discard(request_id)
                    send(protocol, {"op": "cancelled", **identity, "frames": frames, "samples": total,
                        "inference_ms": elapsed})
                else:
                    send(protocol, {"op": "done", **identity, "frames": frames, "samples": total,
                        "inference_ms": elapsed, "native_first_chunk_ms": first_ms})
                continue
            if config["route"] in _VOX_ROUTES and (
                callable(getattr(model.tts_model, "generate_with_prompt_cache_streaming", None))
                or callable(getattr(model.tts_model, "generate_streaming", None))
            ):
                chunks = []
                total = 0
                elapsed = 0.0
                for raw, size, elapsed in synthesize_stream(
                    config, model, np, torch, text, is_cancelled=lambda rid=request_id: is_cancelled(rid)
                ):
                    chunks.append(raw)
                    total += size
                if is_cancelled(request_id):
                    with cancel_lock:
                        cancelled_requests.discard(request_id)
                    send(protocol, {"op": "cancelled", "route": config["route"], "request_id": request_id,
                        "sample_rate": config["sample_rate"], "samples": total, "inference_ms": elapsed,
                        **request_recipe_identity(config, text)})
                    continue
                raw = b"".join(chunks)
            else:
                raw, total, elapsed = synthesize(config, model, np, torch, text)
            send(protocol, {"op": "audio", "route": config["route"], "request_id": request_id,
                "sample_rate": config["sample_rate"], "samples": total, "format": "f32le",
                "inference_ms": elapsed,
                **request_recipe_identity(config, text)}, raw)
    except Exception:
        # No private paths, text, exception strings or tracebacks in protocol.
        send(protocol, {"op": "error", "code": "experimental_voice_worker_failed"})
        raise SystemExit(1)
    finally:
        protocol.close()


if __name__ == "__main__":
    main()
