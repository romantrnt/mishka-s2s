"""Path-free identity of the fixed Shtorm inference contract (stdlib only)."""
from __future__ import annotations

import hashlib
import json


VOICE_IDENTITY_FIELDS = (
    'model_sha256', 'model_inventory_sha256', 'adapter_sha256', 'reference_sha256',
    'source_inventory_sha256', 'source_revision', 'runtime_profile', 'sample_rate',
)
RECIPE_IDENTITY_FIELDS = ('conditioning_mode', 'recipe_sha256')


def is_ultra_short_text(text) -> bool:
    return bool(text) and sum(ch.isalnum() for ch in str(text)) < 8


def use_short_reference(config: dict, text) -> bool:
    return is_ultra_short_text(text) and not (
        config.get('route') == 'shtorm_ru' and config.get('conditioning_mode') == 'continuation_only')


def request_recipe_identity(config: dict, text: str) -> dict:
    if config['route'] != 'shtorm_ru':
        return {}
    return {**{key: config[key] for key in RECIPE_IDENTITY_FIELDS},
            'effective_conditioning_mode': ('reference_only' if use_short_reference(config, text)
                                            else config['conditioning_mode'])}


def separated_prompt_text(text: str) -> str:
    value = text.strip()
    if value and value[-1] not in '.!?…:;':
        value += '.'
    return value + ' '


def plain_prompt_sha256(text: str | None) -> str | None:
    return hashlib.sha256(text.strip().encode('utf-8')).hexdigest() if text else None


def recipe_sha256(config: dict) -> str:
    """Use validated artifact hashes, never paths, plaintext, or visitor data."""
    payload = {key: config[key] for key in VOICE_IDENTITY_FIELDS}
    payload.update(
        schema_version=1, route='shtorm_ru', conditioning_mode=config['conditioning_mode'],
        prompt_wav_sha256=config.get('prompt_wav_sha256'),
        prompt_text_sha256=config.get('prompt_text_sha256'),
        separator_policy='terminal_punctuation_then_space_v1',
        short_text_policy=('continuation_for_all_lengths_v2' if config['conditioning_mode'] == 'continuation_only'
                           else 'alnum_lt8_reference_only_v1'),
        generation=dict(seed=42, cfg_value=2.0, inference_timesteps=10, max_len=300,
                        streaming_prefix_len=4, normalize=False, retry_badcase=False,
                        denoising=False),
    )
    raw = json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def identity_fields(config: dict) -> tuple[str, ...]:
    return (VOICE_IDENTITY_FIELDS + RECIPE_IDENTITY_FIELDS
            if config['route'] == 'shtorm_ru' else VOICE_IDENTITY_FIELDS)


def validate_recipe(config: dict) -> None:
    if config['route'] != 'shtorm_ru':
        if any(key in config for key in RECIPE_IDENTITY_FIELDS):
            raise ValueError('conditioning recipe is Shtorm-only')
        return
    paired = bool(config.get('prompt_wav') and config.get('prompt_text'))
    mode = config.get('conditioning_mode')
    if (mode not in {'reference_only', 'combined', 'continuation_only'}
            or bool(config.get('prompt_wav')) != bool(config.get('prompt_text'))
            or paired != (mode != 'reference_only')
            or not config.get('reference_audio')
            or config.get('prompt_text_sha256') != plain_prompt_sha256(config.get('prompt_text'))
            or bool(config.get('prompt_wav_sha256')) != paired
            or (paired and not any(
                entry.get('absolute_path') == config['prompt_wav']
                and entry.get('sha256') == config['prompt_wav_sha256']
                for entry in config['files']))
            or config.get('recipe_sha256') != recipe_sha256(config)):
        raise ValueError('invalid conditioning recipe')
