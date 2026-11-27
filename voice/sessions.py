"""Your past Claude Code sessions, as short readable summaries the glasses assistant can search.

Claude Code keeps every conversation as a long JSON-lines file in ~/.claude/projects. This turns each one into a
small text digest (what you asked, what Claude answered, no tool noise) with passwords, keys and tokens blanked out.
Run on the Mac it makes a folder (or zip) to carry to the PC; on the PC `glasses sessions import` files it away where
the assistant, and `glasses refresh`, can read it.

Uses only the standard library, so the Mac needs nothing installed: python3 voice/sessions.py export <folder>
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

SECRETS = [
    re.compile(r"\b(?:sk|pk|rk)[-_](?:live|test|ant|proj)?[-_]?[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{25,}|\bAKIA[0-9A-Z]{12,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"(?i)\b((?:api[_ -]?key|secret|token|password|passwd|app password|access code)\b[\"']?\s*(?:is|[:=])\s*)[\"']?[^\s\"',;]{6,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
]
NOISE = ("<command-", "<local-command", "<system-reminder", "Caveat:", "[Request interrupted", "<user-prompt-submit-hook")
USER_CAP = 700
ASSISTANT_CAP = 600
SESSION_CAP = 14000
MIN_TURNS = 2


def redact(text: str) -> str:
    for pattern in SECRETS:
        text = pattern.sub(lambda m: (m.group(1) if m.lastindex else "") + "[hidden]", text)
    return text


def _text_of(content: Any, kinds: tuple[str, ...] = ("text",)) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") in kinds)
    return ""


def _clip(text: str, cap: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= cap else text[:cap].rsplit(" ", 1)[0] + " ..."


@dataclass
class Session:
    id: str
    project: str = ""
    cwd: str = ""
    branch: str = ""
    started: str = ""
    ended: str = ""
    title: str = ""
    turns: list[tuple[str, str]] = field(default_factory=list)  # ("You"|"Claude", text)
    source: str = ""

    @property
    def user_turns(self) -> int:
        return sum(1 for who, _t in self.turns if who == "You")

    def day(self) -> str:
        return (self.started or self.ended or "undated")[:10]


def read_session(path: Path) -> Session | None:
    """One transcript file as a Session, or None if it holds no real conversation."""
    session = Session(id=path.stem, source=str(path))
    summaries: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for raw in lines:
        try:
            record = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        kind = record.get("type")
        if kind == "summary" and record.get("summary"):
            summaries.append(str(record["summary"]))
            continue
        if kind not in ("user", "assistant") or record.get("isSidechain") or record.get("isMeta"):
            continue
        stamp = str(record.get("timestamp") or "")
        if stamp:
            session.started = session.started or stamp
            session.ended = stamp
        session.cwd = session.cwd or str(record.get("cwd") or "")
        session.branch = session.branch or str(record.get("gitBranch") or "")
        message = record.get("message") or {}
        if kind == "user":
            text = _text_of(message.get("content"))
            if not text.strip() or text.lstrip().startswith(NOISE):
                continue
            session.turns.append(("You", _clip(redact(text), USER_CAP)))
        else:
            text = _text_of(message.get("content"))
            if text.strip():
                session.turns.append(("Claude", _clip(redact(text), ASSISTANT_CAP)))
    if session.user_turns < MIN_TURNS:
        return None
    session.project = Path(session.cwd.replace("\\", "/")).name if session.cwd else path.parent.name.strip("-").split("-")[-1]
    session.title = _clip(redact(summaries[-1]), 120) if summaries else _clip(session.turns[0][1], 100)
    return session


def render(session: Session, cap: int = SESSION_CAP) -> str:
    """A session as plain text: a header, then the conversation, shortened in the middle if it is very long."""
    header = [f"# {session.title}", "",
              f"Project: {session.project}" + (f" ({session.cwd})" if session.cwd else ""),
              f"Date: {session.started[:16].replace('T', ' ') or 'unknown'}" + (f" to {session.ended[:16].replace('T', ' ')}" if session.ended and session.ended[:10] != session.started[:10] else ""),
              ]
    if session.branch:
        header.append(f"Branch: {session.branch}")
    header += [f"Turns: {session.user_turns} from you", ""]
    lines = [f"{who}: {text}" for who, text in session.turns]
    body = "\n".join(lines)
    budget = cap - len("\n".join(header))
    if len(body) > budget:
        head, tail = int(budget * 0.3), int(budget * 0.65)
        body = body[:head].rsplit("\n", 1)[0] + "\n... (middle of the conversation left out) ...\n" + body[-tail:].split("\n", 1)[-1]
    return "\n".join(header) + body + "\n"


def _label(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "project"


@dataclass
class ExportStats:
    written: int = 0
    skipped: int = 0
    empty: int = 0
    projects: dict[str, int] = field(default_factory=dict)


def export(projects_dir: Path, out_dir: Path, days: float | None = None, now: float | None = None) -> ExportStats:
    """Digest every session under ~/.claude/projects into out_dir/<project>/<date>-<id>.md. Safe to run again."""
    stats = ExportStats()
    cutoff = (now or time.time()) - days * 86400 if days else None
    for path in sorted(projects_dir.glob("*/*.jsonl")):
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        if cutoff and modified < cutoff:
            continue
        session = read_session(path)
        if session is None:
            stats.empty += 1
            continue
        target = out_dir / _label(session.project) / f"{session.day()}-{_label(session.id)[:8]}.md"
        if target.exists() and target.stat().st_mtime >= modified:
            stats.skipped += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render(session), encoding="utf-8")
        stats.written += 1
        stats.projects[session.project] = stats.projects.get(session.project, 0) + 1
    return stats


def import_digests(source: Path, dest: Path) -> ExportStats:
    """File digests (a folder or a zip made by export) under dest, keeping only plain .md files in project folders."""
    stats = ExportStats()

    def keep(name: str, data: bytes) -> None:
        parts = [p for p in name.replace("\\", "/").split("/") if p]
        if len(parts) < 2 or not parts[-1].endswith(".md") or any(p in (".", "..") or p.startswith(".") for p in parts):
            stats.empty += 1
            return
        project, file = _label(parts[-2]), _label(parts[-1].removesuffix(".md")) + ".md"
        target = dest / project / file
        if target.exists() and target.read_bytes() == data:
            stats.skipped += 1
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        stats.written += 1
        stats.projects[project] = stats.projects.get(project, 0) + 1

    if source.is_file() and zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as archive:
            for info in archive.infolist():
                if not info.is_dir() and info.file_size < 2_000_000:
                    keep(info.filename, archive.read(info))
    elif source.is_dir():
        for path in sorted(source.rglob("*.md")):
            if path.is_file() and path.stat().st_size < 2_000_000:
                keep(str(path.relative_to(source)), path.read_bytes())
    else:
        raise FileNotFoundError(f"{source} is neither a folder nor a zip file")
    return stats


def listing(directory: Path) -> list[tuple[str, int, str]]:
    """(project, number of sessions, date of the latest) for each project folder."""
    rows = []
    try:
        folders = sorted(p for p in directory.iterdir() if p.is_dir())
    except OSError:
        return []
    for folder in folders:
        files = sorted(folder.glob("*.md"))
        if files:
            rows.append((folder.name, len(files), files[-1].name[:10]))
    return rows


def titles(directory: Path, project: str, limit: int = 8) -> list[str]:
    """The newest few session titles of a project, newest first."""
    out = []
    for path in sorted((directory / project).glob("*.md"), reverse=True)[:limit]:
        try:
            first = path.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip()
        except (OSError, IndexError):
            continue
        out.append(f"{path.name[:10]}  {first}")
    return out


def main(argv: Iterable[str]) -> int:
    args = list(argv)
    if not args or args[0] != "export":
        print("Usage: python3 sessions.py export <folder> [--days N] [--zip]")
        return 1
    rest = args[1:]
    days = float(rest[rest.index("--days") + 1]) if "--days" in rest and rest.index("--days") + 1 < len(rest) else None
    zipped = "--zip" in rest
    positional = [a for i, a in enumerate(rest) if not a.startswith("--") and (i == 0 or rest[i - 1] != "--days")]
    out = Path(positional[0]).expanduser() if positional else Path.home() / "Desktop" / "claude-sessions-for-pc"
    projects = Path.home() / ".claude" / "projects"
    if not projects.is_dir():
        print(f"No Claude Code sessions found at {projects}")
        return 1
    stats = export(projects, out, days=days)
    print(f"Wrote {stats.written} session summaries to {out} ({stats.skipped} already there, {stats.empty} too short to keep).")
    for project, count in sorted(stats.projects.items(), key=lambda kv: -kv[1])[:15]:
        print(f"  {project}: {count}")
    if zipped:
        archive = shutil.make_archive(str(out), "zip", root_dir=out)
        print(f"Zipped to {archive}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
