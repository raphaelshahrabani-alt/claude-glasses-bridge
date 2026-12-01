"""The glasses' voice worker, with Claude Code as the brain.

The VisionClaw app on the phone joins a LiveKit room with the glasses' mic and
(when asked) camera. This worker joins the same room: speech-to-text turns what
the user says into words, Claude Code answers (brain.py), and text-to-speech
speaks the answer as it is written. No second AI model sits in between.

Run it with bin/glasses-voice, which sets up its Python environment and loads
the LiveKit keys from VisionClaw's gateway/.env.
"""
from __future__ import annotations

import asyncio
import base64
import importlib
import io
import json
import logging
import os
import re
import sys
import time
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from livekit import rtc  # noqa: E402
from livekit.agents import (  # noqa: E402
    DEFAULT_API_CONNECT_OPTIONS,
    Agent,
    AgentServer,
    AgentSession,
    APIConnectOptions,
    JobContext,
    cli,
    inference,
    llm,
)

# LiveKit only lets plugins be loaded on the main thread, and on Windows every call runs in a thread. So load
# them here, as the program starts, never when a call first needs one ("Plugins must be registered on the
# main thread" ended every call on Windows the moment it began).
for _plugin in ("deepgram", "elevenlabs", "noise_cancellation"):
    try:
        importlib.import_module(f"livekit.plugins.{_plugin}")
    except ImportError:
        pass  # not installed: the call says so when it needs it

from brain import Brain, BrainConfig  # noqa: E402
from claude_lane import LaneConfig  # noqa: E402
import improve  # noqa: E402
import knowledge  # noqa: E402
import selfcode  # noqa: E402
from folders import real_folder  # noqa: E402
from hearing import Hearing, timing_line  # noqa: E402
from vision import Looker  # noqa: E402
from noise import TICK_S, TurnWatchdog, noise_setting, room_options, vad_threshold  # noqa: E402
from speech import speakable_stream  # noqa: E402

log = logging.getLogger("glasses.voice")

HERE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("GLASSES_DATA_DIR", Path.home() / ".claude-glasses-bridge")).expanduser()
SESSIONS_DIR = DATA_DIR / "sessions"  # summaries of past Claude Code sessions (glasses sessions import)
FINISH_AFTER_HANGUP_S = float(os.environ.get("GLASSES_FINISH_AFTER_HANGUP_S", "600"))

# Camera on demand: the phone only streams the glasses camera while asked to
# (VisionClaw's "vc.camera" text-stream topic), so the capture light is on for
# a few seconds, not the whole call.
CAMERA_WAKE_S = float(os.environ.get("GLASSES_CAMERA_WAKE_S", "12"))
CAMERA_SETTLE_S = float(os.environ.get("GLASSES_CAMERA_SETTLE_S", "1.2"))
# After a look the camera stays on this long, so a follow-up ("and the one on the left?") is instant. 0 = off at once.
CAMERA_KEEP_S = float(os.environ.get("GLASSES_CAMERA_KEEP_S", "15"))


def setup_logging() -> None:
    root = logging.getLogger("glasses")
    if root.handlers:
        return
    root.setLevel(logging.INFO)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(DATA_DIR / "voice.log", maxBytes=1_000_000, backupCount=2)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(process)d] %(message)s"))
    root.addHandler(handler)
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
    root.addHandler(console)


def env_dirs(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    found = [real_folder(p) for p in raw.split(os.pathsep) if p.strip()]
    return [f for f in found if f]  # a folder that isn't there would only upset Claude Code


def persona_path() -> Path:
    return Path(os.environ.get("GLASSES_PERSONA", DATA_DIR / "persona.md")).expanduser()


def read_persona() -> str:
    try:
        return persona_path().read_text(encoding="utf-8")
    except OSError:
        return ""


def first_name(persona: str) -> str:
    """What to call the user: a nickname in brackets, else the first name."""
    match = re.search(r"^\s*-\s*Name:\s*(.+)$", persona, re.M)
    if not match or "<" in match.group(1):
        return ""
    name = match.group(1)
    nickname = re.search(r"\(([^)\s]+)\)", name)
    return nickname.group(1) if nickname else name.split()[0].strip(",")


def keyterms(persona: str) -> list[str]:
    """Names speech-to-text should expect: Claude, the user's projects, and
    anything listed in ~/.claude-glasses-bridge/keyterms.txt."""
    terms = ["Claude", "Claude Code"]
    for heading in ("My projects", "My businesses"):
        section = re.search(rf"^## {heading}\s*$(.*?)(?=^## |\Z)", persona, re.M | re.S)
        if not section:
            continue
        titles = re.findall(r"^###\s+(.+?)\s*$", section.group(1), re.M)
        if titles:  # one "### Name: what it is" heading per project
            for title in titles:
                name = re.split(r"\s*[:(]", title, maxsplit=1)[0].strip()
                if name and len(name.split()) <= 3 and name.split()[0].lower() not in ("this", "other", "my", "the"):
                    terms.append(name)
        else:  # one "- Name: what it is" line per project
            for name in re.findall(r"^\s*-\s*\**([A-Z][\w .'-]{1,30}?)\**\s*:", section.group(1), re.M):
                terms.append(name.strip())
    try:
        extra = (DATA_DIR / "keyterms.txt").read_text(encoding="utf-8")
        terms += [line.strip() for line in extra.splitlines() if line.strip() and not line.startswith("#")]
    except OSError:
        pass
    seen: set[str] = set()
    return [t for t in terms if not (t.lower() in seen or seen.add(t.lower()))][:50]


def system_prompt_file(persona: str, rules: str = "prompt.md", name: str = "voice-prompt.md", extra: str = "") -> str:
    """Voice rules, the user's profile and (for the work model) its notes on the businesses, in one file Claude Code
    reads at start."""
    text = (HERE / rules).read_text(encoding="utf-8")
    if persona.strip():
        text += "\n\n" + persona
    if extra.strip():
        text += "\n\n" + extra
    path = DATA_DIR / name
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def mcp_config() -> str:
    """MCP servers the work model gets on top of the user's own: every email account (glasses-email)."""
    path = DATA_DIR / "voice-mcp.json"
    config = {"mcpServers": {"email": {
        "command": sys.executable,
        "args": [str(HERE / "email_mcp.py")],
        "env": {"GLASSES_DATA_DIR": str(DATA_DIR)},
    }}}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return str(path)


def setting(*names: str, default: str) -> str | None:
    """The first of these environment variables that is set; empty means Claude Code's default."""
    for name in names:
        if name in os.environ:
            return os.environ[name] or None
    return default


def work_extra() -> str:
    """What the work model reads on top of the profile: its notes on the businesses, what it has learned about the
    user, and how to look after itself."""
    parts = [knowledge.digest(knowledge.folder(DATA_DIR), sessions=SESSIONS_DIR), improve.lessons(DATA_DIR),
             improve.yourself(HERE.parent, DATA_DIR, sys.executable)]
    return "\n\n".join(p for p in parts if p.strip())


def brain_config(persona: str) -> BrainConfig:
    home = Path.home()
    default_project = home / "Desktop" if (home / "Desktop").is_dir() else home
    project = real_folder(os.environ.get("GLASSES_PROJECT", default_project)) or str(home)
    claude = os.environ.get("CLAUDE_BIN", "claude")
    use_api_key = os.environ.get("GLASSES_USE_API_KEY") == "1"
    # Real work (code, email, calendar, business) runs on the best model.
    work = LaneConfig(
        cwd=project,
        claude=claude,
        model=setting("GLASSES_WORK_MODEL", "GLASSES_MODEL", default="opus"),
        effort=setting("GLASSES_WORK_EFFORT", "GLASSES_EFFORT", default="high"),
        permission_mode=setting("GLASSES_PERMISSION_MODE", default="auto"),
        # Its own code and data folders too, so it can look after itself without asking to open them.
        add_dirs=env_dirs("GLASSES_ADD_DIRS") + ([str(SESSIONS_DIR)] if SESSIONS_DIR.is_dir() else [])
        + [str(HERE.parent), str(DATA_DIR)],
        system_prompt_file=system_prompt_file(persona, extra=work_extra()),
        use_api_key=use_api_key,
        chrome=os.environ.get("GLASSES_CHROME", "1") != "0",
        mcp_config=mcp_config(),
        settings_path=str(DATA_DIR / "voice-settings.json"),
    )
    # A fast model with no tools answers first: small talk and quick facts
    # itself, and "on it" for everything else while the work model starts.
    talk = None
    if os.environ.get("GLASSES_TALK", "1") != "0":
        talk = LaneConfig(
            cwd=project,
            claude=claude,
            model=setting("GLASSES_TALK_MODEL", default="haiku"),
            effort=setting("GLASSES_TALK_EFFORT", default="low"),
            talk_only=True,
            system_prompt_file=system_prompt_file(persona, "talk.md", "talk-prompt.md", extra=improve.lessons(DATA_DIR)),
            use_api_key=use_api_key,
        )
    return BrainConfig(
        lane=work,
        talk=talk,
        data_dir=DATA_DIR,
        max_lanes=int(os.environ.get("GLASSES_LINES", "3")),
        finish_after_hangup_s=FINISH_AFTER_HANGUP_S,
        resume_minutes=float(os.environ.get("GLASSES_RESUME_MINUTES", "30")),
        warm_up=os.environ.get("GLASSES_WARM_UP", "1") != "0",
        look_quick=os.environ.get("GLASSES_LOOK_QUICK", "1") != "0",
    )


def make_stt(terms: list[str]):
    language = os.environ.get("GLASSES_LANGUAGE", "en")
    if os.environ.get("DEEPGRAM_API_KEY"):
        from livekit.plugins import deepgram

        # Without a profile there are no names to listen for; passing None (rather than leaving it out) crashes.
        extra = {"keyterm": terms} if terms else {}
        # smart_format writes numbers, money and addresses the way they are written ("bill@acme.com", "$1,200"),
        # which is what Claude needs; without it they arrive as "bill at acme dot com" and "twelve hundred dollars".
        return deepgram.STT(model="nova-3", language=language, smart_format=True,
                            endpointing_ms=int(os.environ.get("GLASSES_ENDPOINTING_MS", "25")), **extra)
    return os.environ.get("GLASSES_STT", f"deepgram/nova-3:{language}")


# "Eric - smooth, trustworthy", an ElevenLabs voice made for assistants.
ELEVENLABS_VOICE = "cjVigY5qzO86Huf0OWal"
DEFAULT_TTS = "cartesia/sonic-3:9626c31c-bec5-4cca-baa8-f8ba9e84c8bc"


def voice_speed(raw: str | None) -> float | None:
    """GLASSES_VOICE_SPEED as Deepgram takes it: 0.7 to 1.5, in steps of 0.05 (1.0, or unset, is the normal rate)."""
    try:
        value = float(raw or "")
    except ValueError:
        return None
    value = round(min(1.5, max(0.7, value)) * 20) / 20
    return None if value == 1.0 else value


def deepgram_voice(model: str, speed: float | None):
    """A Deepgram voice: the newer Flux voices (flux-...-en) are on Deepgram's second voice service, Aura on the first."""
    from livekit.plugins import deepgram

    if model.startswith("flux-"):
        return deepgram.TTSv2(model=model, speed=speed)
    return deepgram.TTS(model=model, speed=speed)


STEADY_VOICE = "aura-2-draco-en"  # on Deepgram's long-standing voice service: the backup for one of its newer voices


def voice_makers() -> list:
    """How to make every voice that can speak, best first: the one you picked, then backups on other services. A voice
    that fails on a sentence hands it to the next one instead of going silent; with no backup, a few failures in a row
    made LiveKit end the call."""
    makers = []
    key = os.environ.get("ELEVEN_API_KEY") or os.environ.get("ELEVENLABS_API_KEY")
    if key and os.environ.get("GLASSES_ELEVENLABS") != "0":  # =0: turned off, e.g. out of credits (pick-voice free)
        def eleven():
            from livekit.plugins import elevenlabs

            options = {"voice_id": os.environ.get("GLASSES_ELEVENLABS_VOICE", ELEVENLABS_VOICE), "api_key": key}
            if os.environ.get("GLASSES_ELEVENLABS_MODEL"):
                options["model"] = os.environ["GLASSES_ELEVENLABS_MODEL"]
            return elevenlabs.TTS(**options)

        makers.append(("ElevenLabs", eleven))
    if os.environ.get("DEEPGRAM_API_KEY"):
        chosen = os.environ.get("GLASSES_DEEPGRAM_VOICE", "aura-2-thalia-en")
        speed = voice_speed(os.environ.get("GLASSES_VOICE_SPEED"))
        makers.append((f"Deepgram {chosen}", lambda: deepgram_voice(chosen, speed)))
        if chosen.startswith("flux-"):
            makers.append((f"Deepgram {STEADY_VOICE}", lambda: deepgram_voice(STEADY_VOICE, speed)))

    def livekit_voice():
        from livekit.agents import inference

        return inference.TTS.from_model_string(os.environ.get("GLASSES_TTS", DEFAULT_TTS))

    makers.append(("LiveKit", livekit_voice))  # LiveKit's own voice: the last resort
    return makers


def make_tts():
    voices = []
    for name, make in voice_makers():
        try:
            voices.append(make())
        except Exception:
            log.exception("the %s voice can't be set up; the call goes on without it", name)
    if len(voices) == 1:
        return voices[0]
    from livekit.agents import tts

    # When a voice refuses (no credits, a bad key, its service is down), the next one says that sentence.
    # glasses doctor says why a voice refused.
    return tts.FallbackAdapter(voices, max_retry_per_tts=0)


class Camera:
    """Collects the frames the phone sends from the glasses camera, and takes a look when asked (see vision.py)."""

    def __init__(self, room: rtc.Room) -> None:
        self.room = room
        self._readers: dict[str, asyncio.Task[None]] = {}
        self.looker = Looker(send=self._command, to_image=self._to_image, has_track=lambda: bool(self._readers),
                             wake_s=CAMERA_WAKE_S, settle_s=CAMERA_SETTLE_S, keep_s=CAMERA_KEEP_S,
                             directory=DATA_DIR / "camera")

        @room.on("track_subscribed")
        def _on_track(track: rtc.Track, *_: object) -> None:
            self._watch(track)

        for participant in room.remote_participants.values():
            for publication in participant.track_publications.values():
                if publication.track is not None:
                    self._watch(publication.track)

    def _watch(self, track: rtc.Track) -> None:
        if track.kind != rtc.TrackKind.KIND_VIDEO or track.sid in self._readers:
            return

        async def read() -> None:
            stream = rtc.VideoStream(track)
            try:
                async for event in stream:
                    self.looker.add(event.frame, getattr(event, "rotation", 0) or 0)
            finally:
                self._readers.pop(track.sid, None)
                await stream.aclose()

        self._readers[track.sid] = asyncio.create_task(read())

    @staticmethod
    def _to_image(frame: rtc.VideoFrame):
        from PIL import Image

        rgba = frame.convert(rtc.VideoBufferType.RGBA)
        return Image.frombuffer("RGBA", (rgba.width, rgba.height), bytes(rgba.data)).convert("RGB")

    async def _command(self, on: bool) -> None:
        await self.room.local_participant.send_text("on" if on else "off", topic="vc.camera")

    async def look(self):
        return await self.looker.look()

    async def close(self) -> None:
        await self.looker.close()


def hearing_notice(event) -> str | None:
    """What to say out loud when the speech-to-text can't hear the user (otherwise they hear silence)."""
    if getattr(event, "type", "") != "stt_error":
        return None
    error = str(getattr(event, "error", event))
    if "429" in error or "quota" in error.lower() or "credit" in error.lower():
        return ("I can't hear you: the speech service is out of free credits. "
                "On your Mac, add a Deepgram key with glasses key, then restart me.")
    return "I'm having trouble hearing you. Check the Mac, in the voice window."


def last_user_text(chat_ctx: llm.ChatContext) -> str:
    for item in reversed(chat_ctx.items):
        if getattr(item, "type", None) == "message" and getattr(item, "role", None) == "user":
            return (item.text_content or "").strip()
    return ""


class ClaudeCodeLLM(llm.LLM):
    """Plugs the brain into LiveKit where a language model would go."""

    def __init__(self, brain: Brain, look=None, hearing: Hearing | None = None) -> None:
        super().__init__()
        self.brain = brain
        self.look = look
        self.hearing = hearing

    @property
    def model(self) -> str:
        return "claude-code"

    @property
    def provider(self) -> str:
        return "claude-code"

    def chat(
        self,
        *,
        chat_ctx: llm.ChatContext,
        tools: list | None = None,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        **_: object,
    ) -> "ClaudeCodeStream":
        return ClaudeCodeStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class ClaudeCodeStream(llm.LLMStream):
    async def _run(self) -> None:
        brain_llm: ClaudeCodeLLM = self._llm  # type: ignore[assignment]
        words = last_user_text(self._chat_ctx)
        chunk_id = f"claude-{uuid.uuid4().hex[:12]}"
        if brain_llm.hearing is not None:
            # A sentence the speech-to-text isn't sure of is never acted on silently.
            verdict = brain_llm.hearing.verdict(words)
            if verdict.action == "ignore":
                return
            if verdict.action == "say":
                brain_llm.brain.calls.say("You (not clear)", words)
                brain_llm.brain.calls.say("Claude", verdict.say)
                self._event_ch.send_nowait(
                    llm.ChatChunk(id=chunk_id, delta=llm.ChoiceDelta(role="assistant", content=verdict.say))
                )
                return
            words = verdict.text or words
        try:
            async for piece in brain_llm.brain.handle(words, look=brain_llm.look):
                self._event_ch.send_nowait(
                    llm.ChatChunk(id=chunk_id, delta=llm.ChoiceDelta(role="assistant", content=piece))
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("could not answer %r", words[:120])
            self._event_ch.send_nowait(
                llm.ChatChunk(
                    id=chunk_id,
                    delta=llm.ChoiceDelta(role="assistant", content="Sorry, something went wrong on my end."),
                )
            )


class VoiceAgent(Agent):
    """The agent for a call. It only adds one thing: every transcript the speech-to-text produces, with how sure it
    was, goes through Hearing on its way."""

    def __init__(self, hearing: Hearing) -> None:
        super().__init__(instructions="Answers come from Claude Code.")
        self.hearing = hearing

    async def stt_node(self, audio, model_settings):
        async for event in Agent.default.stt_node(self, audio, model_settings):
            try:
                self.hearing.on_event(event)
            except Exception:
                log.exception("could not record a transcript")
            yield event


def always_free() -> float:
    """The load this worker reports to LiveKit. By default it is the PC's processor use, and above 70% LiveKit gives
    the call to no one ("waiting for agent") until it drops. These glasses have one owner and nobody else to hand a
    call to, so they always answer, however busy the PC is with other things (an update, a review, a build)."""
    return 0.0


server = AgentServer(
    load_fnc=always_free,
    # One call at a time; each idle process waiting for a call costs memory.
    num_idle_processes=int(os.environ.get("GLASSES_IDLE_PROCESSES", "1")),
    # After a hang-up, unfinished work keeps going and is told on the next call.
    shutdown_process_timeout=FINISH_AFTER_HANGUP_S + 60,
)


@server.rtc_session()
async def entrypoint(ctx: JobContext) -> None:
    setup_logging()
    try:
        await run_call(ctx)
    except Exception:
        # LiveKit prints this to the console only; the call log is where people look.
        log.exception("the call ended because of an error")
        raise


async def run_call(ctx: JobContext) -> None:
    # While a call (and the work it leaves running) goes on, a restart for a change waits.
    marker = selfcode.mark_call(DATA_DIR)
    try:
        await _run_call(ctx, marker)
    except BaseException:
        marker.unlink(missing_ok=True)
        raise


async def _run_call(ctx: JobContext, marker: Path) -> None:
    await ctx.connect()
    persona = read_persona()
    name = first_name(persona)
    terms = keyterms(persona)
    brain = Brain(brain_config(persona))
    starting = asyncio.create_task(brain.start())
    camera = Camera(ctx.room)
    hearing = Hearing(DATA_DIR / "transcripts", min_confidence=float(os.environ.get("GLASSES_MIN_CONFIDENCE", "0.6")))

    threshold = vad_threshold()
    quieter = {"vad": inference.VAD(model="silero", activation_threshold=threshold)} if threshold else {}
    session = AgentSession(
        stt=make_stt(terms),
        tts=make_tts(),
        llm=ClaudeCodeLLM(brain, look=camera.look, hearing=hearing),
        # Reword paths, links, code names and symbols so the voice doesn't mumble through them.
        tts_text_transforms=["filter_markdown", "filter_emoji", speakable_stream],
        # Guessing ahead would send half-finished sentences to Claude Code. A sound that isn't a word
        # (a cough, a glass, music) doesn't interrupt the agent: it takes at least one real word.
        turn_handling={"preemptive_generation": {"enabled": False}, "interruption": {"min_words": 1}},
        stt_context_options={"keyterms": terms},
        user_away_timeout=None,
        **quieter,
    )

    def commit_turn() -> None:
        future = session.commit_user_turn()
        future.add_done_callback(lambda f: f.cancelled() or f.exception())  # nobody awaits it; don't warn

    # In a loud place the voice detector never sees you stop, so the turn would never end.
    watchdog = TurnWatchdog(commit_turn)

    @session.on("user_state_changed")
    def _on_user_state(event) -> None:
        watchdog.on_state(event.new_state)

    @session.on("user_input_transcribed")
    def _on_words(event) -> None:
        watchdog.on_words(event.transcript)

    async def watch_turns() -> None:
        while True:
            await asyncio.sleep(TICK_S)
            watchdog.tick()

    watching = asyncio.create_task(watch_turns())

    async def stop_watching() -> None:
        watching.cancel()

    ctx.add_shutdown_callback(stop_watching)
    brain.speak = lambda text: session.say(text)

    told_deaf = False

    @session.on("error")
    def _on_error(event) -> None:
        nonlocal told_deaf
        error = getattr(event, "error", event)
        log.error("voice error (%s): %s", getattr(event, "source", "?"), error)
        if "elevenlabs" in str(error).lower():
            log.error("ElevenLabs refused to speak, so the backup voice is speaking. To see why, run: "
                      "~/claude-glasses-bridge/bin/glasses-doctor")
        elif "429" in str(error) or "quota" in str(error).lower() or "credit" in str(error).lower():
            log.error(
                "LiveKit Inference may be out of free credits. Add a Deepgram key: "
                "~/claude-glasses-bridge/bin/glasses-key DEEPGRAM_API_KEY"
            )
        notice = hearing_notice(event)
        if notice and not told_deaf:
            # Without this the user just hears silence and has no idea why.
            told_deaf = True
            try:
                session.say(notice)
            except Exception:
                log.exception("could not say that I can't hear")

    @session.on("conversation_item_added")
    def _on_item(event) -> None:
        item = event.item
        line = timing_line(getattr(item, "role", ""), getattr(item, "metrics", None))
        if line:
            log.info(line)

    @session.on("close")
    def _on_close(event) -> None:
        log.info("call closed: %s", getattr(event, "reason", ""))

    async def end_call(_reason: str = "") -> None:
        try:
            await brain.close()  # unfinished work keeps going for a while after the hang-up
        finally:
            marker.unlink(missing_ok=True)

    ctx.add_shutdown_callback(end_call)
    ctx.add_shutdown_callback(camera.close)
    log.info("call started in room %s", ctx.room.name)
    cleaning = room_options(noise_setting())
    if cleaning is not None:
        log.info("noise cancellation is on (%s)", noise_setting())
    await session.start(agent=VoiceAgent(hearing), room=ctx.room, **({"room_options": cleaning} if cleaning else {}))
    session.say(f"Hey {name}, I'm here." if name else "Hey, I'm here.")

    try:
        await starting
    except Exception:
        # The first request tries again; this call stays up either way.
        log.exception("could not start Claude Code")
    for text in brain.parked():
        await brain._say(f"While you were away: {text}", "")
    for text in selfcode.take_news(DATA_DIR):  # what it learned or fixed in itself since the last call
        await brain._say(text, "")


def keep_awake() -> None:
    """On Windows, stop the PC sleeping while the voice is running (what caffeinate does on a Mac)."""
    if os.name != "nt":
        return
    import ctypes
    import threading
    from ctypes import wintypes

    def hold() -> None:
        # The setting lasts as long as this thread does. The flags are an unsigned number: say so, or
        # ctypes refuses 0x80000001 as too big for a signed one and the PC would still go to sleep.
        try:
            function = ctypes.windll.kernel32.SetThreadExecutionState  # type: ignore[attr-defined]
            function.argtypes = [wintypes.DWORD]
            function.restype = wintypes.DWORD
            function(0x80000000 | 0x00000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        except Exception:
            log.exception("could not ask Windows to stay awake")
            return
        threading.Event().wait()

    threading.Thread(target=hold, daemon=True, name="keep-awake").start()


def start_live_page() -> None:
    """The live page (glasses live): what the glasses say and do, as it happens. It runs as long as this does."""
    if os.environ.get("GLASSES_LIVE_PAGE", "1") == "0":
        return
    import livepage

    visionclaw = Path(os.environ.get("GLASSES_VISIONCLAW_DIR") or Path.home() / "VisionClaw").expanduser()
    livepage.serve_in_background(DATA_DIR, visionclaw)


if __name__ == "__main__":
    keep_awake()
    setup_logging()
    start_live_page()
    cli.run_app(server)
