"""Staying usable in a noisy place.

In a bar or on a street the voice detector hears "speech" all the time, so it never decides you have finished
talking, and the agent waits for ever for a pause that doesn't come. The words you said have already been
transcribed by then; only the end of the turn is missing. TurnWatchdog supplies it: if the detector says you are
still speaking but no new words have arrived for a few seconds, the turn is committed as it stands.

Optionally, LiveKit's noise cancellation can clean the audio before any of this: "nc" removes background noise,
"bvc" also removes other people's voices (what a crowded room needs). Both are LiveKit Cloud features that LiveKit
bills for, so they are off until you turn them on with `glasses noise`.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable

log = logging.getLogger("glasses.voice")

SETTINGS = ("off", "nc", "bvc")
STUCK_S = 2.5  # the detector says "speaking", yet no new words for this long: the turn is over
TICK_S = 0.5


def noise_setting(env: dict[str, str] | None = None) -> str:
    """off, nc or bvc, from GLASSES_NOISE. Anything else means off."""
    value = ((env if env is not None else os.environ).get("GLASSES_NOISE") or "off").strip().lower()
    return value if value in SETTINGS else "off"


def vad_threshold(env: dict[str, str] | None = None) -> float | None:
    """How sure the voice detector must be before it calls something speech (0.5 is LiveKit's default). Higher
    ignores more noise but can miss a quiet voice. None leaves LiveKit's default alone."""
    raw = (env if env is not None else os.environ).get("GLASSES_VAD_THRESHOLD", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if 0.2 <= value <= 0.95 else None


class TurnWatchdog:
    """Commits a turn that noise stops from ending. Feed it the session's events and call tick() every half second."""

    def __init__(self, commit: Callable[[], Any], stuck_s: float = STUCK_S, now: Callable[[], float] = time.monotonic) -> None:
        self.commit = commit
        self.stuck_s = stuck_s
        self.now = now
        self.state = "listening"
        self.has_words = False
        self.last_words_at = 0.0
        self.commits = 0

    def on_state(self, state: str) -> None:
        self.state = state
        if state != "speaking":
            self.has_words = False  # the turn ended on its own

    def on_words(self, text: str) -> None:
        if text.strip():
            self.has_words = True
            self.last_words_at = self.now()

    def tick(self) -> bool:
        """True if it committed the turn."""
        if self.state != "speaking" or not self.has_words:
            return False
        quiet_for = self.now() - self.last_words_at
        if quiet_for < self.stuck_s:
            return False
        self.has_words = False
        self.commits += 1
        log.info("noise: the voice detector never saw you finish, so I ended your turn after %.1fs without new words", quiet_for)
        try:
            self.commit()
        except Exception:
            log.exception("could not end a turn that noise kept open")
            return False
        return True


def room_options(setting: str, plugin: Any = None) -> Any | None:
    """LiveKit room options with noise cancellation switched on, or None for none (or if it can't be set up)."""
    if setting == "off":
        return None
    try:
        from livekit.agents import room_io

        if plugin is None:
            from livekit.plugins import noise_cancellation as plugin  # type: ignore[no-redef]
        cancellation = plugin.BVC() if setting == "bvc" else plugin.NC()
        return room_io.RoomOptions(audio_input=room_io.AudioInputOptions(noise_cancellation=cancellation))
    except Exception:
        log.exception("noise cancellation (%s) isn't available, so the call goes on without it. Run: glasses noise %s", setting, setting)
        return None
