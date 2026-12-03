import hashlib
import json
from pathlib import Path

from app.foundation.canonical_contract import VoiceManifest
from app.foundation.voice_catalog import REQUIRED_PHRASE_IDS, load_phrase_catalog


def test_short_intro_is_one_current_voice_utterance_with_truthful_provenance():
    audio = Path(__file__).resolve().parents[1] / 'content/audio'
    catalogue = load_phrase_catalog(audio / 'phrase_catalog_ru.txt')
    manifest = VoiceManifest(audio / 'voice_manifest.json')
    entry = manifest.resolve('PHRASE_099')
    text = 'Привет! Я Мишка. Скажи, как тебя зовут?'
    assert entry is not None and entry['transcript'] == catalogue['PHRASE_099'] == text
    assert entry['content_hash'] == hashlib.sha256(text.encode()).hexdigest()
    assert entry['asset_sha256'] == '7706a35a4abc432f95bbf4d7861eb383b0d1874c87458a6a67bef12f03b2fab9'
    assert entry['sample_rate'] == 48000 and entry['duration_ms'] == 4480
    assert entry['clipped_sample_count'] == 0
    assert entry['approved_by'] == 'engineering-c21-generation'
    assert entry['listening_acceptance'] == 'pending'
    provenance = entry['provenance']
    assert provenance['kind'] == 'whole_utterance_generation'
    assert provenance['previous_asset_sha256'] == '77efb4621c3c98ca7842afa4ca07d0d59b23e48dc82ddaafc23fb5095a6ad424'
    generation = provenance['generation']
    assert generation['actual_route'] == 'shtorm_ru'
    assert generation['conditioning_mode'] == generation['effective_conditioning_mode'] == 'continuation_only'
    assert generation['recipe_sha256'] == '9f7efcb119fd2258c9dcaf64316d8a8eeabd0aa96e76204b4012f03f31c3636f'
    assert set(catalogue) == REQUIRED_PHRASE_IDS
    assert manifest.resolve('PHRASE_001')['asset_sha256'] == 'ecc44ef9e2d77f4bc92f456670b4964fb8f519d4ee6cf0731491f36a589a9a48'
    assert manifest.resolve('PHRASE_078')['asset_sha256'] == '310f94b70b43bdec56c14db4bca28de75b02a26231a1ac178d2a1ce322f513f1'
