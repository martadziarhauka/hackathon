"""
Dźwięk offline: syrena i synteza mowy.

Kolejność silników mowy:
  1. Piper (jeśli zainstalowany i w audio/voices/ jest model głosu, np. pl_PL-gosia-medium.onnx)
  2. macOS `say` (głosy: Zosia – PL, Samantha – EN, Lesya – UA; trzeba je mieć w systemie)
  3. brak dźwięku – tylko tekst (np. na serwerze bez głośników)

Odtwarzanie działa w tle, żeby nie blokować agenta. Nic nie trafia na stdout
(stdout jest zarezerwowany dla protokołu ACP).
Wyciszenie: zmienna środowiskowa KOORDYNATOR_MUTE=1.
"""
import math
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import wave
from pathlib import Path

from core.config import AUDIO, SIREN_SECONDS

VOICES = AUDIO / "voices"
SAY_VOICES = {"pl": "Zosia", "en": "Samantha", "uk": "Lesya"}
_lock = threading.Lock()          # komunikaty odtwarzane po kolei, nie naraz


def _muted() -> bool:
    return os.environ.get("KOORDYNATOR_MUTE") == "1"


def _player() -> list[str] | None:
    for cmd in (["afplay"], ["paplay"], ["aplay", "-q"]):
        if shutil.which(cmd[0]):
            return cmd
    return None


_procs: list[subprocess.Popen] = []


def _run(cmd: list[str], stdin: bytes | None = None, max_seconds: float = 120) -> None:
    """Uruchamia odtwarzacz i czeka najwyżej max_seconds (potem go zatrzymuje)."""
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE if stdin else None,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return
    _procs.append(p)
    try:
        if stdin:
            p.communicate(stdin, timeout=max_seconds)
        else:
            p.wait(timeout=max_seconds)
    except subprocess.TimeoutExpired:
        p.kill()
    finally:
        if p in _procs:
            _procs.remove(p)


def stop_audio() -> None:
    """Natychmiast zatrzymuje syrenę i komunikat głosowy."""
    for p in list(_procs):
        try:
            p.kill()
        except OSError:
            pass


# ── Syrena ────────────────────────────────────────────────────────────────
def _synth_siren(path: Path, modulated: bool, seconds: float = 6.0) -> None:
    """Syntetyczna syrena: modulowana (alarm) albo jednostajna (odwołanie)."""
    rate = 22050
    frames = bytearray()
    phase = 0.0
    for i in range(int(rate * seconds)):
        t = i / rate
        freq = 600 + 400 * math.sin(2 * math.pi * 0.5 * t) if modulated else 800
        phase += 2 * math.pi * freq / rate
        frames += struct.pack("<h", int(12000 * math.sin(phase)))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))


def siren_file(kind: str = "alarm") -> Path:
    """Oficjalny plik syreny (audio/siren_alarm.mp3 itp.) albo wygenerowany zastępczy."""
    for name in (f"siren_{kind}.mp3", f"siren_{kind}.wav", "siren.mp3" if kind == "alarm" else ""):
        if name and (AUDIO / name).exists():
            return AUDIO / name
    synth = AUDIO / f"siren_{kind}_synth.wav"
    if not synth.exists():
        _synth_siren(synth, modulated=(kind == "alarm"))
    return synth


def _play_file(path: Path, max_seconds: float = 120) -> None:
    player = _player()
    if player:
        _run(player + [str(path)], max_seconds=max_seconds)


# ── Mowa ──────────────────────────────────────────────────────────────────
def _piper_voice(lang: str) -> Path | None:
    prefix = {"pl": "pl_PL", "en": "en_", "uk": "uk_UA"}[lang]
    if not VOICES.exists():
        return None
    models = sorted(VOICES.glob(f"{prefix}*.onnx"))
    return models[0] if models else None


def _speak_now(text: str, lang: str) -> None:
    voice = _piper_voice(lang)
    if voice and shutil.which("piper"):
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            out = f.name
        _run(["piper", "--model", str(voice), "--output_file", out], stdin=text.encode("utf-8"))
        if Path(out).exists() and Path(out).stat().st_size > 0:
            _play_file(Path(out))
            return
    if shutil.which("say"):
        _run(["say", "-v", SAY_VOICES.get(lang, "Zosia"), text])


def _background(fn, *args) -> None:
    def job():
        with _lock:
            fn(*args)
    threading.Thread(target=job, daemon=True).start()


def play_siren(kind: str = "alarm") -> None:
    if not _muted():
        _background(_play_file, siren_file(kind), SIREN_SECONDS.get(kind, 10))


def speak(text: str, lang: str = "pl", repeat: int = 1) -> None:
    if not _muted():
        for _ in range(repeat):
            _background(_speak_now, text, lang)


def engine() -> str:
    """Który silnik mowy jest dostępny (do raportu dla operatora)."""
    if shutil.which("piper") and _piper_voice("pl"):
        return "piper"
    if shutil.which("say"):
        return "macOS say"
    return "brak (tylko tekst)"
