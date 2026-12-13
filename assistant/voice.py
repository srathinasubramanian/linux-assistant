"""Speech in and out: faster-whisper for transcription, Piper for speech synthesis."""

import io
import os
import shutil
import subprocess
import tempfile
import wave
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WHISPER_MODEL = os.environ.get("LA_WHISPER_MODEL", "small.en")
PIPER_VOICE = Path(os.environ.get("LA_PIPER_VOICE", ROOT / "models/piper/en_US-lessac-medium.onnx"))


class VoiceUnavailable(RuntimeError):
    """A voice dependency is missing; the message says how to install it."""


# System package names per distribution family (see agent.distro_family).
_PACKAGES = {
    "ffmpeg": {"debian": "ffmpeg", "fedora": "ffmpeg-free", "suse": "ffmpeg", "arch": "ffmpeg"},
    "audio": {"debian": "pipewire-bin", "fedora": "pipewire-utils", "suse": "pipewire-tools",
              "arch": "pipewire"},
}
_INSTALLERS = {"debian": "sudo apt install", "fedora": "sudo dnf install",
               "suse": "sudo zypper install", "arch": "sudo pacman -S"}


def install_hint(what: str) -> str:
    """'Install it with: <command>' for this distribution."""
    from .agent import distro_family
    family = distro_family()
    if family not in _INSTALLERS:
        return f"Install the {what} package with your package manager."
    return f"Install it with: {_INSTALLERS[family]} {_PACKAGES[what][family]}"


def _need(program: str, what: str) -> str:
    path = shutil.which(program)
    if not path:
        raise VoiceUnavailable(f"`{program}` is not installed. {install_hint(what)}")
    return path


@lru_cache(maxsize=1)
def _whisper():
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise VoiceUnavailable("Speech recognition isn't installed. Install the voice extras: "
                               "./install.sh --voice") from None
    return WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8",
                        download_root=str(ROOT / "models/whisper"))


@lru_cache(maxsize=1)
def _piper():
    try:
        try:
            from piper_tts import PiperVoice
        except ImportError:
            from piper import PiperVoice
    except ImportError:
        raise VoiceUnavailable("Speech output isn't installed. Install the voice extras: "
                               "./install.sh --voice") from None
    if not PIPER_VOICE.exists():
        raise VoiceUnavailable(f"Piper voice model not found at {PIPER_VOICE}; run ./install.sh --voice to download it.")
    return PiperVoice.load(str(PIPER_VOICE))


def transcribe(audio_path: str) -> str:
    """Any audio format ffmpeg understands -> text."""
    ffmpeg = _need("ffmpeg", "ffmpeg")
    try:
        import numpy as np
    except ImportError:
        raise VoiceUnavailable("Speech recognition isn't installed. Install the voice extras: "
                               "./install.sh --voice") from None
    # Decode with ffmpeg ourselves: faster-whisper's PyAV decoder breaks on newer PyAV releases.
    # At most 10 minutes of 16 kHz mono audio, so a huge upload can't exhaust memory.
    r = subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-i", audio_path, "-t", "600",
                        "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
                       capture_output=True, timeout=120)
    if r.returncode != 0:
        raise ValueError("could not decode the recording: " + r.stderr.decode(errors="replace")[:200])
    pcm = r.stdout
    audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
    segments, _ = _whisper().transcribe(audio, vad_filter=True, beam_size=1)
    return " ".join(s.text.strip() for s in segments).strip()


def plain(text: str) -> str:
    """Drop Markdown symbols so they aren't read aloud."""
    import re
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"^\s*(#{1,6}|[-*+]|\d+[.)])\s+", "", text, flags=re.MULTILINE)
    return re.sub(r"[*`]|(?<!\w)_+|_+(?!\w)", "", text)   # keeps snake_case words intact


def synthesize(text: str) -> bytes:
    """Text -> WAV bytes."""
    text = plain(text)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        _piper().synthesize_wav(text, w)
    return buf.getvalue()


def speak(text: str) -> None:
    """Say text through the default speaker."""
    player = shutil.which("pw-play") or shutil.which("aplay")
    if not text:
        return
    if not player:
        raise VoiceUnavailable(f"No audio player found. {install_hint('audio')}")
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        f.write(synthesize(text))
        f.flush()
        subprocess.run([player, f.name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def has_microphone() -> bool:
    try:
        out = subprocess.run(["wpctl", "status"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        try:
            return "card" in subprocess.run(["arecord", "-l"], capture_output=True, text=True,
                                            timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            return False   # no audio tools at all
    section = out.split("Sources:", 1)[-1].split("Source endpoints:", 1)[0]
    return any(ch.isdigit() for ch in section)


def _headsets_without_mic() -> list[tuple[int, str, int]]:
    """Bluetooth headsets connected in a playback-only profile although they have a microphone
    profile: [(device id, name, headset profile index)]."""
    import json
    try:
        dump = json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True,
                                         timeout=10).stdout or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    found = []
    for o in dump:
        info = o.get("info") or {}
        props = info.get("props") or {}
        if not str(o.get("type", "")).endswith("Device") or props.get("device.api") != "bluez5":
            continue
        params = info.get("params") or {}
        active = [p.get("name", "") for p in params.get("Profile", [])]
        heads = [p for p in params.get("EnumProfile", [])
                 if str(p.get("name", "")).startswith("headset-head-unit")
                 and p.get("available") != "no"]
        if heads and not any(a.startswith("headset-head-unit") for a in active):
            found.append((o["id"], props.get("device.description", "Bluetooth headset"),
                          heads[0].get("index")))
    return found


def microphone_help() -> str:
    """Why there is no microphone, and what to do about it."""
    heads = _headsets_without_mic()
    if heads:
        dev, name, profile = heads[0]
        return (f"{name} is connected in playback-only mode (A2DP), which has no microphone. "
                "Switch it to 'Headset Head Unit (HSP/HFP)' in Settings > Sound > Input, or run: "
                f"wpctl set-profile {dev} {profile}   (sound quality is lower in that mode; "
                f"switch back with Settings or another set-profile)")
    return ("No microphone found. Plug one in or connect a headset, and check Settings > Sound > "
            "Input.")


def record_until_enter() -> str | None:
    """Record from the default mic until the user presses Enter. Returns a wav path."""
    recorder = shutil.which("pw-record") or shutil.which("arecord")
    if not recorder:
        raise VoiceUnavailable(f"No recorder found. {install_hint('audio')}")
    fd, path = tempfile.mkstemp(prefix="la-rec-", suffix=".wav")   # reserved, private (0600)
    os.close(fd)
    cmd = [recorder, "--rate", "16000", "--channels", "1", path] if recorder.endswith("pw-record") \
        else [recorder, "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", path]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        os.unlink(path)
        raise
    try:
        input()
    finally:
        proc.terminate()
        proc.wait()
    return path
