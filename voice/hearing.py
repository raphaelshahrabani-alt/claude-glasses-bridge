"""What the glasses hear, and what to do when they aren't sure.

Every transcript the speech-to-text produces is written down with its confidence, so a mangled command can be
looked at later (`glasses transcripts`) instead of guessed about. A sentence the speech-to-text isn't sure of is
never acted on silently: if it is nearly right, the agent reads it back and asks; if it is mostly garbage, the
agent asks you to say it again; if it is a short burst of noise, it is ignored.
"""
from __future__ import annotations

import json
import logging
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from brain import CANCEL as STOP_WORDS, yes_no  # noqa: E402

log = logging.getLogger("glasses.voice")

# Words that must always get through, however they were heard: stopping and answering a question.
CANCEL = re.compile(r"^\W*(?:stop|cancel|never ?mind|forget (?:it|that)|no|yes|yeah|yep|okay|ok|wait)\W*$", re.I)
YES = re.compile(r"^\W*(?:yes|yeah|yep|yup|ya|sure|ok(?:ay)?|correct|right|that'?s right|go ahead|do it)\b", re.I)
NO = re.compile(r"^\W*(?:no|nope|nah|wrong|not (?:quite|really)|that'?s not)\b", re.I)

MIN_CONFIDENCE = 0.6  # below this, a sentence isn't acted on without asking
NOISE_CONFIDENCE = 0.35  # a short burst below this is noise, not a request
CONFIRM_FLOOR = 0.45  # between this and MIN_CONFIDENCE the agent reads it back; below, it asks to repeat
RELAX = 0.15  # asked once already a moment ago: be less strict, so it never loops on "say that again"
RELAX_WINDOW_S = 25.0
CONFIRM_WINDOW_S = 30.0
PENDING_S = 30.0  # transcripts older than this don't belong to the sentence being judged

REPEAT = [
    "Sorry, I didn't catch that. Could you say it again?",
    "I missed that. Could you repeat it?",
    "I couldn't make that out. Say it once more?",
]


@dataclass
class Verdict:
    action: str  # "go" (act on text), "say" (speak `say`, do nothing else), "ignore" (stay silent)
    text: str = ""
    say: str = ""
    confidence: float | None = None
    note: str = ""


@dataclass
class _Final:
    text: str
    confidence: float | None
    language: str
    low_words: list[str]
    at: float


@dataclass
class Hearing:
    directory: Path | None = None
    min_confidence: float = MIN_CONFIDENCE
    now: Callable[[], float] = time.time
    _pending: list[_Final] = field(default_factory=list)
    _asked_at: float = -1e9
    _awaiting: tuple[str, float] | None = None
    _repeats: int = 0

    # ---- from the speech-to-text -----------------------------------------

    def on_event(self, event: Any) -> None:
        """Feed every speech event through here; only final transcripts matter."""
        if str(getattr(event, "type", "")).split(".")[-1].lower() != "final_transcript":
            return
        alternatives = getattr(event, "alternatives", None) or []
        if not alternatives:
            return
        best = alternatives[0]
        words = getattr(best, "words", None) or []
        low = []
        for word in words:
            confidence = getattr(word, "confidence", None)
            if isinstance(confidence, (int, float)) and 0 < confidence < 0.5:
                low.append(str(word).strip())
        self.record(getattr(best, "text", "") or "", getattr(best, "confidence", None),
                    str(getattr(best, "language", "") or ""), low)

    def record(self, text: str, confidence: float | None, language: str = "", low_words: list[str] | None = None) -> None:
        text = " ".join(text.split())
        if not text:
            return
        if not isinstance(confidence, (int, float)) or confidence <= 0:
            confidence = None  # some speech services don't say; 0 means "unknown", not "hopeless"
        self._pending.append(_Final(text, confidence, language, low_words or [], self.now()))
        self._write({"kind": "heard", "text": text, "confidence": _round(confidence), "language": language,
                     "doubtful_words": low_words or []})

    # ---- before acting ----------------------------------------------------

    def verdict(self, words: str) -> Verdict:
        """Decide what to do with what the user just said (the turn's text)."""
        words = " ".join(words.split())
        now = self.now()
        pieces, self._pending = self._pending, []
        finals = [f for f in pieces if now - f.at < PENDING_S]  # what was said and never answered is stale
        confidence = _combine(finals)
        low_words = [w for f in finals for w in f.low_words]

        awaiting, self._awaiting = self._awaiting, None
        if awaiting and now - awaiting[1] < CONFIRM_WINDOW_S:
            if YES.match(words):
                self._log_turn(awaiting[0], confidence, "confirmed")
                return Verdict("go", awaiting[0], confidence=confidence, note="confirmed")
            if NO.match(words):
                self._log_turn(words, confidence, "corrected")
                return Verdict("say", say="Okay, go ahead and say it again.", confidence=confidence, note="corrected")

        count = len(words.split())
        if not words or CANCEL.match(words) or STOP_WORDS.match(words) or yes_no(words) is not None or confidence is None:
            self._log_turn(words, confidence, "go")
            return Verdict("go", words, confidence=confidence)

        relaxed = now - self._asked_at < RELAX_WINDOW_S
        floor = self.min_confidence - (RELAX if relaxed else 0.0)
        if confidence >= floor:
            self._repeats = 0
            self._log_turn(words, confidence, "go", low_words)
            return Verdict("go", words, confidence=confidence)
        if count <= 3 and confidence < NOISE_CONFIDENCE:
            self._log_turn(words, confidence, "ignored as noise", low_words)
            return Verdict("ignore", words, confidence=confidence, note="noise")

        self._asked_at = now
        if count >= 4 and confidence >= CONFIRM_FLOOR:
            self._awaiting = (words, now)
            self._log_turn(words, confidence, "read back", low_words)
            return Verdict("say", say=f"I want to be sure I heard that right. Did you say: {words}?",
                           confidence=confidence, note="read back")
        self._repeats += 1
        self._log_turn(words, confidence, "asked to repeat", low_words)
        return Verdict("say", say=REPEAT[self._repeats % len(REPEAT)], confidence=confidence, note="repeat")

    # ---- the written record ------------------------------------------------

    def _log_turn(self, text: str, confidence: float | None, action: str, low_words: list[str] | None = None) -> None:
        self._write({"kind": "turn", "text": text, "confidence": _round(confidence), "action": action,
                     "doubtful_words": low_words or []})
        if action != "go":
            log.info("hearing: %s (confidence %s): %r", action, _round(confidence), text[:100])

    def _write(self, record: dict[str, Any]) -> None:
        if self.directory is None:
            return
        record = {"at": datetime.fromtimestamp(self.now()).isoformat(timespec="seconds"), **record}
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            path = self.directory / f"{record['at'][:10]}.jsonl"
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            log.exception("could not write the transcript record")


def _round(value: float | None) -> float | None:
    return None if value is None else round(float(value), 2)


def _combine(finals: list[_Final]) -> float | None:
    """One confidence for several pieces of the same sentence: the average, weighted by length. None if unknown."""
    known = [f for f in finals if f.confidence is not None]
    if not known:
        return None
    total = sum(len(f.text.split()) for f in known)
    if not total:
        return None
    return sum(f.confidence * len(f.text.split()) for f in known) / total


# ---- reading the record back ---------------------------------------------


def recent_transcripts(directory: Path, count: int = 30) -> list[dict[str, Any]]:
    """The last few turn records, newest last."""
    records: list[dict[str, Any]] = []
    try:
        files = sorted(directory.glob("*.jsonl"))
    except OSError:
        return []
    for path in reversed(files):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("kind") == "turn":
                records.append(record)
                if len(records) >= count:
                    return list(reversed(records))
    return list(reversed(records))


def render_transcripts(records: list[dict[str, Any]]) -> str:
    """One line per thing you said: time, how sure the speech-to-text was, what was done, what it heard."""
    if not records:
        return "Nothing has been heard yet. Make a call, then run this again."
    lines = []
    for r in records:
        confidence = r.get("confidence")
        sure = "  ?? " if confidence is None else f"{confidence:5.2f}"
        flag = " " if r.get("action") in ("go", "confirmed") else "!"
        doubtful = f"   (unsure of: {', '.join(r['doubtful_words'])})" if r.get("doubtful_words") else ""
        lines.append(f"{str(r.get('at', ''))[11:19]} {sure} {flag} {str(r.get('action', '')):<17} {r.get('text', '')}{doubtful}")
    lines.append("")
    lines.append("Columns: time, how sure the speech-to-text was (1.00 is certain), ! if it wasn't acted on as heard, what it did, what it heard.")
    return "\n".join(lines)


# ---- how long each step of a turn took ---------------------------------------


def timing_line(role: str, metrics: dict[str, Any] | None) -> str | None:
    """A plain line about a turn's delays, for the call log. None when there is nothing to say."""
    if not metrics:
        return None

    def secs(key: str) -> str | None:
        value = metrics.get(key)
        return f"{float(value):.2f}s" if isinstance(value, (int, float)) else None

    if role == "user":
        parts = [("transcript came", secs("transcription_delay")), ("turn ended after", secs("end_of_turn_delay"))]
        label = "timing, you"
    else:
        parts = [("first words from Claude", secs("llm_node_ttft")), ("first sound after", secs("tts_node_ttfb"))]
        label = "timing, agent"
    shown = [f"{name} {value}" for name, value in parts if value]
    return f"{label}: " + ", ".join(shown) if shown else None
