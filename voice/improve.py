"""`glasses improve`: a few minutes after each call (and once more at night) the assistant goes over its calls and
gets better by itself.

Claude Code reads what happened (what it heard and how sure it was, what was said, the errors, how long the user
waited) and then, following self.md:

- learns by itself: the names it kept mishearing (keyterms.txt), how the user wants things done (lessons.md), and
  settings within safe ranges (voice.env);
- may prepare one fix to its own code, which must pass the tests and is only applied when the user says yes on the
  next call ("apply the fix");
- writes a short report, and a sentence or two for the start of the next call.

Everything it changes in the settings is checked afterwards: a change it wasn't allowed to make is put back.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import envfile  # noqa: E402
import selfcode  # noqa: E402
from claude_lane import ApiError, Done, Lane, LaneConfig, Permission, Text, ToolStart  # noqa: E402
from logsummary import problem_lines  # noqa: E402

HERE = Path(__file__).resolve().parent
EVIDENCE_CHARS = 60000
MAX_DAYS = 7
LEARNED = ("lessons.md", "keyterms.txt")
NIGHTLY = "GLASSES_SELF_NIGHTLY"
# Nobody is there to approve anything, and changes go through `glasses improve save`, never git directly.
DENY_RULES = ["Bash(git push:*)", "Bash(git commit:*)", "Bash(git reset:*)", "Bash(git checkout:*)",
              "Bash(git rebase:*)", "Bash(git stash:*)"]


def glasses_command(python: str, root: Path = selfcode.ROOT) -> str:
    """How Claude Code runs the glasses commands: in its bash, on Windows too (forward slashes work everywhere)."""
    return f'"{Path(python).as_posix()}" "{(root / "glasses.py").as_posix()}"'


def yourself(root: Path, data_dir: Path, python: str) -> str:
    """The part of the work model's instructions that tells it it can look after itself, and where everything is."""
    proposal = selfcode.read_proposal(data_dir)
    waiting = ""
    if proposal:
        waiting = (f"\n- A fix from your review of the calls is waiting for the user's yes: {proposal['summary']} If they "
                   "agree (\"apply the fix\", \"yes, do it\"), run `glasses improve apply`, then "
                   "`glasses restart --when-free`, and tell them it works from the next call. If they say no, run "
                   "`glasses improve drop`.")
    return f"""## Yourself

You can look after yourself. When the user talks about you (you misheard, you're slow, your voice, the camera, how
you answer, "fix yourself", "improve yourself", "update yourself", "undo that"), or says "remember that...", first
read {(root / 'voice' / 'self.md').as_posix()} and follow it.

- Your code folder: {root.as_posix()}
- Your data folder: {data_dir.as_posix()}
- `glasses` below and in that file means: {glasses_command(python, root)}
- "Remember that..." or a preference about how you answer: one short line in {(data_dir / 'lessons.md').as_posix()}.
- A word you keep mishearing: its right spelling, on its own line, in {(data_dir / 'keyterms.txt').as_posix()}.{waiting}
"""


def lessons(data_dir: Path, max_chars: int = 5000) -> str:
    """What it has learned about the user, for the start of its instructions."""
    try:
        text = (data_dir / "lessons.md").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if not text:
        return ""
    if len(text) > max_chars:
        text = text[:max_chars].rsplit("\n", 1)[0]
    return "## What you have learned about this user (lessons.md)\n\n" + text


# ---- what happened since the last review --------------------------------------------


def last_review(data_dir: Path) -> dict[str, Any]:
    try:
        return json.loads((selfcode.self_dir(data_dir) / "last-review.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def since_last(data_dir: Path, now: float) -> float:
    at = float(last_review(data_dir).get("reviewed_until", 0) or 0)
    return max(at, now - MAX_DAYS * 86400) if at else now - 86400


def _days(since: float, now: float) -> list[str]:
    day, out = since, []
    while day <= now + 1:
        out.append(datetime.fromtimestamp(day).strftime("%Y-%m-%d"))
        day += 86400
    if datetime.fromtimestamp(now).strftime("%Y-%m-%d") not in out:
        out.append(datetime.fromtimestamp(now).strftime("%Y-%m-%d"))
    return out


def _when(text: str) -> float | None:
    try:
        return datetime.strptime(text[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return None


def call_logs(data_dir: Path, since: float, now: float) -> tuple[str, int]:
    """The calls since `since`, and how many there were."""
    parts, count = [], 0
    for day in _days(since, now):
        try:
            text = (data_dir / "calls" / f"{day}.md").read_text(encoding="utf-8")
        except OSError:
            continue
        for section in re.split(r"(?m)^(?=## Call at )", text):
            match = re.match(r"## Call at (\d\d:\d\d)", section)
            if not match:
                continue
            times = re.findall(r"(?m)^(\d\d:\d\d:\d\d)  ", section)
            ended = _when(f"{day} {times[-1] if times else match.group(1) + ':00'}")
            if ended is not None and ended < since:
                continue  # over before the last review
            count += 1
            parts.append(f"### {day}\n{section.strip()}")
    return "\n\n".join(parts), count


def heard(data_dir: Path, since: float, now: float) -> tuple[list[str], dict[str, int]]:
    """The sentences worth a look (not acted on as heard, or unsure), and counts of what was done."""
    lines: list[str] = []
    counts: dict[str, int] = {}
    for day in _days(since, now):
        try:
            records = (data_dir / "transcripts" / f"{day}.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for raw in records:
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            at = _when(str(record.get("at", "")))
            if record.get("kind") != "turn" or at is None or at < since:
                continue
            action = str(record.get("action", ""))
            counts[action] = counts.get(action, 0) + 1
            confidence = record.get("confidence")
            unsure = isinstance(confidence, (int, float)) and confidence < 0.8
            if action not in ("go", "confirmed") or unsure or record.get("doubtful_words"):
                doubtful = record.get("doubtful_words") or []
                lines.append(f"{str(record.get('at', ''))[5:16]}  {confidence if confidence is not None else '?'}  "
                             f"{action}: {record.get('text', '')}" + (f"  (unsure of: {', '.join(doubtful)})" if doubtful else ""))
    return lines, counts


TIMING = re.compile(r"timing, (you|agent): (.*)")


def voice_log(data_dir: Path, since: float) -> tuple[list[str], dict[str, list[float]]]:
    """The voice program's own log lines since `since` (timings folded into numbers), oldest first."""
    try:
        text = (data_dir / "voice.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], {}
    lines: list[str] = []
    timings: dict[str, list[float]] = {}
    keep = False
    for line in text.splitlines():
        at = _when(line)
        if at is not None:
            keep = at >= since
            if not keep:
                continue
            message = re.sub(r"^\S+ \S+ \[\d+\] ", "", line)
            match = TIMING.search(message)
            if match:
                for name, value in re.findall(r"([a-zA-Z ,]+?) (\d+\.\d+)s", match.group(2)):
                    timings.setdefault(f"{match.group(1)}: {name.strip(' ,')}", []).append(float(value))
                continue
            lines.append(f"{line[11:19]} {message[:300]}")
        elif keep and line.strip() and len(lines) < 2000:
            lines.append("    " + line.strip()[:200])  # a traceback under the line before it
    folded: list[str] = []
    for line in lines:
        if folded and folded[-1][9:] == line[9:]:
            continue
        folded.append(line)
    return folded, timings


def timing_summary(timings: dict[str, list[float]]) -> list[str]:
    out = []
    for name, values in sorted(timings.items()):
        values = sorted(values)
        middle = values[len(values) // 2]
        out.append(f"{name}: typically {middle:.1f}s, worst {values[-1]:.1f}s ({len(values)} turns)")
    return out


def console_problems(data_dir: Path, since: float) -> list[str]:
    try:
        text = (data_dir / "voice-console.log").read_text(encoding="utf-8", errors="replace")[-400000:]
    except OSError:
        return []
    kept = []
    for raw in text.splitlines():
        match = re.search(r'"timestamp":\s*"([^"]+)"', raw)
        at = _when(match.group(1)) if match else None
        if at is None or at >= since - 86400:  # console times are UTC; keep a day either side rather than miss some
            kept.append(raw)
    return problem_lines("\n".join(kept), limit=60)


def evidence(data_dir: Path, since: float, now: float, max_chars: int = EVIDENCE_CHARS) -> tuple[str, int]:
    """Everything the review should look at, in one file, and how many calls there were."""
    calls, count = call_logs(data_dir, since, now)
    unsure, counts = heard(data_dir, since, now)
    log_lines, timings = voice_log(data_dir, since)
    problems = console_problems(data_dir, since)
    learned = {}
    for name in LEARNED:
        try:
            learned[name] = (data_dir / name).read_text(encoding="utf-8").strip()
        except OSError:
            learned[name] = ""
    history = selfcode.read_history(data_dir, 10)
    sections = [
        f"# Evidence for the review of your calls\n\nFrom {datetime.fromtimestamp(since):%Y-%m-%d %H:%M} to "
        f"{datetime.fromtimestamp(now):%Y-%m-%d %H:%M}: {count} call(s).",
        "## What was done with what the user said\n\n" + (", ".join(f"{k}: {v}" for k, v in sorted(counts.items()))
                                                          or "nothing was heard"),
        "## Sentences heard unsure or not acted on as heard\n\nTime, confidence (1.0 is certain), what was done, what "
        "was heard.\n\n" + ("\n".join(unsure[-150:]) or "none"),
        "## How long the user waited\n\n" + ("\n".join(timing_summary(timings)) or "no timings recorded"),
        "## Warnings and errors (console)\n\n" + ("\n".join(problems) or "none"),
        "## The voice program's log\n\n" + ("\n".join(log_lines[-400:]) or "empty"),
        "## Already learned\n\n" + "\n\n".join(f"### {k}\n{v or '(empty)'}" for k, v in learned.items()),
        "## Your recent changes to yourself\n\n" + ("\n".join(f"{h.get('at', '')[:16]} {h.get('kind')}: "
                                                              f"{h.get('summary', '')}" for h in history) or "none"),
    ]
    head = "\n\n".join(sections)
    budget = max(4000, max_chars - len(head) - 200)
    if len(calls) > budget:
        calls = "(earlier calls cut for length)\n" + calls[-budget:]
    return head + "\n\n## The calls\n\n" + (calls or "none") + "\n", count


# ---- the review -------------------------------------------------------------------


@dataclass
class ReviewResult:
    ok: bool
    skipped: str = ""
    say: str = ""
    fix: str = ""
    report: str = ""
    learned: list[str] = field(default_factory=list)
    put_back: list[str] = field(default_factory=list)
    proposal: dict[str, Any] | None = None
    rejected: str = ""
    problem: str = ""
    tools: int = 0
    seconds: float = 0.0


PROMPT = ("This is the review of your calls. Read the evidence in {evidence} and follow \"The review of your calls\" "
          "in {self_md}. Nobody is listening and nobody can approve anything.")


def instructions(data_dir: Path, root: Path, python: str, persona: str) -> str:
    text = (HERE / "self.md").read_text(encoding="utf-8") + "\n\n" + yourself(root, data_dir, python)
    if persona.strip():
        text += "\n\n# The user's profile (for the names and words they use)\n\n" + persona
    path = selfcode.self_dir(data_dir) / "review-prompt.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def parse_ending(text: str) -> tuple[str, str]:
    """(what to say on the next call, the fix prepared) from the SAY: and FIX: lines."""
    say = re.findall(r"(?m)^\W*SAY:\s*(.+)$", text)
    fix = re.findall(r"(?m)^\W*FIX:\s*(.+)$", text)
    spoken = say[-1].strip() if say else ""
    fixed = fix[-1].strip() if fix else ""
    if spoken.lower().rstrip(".") in ("nothing", "none", ""):
        spoken = ""
    if fixed.lower().rstrip(".") in ("none", "nothing", "no", ""):
        fixed = ""
    return spoken, fixed


def _snapshot(data_dir: Path) -> dict[str, str]:
    out = {}
    for name in LEARNED:
        try:
            out[name] = (data_dir / name).read_text(encoding="utf-8")
        except OSError:
            out[name] = ""
    return out


async def run_review(
    data_dir: Path,
    persona: str,
    python: str,
    root: Path = selfcode.ROOT,
    claude: str = "claude",
    model: str | None = "opus",
    effort: str | None = "high",
    git: selfcode.Git | None = None,
    lane_factory: Callable[[LaneConfig, str], Lane] = Lane,
    check: Callable[..., selfcode.Check] = selfcode.check_change,
    timeout_s: float = 2700.0,
    say: Callable[[str], None] = print,
    now: float | None = None,
    force: bool = False,
) -> ReviewResult:
    started = time.monotonic()
    now = time.time() if now is None else now
    since = since_last(data_dir, now)
    text, calls = evidence(data_dir, since, now)
    if calls == 0 and not force:
        _record(data_dir, now, {"ok": True, "skipped": "no calls since the last review"})
        return ReviewResult(ok=True, skipped="no calls since the last review")
    folder = selfcode.self_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    evidence_file = folder / "evidence.md"
    evidence_file.write_text(text, encoding="utf-8")

    git = git or selfcode.Git(root)
    has_git = git.available()
    base = git.head() if has_git else ""
    if has_git:
        git.stash(f"glasses: unsaved changes before the review, {selfcode.stamp(now)}")
    env_file = data_dir / "voice.env"
    settings_before = envfile.read(env_file)
    learned_before = _snapshot(data_dir)

    config = LaneConfig(
        cwd=str(root), claude=claude, model=model, effort=effort, permission_mode="auto", add_dirs=[str(data_dir)],
        system_prompt_file=instructions(data_dir, root, python, persona), deny_rules=list(DENY_RULES), chrome=False,
        settings_path=str(data_dir / "improve-settings.json"), env={NIGHTLY: "1"},
    )
    result = ResultBox()
    lane = lane_factory(config, "review")
    try:
        await lane.start()
        turn = await lane.ask(PROMPT.format(evidence=evidence_file.as_posix(),
                                            self_md=(root / "voice" / "self.md").as_posix()), "review of the calls")

        async def follow() -> None:
            async for event in turn.events():
                if isinstance(event, Text):
                    result.answer.append(event.text)
                elif isinstance(event, ToolStart):
                    result.tools += 1
                    if result.tools % 10 == 1:
                        say(f"  ...working ({result.tools} steps so far)")
                elif isinstance(event, Permission):
                    await lane.answer(event, False, "This is the unattended review of your calls, so nothing that "
                                                    "needs approval is allowed. Skip it and carry on.")
                elif isinstance(event, ApiError):
                    result.problem = f"Claude Code said: {event.text[:200]}"
                elif isinstance(event, Done):
                    result.final = event.text or ""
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

    answer = result.final or "".join(result.answer)
    spoken, fix = parse_ending(answer)
    out = ReviewResult(ok=not result.problem, say=spoken, fix=fix, problem=result.problem, tools=result.tools)
    out.report = selfcode_redact(answer.strip())

    # Settings: anything it wasn't allowed to change goes back.
    back = selfcode.guard_settings(settings_before, envfile.read(env_file))
    for name, value in back.items():
        if value is None:
            envfile.unset(env_file, name)
        else:
            envfile.set_value(env_file, name, value)
    out.put_back = sorted(back)
    settings_after = envfile.read(env_file)
    out.learned = [n for n in LEARNED if _snapshot(data_dir)[n] != learned_before[n]]
    out.learned += [f"setting {n}" for n in sorted(set(settings_before) | set(settings_after))
                    if settings_before.get(n) != settings_after.get(n)]

    # Code: a tested change waits for the user's yes; anything else goes back (kept aside on a branch).
    if has_git and (git.head() != base or git.dirty()):
        blocked = selfcode.protected_touched(git, base)
        verdict = None if blocked else check(git, python, base, data_dir)
        if blocked or not verdict.ok:
            out.rejected = (f"it changed {', '.join(blocked)}, which it may not" if blocked
                            else f"its code change failed the tests: {verdict.problem}")
            if git.dirty():
                git.commit_all("self (rejected): change from the review")
            git.branch(f"self-rejected-{selfcode.stamp(now)}", "HEAD")
            git.reset_hard(base)
        else:
            out.proposal = selfcode.hold_as_proposal(git, data_dir, base, fix or "a fix from the review of the calls")

    out.seconds = time.monotonic() - started
    _finish(data_dir, now, out)
    return out


@dataclass
class ResultBox:
    answer: list[str] = field(default_factory=list)
    final: str = ""
    problem: str = ""
    tools: int = 0


def selfcode_redact(text: str) -> str:
    try:
        from sessions import redact
    except ImportError:
        return text
    return redact(text)


def _record(data_dir: Path, now: float, extra: dict[str, Any], until: float | None = -1.0) -> None:
    path = selfcode.self_dir(data_dir) / "last-review.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    reviewed = now if until == -1.0 else until
    path.write_text(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)),
                                "reviewed_until": reviewed, **extra}, indent=2), encoding="utf-8")


def _finish(data_dir: Path, now: float, out: ReviewResult) -> None:
    """The report to read, the news for the next call, the history."""
    folder = selfcode.self_dir(data_dir) / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"# Review of the calls, {datetime.fromtimestamp(now):%Y-%m-%d %H:%M}", ""]
    if out.problem:
        lines.append(f"Problem: {out.problem}")
    if out.learned:
        lines.append("Learned or changed by itself: " + ", ".join(out.learned))
    if out.put_back:
        lines.append("Put back (it wasn't allowed to change them): " + ", ".join(out.put_back))
    if out.proposal:
        lines.append(f"Fix waiting for your yes: {out.proposal['summary']}")
    if out.rejected:
        lines.append(f"Fix thrown away: {out.rejected}")
    lines += ["", out.report or "(no report)"]
    (folder / f"{datetime.fromtimestamp(now):%Y-%m-%d}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    spoken = out.say
    if out.proposal:
        spoken = (spoken + " " if spoken else "") + (f"I also prepared a fix: {out.proposal['summary'].rstrip('.')}. "
                                                     "Say \"apply the fix\" if you want it.")
    if spoken:
        selfcode.add_news(data_dir, "I went over our last call. " + spoken
                          if not spoken.lower().startswith(("i went over", "overnight", "last night")) else spoken)
    if out.learned or out.put_back:
        selfcode.add_history(data_dir, "learned", ", ".join(out.learned + [f"put back {n}" for n in out.put_back]))
        selfcode.request_restart(data_dir, "the review changed what it knows")
    # A review that failed leaves its calls for the next one.
    until = now if out.ok else float(last_review(data_dir).get("reviewed_until", 0) or 0) or None
    _record(data_dir, now, {"ok": out.ok, "problem": out.problem, "learned": out.learned, "put_back": out.put_back,
                            "proposal": (out.proposal or {}).get("summary", ""), "rejected": out.rejected,
                            "tools": out.tools, "seconds": round(out.seconds)}, until=until)
