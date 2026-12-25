"""Strict runtime configuration shared by the shell and direct Python entrypoints."""
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CANONICAL_PORT = 8000

def _resolve_env_file():
    """Resolve the declared env file without overriding process env values."""
    declared = os.getenv("MISHKA_ENV_FILE")
    if not declared:
        return PROJECT_ROOT / ".env"
    path = Path(declared).expanduser()
    if not path.is_absolute() and ".." in path.parts:
        raise RuntimeError("MISHKA_ENV_FILE path traversal is not allowed")
    return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def _safe_config_source(env_file: Path) -> str:
    """Return a bounded provenance label, never a private absolute path."""
    try:
        return f"project:{env_file.relative_to(PROJECT_ROOT)}"
    except ValueError:
        return "external-env-file"


def _parse_env_file(env_file: Path, *, clinical_private: bool = False) -> dict[str, str]:
    try:
        if clinical_private:
            # The installed Clinical launcher must not follow another checkout's
            # profile or read an aliased/non-regular file even if mode is 0600.
            fd = os.open(env_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "r", encoding="utf-8") as file:
                info = os.fstat(file.fileno())
                mode = stat.S_IMODE(info.st_mode)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or info.st_nlink != 1 or mode & 0o077):
                    raise RuntimeError("clinical_profile_mismatch")
                raw_lines = file.read().splitlines()
        else:
            mode = stat.S_IMODE(env_file.stat().st_mode)
            raw_lines = env_file.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError as exc:
        raise RuntimeError("declared MISHKA_ENV_FILE does not exist") from exc
    except (OSError, UnicodeError) as exc:
        if clinical_private:
            raise RuntimeError("clinical_profile_mismatch") from None
        raise RuntimeError("declared MISHKA_ENV_FILE is unreadable") from exc

    values: dict[str, str] = {}
    for line_number, raw in enumerate(raw_lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise RuntimeError(f"env file is malformed at line {line_number}")
        key, value = (part.strip() for part in line.split("=", 1))
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise RuntimeError(f"env file has an invalid key at line {line_number}")
        if value[:1] in {"'", '"'}:
            quote = value[0]
            if len(value) < 2 or value[-1] != quote:
                raise RuntimeError(f"env file has an unterminated value at line {line_number}")
            value = value[1:-1]
        values[key] = value

    secret_key_pattern = re.compile(r"(?:^|_)(?:SECRET|PASSWORD|API_KEY|PRIVATE_KEY)$|(?:^|_)ACCESS_TOKEN$")
    contains_secret = any(secret_key_pattern.search(key.upper()) and value.strip() for key, value in values.items())
    if contains_secret and mode & 0o077:
        raise RuntimeError("env file containing secrets must not be group/world readable")
    return values


def _load_runtime_env():
    # Runtime secrets are injected by the process manager. A local .env is
    # optional; an explicitly declared MISHKA_ENV_FILE is mandatory. Process
    # environment wins by design, while malformed or unreadable declarations
    # fail closed before the application is constructed.
    declared = bool(os.getenv("MISHKA_ENV_FILE"))
    env_file = _resolve_env_file()
    if not env_file.is_file():
        if declared:
            raise RuntimeError("declared MISHKA_ENV_FILE does not exist")
        return
    values = _parse_env_file(env_file)
    os.environ.setdefault("MISHKA_CONFIG_SOURCE", _safe_config_source(env_file))
    for key, value in values.items():
        os.environ.setdefault(key, value)



def resolve_port() -> int:
    """Resolve the one production/public port without hiding misconfiguration."""
    raw = os.getenv("MISHKA_PORT", str(CANONICAL_PORT))
    try:
        port = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"MISHKA_PORT must be an integer, got {raw!r}") from exc
    if not 1 <= port <= 65535:
        raise RuntimeError("MISHKA_PORT must be between 1 and 65535")
    if port != CANONICAL_PORT and os.getenv("MISHKA_ALLOW_NONCANONICAL_PORT") != "1":
        raise RuntimeError(
            f"canonical stand launch only supports port {CANONICAL_PORT}; "
            "set MISHKA_ALLOW_NONCANONICAL_PORT=1 only for an explicit local/test run"
        )
    return port


def attach_wsl_usb(*, best_effort: bool = False, only_ids: tuple[str, ...] | None = None) -> dict[str, object]:
    """Attach explicitly configured, already-shared USB devices to this WSL."""
    report: dict[str, object] = {
        "attached": [], "already_attached": [], "missing": [],
        "ambiguous": [], "not_shared": [], "error": None,
    }
    # On a guardian-managed deployment, all attach requests (including
    # boot's start.sh) belong to the independently fenced Windows owner.
    # This guest must not invoke usbipd directly even for best-effort attach.
    from .guest_guardian import guardian_required
    if guardian_required():
        report["error"] = "guardian_attach_owned"
        return report
    declared = os.getenv("MISHKA_USB_IDS", "").strip()
    distro = os.getenv("WSL_DISTRO_NAME", "")
    if not declared or not distro:
        return report
    ids = [value.strip().lower() for value in declared.split(",")]
    if (any(not re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", value) for value in ids)
            or len(ids) != len(set(ids))):
        raise RuntimeError("MISHKA_USB_IDS requires unique comma-separated VID:PID values")
    if only_ids is not None:
        ids = [hardware_id for hardware_id in ids if hardware_id in only_ids]
        if not ids:
            return report
    from .lighting_role_recovery import marker_present,LightingRoleRecovery
    if marker_present():
        # Durable native reservation survives a guest/core restart. The boot
        # attach path must not race an uncertain exact lighting-role detach.
        # If profile identity or private marker is corrupted, do not guess.
        reservation=LightingRoleRecovery(False)
        if reservation.phase not in {"held_reserved","waiting_reattach"}:
            report["error"]="lighting_role_reservation_unverified"
            return report
        ids=[vid for vid in ids if vid!=reservation.role_id]
        if not ids:
            report["error"]="lighting_role_host_reserved"
            return report
    executable = shutil.which("usbipd.exe")
    if executable is None:
        if best_effort:
            report["error"] = "usbipd_not_found"
            return report
        raise RuntimeError("USB auto-attach unavailable: usbipd.exe not found")

    def run(*arguments):
        try:
            return subprocess.run([executable, *arguments], capture_output=True, check=True,
                text=True, encoding="utf-8", errors="replace", timeout=15).stdout
        except (OSError, subprocess.SubprocessError):
            # usbipd diagnostics can contain device serials and private host paths.
            raise RuntimeError("USB auto-attach command failed or timed out") from None

    try:
        state = json.loads(run("state"))
    except (RuntimeError, ValueError, TypeError) as exc:
        if best_effort:
            report["error"] = "usbipd_state_unavailable"
            return report
        if isinstance(exc, RuntimeError):
            raise
        raise RuntimeError("USB auto-attach received invalid device state") from None
    devices = state.get("Devices") if isinstance(state, dict) else None
    if not isinstance(devices, list):
        if best_effort:
            report["error"] = "usbipd_state_invalid"
            return report
        raise RuntimeError("USB auto-attach received invalid device state")
    plan = []
    for hardware_id in ids:
        matches = []
        for device in devices:
            if not isinstance(device, dict):
                continue
            instance = device.get("InstanceId")
            identity = re.match(r"USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})(?:\\|&|$)",
                                instance, re.IGNORECASE) if isinstance(instance, str) else None
            bus = device.get("BusId")
            if (identity and ":".join(identity.groups()).lower() == hardware_id
                    and isinstance(bus, str) and re.fullmatch(r"[0-9]+-[0-9]+", bus)):
                matches.append(device)
        if len(matches) != 1:
            reason = "missing" if not matches else "ambiguous"
            if best_effort:
                report[reason].append(hardware_id)
                continue
            raise RuntimeError(f"Required USB device {hardware_id} is {reason}")
        device = matches[0]
        if device.get("ClientIPAddress"):
            report["already_attached"].append(hardware_id)
            continue
        if not device.get("PersistedGuid"):
            if best_effort:
                report["not_shared"].append(hardware_id)
                continue
            raise RuntimeError(f"Required USB device {hardware_id} is not shared")
        plan.append((hardware_id, device["BusId"]))
    for hardware_id, bus in plan:
        try:
            # A hub port may already belong to a different device when the
            # running monitor executes. Re-select by approved identity in
            # usbipd itself; unsupported hosts fail closed, never use a stale port.
            selector = ("--hardware-id", hardware_id) if only_ids is not None else ("--busid", bus)
            run("attach", "--wsl", distro, *selector)
            report["attached"].append(hardware_id)
        except RuntimeError:
            if not best_effort:
                raise
            report["missing"].append(hardware_id)
    return report
