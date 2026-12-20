"""Offline Clinical C21 listening kit. Only fixed fictional utterances, no device I/O."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
from scipy.io import wavfile

if __name__ == "__main__":
    # Run this *same* harness from each trusted checkout, including the older one.
    sys.path.insert(0, str(Path.cwd()))

from app.foundation.s2s import SoundDevicePlaybackController, prepare_provider_tts_text
from app.foundation.russian_stress import ruaccent_available
from scripts.qa_voice_parity import measure, sha256


# Same allowlist as app.foundation.api._build_s2s. Never select another voice.
C21 = {
    "model_sha256": "5c61cb1e9090a852c0f282a6bdd1be31f0c79ad94849f6376f8e6ea312f8d3b1",
    "adapter_sha256": "1dd0515481e8ce75c1c4587bf0dd28935090669878556d1e354f9f0c080021db",
    "reference_sha256": "e643e4de97ee1f01160505b97760ae53b604098cda18f422cd04f9c16ffdff2c",
    "recipe_sha256": "9f7efcb119fd2258c9dcaf64316d8a8eeabd0aa96e76204b4012f03f31c3636f",
    "conditioning_mode": "continuation_only",
    "sample_rate": 48000,
}
ROUTE = "shtorm_ru"
LANES = ("direct", "block", "native")
GAIN = SoundDevicePlaybackController.C21_GENERATED_GAIN
# The second column is the source sent to the normalizer. Listening notes are never sent.
CASES = (
    ("animals", "В лесу бегают белки, а в яйцах есть белки.", "бе́лки / белки́"),
    ("tears", "Мне грустно, я плачу.", "пла́чу"),
    ("pay", "Я плачу за проезд.", "плачу́"),
    ("hat", "На голове синий берет.", "бере́т"),
    ("takes", "Папа берет трубку.", "берёт"),
    ("endings", "У твоего дракона и у моего по два крыла.", "твоего, моего"),
    ("own", "Придумай имя для своего героя.", "своего"),
    ("today", "Из чего сегодня построим дом?", "чего, сегодня"),
    ("short", "Лёша!", "короткое обращение, начало звука"),
    ("address", "Андрюша, хочешь поиграть?", "имя и пауза"),
    ("hyphen", "Анна-Мария, я тебя слышу.", "обе части имени"),
    ("name", "Саша, послушай сказку!", "обращение"),
    ("mention", "Пусть Саша построит мост.", "упоминание, без вставки имени"),
    ("repeat", "Саша или Саша?", "два упоминания без вставки"),
    ("date", "Сегодня 19 декабря 2026 года.", "девятнадцатое декабря"),
    ("clock", "Игра начнётся в 10:35.", "десять часов тридцать пять минут"),
    ("room", "На 2-м этаже кабинет 305.", "втором, триста пять"),
    ("count", "Один кубик, 2 кубика и 5 кубиков.", "число и окончание"),
    ("clinic", "Где найти сенсорную комнату?", "се́нсорную комнату"),
    ("clinic-long", "Покажи, как пройти в сенсорную комнату.", "се́нсорную в середине фразы"),
    ("game", "Давай про Майнкрафт! Что построил Стив?", "переход между предложениями"),
    ("character", "Динозаврик Топ-Топ нашёл красный мяч.", "ритм имени, нашёл"),
    ("turn", "Расскажи, что было потом. Я слушаю.", "пауза, хвост после последнего слога"),
    ("long", "За дверью что-то шуршало. Я тихонько приоткрыл дверь, а там котёнок гонял клубок по полу!", "стыки, начало и конец"),
)


def corpus():
    return [{"id": key, "text": text, "listen": note,
             "prepared": prepare_provider_tts_text(ROUTE, text)}
            for key, text, note in CASES]


def require_c21(info):
    if any(info.get(k) != v for k, v in C21.items()):
        raise ValueError("C21 identity mismatch")


async def capture(provider, lane, text, token):
    """Measure when the consumer receives PCM, not when the handset produces sound."""
    started = time.perf_counter()
    times, blocks = [], []

    def take(chunk):
        times.append(round(1000 * (time.perf_counter() - started), 3))
        if (chunk is None or chunk.token != token or chunk.sample_rate != C21["sample_rate"]
                or not len(chunk.samples)):
            raise ValueError("missing or stale PCM")
        blocks.append(chunk.samples)

    args = (text, token, lambda: False)
    if lane == "native":
        async for chunk in provider.synthesize_audio_stream(*args, first_chunk=True):
            take(chunk)
    elif lane == "block":
        take(await provider.synthesize_stream_chunk(*args, first_chunk=True))
    elif lane == "direct":
        take(await provider.synthesize(*args))
    else:
        raise ValueError("unknown lane")
    meta = provider.request_metadata()
    require_c21(meta)
    if (not blocks or meta.get("actual_route") != ROUTE or meta.get("status") != "completed"
            or meta.get("effective_conditioning_mode") != "continuation_only"
            or meta.get("fallback_used") is not False or meta.get("passthrough_used") is not False
            or meta.get("native_streaming") is not (lane == "native")):
        raise ValueError("incomplete or substituted synthesis")
    audio = np.concatenate(blocks).astype(np.float32)
    if not np.isfinite(audio).all() or not np.any(audio):
        raise ValueError("invalid PCM")
    return audio * np.float32(GAIN), [len(block) for block in blocks], times


async def cancel_after_first(provider):
    """Native generator close and drain times. Does not measure a physical speaker."""
    stream = provider.synthesize_audio_stream(CASES[-1][1], 1000, lambda: False, first_chunk=True)
    try:
        first = await anext(stream)
        if first.token != 1000 or not len(first.samples):
            raise ValueError("invalid first block")
    finally:
        start = time.perf_counter()
        await stream.aclose()
    closed = time.perf_counter()
    meta = provider.request_metadata()
    require_c21(meta)
    if meta.get("status") != "cancelled" or meta.get("actual_route") != ROUTE:
        raise ValueError("cancellation not observed")
    await provider.wait_for_idle(lambda: False)
    idle = time.perf_counter()
    if not provider.readiness()["ready"]:
        raise ValueError("worker not ready after cancellation")
    await capture(provider, "native", "Я слушаю.", 1001)
    return {"close_ms": round((closed - start) * 1000, 3),
            "idle_ms": round((idle - start) * 1000, 3)}


def metrics(audio, lengths, arrivals):
    if (audio.ndim != 1 or not lengths or len(arrivals) != len(lengths)
            or any(type(n) is not int or n < 1 for n in lengths) or sum(lengths) != len(audio)
            or not np.isfinite(audio).all() or not np.isfinite(arrivals).all()
            or arrivals[0] < 0 or sorted(arrivals) != arrivals):
        raise ValueError("invalid waveform or timing")
    stats = measure(audio, C21["sample_rate"])
    if not stats["active_fraction"]:
        raise ValueError("silent waveform")
    seams = np.cumsum(lengths)[:-1]
    first_active = int(np.flatnonzero(np.abs(audio) >= 10 ** (stats["activity_threshold_dbfs"] / 20))[0])
    return {
        "first_pcm_ms": arrivals[0],
        "first_active_block_ms": arrivals[int(np.searchsorted(seams, first_active, side="right"))],
        "leading_quiet_ms": round(1000 * stats["leading_quiet_s"], 2),
        "longest_pause_ms": round(1000 * max(stats["internal_pauses_s"], default=0), 2),
        "trailing_quiet_ms": round(1000 * stats["trailing_quiet_s"], 2),
        "duration_ms": round(1000 * stats["duration_s"], 2),
        "peak": stats["peak"],
        "near_clip_fraction": stats["clipped_sample_fraction"],
        "source_near_clip_fraction": float(np.mean(np.abs(audio) >= .999 * GAIN)),
        "edge_step": float(max(abs(audio[0]), abs(audio[-1]))),
        "max_join_step": float(np.max(np.abs(audio[seams] - audio[seams - 1]))) if len(seams) else None,
    }


async def render(manifest, destination):
    from app.foundation.experimental_voice import create_experimental_tts_provider

    root = Path.cwd().resolve()
    if destination.resolve().is_relative_to(root):
        raise ValueError("choose a new private directory outside the checkout")
    revision = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    if subprocess.check_output(["git", "-C", str(root), "status", "--porcelain", "--", "app", "content", "scripts"]):
        raise ValueError("use a clean revision")
    provider = create_experimental_tts_provider(ROUTE, manifest)
    entries = {}
    try:
        require_c21(provider.configuration_readiness())
        destination.mkdir(mode=0o700, exist_ok=False)
        await provider.start()
        state = provider.readiness()
        require_c21(state)
        if not state["ready"] or state["actual_route"] != ROUTE or not state["native_streaming"]:
            raise ValueError("approved worker is not ready")
        versions = {key: state["worker_info"][key] for key in ("torch_version", "transformers_version")}
        rows = corpus()
        for lane in LANES:
            await capture(provider, lane, "Привет! Я Мишка.", 0)  # Warm up each path.
            for row in rows:
                pcm, sizes, times = await capture(provider, lane, row["prepared"], len(entries) + 1)
                key = row["id"] + "-" + lane
                path = destination / (key + ".wav")
                wavfile.write(path, C21["sample_rate"], pcm)
                entries[key] = dict(sha256=sha256(path), frames=sizes, arrival_ms=times)
        cancel = await cancel_after_first(provider)
    finally:
        await provider.close()
    report = dict(revision=revision, voice=C21, gain=GAIN, ruaccent=ruaccent_available(), cancel=cancel,
                  versions=versions, cases=rows, entries=entries)
    (destination / "run.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def load_run(folder):
    run = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    require_c21(run["voice"])
    keys = [key + "-" + lane for key, _, _ in CASES for lane in LANES]
    if (run["gain"] != GAIN or set(run["entries"]) != set(keys)
            or [(row["id"], row["text"]) for row in run["cases"]] != [(k, s) for k, s, _ in CASES]):
        raise ValueError("inconsistent corpus, routes or gain")
    values = {}
    for key in keys:
        entry = run["entries"][key]
        path = folder / (key + ".wav")
        if path.is_symlink() or path.stat().st_size > 40 * 1024 * 1024 or sha256(path) != entry["sha256"]:
            raise ValueError("WAV integrity check failed")
        rate, audio = wavfile.read(path)
        if rate != C21["sample_rate"] or audio.dtype != np.float32:
            raise ValueError("unexpected WAV format")
        values[key] = metrics(audio, entry["frames"], entry["arrival_ms"])
    return run, values


def compare(before, after):
    if before.samefile(after):
        raise ValueError("supply two independent recordings")
    left, a = load_run(before)
    right, b = load_run(after)
    if left["versions"] != right["versions"]:
        raise ValueError("different worker versions")
    if left["ruaccent"] != right["ruaccent"]:
        raise ValueError("different accent settings")
    return {"before": left["revision"], "after": right["revision"],
            "cancel": {"before": left["cancel"], "after": right["cancel"]},
            "prepared_changed": [x["id"] for x, y in zip(left["cases"], right["cases"])
                                 if x["prepared"] != y["prepared"]],
            "pairs": {k: {"before": a[k], "after": b[k]} for k in a}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("corpus")
    render_cli = commands.add_parser("render")
    render_cli.add_argument("manifest", type=Path)
    render_cli.add_argument("destination", type=Path)
    pair = commands.add_parser("compare")
    pair.add_argument("before", type=Path)
    pair.add_argument("after", type=Path)
    args = parser.parse_args()
    if args.command == "render":
        asyncio.run(render(args.manifest, args.destination))
        return
    result = corpus() if args.command == "corpus" else compare(args.before, args.after)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
