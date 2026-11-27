"""What the glasses assistant knows about your businesses, kept as notes it reads at the start of every call.

The notes are plain text files in ~/.claude-glasses-bridge/knowledge: overview.md (what matters most today), one
file per business, and capabilities.md (what it can and can't reach, so it can say so honestly instead of guessing).
`glasses refresh` writes them from live sources; the voice program puts them in front of the agent on every call.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Callable

ORDER_FIRST = "overview.md"
ORDER_LAST = "capabilities.md"
STALE_DAYS = 3
FILE_BLOCK = re.compile(r"=== FILE: ([a-z0-9][a-z0-9-]*\.md) ===\r?\n(.*?)\r?\n=== END FILE ===", re.S)


def folder(data_dir: Path) -> Path:
    return data_dir / "knowledge"


def age_text(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{round(seconds / 60)} minutes ago"
    if seconds < 36 * 3600:
        return f"{round(seconds / 3600)} hours ago"
    return f"{round(seconds / 86400)} days ago"


def listing(directory: Path, now: Callable[[], float] = time.time) -> list[tuple[str, float, int]]:
    """(file name, age in seconds, characters) of every note, in reading order."""
    try:
        files = [p for p in directory.glob("*.md") if p.is_file()]
    except OSError:
        return []

    def order(path: Path) -> tuple[int, str]:
        return (0 if path.name == ORDER_FIRST else 2 if path.name == ORDER_LAST else 1, path.name)

    rows = []
    for path in sorted(files, key=order):
        try:
            rows.append((path.name, now() - path.stat().st_mtime, len(path.read_text(encoding="utf-8"))))
        except OSError:
            continue
    return rows


def newest_age(directory: Path, now: Callable[[], float] = time.time) -> float | None:
    rows = listing(directory, now)
    return min((age for _n, age, _c in rows), default=None) if rows else None


def sessions_note(sessions: Path | None) -> str:
    """A paragraph pointing at the folder of past Claude Code session summaries, if there is one."""
    if sessions is None:
        return ""
    import sessions as past

    rows = past.listing(sessions)
    if not rows:
        return ""
    total = sum(n for _p, n, _d in rows)
    newest = max(d for _p, _n, d in rows)
    projects = ", ".join(f"{p} ({n})" for p, n, _d in sorted(rows, key=lambda r: -r[1])[:14])
    return (f"\nYou also have summaries of the user's past Claude Code sessions in {sessions}: {total} sessions across "
            f"{len(rows)} projects, the newest from {newest}, one folder per project and one file per session. Projects: "
            f"{projects}. When asked about earlier work, a decision, or where something was left off, search them (Grep, then "
            f"Read the best matches) instead of saying you don't remember.\n")


def digest(directory: Path, max_chars: int = 14000, now: Callable[[], float] = time.time,
           sessions: Path | None = None) -> str:
    """The notes as one block for the agent's instructions, with how fresh they are."""
    rows = listing(directory, now)
    intro = "## What you know about the user's businesses right now\n\n"
    if not rows:
        return (intro + "You have no notes yet. If asked for the status of a business, gather what you can with your "
                "tools, say plainly what you couldn't reach, and offer to run `glasses refresh` to build lasting notes.\n"
                + sessions_note(sessions))
    newest = min(age for _n, age, _c in rows)
    stale = newest > STALE_DAYS * 86400
    intro += (f"These are your own notes, last refreshed {age_text(newest)}"
              f"{'. THEY ARE OLD, so check anything that matters live before you say it' if stale else ''}. "
              "They are the starting point, not the last word. For anything that can have changed (numbers, "
              "deployments, the inbox, posts, deals), check live with your tools, say what changed since your "
              "notes, and say when something isn't in them. To refresh them, run `glasses refresh` in the "
              "background (it takes several minutes) and tell the user it's running.\n")
    intro += sessions_note(sessions)
    budget = max(1500, max_chars // max(len(rows), 1))
    parts = [intro]
    used = len(intro)
    for name, age, _chars in rows:
        try:
            text = (directory / name).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        limit = 4000 if name == ORDER_FIRST else budget
        if len(text) > limit:
            text = text[:limit].rsplit("\n", 1)[0] + "\n(cut short; read the full file with your tools: " + str(directory / name) + ")"
        block = f"\n### {name[:-3]} (updated {age_text(age)})\n\n{text}\n"
        if used + len(block) > max_chars:
            parts.append(f"\n(More notes are in {directory}.)\n")
            break
        parts.append(block)
        used += len(block)
    return "".join(parts)


def parse_files(text: str) -> dict[str, str]:
    """The files in an answer written as '=== FILE: name.md === ... === END FILE ==='. Only plain names are accepted."""
    return {name: body.strip() + "\n" for name, body in FILE_BLOCK.findall(text or "")}


def write_files(directory: Path, files: dict[str, str]) -> list[str]:
    """Write the notes, keeping the previous version of each as name.md.bak. Returns the names written."""
    written = []
    directory.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        if not FILE_BLOCK.fullmatch(f"=== FILE: {name} ===\nx\n=== END FILE ===") or not body.strip():
            continue
        path = directory / name
        try:
            if path.exists():
                path.replace(directory / (name + ".bak"))
            path.write_text(body, encoding="utf-8")
            written.append(name)
        except OSError:
            continue
    return written


def record_run(directory: Path, summary: dict) -> None:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / ".last-refresh.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    except OSError:
        pass
