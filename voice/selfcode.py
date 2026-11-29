"""The glasses looking after themselves: changing their own program safely, updating, restarting between calls.

Every change to the voice program's own code goes through here, whoever makes it (the assistant fixing itself on a
call, the nightly review, or an update from GitHub):

- it must pass the program's own tests: no test that passed before may fail after (a few may already fail on a PC);
- it is committed to this PC's copy only and never pushed anywhere (the GitHub copy is public);
- it is written in a history, so "undo your last change" puts things back;
- it takes effect at a restart, which waits until no call is going on;
- if the voice program then won't start, the change is undone by itself.

Settings (voice.env) and what it has learned (lessons.md, keyterms.txt) live in the data folder, outside the code, so
an update never collides with them.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
REPO_URL = "https://github.com/raphaelshahrabani-alt/vision-claw"
OLD_REPO_URLS = ("https://github.com/raphaelshahrabani-alt/claude-glasses-bridge",)
BRANCH = "main"
UPSTREAM = f"origin/{BRANCH}"
# Commits made on this PC say who made them, without needing git to be set up with a name.
WHO = ["-c", "user.name=Glasses (self)", "-c", "user.email=glasses@localhost"]
CALL_STALE_S = 3 * 3600  # a call marker older than this was left by a crash
TESTS_TIMEOUT_S = 900
MARK = "@@TESTS@@"


# On Windows, a program started from a background job with no window would open one (git, the tests).
HIDDEN: dict[str, Any] = {"creationflags": 0x08000000} if os.name == "nt" else {}  # CREATE_NO_WINDOW


def stamp(now: float | None = None) -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now))


def self_dir(data_dir: Path) -> Path:
    return data_dir / "self"


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# ---- git ---------------------------------------------------------------------


@dataclass
class Git:
    """The few git commands the glasses need, on their own copy of the program."""

    root: Path = ROOT
    run: Callable[..., Any] = subprocess.run

    def __call__(self, *args: str, timeout: float = 120) -> subprocess.CompletedProcess:
        command = ["git", "-C", str(self.root), *WHO, *args]
        try:
            return self.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                            **HIDDEN)
        except (OSError, subprocess.TimeoutExpired) as err:
            return subprocess.CompletedProcess(command, 1, "", str(err))

    def ok(self, *args: str, timeout: float = 120) -> bool:
        return self(*args, timeout=timeout).returncode == 0

    def out(self, *args: str) -> str:
        done = self(*args)
        return done.stdout.strip() if done.returncode == 0 else ""

    def available(self) -> bool:
        return self.out("rev-parse", "--is-inside-work-tree") == "true"

    def head(self) -> str:
        return self.out("rev-parse", "HEAD")

    def dirty(self) -> list[str]:
        """Files changed and not committed (new files too, but not ignored ones)."""
        done = self("status", "--porcelain")
        return [line[3:] for line in done.stdout.splitlines() if line.strip()] if done.returncode == 0 else []

    def commit_all(self, message: str) -> str:
        """Commits every change; returns the new commit, or "" if there was nothing to commit or it failed."""
        if not self.ok("add", "-A"):
            return ""
        if not self.ok("commit", "--no-verify", "-q", "-m", message):
            return ""
        return self.head()

    def stash(self, message: str) -> bool:
        if not self.dirty():
            return False
        return self.ok("stash", "push", "--include-untracked", "-m", message)

    def branch(self, name: str, ref: str = "HEAD") -> bool:
        return self.ok("branch", "-f", name, ref)

    def reset_hard(self, ref: str) -> bool:
        return self.ok("reset", "--hard", "-q", ref)

    def is_ancestor(self, older: str, newer: str) -> bool:
        return self.ok("merge-base", "--is-ancestor", older, newer)

    def changed(self, older: str, newer: str = "HEAD") -> list[str]:
        return self.out("diff", "--name-only", older, newer).splitlines()

    def subjects(self, older: str, newer: str = "HEAD") -> list[str]:
        return self.out("log", "--format=%s", f"{older}..{newer}").splitlines()


def same_repo(a: str, b: str) -> bool:
    def norm(url: str) -> str:
        url = url.strip().lower().rstrip("/")
        return url[:-4] if url.endswith(".git") else url

    return norm(a) == norm(b)


# ---- the tests: nothing that worked may break ----------------------------------


@dataclass
class TestRun:
    ran: int
    failed: dict[str, str] = field(default_factory=dict)
    stopped_at: str = ""  # the test that was running when the run died (a crash or a hang), if it didn't finish
    detail: str = ""  # why it didn't finish, in a line
    started: list[str] = field(default_factory=list)  # for a run that died: the tests that had started
    listed: list[str] = field(default_factory=list)  # for a run that died: every test there was


RUN = "@@RUN@@"
FAILED = "@@FAILED@@"
LISTED = "@@LISTED@@"


def run_tests(python: str, tests: Path, data_dir: Path | None = None, run: Callable[..., Any] = subprocess.run,
              timeout: float = TESTS_TIMEOUT_S, save_to: Path | None = None, only: list[str] | None = None
              ) -> TestRun | None:
    """Runs the tests in a folder. None if they couldn't be started at all; a TestRun with stopped_at if they died
    part way (with what failed until then). save_to keeps everything they printed, for a closer look."""
    scratch = Path(tempfile.mkdtemp(prefix="glasses-tests-"))
    env = dict(os.environ)
    env["GLASSES_DATA_DIR"] = str(scratch)  # the tests must never touch the real settings, notes or logs
    env["PYTHONUTF8"] = "1"
    # Compiled files go to a fresh folder for each run: a file changed within the same second, to the same size, would
    # otherwise be read from its old compiled copy, and the tests would check the old code.
    env["PYTHONPYCACHEPREFIX"] = str(scratch / "pycache")
    try:
        done = run([python, "-X", "faulthandler", str(Path(__file__).resolve().parent / "testids.py"), str(tests),
                    *(["--only", *only] if only else [])],
                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env,
                   cwd=str(tests.parent), stdin=subprocess.DEVNULL, **HIDDEN)
    except subprocess.TimeoutExpired as err:
        out = err.stdout.decode("utf-8", "replace") if isinstance(err.stdout, bytes) else (err.stdout or "")
        errs = err.stderr.decode("utf-8", "replace") if isinstance(err.stderr, bytes) else (err.stderr or "")
        done = subprocess.CompletedProcess([], -1, out, errs + f"\n(stopped after {int(timeout)} seconds)")
    except OSError as err:
        if save_to is not None:
            _save(save_to, f"couldn't start the tests: {err}\n")
        return None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    stdout, stderr = done.stdout or "", done.stderr or ""
    if save_to is not None:
        _save(save_to, f"exit code {done.returncode}\n--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}\n")
    for line in reversed(stdout.splitlines()):
        if line.startswith(MARK):
            try:
                data = json.loads(line[len(MARK):])
            except ValueError:
                break
            return TestRun(int(data.get("ran", 0)), dict(data.get("failed", {})))
    # It died part way: what failed until then, and where it was.
    started = [line[len(RUN):].strip() for line in stderr.splitlines() if line.startswith(RUN)]
    failed = {}
    for line in stdout.splitlines():
        if line.startswith(FAILED):
            name, _, why = line[len(FAILED):].partition("\t")
            failed[name.strip()] = why.strip()
    if not started:
        return None
    listed: list[str] = []
    for line in stdout.splitlines():
        if line.startswith(LISTED):
            try:
                listed = [str(name) for name in json.loads(line[len(LISTED):])]
            except ValueError:
                pass
    return TestRun(len(started), failed, stopped_at=started[-1], detail=why_it_stopped(stderr, done.returncode),
                   started=started, listed=listed)


def why_it_stopped(stderr: str, code: int) -> str:
    """One line on why a test run died: a hang or a crash (with the innermost place, from faulthandler), or else the
    last thing it printed."""
    lines = [l.strip() for l in stderr.splitlines() if l.strip() and not l.startswith(RUN)]
    where = next((l for l in lines if l.startswith("File ")), "")
    if any(l.startswith("Timeout (") for l in lines):
        return ("it hung" + (f": {where}" if where else ""))[:240]
    crash = next((l for l in lines if l.startswith(("Fatal Python error", "Windows fatal exception"))), "")
    if crash:
        return (crash + (f"; {where}" if where else ""))[:240]
    return lines[-1][:200] if lines else f"it stopped with exit code {code}"


def _save(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError:
        pass


@dataclass
class Check:
    ok: bool
    problem: str = ""
    new_failures: dict[str, str] = field(default_factory=dict)
    ran: int = 0


def loads(python: str, root: Path, run: Callable[..., Any] = subprocess.run) -> str | None:
    """The simplest check, for a PC where the tests can't run at all: every file compiles, and the main parts load.
    None if fine, else what went wrong."""
    script = ("import sys, compileall; sys.path.insert(0, sys.argv[1]); "
              "ok = compileall.compile_dir(sys.argv[1], quiet=1, maxlevels=0); "
              "import brain, hearing, vision, speech, noise, claude_lane, launcher, glasses_cli, improve, selfcode; "
              "sys.exit(0 if ok else 3)")
    try:
        done = run([python, "-c", script, str(root / "voice")], capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=300, stdin=subprocess.DEVNULL, **HIDDEN)
    except (OSError, subprocess.TimeoutExpired) as err:
        return str(err)
    if done.returncode == 0:
        return None
    lines = (done.stderr or done.stdout or "").strip().splitlines()
    return lines[-1][:200] if lines else f"exit code {done.returncode}"


def check_change(git: Git, python: str, base: str, data_dir: Path, run: Callable[..., Any] = subprocess.run) -> Check:
    """Do the program's tests pass as well now (the files as they are) as they did at `base`? Both are run at
    once: `base` in a temporary copy, so the files being worked on are never touched."""
    cache_path = self_dir(data_dir) / "tests-at.json"
    cache = _read_json(cache_path, {})
    folder = self_dir(data_dir)

    def at_base() -> TestRun | None:
        if base in cache:
            entry = cache[base]
            return TestRun(int(entry.get("ran", 0)), dict(entry.get("failed", {})), entry.get("stopped_at", ""),
                           started=list(entry.get("started", [])), listed=list(entry.get("listed", [])))
        copy = Path(tempfile.mkdtemp(prefix="glasses-base-")) / "copy"
        try:
            if not git.ok("worktree", "add", "--detach", "-f", str(copy), base, timeout=300):
                return None
            return run_tests(python, copy / "voice" / "tests", run=run, save_to=folder / "tests-output-before.txt")
        finally:
            git("worktree", "remove", "--force", str(copy))
            shutil.rmtree(copy.parent, ignore_errors=True)
            git("worktree", "prune")

    def now() -> TestRun | None:
        return run_tests(python, git.root / "voice" / "tests", run=run, save_to=folder / "tests-output.txt")

    with ThreadPoolExecutor(max_workers=2) as pool:
        before_job, after_job = pool.submit(at_base), pool.submit(now)
        before, after = before_job.result(), after_job.result()
    if before is not None and base not in cache:
        entry: dict[str, Any] = {"ran": before.ran, "failed": before.failed, "stopped_at": before.stopped_at}
        if before.stopped_at:
            entry.update(started=before.started, listed=before.listed)
        cache = {base: entry, **dict(list(cache.items())[:20])}
        _write_json(cache_path, cache)
    if after is None and before is None:
        # The tests can't run on this PC at all, before or after: don't block every change for that. Check at least
        # that everything loads (and a change that then stops the voice starting is still undone by itself).
        problem = loads(python, git.root, run=run)
        if problem:
            return Check(False, f"the program doesn't load: {problem}")
        return Check(True, problem="the tests can't run on this PC, so I only checked that the program loads")
    if after is None:
        return Check(False, "the tests couldn't run at all, so something basic is broken (a typo, a missing import)")
    if after.stopped_at and not (before and before.stopped_at == after.stopped_at):
        return Check(False, f"the tests stopped part way, at {after.stopped_at} ({after.detail})",
                     {after.stopped_at: after.detail}, after.ran)
    if after.ran == 0:
        return Check(False, "no tests were found")
    new = {name: why for name, why in after.failed.items() if name not in (before.failed if before else {})}
    if before is not None and before.stopped_at:
        # The old version's tests died part way (at a test that kills or hangs on this PC), so tests after that one
        # never ran there: their failing now says nothing about this change. A test that is new does count.
        passed_before = set(before.started) - {before.stopped_at}
        existed = set(before.listed)
        new = {name: why for name, why in new.items() if name in passed_before or (existed and name not in existed)}
    if new and len(new) <= 20:
        # A test can fail once for reasons of timing on a busy PC. Try the new failures again, on their own: only
        # those that fail again count.
        again = run_tests(python, git.root / "voice" / "tests", run=run, only=sorted(new))
        if again is not None and not again.stopped_at and again.ran >= len(new):
            new = {name: why for name, why in new.items() if name in again.failed}
    if new:
        return Check(False, f"{len(new)} test(s) that passed before now fail", new, after.ran)
    return Check(True, ran=after.ran)


def describe_failures(failures: dict[str, str], limit: int = 8) -> list[str]:
    lines = [f"  {name}: {why}" for name, why in list(failures.items())[:limit]]
    if len(failures) > limit:
        lines.append(f"  ...and {len(failures) - limit} more")
    return lines


# ---- history, news for the next call, the commit that last started fine -------------


def add_history(data_dir: Path, kind: str, summary: str, before: str = "", after: str = "", **extra: Any) -> None:
    record = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, "summary": summary, "before": before,
              "after": after, **extra}
    path = self_dir(data_dir) / "history.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_history(data_dir: Path, count: int = 20) -> list[dict[str, Any]]:
    try:
        lines = (self_dir(data_dir) / "history.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-count:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def add_news(data_dir: Path, text: str) -> None:
    """Something to tell the user at the start of the next call."""
    path = self_dir(data_dir) / "news.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"text": text, "at": time.time()}, ensure_ascii=False) + "\n")


def take_news(data_dir: Path, max_age_s: float = 7 * 86400, now: float | None = None) -> list[str]:
    """The news for this call; reading it clears it. Old news is dropped."""
    path = self_dir(data_dir) / "news.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        path.unlink()
    except OSError:
        return []
    now = time.time() if now is None else now
    out = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get("text") and now - float(item.get("at", 0)) < max_age_s:
            out.append(str(item["text"]))
    return out


def record_good(git: Git, data_dir: Path) -> None:
    """The voice program started with this code: remember it, to go back to if a later change stops it starting."""
    head = git.head()
    if head:
        _write_json(data_dir / "run" / "good.json", {"commit": head, "at": time.time()})
    rollback = data_dir / "run" / "rollback.json"
    if head and _read_json(rollback, {}).get("from") != head:
        rollback.unlink(missing_ok=True)


def good_commit(data_dir: Path) -> str:
    return str(_read_json(data_dir / "run" / "good.json", {}).get("commit", ""))


def roll_back_after_failed_start(git: Git, data_dir: Path) -> str | None:
    """The voice program didn't start. If its code changed since it last started fine, go back to that version
    (keeping the change on a branch). Returns what was done, or None if this wasn't a case for it."""
    good = good_commit(data_dir)
    head = git.head()
    if not good or not head or head == good or not git.available():
        return None
    marker = data_dir / "run" / "rollback.json"
    if _read_json(marker, {}).get("from") == head:
        return None  # already tried for this version
    git.stash(f"glasses: unsaved changes when the voice wouldn't start, {stamp()}")
    git.branch(f"self-failed-start-{stamp()}", head)
    if not git.reset_hard(good):
        return None
    _write_json(marker, {"from": head, "to": good, "at": time.time()})
    add_history(data_dir, "rollback", "the voice program wouldn't start after a change, so it went back to the "
                "version that last started", before=head, after=good)
    add_news(data_dir, "Heads up: after my last change I wouldn't start, so I went back to the version before it.")
    return "the voice program wouldn't start after the last change to its code, so I went back to the version that worked"


def put_back_after_rollback(git: Git, data_dir: Path) -> str | None:
    """Going back didn't help either: the change wasn't the cause (no internet, LiveKit down), so put it back."""
    marker = data_dir / "run" / "rollback.json"
    tried = _read_json(marker, {})
    if not tried or tried.get("restored") or git.head() != tried.get("to"):
        return None
    if not git.reset_hard(str(tried["from"])):
        return None
    tried["restored"] = True
    _write_json(marker, tried)
    add_history(data_dir, "rollback undone", "going back didn't help, so the change wasn't the cause; put it back",
                before=str(tried.get("to")), after=str(tried["from"]))
    take_news(data_dir)
    return "the older version didn't start either, so the change wasn't the cause; I put it back"


# ---- calls and restarts ----------------------------------------------------------


def calls_dir(data_dir: Path) -> Path:
    return data_dir / "run" / "calls"


def mark_call(data_dir: Path, pid: int | None = None) -> Path:
    """A call began: while this file exists, restarts wait. Returns it; delete it when the call is over."""
    path = calls_dir(data_dir) / f"{uuid.uuid4().hex[:12]}.json"
    _write_json(path, {"pid": pid or os.getpid(), "at": time.time()})
    return path


def call_active(data_dir: Path, alive: Callable[[int], bool] | None = None, now: float | None = None) -> bool:
    if alive is None:
        from launcher import pid_alive as alive  # noqa: F811
    now = time.time() if now is None else now
    try:
        markers = list(calls_dir(data_dir).glob("*.json"))
    except OSError:
        return False
    for path in markers:
        info = _read_json(path, {})
        if now - float(info.get("at", 0)) < CALL_STALE_S and alive(int(info.get("pid", 0))):
            return True
        path.unlink(missing_ok=True)  # left behind by a crash
    return False


def request_restart(data_dir: Path, reason: str = "") -> None:
    _write_json(data_dir / "run" / "restart.json", {"at": time.time(), "reason": reason})


def restart_pending(data_dir: Path) -> bool:
    return (data_dir / "run" / "restart.json").exists()


def clear_restart(data_dir: Path) -> None:
    (data_dir / "run" / "restart.json").unlink(missing_ok=True)


# ---- saving, holding, applying and undoing a change to the code -------------------


# The parts that keep changes safe (the tests check, going back, this file). The assistant may not change them itself;
# they only change through an update from GitHub.
PROTECTED = ("voice/selfcode.py", "voice/testids.py", "voice/improve.py", "voice/self.md", "voice/launcher.py",
             "voice/glasses_cli.py", "glasses.py", "glasses.cmd")


def touched(git: Git, base: str) -> list[str]:
    """Every file changed since `base`, committed or not."""
    names = git.changed(base, "HEAD") + [d.split(" -> ")[-1].strip('"') for d in git.dirty()]
    return sorted({n.replace("\\", "/") for n in names if n})


def protected_touched(git: Git, base: str) -> list[str]:
    return [n for n in touched(git, base) if n in PROTECTED]


def base_of_change(git: Git, data_dir: Path) -> str:
    """Where a change starts from: the version running now (if the change was already committed on top of it), else
    the last commit."""
    good, head = good_commit(data_dir), git.head()
    if good and good != head and git.is_ancestor(good, head):
        return good
    return head


def save_change(git: Git, python: str, data_dir: Path, message: str, say: Callable[[str], None] = print,
                run: Callable[..., Any] = subprocess.run, held: bool = False) -> int:
    """`glasses improve save "what changed"`: test the change to the code, keep it, and restart between calls.
    held: the nightly review's change, which is only committed here and waits for the user's yes."""
    if not git.available():
        say("This copy of the program wasn't downloaded with git, so changes to it can't be kept safely.")
        return 1
    message = " ".join(message.split()) or "a change to the voice program"
    base = base_of_change(git, data_dir)
    if git.head() == base and not git.dirty():
        say("Nothing has changed in the program, so there's nothing to save.")
        return 1
    blocked = protected_touched(git, base)
    if blocked:
        say(f"✗ Not saved: {', '.join(blocked)} keep changes to you safe, so you can't change them yourself. Throw "
            "the change away with: improve discard. Then tell the user what you would change there.")
        return 1
    say("Running the program's tests on the change (this takes a minute or two)...")
    check = check_change(git, python, base, data_dir, run=run)
    if not check.ok:
        say(f"✗ Not saved: {check.problem}.")
        for line in describe_failures(check.new_failures):
            say(line)
        say("Fix it and run this again, or throw the change away with: improve discard")
        return 1
    if git.dirty() and not git.commit_all(f"self: {message}"):
        say("✗ The tests passed, but git wouldn't save the change.")
        return 1
    if check.problem:
        say(f"({check.problem}.)")
    if held:
        say(f"✓ Saved and tested ({check.ran} tests): {message}. It waits for the user's yes; it isn't in use yet.")
        return 0
    head = git.head()
    add_history(data_dir, "code", message, before=base, after=head, files=git.changed(base, head))
    request_restart(data_dir, message)
    say(f"✓ Saved and tested ({check.ran} tests): {message}.")
    say("It takes effect when the voice program restarts, which happens by itself within five minutes of no call "
        "going on. If it then won't start, it goes back to the version before by itself.")
    return 0


def discard_change(git: Git, data_dir: Path, say: Callable[[str], None] = print) -> int:
    """`glasses improve discard`: throw away a change that wasn't saved (kept aside, in case)."""
    base = base_of_change(git, data_dir)
    stashed = git.stash(f"glasses: thrown away {stamp()}")
    moved = git.head() != base
    if moved:
        git.branch(f"self-discarded-{stamp()}", "HEAD")
        git.reset_hard(base)
    say("Thrown away; the program is as it was." if stashed or moved else "There was no unsaved change.")
    return 0


def proposal_path(data_dir: Path) -> Path:
    return self_dir(data_dir) / "proposal.json"


def read_proposal(data_dir: Path) -> dict[str, Any] | None:
    proposal = _read_json(proposal_path(data_dir), None)
    return proposal if isinstance(proposal, dict) and proposal.get("commit") else None


def hold_as_proposal(git: Git, data_dir: Path, base: str, summary: str) -> dict[str, Any] | None:
    """Move a tested change aside, to be applied only after the user says yes: the program goes back to `base`."""
    if git.dirty():
        git.commit_all(f"self (proposed): {summary}")
    head = git.head()
    if not head or head == base:
        return None
    name = f"self-proposal-{stamp()}"
    git.branch(name, head)
    git.reset_hard(base)
    proposal = {"commit": head, "base": base, "branch": name, "summary": summary,
                "files": git.changed(base, head), "at": time.time()}
    _write_json(proposal_path(data_dir), proposal)
    return proposal


def apply_proposal(git: Git, python: str, data_dir: Path, say: Callable[[str], None] = print,
                   run: Callable[..., Any] = subprocess.run) -> int:
    """`glasses improve apply`: the user said yes to the fix the nightly review prepared."""
    proposal = read_proposal(data_dir)
    if proposal is None:
        say("There's no prepared fix waiting.")
        return 1
    git.stash(f"glasses: unsaved changes before applying a fix, {stamp()}")
    before = git.head()
    if before == proposal["base"]:
        applied = git.ok("merge", "--ff-only", "-q", proposal["commit"])
    else:
        applied = git.ok("cherry-pick", f"{proposal['base']}..{proposal['commit']}")
        if not applied:
            git("cherry-pick", "--abort")
    if not applied:
        git.reset_hard(before)
        proposal_path(data_dir).unlink(missing_ok=True)
        say("✗ The prepared fix no longer fits the program (it changed since), so I dropped it. The next nightly "
            "review will look at the problem again.")
        return 1
    say("Running the program's tests on the fix...")
    check = check_change(git, python, before, data_dir, run=run)
    if not check.ok:
        git.reset_hard(before)
        say(f"✗ Not applied: {check.problem}. The program is unchanged.")
        for line in describe_failures(check.new_failures):
            say(line)
        return 1
    proposal_path(data_dir).unlink(missing_ok=True)
    add_history(data_dir, "code", proposal["summary"], before=before, after=git.head(), files=proposal.get("files", []),
                source="nightly review, approved")
    request_restart(data_dir, proposal["summary"])
    say(f"✓ Applied: {proposal['summary']}. It takes effect at the next restart, which happens by itself once no "
        "call is going on.")
    return 0


def drop_proposal(data_dir: Path, say: Callable[[str], None] = print) -> int:
    proposal = read_proposal(data_dir)
    proposal_path(data_dir).unlink(missing_ok=True)
    say("Dropped the prepared fix." if proposal else "There's no prepared fix waiting.")
    return 0


UNDOABLE = ("code", "update")


def undo_last(git: Git, data_dir: Path, say: Callable[[str], None] = print) -> int:
    """`glasses improve undo`: back to how the program was before its last change (kept aside, in case)."""
    history = read_history(data_dir, 200)
    undone = {h.get("after") for h in history if h.get("kind") == "undo"}
    last = next((h for h in reversed(history) if h.get("kind") in UNDOABLE and h.get("before")
                 and h.get("after") not in undone), None)
    if last is None:
        say("There's no change of mine to undo.")
        return 1
    head = git.head()
    git.stash(f"glasses: unsaved changes before an undo, {stamp()}")
    git.branch(f"self-undone-{stamp()}", head)
    if not git.reset_hard(last["before"]):
        say("✗ git wouldn't go back to the earlier version.")
        return 1
    add_history(data_dir, "undo", f"undid: {last.get('summary', '')}", before=head, after=last["after"])
    request_restart(data_dir, "undo")
    say(f"✓ Undone: {last.get('summary', 'the last change')}. It takes effect at the next restart, once no call is "
        "going on.")
    return 0


# ---- updating from GitHub ------------------------------------------------------------


def update_waiting(git: Git, data_dir: Path) -> bool:
    """Is there a newer version on GitHub than this copy has (one that didn't already fail its tests here)? A quick
    look that downloads nothing."""
    listed = git("ls-remote", "origin", f"refs/heads/{BRANCH}", timeout=30)
    newest = listed.stdout.split()[0] if listed.returncode == 0 and listed.stdout.strip() else ""
    if not newest:
        return False  # offline, or GitHub didn't answer: next time
    if newest == _read_json(self_dir(data_dir) / "update.json", {}).get("failed"):
        return False
    return not git.is_ancestor(newest, "HEAD")


def update(git: Git, python: str, data_dir: Path, say: Callable[[str], None] = print,
           run: Callable[..., Any] = subprocess.run, pause_voice: Callable[[], bool] | None = None) -> int:
    """`glasses update`: get the newest version from GitHub, keep this PC's own fixes on top of it, check it with the
    tests, and restart between calls. If anything goes wrong, the program stays as it was.
    pause_voice stops the voice program so new parts can be installed (Windows won't replace files in use); it
    returns False when it can't, because a call is going on."""
    if not git.available():
        say("This copy of the program wasn't downloaded with git, so it can't update itself. See docs/WINDOWS.md.")
        return 1
    url = git.out("remote", "get-url", "origin")
    if not url:
        git.ok("remote", "add", "origin", REPO_URL)
    elif any(same_repo(url, old) for old in OLD_REPO_URLS):
        # The program moved to its own repository; a copy still pointing at the old one never sees another update.
        git.ok("remote", "set-url", "origin", REPO_URL)
        say("(Pointed this copy at the program's new home on GitHub.)")
    fetched = git("fetch", "-q", "origin", BRANCH, timeout=300)
    if fetched.returncode != 0:
        say("✗ Couldn't reach GitHub: " + ((fetched.stderr or "").strip().splitlines() or ["no reason given"])[-1])
        return 1
    if git.is_ancestor(UPSTREAM, "HEAD"):
        say("Already up to date.")
        return 0
    before = git.head()
    if git.stash(f"glasses: unsaved changes before an update, {stamp()}"):
        say("(There were unsaved changes to the program; they're kept aside in git's stash.)")
    own = git.subjects(UPSTREAM, "HEAD")  # this PC's own fixes, not on GitHub
    kept_aside = ""
    if own and not git.ok("rebase", "-q", UPSTREAM, timeout=300):
        git("rebase", "--abort")
        kept_aside = f"self-kept-{stamp()}"
        git.branch(kept_aside, before)
        git.reset_hard(UPSTREAM)
    elif not own:
        git.reset_hard(UPSTREAM)
    news = git.subjects(before, "HEAD")
    target = git.out("rev-parse", UPSTREAM)
    say(f"Got {len(news)} change(s). Running the program's tests (a minute or two)...")
    check = check_change(git, python, before, data_dir, run=run)
    if not check.ok:
        git.branch(f"self-update-failed-{stamp()}", "HEAD")
        git.reset_hard(before)
        _write_json(self_dir(data_dir) / "update.json", {"failed": target, "at": time.time(), "why": check.problem})
        say(f"✗ Not updated: {check.problem} on this PC, so I kept the version you had.")
        for line in describe_failures(check.new_failures):
            say(line)
        add_history(data_dir, "update failed", check.problem, before=before, after=before)
        return 1
    if "voice/requirements.txt" in git.changed(before, "HEAD"):
        if pause_voice is not None and not pause_voice():
            git.reset_hard(before)
            say("The new version needs new parts, which can't be installed during a call. Run this again once no "
                "call is going on (the nightly update does it by itself).")
            return 1
        say("Installing the parts the new version needs...")
        got = run([python, "-m", "pip", "install", "--quiet", "-r", str(git.root / "voice" / "requirements.txt")],
                  capture_output=True, text=True, encoding="utf-8", errors="replace", **HIDDEN)
        if got.returncode != 0:
            git.reset_hard(before)
            _write_json(self_dir(data_dir) / "update.json", {"failed": target, "at": time.time(),
                                                             "why": "the new parts wouldn't install"})
            say("✗ Not updated: the new parts wouldn't install, so I kept the version you had.")
            return 1
    summary = "; ".join(s for s in news if not s.startswith("self")) or "the newest version"
    add_history(data_dir, "update", summary[:500], before=before, after=git.head())
    request_restart(data_dir, "update")
    say(f"✓ Updated ({check.ran} tests passed)." if not check.problem else f"✓ Updated ({check.problem}).")
    for subject in news[:10]:
        say(f"  • {subject}")
    if kept_aside:
        say(f"Your PC's own fixes didn't fit the new version, so they're set aside (branch {kept_aside}).")
        add_news(data_dir, "I updated to the newest version, but my own earlier fixes didn't fit it, so I set them aside.")
    say("It takes effect when the voice program restarts, which happens by itself once no call is going on.")
    return 0


# ---- settings -----------------------------------------------------------------------------

SECRET = re.compile(r"KEY|SECRET|TOKEN|PASSWORD", re.I)

# Settings the assistant may tune by itself, with the range that is safe. Others need the user to ask.
TUNABLE: dict[str, tuple[str, Any]] = {
    "GLASSES_MIN_CONFIDENCE": ("how sure the speech-to-text must be before acting without asking "
                               "(default 0.6; lower asks less but acts on more mishearings)", (0.4, 0.8)),
    "GLASSES_VAD_THRESHOLD": ("how sure the voice detector must be that a sound is speech (default 0.5; higher "
                              "ignores more background noise but can miss a quiet voice)", (0.3, 0.9)),
    "GLASSES_ENDPOINTING_MS": ("milliseconds of silence before the speech-to-text closes a sentence (default 25; "
                               "higher cuts the user off less in the middle of a sentence)", (10, 600)),
    "GLASSES_CAMERA_WAKE_S": ("seconds to wait for the first picture after waking the camera (default 12)", (5, 30)),
    "GLASSES_CAMERA_SETTLE_S": ("seconds to let the camera adjust to the light before picking a picture "
                                "(default 1.2)", (0.3, 4.0)),
    "GLASSES_CAMERA_KEEP_S": ("seconds the camera stays on after a look, for follow-up questions (default 15)",
                              (0, 60)),
    "GLASSES_VOICE_SPEED": ("how fast the Deepgram voice talks (1.0 is normal; 1.15 is brisk; only for the free "
                            "Deepgram voices, not ElevenLabs)", (0.7, 1.5)),
    "GLASSES_LOOK_QUICK": ("1: the quick voice answers simple picture questions; 0: every picture goes to the work "
                           "model (default 1)", ("0", "1")),
}


def setting_problem(name: str, value: str, tunable_only: bool = False) -> str | None:
    """Why this setting can't be set to this value, or None if it can."""
    if SECRET.search(name):
        return f"{name} is a key: only the user saves keys, with: glasses key {name}"
    if not re.fullmatch(r"GLASSES_[A-Z0-9_]+", name):
        return f"only GLASSES_ settings can be changed here, not {name}"
    if name not in TUNABLE:
        return f"{name} isn't one the assistant may tune by itself" if tunable_only else None
    allowed = TUNABLE[name][1]
    if isinstance(allowed[0], str):
        return None if value in allowed else f"{name} must be one of: {', '.join(allowed)}"
    try:
        number = float(value)
    except ValueError:
        return f"{name} must be a number"
    low, high = allowed
    return None if low <= number <= high else f"{name} must be between {low} and {high}"


def shown_settings(values: dict[str, str]) -> list[str]:
    """The settings, with every key hidden."""
    return [f"{name}={'(set, hidden)' if SECRET.search(name) else value}" for name, value in sorted(values.items())]


def guard_settings(before: dict[str, str], after: dict[str, str]) -> dict[str, str | None]:
    """Changes made without the user that aren't allowed: {name: the value to put back (None: remove it)}."""
    back: dict[str, str | None] = {}
    for name in set(before) | set(after):
        if before.get(name) == after.get(name):
            continue
        new = after.get(name)
        if new is not None and setting_problem(name, new, tunable_only=True) is None:
            continue
        back[name] = before.get(name)
    return back
