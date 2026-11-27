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
# Prompts this program sends by itself: a session that starts with one is the assistant's own housekeeping, not your work.
AUTOMATED = ("(Automatic warm-up", "Update the notes on all of my businesses")
VOICE_WRAPPER = "[The user just said]"
CONFIG_DIR = "_claude-config"  # in an export: your Claude Code agents, skills, commands and CLAUDE.md
CONFIG_PARTS = ("agents", "skills", "commands")
CONFIG_FILE_CAP = 1_000_000
USER_CAP = 700
ASSISTANT_CAP = 600
SESSION_CAP = 14000
MIN_TURNS = 2
# Projects whose name says they are about secrets are never exported: blanking out known key formats isn't enough there.
PRIVATE_PROJECT = re.compile(r"secret|credential|password|passwd|private|\bkeys?\b|token|vault|\.env", re.I)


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
            if not session.turns and text.lstrip().startswith(AUTOMATED):
                return None
            if VOICE_WRAPPER in text:  # a request from the glasses: keep what was said, not the background around it
                text = text.split(VOICE_WRAPPER)[-1]
            text = "\n".join(l for l in text.splitlines() if not l.startswith(("(The user already heard", "(The picture is what")))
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
    private: int = 0
    projects: dict[str, int] = field(default_factory=dict)
    config_installed: int = 0
    config_skipped: int = 0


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
        if PRIVATE_PROJECT.search(session.project) or PRIVATE_PROJECT.search(session.cwd.replace("\\", "/")):
            stats.private += 1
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


def export_config(claude_dir: Path, out_dir: Path) -> int:
    """Copy your Claude Code agents, skills, commands and CLAUDE.md (never settings or logins) into out_dir/_claude-config."""
    target = out_dir / CONFIG_DIR
    count = 0
    candidates: list[Path] = []
    if (claude_dir / "CLAUDE.md").is_file():
        candidates.append(claude_dir / "CLAUDE.md")
    for part in CONFIG_PARTS:
        base = claude_dir / part
        if base.is_dir():
            candidates += [p for p in base.rglob("*") if p.is_file()]
    for path in candidates:
        relative = path.relative_to(claude_dir)
        if any(piece.startswith(".") for piece in relative.parts) or path.stat().st_size > CONFIG_FILE_CAP:
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        count += 1
    return count


def install_config(files: dict[str, bytes], claude_dir: Path) -> tuple[int, int]:
    """Put exported agents, skills, commands and CLAUDE.md into ~/.claude without replacing anything already there.
    Returns (installed, skipped because it exists)."""
    installed = skipped = 0
    for name, data in files.items():
        parts = [p for p in name.replace("\\", "/").split("/") if p]
        if not parts or any(p in (".", "..") or p.startswith(".") for p in parts) or parts[0] not in (*CONFIG_PARTS, "CLAUDE.md"):
            continue
        target = claude_dir.joinpath(*parts)
        if target.exists():
            skipped += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        installed += 1
    return installed, skipped


def import_digests(source: Path, dest: Path, claude_dir: Path | None = None) -> ExportStats:
    """File digests (a folder or a zip made by export) under dest, keeping only plain .md files in project folders."""
    stats = ExportStats()
    config: dict[str, bytes] = {}

    def keep(name: str, data: bytes) -> None:
        parts = [p for p in name.replace("\\", "/").split("/") if p]
        if parts and parts[0] == CONFIG_DIR:
            config["/".join(parts[1:])] = data
            return
        if len(parts) < 2 or not parts[-1].endswith(".md") or any(p in (".", "..") or p.startswith(".") for p in parts):
            stats.empty += 1
            return
        project, file = _label(parts[-2]), _label(parts[-1].removesuffix(".md")) + ".md"
        if PRIVATE_PROJECT.search(project):
            stats.private += 1  # an older export may still carry one; it isn't brought in
            return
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
                if not info.is_dir() and info.file_size <= CONFIG_FILE_CAP * 2:
                    name = info.filename.replace("\\", "/")
                    if name.startswith(CONFIG_DIR + "/") or name.endswith(".md"):
                        keep(info.filename, archive.read(info))
    elif source.is_dir():
        for path in sorted(p for p in source.rglob("*") if p.is_file()):
            relative = str(path.relative_to(source))
            parts = [p for p in relative.replace("\\", "/").split("/") if p]
            if len(parts) >= 2 and parts[0] != CONFIG_DIR and path.suffix == ".md":
                here = dest / _label(parts[-2]) / (_label(parts[-1].removesuffix(".md")) + ".md")
                try:
                    if here.exists() and here.stat().st_size == path.stat().st_size and here.stat().st_mtime >= path.stat().st_mtime:
                        stats.skipped += 1
                        continue
                except OSError:
                    pass
            if relative.replace("\\", "/").startswith(CONFIG_DIR + "/") and path.stat().st_size <= CONFIG_FILE_CAP:
                keep(relative, path.read_bytes())
            elif path.suffix == ".md" and path.stat().st_size < 2_000_000:
                keep(relative, path.read_bytes())
    else:
        raise FileNotFoundError(f"{source} is neither a folder nor a zip file")
    if config and claude_dir is not None:
        stats.config_installed, stats.config_skipped = install_config(config, claude_dir)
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


LAUNCH_LABEL = "com.vision-claw.export-sessions"


EVERY_S = 1800  # while the Mac is on, new work reaches the PC within about half an hour


def schedule_plist(folder: Path, days: float, with_config: bool, python: str, script: str, log: Path) -> bytes:
    """A macOS launchd job that exports the summaries when the Mac starts or wakes, and every half hour while it's on.
    Only new or changed sessions are written, so running it often costs next to nothing."""
    import plistlib

    arguments = [python, script, "export", str(folder), "--days", str(int(days))] + (["--with-config"] if with_config else [])
    return plistlib.dumps({
        "Label": LAUNCH_LABEL, "ProgramArguments": arguments, "RunAtLoad": True, "StartInterval": EVERY_S,
        "StandardOutPath": str(log), "StandardErrorPath": str(log),
    })


def schedule(folder: Path, days: float = 120, with_config: bool = True, home: Path | None = None,
             run: Any = None) -> Path:
    """Install (or replace) the launchd job and start it. Returns the job file."""
    import subprocess

    run = run or subprocess.run
    home = home or Path.home()
    job = home / "Library" / "LaunchAgents" / f"{LAUNCH_LABEL}.plist"
    job.parent.mkdir(parents=True, exist_ok=True)
    log = home / "Library" / "Logs" / "vision-claw-export-sessions.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    job.write_bytes(schedule_plist(folder, days, with_config, sys.executable, str(Path(__file__).resolve()), log))
    run(["launchctl", "unload", str(job)], capture_output=True)
    run(["launchctl", "load", "-w", str(job)], capture_output=True)
    return job


def unschedule(home: Path | None = None, run: Any = None) -> bool:
    import subprocess

    run = run or subprocess.run
    job = (home or Path.home()) / "Library" / "LaunchAgents" / f"{LAUNCH_LABEL}.plist"
    if not job.exists():
        return False
    run(["launchctl", "unload", "-w", str(job)], capture_output=True)
    job.unlink()
    return True


def _options(rest: list[str]) -> tuple[Path | None, float | None, bool, bool]:
    days = None
    if "--days" in rest and rest.index("--days") + 1 < len(rest):
        days = float(rest[rest.index("--days") + 1])
    positional = [a for i, a in enumerate(rest) if not a.startswith("--") and (i == 0 or rest[i - 1] != "--days")]
    folder = Path(positional[0]).expanduser() if positional else None
    return folder, days, "--zip" in rest, "--with-config" in rest


def main(argv: Iterable[str]) -> int:
    args = list(argv)
    command, rest = (args[0], args[1:]) if args else ("", [])
    folder, days, zipped, with_config = _options(rest)
    default = Path.home() / "Desktop" / "claude-sessions-for-pc"
    if command == "schedule":
        job = schedule(folder or default, days or 120, with_config=True)
        print(f"Whenever the Mac is on (at start, on waking, and every half hour) new sessions, agents and skills are exported to {folder or default}.")
        print(f"Make that a folder that syncs to the PC (Google Drive, OneDrive, iCloud, Dropbox). Job: {job}")
        print("Stop it with: glasses-export-sessions --unschedule")
        return 0
    if command == "unschedule":
        print("Stopped the daily export." if unschedule() else "There was no daily export to stop.")
        return 0
    if command != "export":
        print("Usage: python3 sessions.py export <folder> [--days N] [--zip] [--with-config]\n"
              "       python3 sessions.py schedule <folder> [--days N]   |   unschedule")
        return 1
    out = folder or default
    projects = Path.home() / ".claude" / "projects"
    if not projects.is_dir():
        print(f"No Claude Code sessions found at {projects}")
        return 1
    stats = export(projects, out, days=days)
    print(f"Wrote {stats.written} session summaries to {out} ({stats.skipped} already there, {stats.empty} too short to keep, "
          f"{stats.private} left out because their project is about secrets or keys).")
    for project, count in sorted(stats.projects.items(), key=lambda kv: -kv[1])[:15]:
        print(f"  {project}: {count}")
    if with_config:
        copied = export_config(Path.home() / ".claude", out)
        print(f"Copied {copied} agent, skill and command files (and CLAUDE.md if you have one). Settings and logins are never copied.")
    if zipped:
        archive = shutil.make_archive(str(out), "zip", root_dir=out)
        print(f"Zipped to {archive}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
