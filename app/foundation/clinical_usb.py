"""Clinical stand USB allowlist and Linux read-back. Discovery never opens a device."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
import threading
import time
import uuid


@dataclass(frozen=True)
class Endpoint:
    parent: Path
    generation: tuple
    node: Path
    card: str = ""


def value(path):
    return path.read_text().strip()


DEFAULT_LIGHTING_ID = "0000:0004"

class ClinicalUSB:
    # An alternative requires an explicit role ID and the operator's device
    # link (HID/tty) or exact USB product (duplex audio). Never match keys.
    ids = dict(hid="0000:0003", lighting=DEFAULT_LIGHTING_ID, audio="0d8c:0014", rfid="0000:0001")

    def __init__(self, settings, *, sys=Path("/sys"), dev=Path("/dev"), clock=None):
        self.sys, self.dev = sys, dev
        self.links = {"hid": Path(settings.hid_device), "lighting": Path(settings.lighting_device)}
        self.approved = set(os.getenv("MISHKA_USB_IDS", "").lower().replace(" ", "").split(","))
        self.roles = self.ids.copy()
        for role in self.links.keys() | {"audio"}:
            self.roles[role] = os.getenv("MISHKA_CLINICAL_" + role.upper() + "_ID", self.ids[role]).lower()
        rfid = os.getenv("MISHKA_CLINICAL_RFID_ID", self.ids["rfid"]).lower()
        self.roles["rfid"] = rfid if re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", rfid) else None
        self.audio_name = os.getenv("MISHKA_CLINICAL_AUDIO_PRODUCT", "")
        self.status = {}
        self.bound = {}
        self._audio_output_probe = None
        self._audio_probe_retirement_unverified = None
        self._audio_probe_retirement_incident = None
        # Observer-only latest result from the actual existing inspection.
        # The endpoint stays local and is never exported in diagnostics.
        self.observations = {}
        self._observation_lock = threading.Lock()
        self.clock = clock or time.monotonic

    def _parents(self, role):
        target = self.roles[role]
        if target is None or target not in self.approved or list(self.roles.values()).count(target) != 1:
            return []
        found = []
        for p in (self.sys / "bus/usb/devices").glob("*"):
            if ":" in p.name:
                continue
            try:
                if (value(p/"idVendor")+":"+value(p/"idProduct")).lower() == target:
                    found.append(p.resolve(strict=True))
            except OSError:
                continue
        return found

    def _interface(self, node, parent, kind):
        path = node.resolve(strict=True)
        if parent not in path.parents:
            return False
        for p in (path, *path.parents):
            if p == parent:
                break
            if (p/"bInterfaceClass").exists():
                return value(p/"bInterfaceClass").lower() == kind
        return False

    def inspect(self, role):
        result = None
        observed_state = None
        started = self.clock()
        try:
            parents = self._parents(role)
            if len(parents) != 1:
                self.status[role] = observed_state = "ambiguous" if parents else "missing_or_unapproved"
                return None
            parent = parents[0]
            generation = (value(parent/"busnum"), value(parent/"devnum"), parent.stat().st_ino)
            self.status[role] = observed_state = "interface_mismatch"
            card = ""
            if role == "rfid":
                # The vendor reader owns actual HID enumeration and authentication.
                if not any(value(p).lower() == "03" for p in parent.glob("*/bInterfaceClass")):
                    return None
                node = parent
            elif role == "audio":
                if self.roles[role] != self.ids[role] and not self.audio_name:
                    return None
                if self.audio_name and value(parent/"product") != self.audio_name:
                    return None
                sound = self.sys/"class/sound"
                cards = [p for p in sound.glob("card[0-9]*") if self._interface(p, parent, "01")]
                if len(cards) != 1:
                    self.status[role] = observed_state = "ambiguous" if cards else "card_missing"
                    return None
                node = cards[0]
                card = value(node/"id")
                if not re.fullmatch("[A-Za-z0-9_]+", card):
                    return None
                number = node.name[4:]
                for direction, label in (("c", "input"), ("p", "output")):
                    pcm = sound/f"pcmC{number}D0{direction}"
                    endpoint = self.dev/"snd"/pcm.name
                    if not endpoint.exists() or not pcm.exists() or node.resolve() not in pcm.resolve().parents:
                        self.status[role] = observed_state = label+"_missing"
                        return None
                    generation += (endpoint.stat().st_ino, pcm.resolve().stat().st_ino)
            else:
                link = self.links[role]
                folder, pattern, kind = (("input", r"event\d+", "03") if role == "hid"
                                          else ("tty", r"ttyACM\d+", "02"))
                expected = self.dev/("input" if role == "hid" else "serial")/"by-id"
                if link.parent != expected or not link.is_symlink():
                    return None
                node = link.resolve(strict=True)
                if not re.fullmatch(pattern, node.name) or node.parent != (self.dev/"input" if role == "hid" else self.dev):
                    return None
                endpoint = self.sys/"class"/folder/node.name
                if not self._interface(endpoint, parent, kind):
                    return None
                generation += (endpoint.resolve().stat().st_ino, node.stat().st_ino)
            result = Endpoint(parent, generation, node, card)
            self.status[role] = observed_state = "present"
            return result
        except (OSError, RuntimeError, UnicodeError):
            self.status[role] = observed_state = "endpoint_unavailable"
            return None
        finally:
            # One immutable tuple binds age/status to the exact observed
            # generation, even if a different device later reuses a by-id.
            with self._observation_lock:
                prior = self.observations.get(role)
                if prior is None or started >= prior[0]:
                    self.observations[role] = (started, observed_state, result)

    def require(self, role):
        candidate = self.inspect(role)
        if candidate is None:
            raise RuntimeError(role+"_unavailable")
        return candidate

    def check_fd(self, role, candidate, fd):
        # A by-id symlink or eventN can change between discovery and open.
        # Prevent termios changes, writes and HID reader startup on a reused node.
        actual = os.fstat(fd)
        if (candidate != self.require(role) or not os.path.samestat(actual, candidate.node.stat())
                or not stat.S_ISCHR(actual.st_mode)):
            raise OSError("untrusted USB descriptor")

    def confirm(self, role, candidate):
        if candidate != self.require(role):
            raise RuntimeError(role+"_changed")
        self.bound[role] = candidate

    def live(self, role):
        current = self.inspect(role)
        return current is not None and self.bound.get(role) == current

    def invalidate_audio_output_probe(self):
        self._audio_output_probe = None

    def audio_output_probe_current(self, index):
        """Actual no-start PCM open/strict close for this bound incarnation."""
        proof = self._audio_output_probe
        if proof is None or self._audio_probe_retirement_unverified is not None:
            return False
        candidate, device = proof
        if (device != index or self.bound.get("audio") != candidate
                or self.inspect("audio") != candidate):
            self.invalidate_audio_output_probe()
            return False
        return True

    def audio_devices(self, sample_rate, *, sd=None):
        """Called only while playback is idle and capture cleanup has settled."""
        self.invalidate_audio_output_probe()
        self.bound.pop("audio", None)
        if self._audio_probe_retirement_unverified is not None:
            raise RuntimeError("native_audio_probe_retirement_unverified")
        candidate = self.require("audio")
        os.environ["MISHKA_ALSA_CARD"] = candidate.card
        os.environ["ALSA_CONFIG_PATH"] = str(Path(__file__).with_name("clinical-alsa.conf"))
        if sd is None:
            import sys
            loaded = "sounddevice" in sys.modules
            import sounddevice as sd
            if loaded:
                # PortAudio snapshots its device table on initialization.
                sd._terminate()
                sd._initialize()
        indices = [i for i, info in enumerate(sd.query_devices())
                   if info["name"] == "mishka_clinical"
                   and sd.query_hostapis(info["hostapi"])["name"] == "ALSA"
                   and info["max_input_channels"] >= 1 and info["max_output_channels"] >= 1]
        if len(indices) != 1:
            raise RuntimeError("clinical_pcm_missing_or_ambiguous")
        index = indices[0]
        for direction, rate in (("input", sample_rate), ("output", 24000)):
            options = dict(device=index, channels=1, dtype="float32", samplerate=rate)
            # Output is otherwise lazy: metadata success is not a native
            # open. Verify it once per genuine bind, even when format
            # support succeeds. The existing ALSA plug workaround uses
            # this same probe, never a second output stream.
            open_probe = direction == "output"
            try:
                getattr(sd, f"check_{direction}_settings")(**options)
            except Exception as exc:
                if not (isinstance(exc, getattr(sd, "PortAudioError", ())) and -9993 in exc.args):
                    raise
                open_probe = True
            if not open_probe:
                continue
            if self.require("audio") != candidate:
                raise RuntimeError("audio_changed")
            stream = getattr(sd, direction.title() + "Stream")(**options)
            try:
                if (stream.samplerate != rate or stream.device != index
                        or stream.channels != 1 or str(stream.dtype) != "float32"):
                    raise RuntimeError("audio_probe_mismatch")
            finally:
                try:
                    stream.close(ignore_errors=False)
                except BaseException:
                    self._audio_probe_retirement_unverified = stream
                    if self._audio_probe_retirement_incident is None:
                        self._audio_probe_retirement_incident = uuid.uuid4().hex
                    raise
            if self.require("audio") != candidate:
                raise RuntimeError("audio_changed")
        self.confirm("audio", candidate)
        self._audio_output_probe = (candidate, index)
        return index
