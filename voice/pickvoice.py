"""Pick the glasses' voice by listening to it.

    pickvoice.py              ElevenLabs voices; type a number to hear it, then y to keep it
    pickvoice.py VOICE_ID     hear one ElevenLabs voice by its id (for one added from elevenlabs.io/voice-library)
    pickvoice.py free         Deepgram's voices instead, paid from Deepgram's free credit (the same key as the
                              hearing). Keeping one turns ElevenLabs off, so that voice always speaks.
    pickvoice.py free MODEL   hear one Deepgram voice by its model name (aura-2-...-en, or flux-...-en)
    While listening: f makes it faster, s slower (saved with the voice as GLASSES_VOICE_SPEED).

Samples are made with your own ElevenLabs key, in the same model the glasses use, and
played with the Mac's afplay, or Windows' own media player. Keeping one writes GLASSES_ELEVENLABS_VOICE into
~/.claude-glasses-bridge/voice.env; restart the voice window to use it.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from voicecheck import DEFAULT_MODEL, DEFAULT_VOICE, key_from_env_file  # noqa: E402

DATA_DIR = Path(os.environ.get("GLASSES_DATA_DIR", Path.home() / ".claude-glasses-bridge")).expanduser()
API = "https://api.elevenlabs.io/v1"
SAMPLE = ("Hey, it's me, your assistant. I checked your email, and two messages need you. "
          "Want me to read them out?")

# ElevenLabs' own conversational voices, used when the account's list can't be read.
CURATED = [
    ("cjVigY5qzO86Huf0OWal", "Eric", "smooth, trustworthy man, made for assistants (the default)"),
    ("iP95p4xoKVk53GoZ742B", "Chris", "charming, down-to-earth man"),
    ("bIHbv24MWmeRgasZH58o", "Will", "relaxed, optimistic young man"),
    ("CwhRBWXzGAHq8TQ4Fs17", "Roger", "laid-back, resonant man"),
    ("IKne3meq5aSn9XLyUdCD", "Charlie", "confident, energetic young Australian man"),
    ("cgSgspJ2msm6clMCkdW9", "Jessica", "playful, bright, warm young woman"),
    ("SAz9YHcvj6GT2YYXdXww", "River", "relaxed, neutral, calm"),
]

DEEPGRAM_API = "https://api.deepgram.com/v1/speak"
DEEPGRAM_FLUX_API = "https://api.deepgram.com/v2/speak"  # the newer, livelier Flux voices
DEEPGRAM_SAMPLE = ("Good evening. I've gone through your inbox, and two messages need your attention. "
                   "Shall I read them to you?")
# Deepgram's voices that suit a polished assistant: the British men first, the livelier newer ones before the calm.
FREE_VOICES = [
    ("flux-jack-en", "Jack", "British man, from Deepgram's newest, livelier voices"),
    ("flux-colin-en", "Colin", "British man, from Deepgram's newest, livelier voices"),
    ("flux-rufus-en", "Rufus", "British man, from Deepgram's newest, livelier voices"),
    ("flux-tanner-en", "Tanner", "British man, from Deepgram's newest, livelier voices"),
    ("aura-2-draco-en", "Draco", "British man, warm and calm: the closest to a polished butler"),
    ("aura-helios-en", "Helios", "British man, from Deepgram's older, less natural model"),
    ("aura-2-orion-en", "Orion", "American man, calm"),
    ("aura-2-zeus-en", "Zeus", "American man, deep"),
    ("aura-2-arcas-en", "Arcas", "American man, smooth"),
    ("aura-2-thalia-en", "Thalia", "American woman: the backup voice until now"),
]

Opener = Callable[..., Any]
Player = Callable[[Path], bool]


def api_key() -> str | None:
    return (os.environ.get("ELEVEN_API_KEY") or os.environ.get("ELEVENLABS_API_KEY")
            or key_from_env_file(directory=DATA_DIR))


def account_voices(key: str, opener: Opener = urllib.request.urlopen) -> list[tuple[str, str, str]] | None:
    """The voices this ElevenLabs account can use, or None if the key may not list them."""
    request = urllib.request.Request(f"{API}/voices", headers={"xi-api-key": key})
    try:
        with opener(request, timeout=20) as response:
            voices = json.loads(response.read())["voices"]
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError):
        return None
    found = []
    for v in voices:
        labels = v.get("labels") or {}
        bits = [labels.get(k) for k in ("gender", "age", "accent", "descriptive", "use_case") if labels.get(k)]
        text = (v.get("description") or ", ".join(bits) or v.get("category") or "").strip().replace("\n", " ")
        found.append((v["voice_id"], v.get("name", v["voice_id"]), text[:90]))
    return found or None


def sample(key: str, voice: str, model: str, opener: Opener = urllib.request.urlopen) -> bytes:
    request = urllib.request.Request(
        f"{API}/text-to-speech/{voice}?output_format=mp3_44100_64",
        data=json.dumps({"text": SAMPLE, "model_id": model}).encode(),
        headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"},
        method="POST",
    )
    with opener(request, timeout=30) as response:
        return response.read()


def player_command(path: Path, platform: str | None = None) -> list[str] | None:
    """How to play an mp3 here: afplay on a Mac, Windows' own media player through PowerShell."""
    platform = platform or sys.platform
    if platform == "darwin":
        return ["afplay", str(path)]
    if platform.startswith("win"):
        quoted = str(path).replace("'", "''")
        script = (
            "Add-Type -AssemblyName presentationCore; $p = New-Object System.Windows.Media.MediaPlayer; "
            f"$p.Open([uri]'{quoted}'); while (-not $p.NaturalDuration.HasTimeSpan) {{ Start-Sleep -Milliseconds 100 }}; "
            "$p.Play(); Start-Sleep -Seconds ([math]::Ceiling($p.NaturalDuration.TimeSpan.TotalSeconds) + 1)"
        )
        return ["powershell", "-NoProfile", "-Command", script]
    for player in ("mpg123", "ffplay", "mpv"):
        if shutil.which(player):
            return [player, *(["-nodisp", "-autoexit"] if player == "ffplay" else []), str(path)]
    return None


def afplay(path: Path) -> bool:
    command = player_command(path)
    if command is None:
        return False
    try:
        return subprocess.run(command, timeout=90).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def save_voice(voice: str, directory: Path | None = None) -> Path:
    """Sets GLASSES_ELEVENLABS_VOICE in voice.env (keeping every other line), and turns ElevenLabs back on."""
    import envfile

    file = (directory or DATA_DIR) / "voice.env"
    envfile.set_value(file, "GLASSES_ELEVENLABS_VOICE", voice)
    envfile.unset(file, "GLASSES_ELEVENLABS")
    return file


def save_free_voice(model: str, directory: Path | None = None, speed: float = 1.0) -> Path:
    """Deepgram's voice speaks from now on: GLASSES_DEEPGRAM_VOICE at GLASSES_VOICE_SPEED, and ElevenLabs off
    (GLASSES_ELEVENLABS=0)."""
    import envfile

    file = (directory or DATA_DIR) / "voice.env"
    envfile.set_value(file, "GLASSES_DEEPGRAM_VOICE", model)
    envfile.set_value(file, "GLASSES_ELEVENLABS", "0")
    if speed == 1.0:
        envfile.unset(file, "GLASSES_VOICE_SPEED")
    else:
        envfile.set_value(file, "GLASSES_VOICE_SPEED", f"{speed:.2f}")
    return file


def current_speed() -> float:
    try:
        value = float(os.environ.get("GLASSES_VOICE_SPEED") or _current("GLASSES_VOICE_SPEED") or 1.0)
    except ValueError:
        return 1.0
    return round(min(1.5, max(0.7, value)) * 20) / 20


def deepgram_key() -> str | None:
    return os.environ.get("DEEPGRAM_API_KEY") or key_from_env_file(("DEEPGRAM_API_KEY",), directory=DATA_DIR)


def deepgram_sample(key: str, model: str, opener: Opener = urllib.request.urlopen, speed: float = 1.0) -> bytes:
    params = {"model": model}
    if model.startswith("flux-"):
        params["encoding"] = "mp3"  # the Flux service sends raw audio unless asked
    if speed != 1.0:
        params["speed"] = f"{speed:.2f}"
    url = DEEPGRAM_FLUX_API if model.startswith("flux-") else DEEPGRAM_API
    request = urllib.request.Request(
        f"{url}?{urllib.parse.urlencode(params)}",
        data=json.dumps({"text": DEEPGRAM_SAMPLE}).encode(),
        headers={"Authorization": f"Token {key}", "Content-Type": "application/json", "Accept": "audio/mpeg"},
        method="POST",
    )
    with opener(request, timeout=30) as response:
        return response.read()


def hear_free(key: str, model: str, name: str, opener: Opener, play: Player, speed: float = 1.0) -> bool:
    """Plays a Deepgram sample. False when it couldn't be made or played, after saying why."""
    try:
        audio = deepgram_sample(key, model, opener, speed)
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read() or b"{}")
            detail = body.get("err_msg") or body.get("message") or body.get("reason") or ""
        except (ValueError, AttributeError):
            detail = ""
        if e.code in (401, 403):
            why = "Deepgram refused the key (run: glasses key DEEPGRAM_API_KEY)"
        elif e.code == 402:
            why = "the Deepgram account is out of credit"
        else:
            why = detail or f"error {e.code}"
        print(f"  Couldn't make a sample of {name}: {why}.")
        return False
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print(f"  Couldn't reach Deepgram: {e}")
        return False
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sample.mp3"
        path.write_bytes(audio)
        if not play(path):
            print("  Couldn't play it on this computer.")
            return False
    return True


def free_main(argv: list[str], ask: Callable[[str], str], opener: Opener, play: Player) -> int:
    key = deepgram_key()
    if not key:
        print("No Deepgram key is saved yet. Make a free account at deepgram.com, then run: glasses key DEEPGRAM_API_KEY")
        return 1
    voices = list(FREE_VOICES)
    if argv:
        voices = [(argv[0].strip(), argv[0].strip(), "")]
    current = os.environ.get("GLASSES_DEEPGRAM_VOICE") or _current("GLASSES_DEEPGRAM_VOICE") or "aura-2-thalia-en"
    speed = current_speed()
    print("\nDeepgram's voices are paid from the free credit Deepgram gives every new account, the same key the")
    print("glasses use to hear you. Keeping one turns ElevenLabs off, so this voice always speaks.")
    while True:
        print()
        for i, (model, name, text) in enumerate(voices, 1):
            print(f"  {i:>2}. {name}{'  (current)' if model == current else ''}" + (f": {text}" if text else ""))
        answer = "1" if len(voices) == 1 else ask("\nType a number to hear it, or q to quit: ").strip().lower()
        if answer in ("q", "quit", ""):
            print("Nothing changed.")
            return 0
        if not answer.isdigit() or not 1 <= int(answer) <= len(voices):
            print(f"Type a number from 1 to {len(voices)}.")
            continue
        model, name, _ = voices[int(answer) - 1]
        print(f"\nPlaying {name}{'' if speed == 1.0 else f' at speed {speed:.2f}'}...")
        if not hear_free(key, model, name, opener, play, speed):
            if len(voices) == 1:
                return 1
            continue
        question = f"Use {name}? y = use it, f = faster, s = slower, r = hear it again, n = keep looking: "
        reply = ask(question).strip().lower()
        while reply[:1] in ("r", "f", "s"):
            if reply.startswith("f"):
                speed = min(1.5, round(speed * 20 + 2) / 20)
            elif reply.startswith("s"):
                speed = max(0.7, round(speed * 20 - 2) / 20)
            print(f"  Speed {speed:.2f} (1.00 is normal)")
            hear_free(key, model, name, opener, play, speed)
            reply = ask(question).strip().lower()
        if reply.startswith("y"):
            save_free_voice(model, speed=speed)
            print(f"Saved {name}{'' if speed == 1.0 else f' at speed {speed:.2f}'}. Restart to use it: glasses restart")
            print("To go back to ElevenLabs when it has credits again: glasses pick-voice")
            return 0
        if len(voices) == 1:
            print("Nothing changed.")
            return 0


def hear(key: str, voice: str, name: str, model: str, opener: Opener, play: Player) -> bool:
    """Plays a sample. False when it couldn't be made or played, after saying why."""
    try:
        audio = sample(key, voice, model, opener)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            body = json.loads(e.read() or b"{}").get("detail") or {}
            detail = body.get("message", "") if isinstance(body, dict) else str(body)
        except (ValueError, AttributeError):
            pass
        why = "needs a paid ElevenLabs plan" if e.code == 402 or "paid" in detail.lower() else (detail or f"error {e.code}")
        print(f"  Couldn't make a sample of {name}: {why}.")
        return False
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print(f"  Couldn't reach ElevenLabs: {e}")
        return False
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sample.mp3"
        path.write_bytes(audio)
        if not play(path):
            print("  Couldn't play it on this computer.")
            return False
    return True


def main(argv: list[str], ask: Callable[[str], str] = input, opener: Opener = urllib.request.urlopen,
         play: Player = afplay) -> int:
    if argv[:1] == ["free"]:
        return free_main(argv[1:], ask, opener, play)
    key = api_key()
    if not key:
        print("No ElevenLabs key is saved yet. Run: glasses key ELEVEN_API_KEY "
              "(on a Mac: ~/claude-glasses-bridge/bin/glasses-key ELEVEN_API_KEY)")
        print("Or pick one of Deepgram's voices, paid from its free credit: glasses pick-voice free")
        return 1
    model = os.environ.get("GLASSES_ELEVENLABS_MODEL") or DEFAULT_MODEL

    if argv:
        voice = argv[0].strip()
        print(f"Playing a sample of voice {voice}...")
        if not hear(key, voice, voice, model, opener, play):
            return 1
        if ask("Use this voice? [y/n] ").strip().lower().startswith("y"):
            print(f"Saved. Restart the voice window to use it ({save_voice(voice)}).")
        else:
            print("Nothing changed.")
        return 0

    voices = account_voices(key, opener)
    source = "your ElevenLabs account"
    if voices is None:
        voices, source = [(i, n, d) for i, n, d in CURATED], "ElevenLabs' conversational voices"
    voices = voices[:20]
    current = os.environ.get("GLASSES_ELEVENLABS_VOICE") or _current() or DEFAULT_VOICE
    while True:
        print(f"\nVoices from {source}:\n")
        for i, (vid, name, text) in enumerate(voices, 1):
            print(f"  {i:>2}. {name}{'  (current)' if vid == current else ''}" + (f": {text}" if text else ""))
        print("\n  To use a voice from elevenlabs.io/voice-library, add it to My Voices there, then run this again.")
        answer = ask("\nType a number to hear it, or q to quit: ").strip().lower()
        if answer in ("q", "quit", ""):
            print("Nothing changed.")
            return 0
        if not answer.isdigit() or not 1 <= int(answer) <= len(voices):
            print(f"Type a number from 1 to {len(voices)}.")
            continue
        vid, name, _ = voices[int(answer) - 1]
        print(f"\nPlaying {name}...")
        if not hear(key, vid, name, model, opener, play):
            print("  (Out of ElevenLabs credits? Deepgram's voices are paid from its free credit: glasses pick-voice free)")
            continue
        reply = ask(f"Use {name}? y = use it, r = hear it again, n = keep looking: ").strip().lower()
        while reply.startswith("r"):
            hear(key, vid, name, model, opener, play)
            reply = ask(f"Use {name}? y = use it, r = hear it again, n = keep looking: ").strip().lower()
        if reply.startswith("y"):
            print(f"Saved {name}. Restart the voice window to use it ({save_voice(vid)}).")
            return 0


def _current(name: str = "GLASSES_ELEVENLABS_VOICE") -> str | None:
    try:
        for line in (DATA_DIR / "voice.env").read_text(encoding="utf-8").splitlines():
            line = line.strip().removeprefix("export ").lstrip()
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip("'\"") or None
    except OSError:
        pass
    return None


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
