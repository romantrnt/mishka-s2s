from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
import os
from typing import Any


def public_model_reference(value: str) -> str:
    """Keep ordinary model names, never disclose local/URL references."""
    return "[configured]" if any(char in str(value) for char in ("/", "\\")) else value


class SettingsError(ValueError):
    """Safe, field-scoped configuration error with no secret values."""


@dataclass(frozen=True)
class WeatherConfiguration:
    provider: str
    endpoint: str
    api_key: str
    latitude: float | None
    longitude: float | None
    timeout_s: float
    enabled: bool
    sources: dict[str, str] = field(default_factory=dict)
    conflicts: tuple[str, ...] = ()

    @property
    def available(self) -> bool:
        return self.enabled and self.provider == "yandex" and bool(
            self.api_key and self.latitude is not None and self.longitude is not None
        )


@dataclass(frozen=True)
class DeploymentPolicy:
    """Versioned canonical deployment policy for the production profile."""

    version: str = "mishka-deployment/v1"
    profile: str = "production_candidate"
    min_available_ram_gb: float = 12.0
    min_available_vram_gb: float = 8.0
    provenance: str = "canonical project-relative runtime configuration"
    benchmark_status: str = "benchmark_pending"


CANONICAL_POLICY = DeploymentPolicy()
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _raw(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name, default)
    return value.strip() if isinstance(value, str) else value


def _text(name: str, default: str) -> str:
    value = _raw(name, default)
    return value if value else default


def _bool(name: str, default: bool) -> bool:
    value = _raw(name, "true" if default else "false").lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise SettingsError(f"{name} must be a boolean")


def _int(name: str, default: int) -> int:
    value = _raw(name, str(default))
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise SettingsError(f"{name} must be an integer") from exc


def _compat_text(canonical: str, legacy: str, default: str) -> str:
    canonical_value = _raw(canonical)
    if canonical_value:
        return canonical_value
    legacy_value = _raw(legacy)
    return legacy_value if legacy_value else default


def _compat_source(canonical: str, legacy: str) -> str:
    if _raw(canonical):
        return canonical
    if _raw(legacy):
        return legacy
    return "default"


def _compat_conflict(canonical: str, legacy: str) -> bool:
    canonical_value = _raw(canonical)
    legacy_value = _raw(legacy)
    return bool(canonical_value and legacy_value and canonical_value != legacy_value)


def _compat_float(canonical: str, legacy: str, default: float) -> float:
    raw = _compat_text(canonical, legacy, str(default))
    try:
        result = float(raw)
    except (TypeError, ValueError) as exc:
        raise SettingsError(f"{canonical} must be a number") from exc
    if not math.isfinite(result):
        raise SettingsError(f"{canonical} must be finite")
    return result


def _compat_optional_float(canonical: str, legacy: str) -> float | None:
    raw = _compat_text(canonical, legacy, "")
    return None if not raw else _compat_float(canonical, legacy, 0.0)


def _float(name: str, default: float) -> float:
    value = _raw(name, str(default))
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise SettingsError(f"{name} must be a number") from exc
    if not math.isfinite(result):
        raise SettingsError(f"{name} must be finite")
    return result



def tts_evidence_key(settings: object) -> str:
    """Bounded public name of the configured synthesizer; VAD has its own identity."""
    name = getattr(settings, "tts_provider", "silero")
    return name if isinstance(name, str) and name in {"silero", "shtorm_ru", "vox555", "voxcpm765"} else "tts"



@dataclass(frozen=True)
class Settings:
    """Single typed boundary for canonical and explicit local/mock profiles."""

    profile: str = "mock"
    runtime_mode: str = "exhibition"
    venue_context: str = "clinical"
    # Child-data authorization is independent of operator authentication and
    # exhibition/clinical scenario policy. No production provider is assumed.
    identity_mode: str = "guest_only"
    max_client_source: str = "disabled"
    max_client_bundle: str = ""
    max_demo_state: str = ""
    max_demo_port: int = 19443
    max_demo_profiles_bundle: str = ""
    max_synthetic_data: bool = False
    max_server_url: str = ""
    max_ca_certificate: str = ""
    max_credential_file: str = ""
    profile_ready_ttl_s: float = 60.0
    host: str = "0.0.0.0"
    port: int = 8000
    policy_version: str = CANONICAL_POLICY.version
    no_voice_recording: bool = True
    content_root: str = "content"
    history_db: str = "runtime/data/session_history.sqlite3"
    stand_access_token: str = ""
    allow_query_token: bool = False
    mutation_auth_policy: str = "token_required"
    audio_output_device: str = ""
    audio_input_device: str = ""
    headless_turn_taking: bool = False
    vad_device: str = "cpu"
    hardware_mode: str = "fake"
    # Explicit exhibition operational policies. These are configuration
    # contracts, not alternate runtimes.
    audio_policy: str = "recorded_catalog"
    hid_policy: str = "space_lifecycle"
    lighting_policy: str = "canonical_effects"
    lighting_digit_mode: str = "legacy"
    session_journal_mode: str = "off"
    # Deprecated and ignored: SESSION_JOURNAL_MODE alone controls collection.
    dialogue_journal_enabled: bool = False
    dialogue_journal_dir: str = "runtime/private/session-journal"
    # Independent opt-in archive of newly created, anonymized stories.
    story_archive_mode: str = "off"
    story_archive_dir: str = "runtime/private/story-archive"
    webpanel_enabled: bool = True
    diagnostics_level: str = "standard"
    allow_degraded_hardware: bool = True
    usb_best_effort: bool = False
    lighting_device: str = ""
    lighting_baudrate: int = 115200
    lighting_timeout_s: float = 1.0
    hid_device: str = ""
    max_input_chars: int = 512
    session_timeout_s: int = 1200
    session_idle_timeout_s: int = 300
    confidence_threshold: float = 0.6

    llm_provider: str = "ollama"
    llm_model: str = "qwen3:14b"
    llm_quantization: str = "Q4_K_M"
    llm_context_length: int = 32_768
    llm_num_ctx: int = 4_096
    llm_temperature: float = 0.2
    llm_max_tokens: int = 96
    llm_keep_alive: str = "-1"
    llm_think: bool = False
    llm_warmup_timeout_s: float = 120.0
    ollama_base_url: str = "http://127.0.0.1:11434"
    vllm_base_url: str = "http://127.0.0.1:8001"

    stt_model: str = "large-v3-turbo"
    tts_provider: str = "silero"
    experimental_voice_manifest: str = ""
    silero_model: str = "v5_5_ru"
    silero_language: str = "ru"
    silero_speaker: str = "aidar"
    silero_sample_rate: int = 48_000
    silero_cache_path: str = "runtime/cache/silero/v5_5_ru.pt"
    silero_leading_silence_ms: int = 150
    voice_conversion: str = "rvc_v2"
    fast_audio_ack: bool = False
    fast_audio_ack_cooldown_s: float = 4.0

    rvc_project_root: str = "vendor/rvc"
    rvc_python: str = ".venv/bin/python"
    rvc_worker_script: str = ""
    rvc_model: str = "models/rvc/mishka-rvc.pth"
    rvc_index: str = "models/rvc/mishka-rvc.index"
    rvc_f0_method: str = "rmvpe"
    rvc_filter_radius: float = 3.0
    rvc_index_rate: float = 0.0
    rvc_protect: float = 0.33
    rvc_tmp_dir: str = "runtime/cache/rvc-tmp"
    rvc_f0_up_key: int = 0
    rvc_fallback_mode: str = "passthrough"

    min_available_ram_gb: float = CANONICAL_POLICY.min_available_ram_gb
    min_available_vram_gb: float = CANONICAL_POLICY.min_available_vram_gb

    audio_sample_rate: int = 16_000
    audio_channels: int = 1
    audio_format: str = "float32"
    vad_threshold: float = 0.25
    vad_continue_threshold: float = 0.15
    vad_preroll_ms: int = 320
    vad_silence_ms: int = 250
    min_speech_ms: int = 200
    max_speech_ms: int = 12_000
    max_audio_buffer_seconds: int = 15
    stt_timeout_s: float = 8.0
    llm_timeout_s: float = 10.0
    tts_timeout_s: float = 10.0
    rvc_timeout_s: float = 45.0
    rvc_startup_timeout_s: float = 60.0
    playback_timeout_s: float = 60.0
    max_response_chars: int = 320
    # Semantic TTS/RVC block, not token streaming.  Keep one to three
    # sentences together so Silero and RVC see a stable prosodic context.
    max_tts_chunk_chars: int = 240
    max_tts_first_chunk_chars: int = 240
    tts_queue_size: int = 4
    tts_queue_put_timeout_s: float = 2.0
    stt_confidence_threshold: float = 0.25
    stt_beam_size: int = 3
    max_turn_seconds: float = 60.0
    max_tts_queue_bytes: int = 256 * 1024
    max_tts_chunks_per_generation: int = 32
    max_history_entries: int = 20
    max_history_chars: int = 8192

    validation_provider: str | None = None
    story_backend_receipt_path: str = ""
    validation_model: str = "qwen3:14b"
    validation_timeout_ms: int = 10_000
    validation_keep_alive: str = "-1"
    validation_num_ctx: int = 4096
    validation_fail_closed: bool = True
    output_regex_validation: bool = True
    output_llm_validation: bool = True
    isolated_adult_test: bool = False

    watchdog_interval_s: float = 5.0
    watchdog_stale_after_s: float = 30.0
    watchdog_cooldown_s: float = 30.0
    audio_cleanup_timeout_s: float = 1.0
    observability_latency_limit: int = 500
    observability_event_limit: int = 500
    observability_watchdog_limit: int = 200
    # Cold GPU/model initialization can be much slower than steady-state;
    # keep startup fail-closed but leave enough room for the first load.
    e2e_warmup_timeout_s: float = 180.0
    e2e_stage_timeout_s: float = 120.0
    warmup_pcm_path: str = "assets/reference/mishka_24k_mono.wav"

    # Product identity and execution backend are separate contracts.
    scenario_id: str = "canonical_product"
    graph_backend: str = "langgraph"
    # Temporary compatibility alias; never use it to select the product flow.
    scenario_engine: str | None = None
    langgraph_strict: bool | None = None
    weather_provider: str | None = None
    weather_endpoint: str = "https://api.weather.yandex.ru/v2/forecast"
    yandex_weather_api_key: str = ""
    yandex_weather_latitude: float | None = None
    yandex_weather_longitude: float | None = None
    yandex_weather_timeout_s: float = 2.0

    def __post_init__(self) -> None:
        profile = str(self.profile).strip().lower()
        if self.validation_provider is None:
            object.__setattr__(self, "validation_provider", "mock" if profile == "mock" else "ollama")
        object.__setattr__(self, "scenario_id", str(self.scenario_id).strip().lower())
        object.__setattr__(self, "graph_backend", str(self.graph_backend).strip().lower())
        # Compatibility projection for legacy callers. "langgraph" here is
        # accepted only as an old alias for the LangGraph backend.
        if self.scenario_engine != "canonical":
            object.__setattr__(self, "scenario_engine", "canonical")
        if self.langgraph_strict is not True:
            object.__setattr__(self, "langgraph_strict", True)
        if self.weather_provider is None:
            object.__setattr__(self, "weather_provider", "demo" if profile == "mock" else "yandex")

    def validate(self) -> "Settings":
        profiles = {"mock", "local_cpu", "local_gpu", "production", "production_candidate", "exhibition_candidate", "production_qwen_rvc"}
        if self.profile not in profiles:
            raise SettingsError("MISHKA_PROFILE is unsupported")
        if self.runtime_mode not in {"exhibition", "clinical"}:
            raise SettingsError("MISHKA_RUNTIME_MODE must be exhibition or clinical")
        if self.venue_context not in {"exhibition", "clinical"}:
            raise SettingsError("MISHKA_VENUE_CONTEXT must be exhibition or clinical")
        if self.identity_mode not in {"guest_only", "max_json"}:
            raise SettingsError("MISHKA_IDENTITY_MODE must be guest_only or max_json")
        if self.identity_mode == "max_json" and self.runtime_mode != "exhibition":
            raise SettingsError("max_json currently requires the exhibition session policy")
        if self.max_client_source not in {"disabled", "local_demo", "expo_phone"}:
            raise SettingsError("MISHKA_MAX_CLIENT_SOURCE must be disabled, local_demo or expo_phone")
        from pathlib import Path
        if self.max_demo_profiles_bundle and (self.max_client_source != "local_demo"
                or not self.max_synthetic_data or not Path(self.max_demo_profiles_bundle).is_absolute()):
            raise SettingsError("Local demo profiles require an explicit synthetic local_demo source and absolute ZIP path")
        if self.max_client_source == "expo_phone":
            from urllib.parse import urlsplit
            try:
                origin = urlsplit(self.max_server_url)
                valid_origin = (origin.scheme == "https" and bool(origin.hostname)
                    and origin.username is None and origin.password is None
                    and origin.path in {"", "/"} and not origin.query and not origin.fragment
                    and (origin.port is None or 1 <= origin.port <= 65535))
            except ValueError:
                valid_origin = False
            if (self.identity_mode != "max_json" or self.runtime_mode != "exhibition"
                    or self.profile not in {"mock", "local_cpu", "local_gpu"}
                    or self.max_demo_state or not valid_origin
                    or not all(value and Path(value).is_absolute() for value in (
                        self.max_client_bundle, self.max_ca_certificate, self.max_credential_file))):
                raise SettingsError("expo_phone requires explicit HTTPS origin, package, CA and private credential paths")
        elif self.max_server_url or self.max_ca_certificate or self.max_credential_file:
            raise SettingsError("Expo settings require an explicit expo_phone source")
        if self.max_client_source == "local_demo":
            if (self.identity_mode != "max_json" or self.runtime_mode != "exhibition"
                    or self.max_synthetic_data is not True
                    or self.profile not in {"mock", "local_cpu", "local_gpu"}):
                raise SettingsError("local_demo requires explicit synthetic exhibition configuration")
            from pathlib import Path
            if not all(value and Path(value).is_absolute() for value in (self.max_client_bundle, self.max_demo_state)):
                raise SettingsError("local_demo requires absolute package and existing state paths")
            if type(self.max_demo_port) is not int or not 1024 <= self.max_demo_port <= 65535:
                raise SettingsError("local_demo requires a valid unprivileged loopback port")
        elif self.max_client_source != "expo_phone" and (self.max_synthetic_data or self.max_client_bundle or self.max_demo_state):
            raise SettingsError("Max client settings require an explicit local_demo source")
        if self.identity_mode == "max_json":
            injected_mock = self.profile == "mock" and self.hardware_mode in {"fake", "simulator"}
            live_demo = (self.max_client_source == "local_demo" and self.max_synthetic_data
                         and self.profile in {"local_cpu", "local_gpu"} and self.hardware_mode == "physical")
            remote_demo = (self.max_client_source == "local_demo" and self.max_synthetic_data
                           and self.profile in {"local_cpu", "local_gpu"} and self.hardware_mode == "simulator")
            live_expo = (self.max_client_source == "expo_phone"
                         and self.profile in {"local_cpu", "local_gpu"} and self.hardware_mode == "physical")
            if not (injected_mock or live_demo or remote_demo or live_expo):
                raise SettingsError("max_json requires mock injection or explicitly synthetic live-demo hardware")
            if remote_demo and (not self.stand_access_token or self.allow_query_token
                                or self.mutation_auth_policy != "token_required"):
                raise SettingsError("remote_demo requires token_required and header/cookie authentication")
            if (live_demo or live_expo) and ((self.allow_degraded_hardware and not self.usb_best_effort) or not self.hid_device or not self.lighting_device
                              or not self.stand_access_token or self.allow_query_token):
                raise SettingsError("live_demo requires explicit devices, fail-closed hardware and header/cookie authentication")


        for name, value, lower, upper in (
                ("MISHKA_PROFILE_READY_TTL_S", self.profile_ready_ttl_s, 0.1, 3600.0),
):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not lower <= value <= upper):
                raise SettingsError(f"{name} must be finite and within supported bounds")
        if self.audio_policy not in {"recorded_catalog"}:
            raise SettingsError("MISHKA_AUDIO_POLICY is unsupported")
        if self.hid_policy not in {"space_lifecycle"}:
            raise SettingsError("MISHKA_HID_POLICY is unsupported")
        if self.lighting_policy not in {"canonical_effects"}:
            raise SettingsError("MISHKA_LIGHTING_POLICY is unsupported")
        if type(self.lighting_digit_mode) is not str or self.lighting_digit_mode not in {"legacy", "fill_color"}:
            raise SettingsError("LIGHTING_DIGIT_MODE must be legacy or fill_color")
        if type(self.session_journal_mode) is not str or self.session_journal_mode not in {"off", "session", "file"}:
            raise SettingsError("SESSION_JOURNAL_MODE must be off, session or file")
        if not isinstance(self.dialogue_journal_dir, str) or not self.dialogue_journal_dir.strip():
            raise SettingsError("DIALOGUE_JOURNAL_DIR must not be empty")
        if type(self.story_archive_mode) is not str or self.story_archive_mode not in {"off", "file"}:
            raise SettingsError("STORY_ARCHIVE_MODE must be off or file")
        if not isinstance(self.story_archive_dir, str) or not self.story_archive_dir.strip():
            raise SettingsError("STORY_ARCHIVE_DIR must not be empty")
        if self.diagnostics_level not in {"quiet", "standard", "verbose"}:
            raise SettingsError("MISHKA_DIAGNOSTICS_LEVEL is unsupported")
        if self.mutation_auth_policy != "token_required":
            raise SettingsError("MISHKA_MUTATION_AUTH_POLICY is unsupported")
        if self.policy_version != CANONICAL_POLICY.version:
            raise SettingsError("MISHKA_POLICY_VERSION is unsupported")
        if not self.no_voice_recording:
            raise SettingsError("NO_VOICE_RECORDING must remain true")
        if self.port != 8000 and self.profile not in {"mock", "local_cpu", "local_gpu"}:
            raise SettingsError("production profile requires canonical port 8000")
        if self.llm_provider not in {"mock", "ollama", "vllm"}:
            raise SettingsError("LLM_PROVIDER is unsupported")
        if self.validation_provider not in {"mock", "ollama"}:
            raise SettingsError("VALIDATION_PROVIDER is unsupported")
        if (not self.output_regex_validation or not self.output_llm_validation) and (
                self.profile not in {"mock", "local_cpu", "local_gpu"} or not self.isolated_adult_test):
            raise SettingsError(
                "output regex/LLM validation cannot be disabled on child-facing profiles; "
                "set MISHKA_ISOLATED_ADULT_TEST=true on an isolated non-production profile"
            )
        if self.weather_provider not in {"demo", "yandex", "disabled"}:
            raise SettingsError("MISHKA_WEATHER_PROVIDER is unsupported")
        if not self.weather_endpoint.strip():
            raise SettingsError("YANDEX_WEATHER_URL must not be empty")
        if self.profile in {"production", "production_candidate", "exhibition_candidate", "production_qwen_rvc"} and self.weather_provider == "demo":
            raise SettingsError("production profile cannot use demo weather")
        if self.voice_conversion not in {"rvc_v2", "off", "disabled"}:
            raise SettingsError("unsupported MISHKA_VOICE_CONVERSION")
        if self.tts_provider not in {"silero", "voxcpm765", "vox555", "shtorm_ru"}:
            raise SettingsError("unsupported TTS provider")
        if self.tts_provider in {"voxcpm765", "vox555", "shtorm_ru"} and (self.profile != "local_gpu" or not self.experimental_voice_manifest):
            raise SettingsError("trained TTS requires local_gpu and explicit manifest")
        if self.rvc_fallback_mode not in {"passthrough", "controlled_passthrough", "fail_closed"}:
            raise SettingsError("unsupported RVC_FALLBACK_MODE")
        if not -24 <= self.rvc_f0_up_key <= 24:
            raise SettingsError("RVC_F0_UP_KEY is out of range")
        if self.rvc_f0_method != "rmvpe":
            raise SettingsError("RVC_F0_METHOD must match the accepted rmvpe release")
        if self.rvc_filter_radius < 0:
            raise SettingsError("RVC_FILTER_RADIUS must be non-negative")
        if not 0 <= self.rvc_index_rate <= 1 or not 0 <= self.rvc_protect <= 0.5:
            raise SettingsError("RVC index/protect settings are invalid")
        if self.voice_conversion == "rvc_v2" and not all((self.rvc_project_root.strip(), self.rvc_python.strip(), self.rvc_model.strip(), self.rvc_index.strip(), self.rvc_tmp_dir.strip())):
            raise SettingsError("RVC v2 requires project, python, model, index and tmp paths")
        production = self.profile in {"production", "production_candidate", "exhibition_candidate", "production_qwen_rvc"}
        if production and self.allow_query_token:
            raise SettingsError("MISHKA_ALLOW_QUERY_TOKEN is forbidden for production profiles")
        if production and self.llm_provider == "mock":
            raise SettingsError("production profile cannot use mock LLM")
        if production and self.validation_provider != "ollama":
            raise SettingsError("production profile requires Ollama validation")
        if self.scenario_id != "canonical_product":
            raise SettingsError("MISHKA_SCENARIO_ID must be canonical_product")
        if self.graph_backend != "langgraph":
            raise SettingsError("MISHKA_GRAPH_BACKEND must be langgraph")
        if self.scenario_engine != "canonical":
            raise SettingsError("MISHKA_SCENARIO_ENGINE compatibility alias is invalid")
        if not self.langgraph_strict:
            raise SettingsError("MISHKA_LANGGRAPH_STRICT must remain true")
        if not self.llm_model.strip():
            raise SettingsError("LLM_MODEL must not be empty")
        if not 0 <= self.llm_temperature <= 2:
            raise SettingsError("LLM_TEMPERATURE must be 0..2")
        if self.llm_num_ctx <= 0 or self.llm_context_length <= 0 or self.llm_num_ctx > self.llm_context_length:
            raise SettingsError("LLM_NUM_CTX must be positive and <= LLM_CONTEXT_LENGTH")
        if self.llm_max_tokens <= 0 or self.llm_warmup_timeout_s <= 0:
            raise SettingsError("LLM limits must be positive")
        if self.session_timeout_s <= 0 or self.session_idle_timeout_s <= 0 or self.session_idle_timeout_s > self.session_timeout_s:
            raise SettingsError("session timeouts are invalid")
        if not 0 < self.confidence_threshold <= 1:
            raise SettingsError("INTENT_CONFIDENCE_THRESHOLD must be 0..1")
        if not 0 < self.min_available_ram_gb <= 1024 or not 0 < self.min_available_vram_gb <= 1024:
            raise SettingsError("resource thresholds must be positive and bounded")
        if self.audio_format != "float32" or self.audio_channels != 1 or self.audio_sample_rate <= 0:
            raise SettingsError("audio contract must be mono float32 with positive sample rate")
        if not 0 < self.vad_continue_threshold <= self.vad_threshold <= 1:
            raise SettingsError("VAD thresholds are invalid")
        if not 200 <= self.vad_silence_ms <= 1200 or self.min_speech_ms >= self.max_speech_ms:
            raise SettingsError("speech timing limits are invalid")
        numeric = (self.stt_timeout_s, self.llm_timeout_s, self.tts_timeout_s, self.rvc_timeout_s, self.rvc_startup_timeout_s,
                   self.playback_timeout_s, self.tts_queue_put_timeout_s, self.max_turn_seconds,
                   self.audio_cleanup_timeout_s, self.watchdog_interval_s, self.watchdog_stale_after_s,
                   self.watchdog_cooldown_s, self.e2e_warmup_timeout_s, self.e2e_stage_timeout_s,
                   self.yandex_weather_timeout_s)
        if any(value <= 0 for value in numeric):
            raise SettingsError("duration settings must be positive")
        integers = (self.max_input_chars, self.max_response_chars, self.max_tts_chunk_chars,
                    self.max_tts_first_chunk_chars, self.tts_queue_size, self.max_tts_queue_bytes,
                    self.max_tts_chunks_per_generation, self.max_history_entries, self.max_history_chars,
                    self.validation_timeout_ms, self.validation_num_ctx, self.stt_beam_size,
                    self.observability_latency_limit, self.observability_event_limit, self.observability_watchdog_limit)
        if any(value <= 0 for value in integers):
            raise SettingsError("queue/history/observability limits must be positive")
        if not 0 <= self.stt_confidence_threshold <= 1:
            raise SettingsError("STT threshold is invalid")
        for name, value, lower, upper in (("YANDEX_WEATHER_LATITUDE", self.yandex_weather_latitude, -90, 90), ("YANDEX_WEATHER_LONGITUDE", self.yandex_weather_longitude, -180, 180)):
            if value is not None and not lower <= value <= upper:
                raise SettingsError(f"{name} is out of range")
        return self

    def weather_configuration(self) -> WeatherConfiguration:
        pairs = (("provider", "MISHKA_WEATHER_PROVIDER", "WEATHER_PROVIDER"),
                 ("endpoint", "YANDEX_WEATHER_URL", "WEATHER_URL"),
                 ("api_key", "YANDEX_WEATHER_API_KEY", "WEATHER_API_KEY"),
                 ("latitude", "YANDEX_WEATHER_LATITUDE", "WEATHER_LATITUDE"),
                 ("longitude", "YANDEX_WEATHER_LONGITUDE", "WEATHER_LONGITUDE"),
                 ("timeout_s", "YANDEX_WEATHER_TIMEOUT_S", "WEATHER_TIMEOUT_S"))
        sources = {name: _compat_source(canonical, legacy) for name, canonical, legacy in pairs}
        conflicts = tuple(name for name, canonical, legacy in pairs if _compat_conflict(canonical, legacy))
        return WeatherConfiguration(
            provider=self.weather_provider or ("demo" if self.profile == "mock" else "yandex"),
            endpoint=self.weather_endpoint, api_key=self.yandex_weather_api_key,
            latitude=self.yandex_weather_latitude, longitude=self.yandex_weather_longitude,
            timeout_s=self.yandex_weather_timeout_s,
            enabled=(self.weather_provider not in {"disabled", "off"}),
            sources=sources, conflicts=conflicts,
        )

    def redacted_snapshot(self) -> dict[str, Any]:
        # This projection is public (/ready), including on a mock runtime.
        # Keep location, local filesystem/device names and endpoint credentials
        # out of it; presence flags are sufficient for operational diagnostics.
        private = {"stand_access_token", "history_db", "story_backend_receipt_path", "yandex_weather_api_key", "dialogue_journal_dir", "story_archive_dir",
                   "content_root", "max_client_bundle", "max_demo_state", "max_demo_profiles_bundle", "max_server_url", "max_ca_certificate", "max_credential_file", "host",
                   "audio_output_device", "audio_input_device", "lighting_device", "hid_device",
                   "ollama_base_url", "vllm_base_url", "weather_endpoint",
                   "yandex_weather_latitude", "yandex_weather_longitude",
                   "silero_cache_path", "rvc_project_root", "rvc_python", "rvc_model",
                   "rvc_index", "rvc_tmp_dir", "warmup_pcm_path", "experimental_voice_manifest", "rvc_worker_script"}
        data = asdict(self)
        for key in ("stt_model", "llm_model", "validation_model", "silero_model"):
            data[key] = public_model_reference(data[key])
        return {**{key: value for key, value in data.items() if key not in private},
                "private_configuration_present": {key: value is not None and value != ""
                                                  for key, value in data.items() if key in private}}

    @property
    def operator_token_present(self) -> bool:
        return bool(self.stand_access_token.strip())

    @property
    def mutation_policy_ready(self) -> bool:
        return self.mutation_auth_policy == "token_required" and self.operator_token_present

    def policy_snapshot(self) -> dict[str, Any]:
        return {"version": self.policy_version, "profile": self.profile,
                "min_available_ram_gb": self.min_available_ram_gb,
                "min_available_vram_gb": self.min_available_vram_gb,
                "provenance": CANONICAL_POLICY.provenance,
                "benchmark_status": CANONICAL_POLICY.benchmark_status}

    @classmethod
    def from_env(cls, *, validate: bool = True) -> "Settings":
        # Fail explicitly rather than silently accepting retired UID/provider config.
        for retired in ("MISHKA_IDENTITY_PROVIDER", "MISHKA_RFID_LOOKUP_TIMEOUT_S",
                        "MISHKA_RFID_READY_TTL_S", "MISHKA_RFID_DEBOUNCE_S", "MISHKA_PROFILE_DB"):
            if retired in os.environ:
                raise SettingsError(f"{retired} is removed from the JSON-only build; see MAX_JSON_RUNBOOK_RU.md")
        profile = _text("MISHKA_PROFILE", "mock").lower()
        validation_default = "mock" if profile == "mock" else "ollama"
        legacy_scenario_engine = _text("MISHKA_SCENARIO_ENGINE", "").lower()
        if legacy_scenario_engine and legacy_scenario_engine not in {"canonical", "langgraph"}:
            raise SettingsError("MISHKA_SCENARIO_ENGINE compatibility alias must be canonical or langgraph")
        scenario_id = _text("MISHKA_SCENARIO_ID", "canonical_product").lower()
        graph_backend = _text("MISHKA_GRAPH_BACKEND", "langgraph").lower()
        settings = cls(
            profile=profile, runtime_mode=_text("MISHKA_RUNTIME_MODE", "exhibition").lower(), host=_text("MISHKA_HOST", "0.0.0.0"), port=_int("MISHKA_PORT", 8000),
            identity_mode=_text("MISHKA_IDENTITY_MODE", "guest_only").lower(),
            max_client_source=_text("MISHKA_MAX_CLIENT_SOURCE", "disabled").lower(),
            max_client_bundle=_text("MISHKA_MAX_CLIENT_BUNDLE", ""),
            max_demo_state=_text("MISHKA_MAX_DEMO_STATE", ""),
            max_demo_port=_int("MISHKA_MAX_DEMO_PORT", 19443),
            max_demo_profiles_bundle=_text("MISHKA_MAX_DEMO_PROFILES_BUNDLE", ""),
            max_synthetic_data=_bool("MISHKA_MAX_SYNTHETIC_DATA", False),
            max_server_url=_text("MISHKA_MAX_SERVER_URL", ""),
            max_ca_certificate=_text("MISHKA_MAX_CA_CERTIFICATE", ""),
            max_credential_file=_text("MISHKA_MAX_CREDENTIAL_FILE", ""),
            profile_ready_ttl_s=_float("MISHKA_PROFILE_READY_TTL_S", 60.0),
            policy_version=_text("MISHKA_POLICY_VERSION", CANONICAL_POLICY.version),
            no_voice_recording=_bool("NO_VOICE_RECORDING", True), content_root=_text("MISHKA_CONTENT_ROOT", "content"),
            history_db=_text("MISHKA_HISTORY_DB", "runtime/data/session_history.sqlite3"), stand_access_token=_text("STAND_ACCESS_TOKEN", ""), allow_query_token=_bool("MISHKA_ALLOW_QUERY_TOKEN", False), mutation_auth_policy=_text("MISHKA_MUTATION_AUTH_POLICY", "token_required").lower(),
            audio_output_device=_text("AUDIO_OUTPUT_DEVICE", ""), audio_input_device=_text("AUDIO_INPUT_DEVICE", ""), vad_device=_text("MISHKA_VAD_DEVICE", "cpu").lower(),
            headless_turn_taking=_bool("MISHKA_HEADLESS_TURN_TAKING", False),
            max_input_chars=_int("MAX_INPUT_CHARS", 512), session_timeout_s=_int("MISHKA_MAX_SESSION_SECONDS", 1200),
            session_idle_timeout_s=_int("MISHKA_SESSION_IDLE_TTL_SECONDS", 300), confidence_threshold=_float("INTENT_CONFIDENCE_THRESHOLD", 0.6),
            llm_provider=_text("LLM_PROVIDER", "ollama"), llm_model=_text("LLM_MODEL", "qwen3:14b"),
            llm_quantization=_text("LLM_QUANTIZATION", "Q4_K_M"), llm_context_length=_int("LLM_CONTEXT_LENGTH", 32768),
            llm_num_ctx=_int("LLM_NUM_CTX", 4096), llm_temperature=_float("LLM_TEMPERATURE", 0.2),
            llm_max_tokens=_int("LLM_MAX_TOKENS", 96), llm_keep_alive=_text("LLM_KEEP_ALIVE", "-1"),
            llm_think=_bool("LLM_THINK", False), llm_warmup_timeout_s=_float("LLM_WARMUP_TIMEOUT_SECONDS", 120),
            ollama_base_url=_text("OLLAMA_BASE_URL", "http://127.0.0.1:11434"), vllm_base_url=_text("VLLM_BASE_URL", "http://127.0.0.1:8001"),
            stt_model=_text("WHISPER_MODEL", "large-v3-turbo"),
            tts_provider=_compat_text("MISHKA_TTS_PROVIDER", "TTS_PROVIDER", "silero").lower(),
            experimental_voice_manifest=_compat_text("MISHKA_EXPERIMENTAL_VOICE_MANIFEST", "EXPERIMENTAL_VOICE_MANIFEST", ""),
            silero_model=_text("SILERO_MODEL", "v5_5_ru"), silero_language=_text("SILERO_LANGUAGE", "ru"), silero_speaker=_text("SILERO_SPEAKER", "aidar").lower(), silero_sample_rate=_int("SILERO_SAMPLE_RATE", 48000), silero_cache_path=_text("SILERO_CACHE_PATH", "runtime/cache/silero/v5_5_ru.pt"), silero_leading_silence_ms=_int("SILERO_LEADING_SILENCE_MS", 150),
            voice_conversion=_text("MISHKA_VOICE_CONVERSION", "rvc_v2").lower(), fast_audio_ack=_bool("FAST_AUDIO_ACK", False), fast_audio_ack_cooldown_s=_float("FAST_AUDIO_ACK_COOLDOWN_S", 4),
            rvc_project_root=_text("RVC_PROJECT_ROOT", "vendor/rvc"), rvc_python=_text("RVC_PYTHON", ".venv/bin/python"), rvc_model=_text("RVC_MODEL_PATH", "models/rvc/mishka-rvc.pth"), rvc_index=_text("RVC_INDEX_PATH", "models/rvc/mishka-rvc.index"), rvc_f0_method=_text("RVC_F0_METHOD", "rmvpe"), rvc_filter_radius=_float("RVC_FILTER_RADIUS", 3), rvc_f0_up_key=_int("RVC_F0_UP_KEY", 0), rvc_index_rate=_float("RVC_INDEX_RATE", 0.0), rvc_protect=_float("RVC_PROTECT", .33), rvc_tmp_dir=_text("RVC_TMP_DIR", "runtime/cache/rvc-tmp"), rvc_startup_timeout_s=_float("RVC_STARTUP_TIMEOUT_SECONDS", 60), rvc_fallback_mode=_text("RVC_FALLBACK_MODE", "passthrough").lower(),
            min_available_ram_gb=_float("MIN_AVAILABLE_RAM_GB", CANONICAL_POLICY.min_available_ram_gb), min_available_vram_gb=_float("MIN_AVAILABLE_VRAM_GB", CANONICAL_POLICY.min_available_vram_gb),
            audio_sample_rate=_int("AUDIO_SAMPLE_RATE", 16000), audio_channels=_int("AUDIO_CHANNELS", 1), audio_format=_text("AUDIO_FORMAT", "float32"), vad_threshold=_float("VAD_THRESHOLD", .25), vad_continue_threshold=_float("VAD_CONTINUE_THRESHOLD", .15), vad_preroll_ms=_int("VAD_PREROLL_MS", 320), vad_silence_ms=_int("VAD_SILENCE_MS", 250), min_speech_ms=_int("MIN_SPEECH_MS", 200), max_speech_ms=_int("MAX_SPEECH_MS", 12000), max_audio_buffer_seconds=_int("MAX_AUDIO_BUFFER_SECONDS", 15), stt_timeout_s=_float("STT_TIMEOUT_SECONDS", 8), llm_timeout_s=_float("LLM_TIMEOUT_SECONDS", 10), tts_timeout_s=_float("TTS_TIMEOUT_SECONDS", 10), rvc_timeout_s=_float("RVC_TIMEOUT_SECONDS", 45), playback_timeout_s=_float("PLAYBACK_TIMEOUT_SECONDS", 60), max_response_chars=_int("MAX_RESPONSE_CHARS", 320), max_tts_chunk_chars=_int("MAX_TTS_CHUNK_CHARS", 240), max_tts_first_chunk_chars=_int("MAX_TTS_FIRST_CHUNK_CHARS", 240), tts_queue_size=_int("TTS_QUEUE_SIZE", 4), tts_queue_put_timeout_s=_float("TTS_QUEUE_PUT_TIMEOUT_SECONDS", 2), stt_confidence_threshold=_float("STT_CONFIDENCE_THRESHOLD", .25), stt_beam_size=_int("STT_BEAM_SIZE", 3), max_turn_seconds=_float("MISHKA_MAX_TURN_SECONDS", 60), max_tts_queue_bytes=_int("MAX_TTS_QUEUE_BYTES", 256*1024), max_tts_chunks_per_generation=_int("MAX_TTS_CHUNKS_PER_GENERATION", 32), max_history_entries=_int("MAX_HISTORY_ENTRIES", 20), max_history_chars=_int("MAX_HISTORY_CHARS", 8192),
            story_backend_receipt_path=_text("MISHKA_STORY_BACKEND_RECEIPT_PATH", ""),
            validation_provider=_text("VALIDATION_PROVIDER", validation_default).lower(), validation_model=_text("VALIDATION_MODEL", "qwen3:14b"), validation_timeout_ms=_int("VALIDATION_TIMEOUT_MS", 120 if profile == "mock" else 10000), validation_keep_alive=_text("VALIDATION_KEEP_ALIVE", "-1"), validation_num_ctx=_int("VALIDATION_NUM_CTX", 4096), validation_fail_closed=_bool("VALIDATION_FAIL_CLOSED", True),
            output_regex_validation=_bool("MISHKA_OUTPUT_REGEX_VALIDATION", True), output_llm_validation=_bool("MISHKA_OUTPUT_LLM_VALIDATION", True), isolated_adult_test=_bool("MISHKA_ISOLATED_ADULT_TEST", False),
            watchdog_interval_s=_float("MISHKA_WATCHDOG_INTERVAL_SECONDS", 5), watchdog_stale_after_s=_float("MISHKA_WATCHDOG_STALE_AFTER_SECONDS", 30), watchdog_cooldown_s=_float("MISHKA_WATCHDOG_COOLDOWN_SECONDS", 30), audio_cleanup_timeout_s=_float("MISHKA_AUDIO_CLEANUP_TIMEOUT_SECONDS", 1), observability_latency_limit=_int("OBSERVABILITY_LATENCY_LIMIT", 500), observability_event_limit=_int("OBSERVABILITY_EVENT_LIMIT", 500), observability_watchdog_limit=_int("OBSERVABILITY_WATCHDOG_LIMIT", 200), e2e_warmup_timeout_s=_float("MISHKA_WARMUP_E2E_TIMEOUT_S", 180), e2e_stage_timeout_s=_float("MISHKA_WARMUP_E2E_STAGE_TIMEOUT_S", 120), warmup_pcm_path=_text("MISHKA_WARMUP_PCM_PATH", "assets/reference/mishka_24k_mono.wav"), scenario_id=scenario_id, graph_backend=graph_backend, scenario_engine="canonical", langgraph_strict=_bool("MISHKA_LANGGRAPH_STRICT", True),
            weather_provider=_compat_text("MISHKA_WEATHER_PROVIDER", "WEATHER_PROVIDER", "demo" if profile == "mock" else "yandex").lower(),
            weather_endpoint=_compat_text("YANDEX_WEATHER_URL", "WEATHER_URL", "https://api.weather.yandex.ru/v2/forecast"),
            yandex_weather_api_key=_compat_text("YANDEX_WEATHER_API_KEY", "WEATHER_API_KEY", ""),
            yandex_weather_latitude=_compat_optional_float("YANDEX_WEATHER_LATITUDE", "WEATHER_LATITUDE"),
            yandex_weather_longitude=_compat_optional_float("YANDEX_WEATHER_LONGITUDE", "WEATHER_LONGITUDE"),
            yandex_weather_timeout_s=_compat_float("YANDEX_WEATHER_TIMEOUT_S", "WEATHER_TIMEOUT_S", 2),
        )
        object.__setattr__(settings, "hardware_mode", _text("MISHKA_HARDWARE_MODE", "fake" if profile in {"mock", "local_cpu", "local_gpu"} else "physical").lower())
        object.__setattr__(settings, "audio_policy", _text("MISHKA_AUDIO_POLICY", "recorded_catalog").lower())
        object.__setattr__(settings, "hid_policy", _text("MISHKA_HID_POLICY", "space_lifecycle").lower())
        object.__setattr__(settings, "lighting_policy", _text("MISHKA_LIGHTING_POLICY", "canonical_effects").lower())
        object.__setattr__(settings, "webpanel_enabled", _bool("MISHKA_WEBPANEL_ENABLED", True))
        object.__setattr__(settings, "diagnostics_level", _text("MISHKA_DIAGNOSTICS_LEVEL", "standard").lower())
        object.__setattr__(settings, "allow_degraded_hardware", _bool("MISHKA_ALLOW_DEGRADED_HARDWARE", True))
        object.__setattr__(settings, "usb_best_effort", _bool("MISHKA_USB_BEST_EFFORT", False))
        object.__setattr__(settings, "lighting_device", _text("MISHKA_LIGHTING_DEVICE", ""))
        object.__setattr__(settings, "lighting_baudrate", _int("MISHKA_LIGHTING_BAUDRATE", 115200))
        object.__setattr__(settings, "lighting_timeout_s", _float("MISHKA_LIGHTING_TIMEOUT_S", 1.0))
        object.__setattr__(settings, "lighting_digit_mode", _text("LIGHTING_DIGIT_MODE", "legacy").lower())
        object.__setattr__(settings, "session_journal_mode", _text("SESSION_JOURNAL_MODE", "off").lower())
        object.__setattr__(settings, "dialogue_journal_dir", _text("DIALOGUE_JOURNAL_DIR", "runtime/private/session-journal"))
        object.__setattr__(settings, "story_archive_mode", _text("STORY_ARCHIVE_MODE", "off").lower())
        object.__setattr__(settings, "story_archive_dir", _text("STORY_ARCHIVE_DIR", "runtime/private/story-archive"))
        object.__setattr__(settings, "hid_device", _text("MISHKA_HID_DEVICE", ""))
        return settings.validate() if validate else settings

    def operational_snapshot(self) -> dict[str, Any]:
        """Return the non-secret configuration contract for health/diagnostics."""
        if os.getenv("MISHKA_CONFIG_SOURCE"):
            config_source = os.getenv("MISHKA_CONFIG_SOURCE")
        elif os.getenv("MISHKA_ENV_FILE"):
            config_source = "declared-env-file"
        else:
            config_source = "process-environment"
        return {
            "mode": self.runtime_mode,
            "identity_mode": self.identity_mode,
            "profile_ready_ttl_s": self.profile_ready_ttl_s,
            "scenario_id": self.scenario_id,
            "graph_backend": self.graph_backend,
            # Deprecated projection retained for old health consumers.
            "graph": self.graph_backend,
            "scenario_engine": self.scenario_engine,
            "content_manifest": "content/audio/voice_manifest.json",
            "audio_policy": self.audio_policy,
            "audio_output_device": self.audio_output_device,
            "audio_input_device": self.audio_input_device,
            "headless_turn_taking": self.headless_turn_taking,
            "hid_policy": self.hid_policy,
            "lighting_policy": self.lighting_policy,
            "hardware_mode": self.hardware_mode,
            "webpanel_enabled": self.webpanel_enabled,
            "diagnostics_level": self.diagnostics_level,
            "allow_degraded_hardware": self.allow_degraded_hardware,
            "mutation_auth_policy": self.mutation_auth_policy,
            "operator_token_present": self.operator_token_present,
            "mutation_policy_ready": self.mutation_policy_ready,
            "no_voice_recording": self.no_voice_recording,
            "provenance": {
                "config_source": config_source,
                "entrypoint": os.path.basename(__import__("sys").argv[0]) or None,
                "python": ".".join(str(part) for part in __import__("sys").version_info[:3]),
            },
        }


# Explicit compatibility boundary for older direct-construction call sites.
# Production code still receives one validated Settings object; these helpers
# keep legacy tests/demo adapters from reimplementing env parsing themselves.
_COMPAT_ENV_FIELDS = {
    "MISHKA_PROFILE": "profile",
    "MISHKA_HISTORY_DB": "history_db",
    "STAND_ACCESS_TOKEN": "stand_access_token",
    "MISHKA_VOICE_CONVERSION": "voice_conversion",
    "MISHKA_SCENARIO_ID": "scenario_id",
    "MISHKA_GRAPH_BACKEND": "graph_backend",
    "MISHKA_SCENARIO_ENGINE": "scenario_engine",
    "MISHKA_LANGGRAPH_STRICT": "langgraph_strict",
    "MISHKA_WARMUP_PCM_PATH": "warmup_pcm_path",
    "MISHKA_WARMUP_E2E_TIMEOUT_S": "e2e_warmup_timeout_s",
    "MISHKA_WARMUP_E2E_STAGE_TIMEOUT_S": "e2e_stage_timeout_s",
    "MISHKA_CONTENT_ROOT": "content_root",
    "MISHKA_AUDIO_OUTPUT_DEVICE": "audio_output_device",
    "MISHKA_AUDIO_INPUT_DEVICE": "audio_input_device",
}


def settings_with_compat_env(settings: Settings, env_names: tuple[str, ...] | list[str]) -> Settings:
    """Apply only explicitly requested legacy env overrides via the parser."""
    names = tuple(name for name in env_names if name in os.environ and name in _COMPAT_ENV_FIELDS)
    if not names:
        return settings
    parsed = Settings.from_env()
    values = asdict(settings)
    for env_name in names:
        values[_COMPAT_ENV_FIELDS[env_name]] = getattr(parsed, _COMPAT_ENV_FIELDS[env_name])
    return Settings(**values).validate()


def settings_from_compat_env(default_profile: str = "mock") -> Settings:
    """Use env only when a legacy caller explicitly supplied a config key."""
    if any(name in os.environ for name in _COMPAT_ENV_FIELDS):
        try:
            return Settings.from_env()
        except SettingsError as exc:
            # Direct ScenarioApplication callers historically exercised the
            # strict transition rejection path with an intentionally disabled
            # graph. Canonical production construction still uses validated
            # Settings.from_env() and fails closed before serving traffic.
            if "LangGraph scenario engine" in str(exc) and "MISHKA_SCENARIO_ENGINE" in os.environ:
                return Settings.from_env(validate=False)
            raise
    return Settings(profile=default_profile).validate()


def compatibility_env_value(name: str, default: str) -> str:
    """Read a legacy value only through the canonical config boundary."""
    if name not in _COMPAT_ENV_FIELDS:
        raise SettingsError(f"unsupported compatibility environment key: {name}")
    return _text(name, default)
