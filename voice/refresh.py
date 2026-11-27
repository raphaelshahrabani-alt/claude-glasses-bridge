"""`glasses refresh`: Claude Code goes and finds out how each of your businesses is doing, and writes it down.

It runs the same Claude Code the voice assistant uses, with every connector, skill and folder the PC has, but strictly
read-only: it can't write files (it hands the notes back and this program saves them), and anything that would ask for
permission to change something is refused, because nobody is there to approve it.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import knowledge  # noqa: E402
from claude_lane import ApiError, Done, Lane, LaneConfig, Permission, Text, ToolStart  # noqa: E402

HERE = Path(__file__).resolve().parent
PROMPT = ("Update the notes on all of my businesses now. Follow your instructions: find out the current truth from "
          "everything you can reach, read-only, and return the files in the exact format given.")
NO_WRITING = ["Write", "Edit", "MultiEdit", "NotebookEdit"]
PLACEHOLDER = "one-file-per-business.md"


@dataclass
class RefreshResult:
    ok: bool
    written: list[str] = field(default_factory=list)
    summary: str = ""
    problem: str = ""
    tools: int = 0
    refused: int = 0
    seconds: float = 0.0


def email_mcp_config(data_dir: Path, python: str) -> str:
    """MCP config that gives the run the email accounts added with `glasses email add`."""
    path = data_dir / "refresh-mcp.json"
    config = {"mcpServers": {"email": {"command": python, "args": [str(HERE / "email_mcp.py")],
                                       "env": {"GLASSES_DATA_DIR": str(data_dir)}}}}
    data_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return str(path)


def instructions(data_dir: Path, persona: str) -> str:
    """The rules, the user's profile and the existing notes, in one file for Claude Code to read."""
    text = (HERE / "refresh.md").read_text(encoding="utf-8")
    if persona.strip():
        text += "\n\n# The user's profile\n\n" + persona
    existing = knowledge.digest(knowledge.folder(data_dir), max_chars=30000)
    text += "\n\n# The existing notes (they may be out of date)\n\n" + existing
    path = data_dir / "refresh-prompt.md"
    data_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


async def run_refresh(
    data_dir: Path,
    persona: str,
    project: str,
    add_dirs: list[str] | None = None,
    claude: str = "claude",
    model: str | None = "opus",
    effort: str | None = "medium",
    mcp_config: str | None = None,
    lane_factory: Callable[[LaneConfig, str], Lane] = Lane,
    timeout_s: float = 1800.0,
    say: Callable[[str], None] = print,
) -> RefreshResult:
    started = time.monotonic()
    notes = knowledge.folder(data_dir)
    notes.mkdir(parents=True, exist_ok=True)
    config = LaneConfig(
        cwd=str(notes), claude=claude, model=model, effort=effort, permission_mode="auto",
        add_dirs=[d for d in [project, *(add_dirs or [])] if d], system_prompt_file=instructions(data_dir, persona),
        mcp_config=mcp_config, deny_tools=list(NO_WRITING), chrome=False,
        settings_path=str(data_dir / "refresh-settings.json"),
    )
    lane = lane_factory(config, "refresh")
    result = RefreshResult(ok=False)
    answer: list[str] = []
    final = ""
    try:
        await lane.start()
        turn = await lane.ask(PROMPT, "refresh the notes")

        async def follow() -> None:
            nonlocal final
            async for event in turn.events():
                if isinstance(event, Text):
                    answer.append(event.text)
                elif isinstance(event, ToolStart):
                    result.tools += 1
                    if result.tools % 5 == 1:
                        say(f"  ...working ({result.tools} lookups so far)")
                elif isinstance(event, Permission):
                    result.refused += 1
                    await lane.answer(event, False, "This is an unattended read-only run, so nothing that changes "
                                                    "something is allowed. Skip it and carry on.")
                elif isinstance(event, ApiError):
                    result.problem = f"Claude Code said: {event.text[:200]}"
                elif isinstance(event, Done):
                    final = event.text or ""
                    if not event.ok and not result.problem:
                        result.problem = event.error or "Claude Code stopped before it finished"

        await asyncio.wait_for(follow(), timeout_s)
    except asyncio.TimeoutError:
        result.problem = f"it didn't finish within {int(timeout_s // 60)} minutes"
    except Exception as err:  # noqa: BLE001
        result.problem = f"couldn't run Claude Code: {err}"
    finally:
        try:
            await lane.close()
        except Exception:  # noqa: BLE001
            pass
    text = final if knowledge.FILE_BLOCK.search(final or "") else "".join(answer)
    files = {n: b for n, b in knowledge.parse_files(text).items() if n != PLACEHOLDER}
    result.written = knowledge.write_files(notes, files)
    summary = re.sub(r"=== FILE:.*?=== END FILE ===", "", text, flags=re.S).strip()
    result.summary = " ".join(summary.split())[:600]
    result.seconds = time.monotonic() - started
    result.ok = bool(result.written)
    if not result.ok and not result.problem:
        result.problem = "it didn't return any notes in the expected format"
    knowledge.record_run(notes, {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "ok": result.ok, "written": result.written, "tools": result.tools,
        "refused": result.refused, "seconds": round(result.seconds), "summary": result.summary, "problem": result.problem,
    })
    return result
