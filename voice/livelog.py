"""What the live page shows: the conversation, and every step of the work, as it happens.

One JSON line per thing that happened, in ~/.claude-glasses-bridge/live/<date>.jsonl:

    call    a call began                      you     what the user said
    claude  what the glasses said             said    anything else said (a sentence not heard clearly)
    note    something about the call          job     a request handed to Claude Code, on a line
    step    a step of that work, in words     result  what the step found (short)
    ask     a spoken "is that okay?"          done    the work finished (seconds, steps, ok)

Keys, tokens and passwords that show up in a step or a result are blanked out before they are written.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

log = logging.getLogger("glasses.voice")

TEXT_CAP = 4000
DETAIL_CAP = 600
RESULT_CAP = 400


def _redact(text: str) -> str:
    try:
        from sessions import redact
    except ImportError:  # pragma: no cover - sessions.py is always next to this file
        return text
    return redact(text)


class LiveLog:
    def __init__(self, directory: Path, now: Callable[[], float] = time.time) -> None:
        self.directory = directory
        self.now = now

    def path(self, at: float | None = None) -> Path:
        return self.directory / f"{datetime.fromtimestamp(self.now() if at is None else at):%Y-%m-%d}.jsonl"

    def write(self, kind: str, text: str = "", **extra: Any) -> None:
        """Adds one record. Never raises: the live page is a view, and a call must not fail because of it."""
        at = self.now()
        record = {"at": round(at, 3), "kind": kind, "text": str(text)[:TEXT_CAP], **extra}
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            # One appended write per line, so a reader never sees half a line from one writer and half from another.
            fd = os.open(self.path(at), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
        except OSError:
            log.exception("could not write the live log")

    # ---- the steps of the work --------------------------------------------

    def step(self, lane: str, name: str, given: dict[str, Any] | None) -> None:
        detail = _redact(json.dumps(given or {}, ensure_ascii=False))[:DETAIL_CAP]
        self.write("step", _redact(describe(name, given or {})), lane=lane, tool=name, detail=detail)

    def result(self, lane: str, ok: bool, text: str) -> None:
        self.write("result", _redact(" ".join(str(text).split()))[:RESULT_CAP], lane=lane, ok=ok)


def _short(text: Any, cap: int = 90) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= cap else text[:cap - 1] + "…"


def _file(path: Any) -> str:
    """The file's name, whichever computer the path is from (C:\\Users\\...\\a.txt or /home/.../a.txt)."""
    text = str(path or "").rstrip("/\\")
    return re.split(r"[/\\]", text)[-1] or text


def _words(name: str) -> str:
    return re.sub(r"[_-]+", " ", name).strip()


def describe(name: str, given: dict[str, Any]) -> str:
    """A step in plain words: "Searching email: invoice from Acme", "Reading budget.xlsx"."""
    get = given.get
    if name.startswith("mcp__"):
        parts = name.split("__")
        server, tool = (parts[1] if len(parts) > 1 else ""), (parts[-1] if len(parts) > 2 else "")
        query = get("query") or get("q") or get("search") or get("text") or ""
        if server == "email" or "gmail" in server.lower() or "mail" in tool.lower():
            if "search" in tool or "list" in tool:
                return f"Searching email: {_short(query)}" if query else "Checking email"
            if "read" in tool or "get" in tool:
                return "Reading an email"
            if "draft" in tool:
                return f"Drafting an email{' to ' + _short(get('to'), 60) if get('to') else ''}"
            if "send" in tool or "reply" in tool or "forward" in tool:
                return f"Sending an email{' to ' + _short(get('to'), 60) if get('to') else ''}"
        if "calendar" in server.lower() or "event" in tool.lower():
            return f"Checking the calendar{': ' + _short(query) if query else ''}"
        if "chrome" in server.lower() or "browser" in server.lower():
            url = get("url")
            return f"Using Chrome: {_words(tool)}" + (f" ({urlparse(str(url)).netloc or _short(url, 60)})" if url else "")
        label = _words(server).replace("plugin ", "").replace("claude ai ", "").strip().title() or "Connector"
        return f"{label}: {_words(tool)}" + (f": {_short(query)}" if query else "")
    if name == "WebSearch":
        return f"Searching the web: {_short(get('query'))}"
    if name == "WebFetch":
        url = str(get("url") or "")
        return f"Opening {urlparse(url).netloc or _short(url, 60) or 'a web page'}"
    if name == "Read":
        return f"Reading {_file(get('file_path'))}"
    if name == "Write":
        return f"Writing {_file(get('file_path'))}"
    if name in ("Edit", "MultiEdit", "NotebookEdit"):
        return f"Editing {_file(get('file_path') or get('notebook_path'))}"
    if name in ("Bash", "PowerShell"):
        return f"Running: {_short(get('description') or get('command'))}"
    if name == "Glob":
        return f"Looking for files: {_short(get('pattern'))}"
    if name == "Grep":
        return f"Searching files for: {_short(get('pattern'))}"
    if name in ("Task", "Agent"):
        return f"Asking a helper: {_short(get('description') or get('prompt'))}"
    if name == "ToolSearch":
        return "Finding the right tool"
    if name == "TodoWrite":
        return "Planning the steps"
    if name == "Skill":
        return f"Using the {_short(get('skill') or get('name') or 'skill', 40)} skill"
    return _words(name) or "Working"


# ---- reading it back (for the live page) -----------------------------------------


def days(directory: Path, count: int = 14) -> list[str]:
    """The days that have a record, newest first."""
    try:
        names = sorted((p.stem for p in directory.glob("*.jsonl")), reverse=True)
    except OSError:
        return []
    return [n for n in names if re.fullmatch(r"\d{4}-\d{2}-\d{2}", n)][:count]


def read(directory: Path, day: str, after: int = 0, limit: int = 1000) -> tuple[list[dict[str, Any]], int]:
    """The records of a day from byte `after` on, and where to read from next time. A line still being written is
    left for next time."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
        return [], 0
    path = directory / f"{day}.jsonl"
    try:
        with path.open("rb") as f:
            f.seek(max(0, after))
            data = f.read(4_000_000)
    except OSError:
        return [], 0
    events: list[dict[str, Any]] = []
    used = 0
    for line in data.splitlines(keepends=True):
        if not line.endswith(b"\n") or len(events) >= limit:
            break
        used += len(line)
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events, max(0, after) + used
