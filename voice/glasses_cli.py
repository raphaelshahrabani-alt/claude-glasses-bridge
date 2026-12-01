"""The `glasses` command for a PC. Run it as `glasses <command>` (glasses.cmd) or `py glasses.py <command>`."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from launcher import GATEWAY_PORT, ROOT, Launcher, default_data_dir, venv_python  # noqa: E402

USAGE = """glasses: your Meta glasses assistant, on this PC

  glasses setup               one-time setup of a new PC (safe to run again)
  glasses start [folder ...]  start everything; Claude Code works in the first folder
  glasses stop                stop everything
  glasses status              what is running
  glasses doctor              check every piece and say what to fix (--quick skips the live test)
  glasses phone               let your phone reach this PC from anywhere (Tailscale)
  glasses newcode             make a new access code for the phone app
  glasses livekit             enter your LiveKit address, key and secret again
  glasses key NAME            save a key: ELEVEN_API_KEY (voice) or DEEPGRAM_API_KEY (hearing)
  glasses email add you@example.com | list | remove you@example.com
  glasses pick-voice [free]   hear the voices and pick one (free: Deepgram's, paid from its free credit)
  glasses profile             tell it who you are and about your businesses (it asks questions)
  glasses logs [voice|console|gateway] [lines]  the end of a log (console shows start-up errors)
  glasses logs problems [lines]  only the warnings and errors, one short line each
  glasses transcripts [n]     what it heard you say, how sure it was, and what it did about it
  glasses noise [off|nc|bvc]  clean up the audio in a noisy place (LiveKit may bill for nc and bvc)
  glasses lastlook            open the last picture the glasses camera sent, to see what Claude saw
  glasses refresh             find out how each business is doing and update its notes (schedule on|off: every morning)
  glasses knowledge [name]    what the assistant knows about your businesses
  glasses sessions [sync | from <folder> | import <zip>]  your Claude Code sessions from this PC and the Mac, for it to search
  glasses autostart on|off    keep it always on: start at sign-in, restart it if it stops, never sleep
  glasses live                a page with the conversation and every step of the work, as it happens (PC and phone)
  glasses improve             it goes over its calls, learns, and prepares fixes (schedule on|off: every night)
  glasses improve history | report | apply | undo   what it changed in itself, the last review, a fix, going back
  glasses update              get the newest version from GitHub (tested first; kept only if nothing breaks)
  glasses restart [--when-free]  restart the voice program (--when-free: as soon as no call is going on)
  glasses settings [NAME VALUE]  its settings (keys hidden), or change one
"""

VENV_COMMANDS = {"email", "pick-voice"}  # these use the voice program's own Python (it has the password keychain)


def in_venv(script: str, args: list[str]) -> int:
    python = venv_python(default_data_dir())
    if not python.exists():
        print("The voice program isn't installed yet. Run: glasses setup")
        return 1
    return subprocess.run([str(python), str(ROOT / "voice" / script), *args]).returncode


def startup_script() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home())
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "claude-glasses.cmd"


TASK_NAME = "Claude Glasses"
WATCH_MINUTES = 5


def background_python() -> str:
    """pythonw.exe runs without a console window; fall back to the usual python."""
    candidate = Path(sys.executable).with_name("pythonw.exe")
    return str(candidate) if candidate.exists() else sys.executable


def autostart(on: bool, say=print, windows: bool | None = None, run=subprocess.run) -> int:
    """Always on: a check every few minutes, from when you sign in, that starts whatever isn't running."""
    if not (os.name == "nt" if windows is None else windows):
        say("Starting at login is set up for Windows only.")
        return 1
    path = startup_script()
    path.unlink(missing_ok=True)  # an older version used a login script; the check below replaces it
    if not on:
        run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], capture_output=True, text=True)
        say("Won't start by itself any more.")
        return 0
    command = f'"{background_python()}" "{ROOT / "glasses.py"}" start --watch'
    made = run(["schtasks", "/Create", "/TN", TASK_NAME, "/TR", command, "/SC", "MINUTE", "/MO", str(WATCH_MINUTES), "/F"],
               capture_output=True, text=True)
    if made.returncode != 0:
        # Without the scheduled check it still starts at sign-in, but nothing brings it back if it stops.
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'@echo off\r\nstart "" /min "{sys.executable}" "{ROOT / "glasses.py"}" start --quiet\r\n')
        say(f"Windows wouldn't set up the automatic check ({(made.stderr or made.stdout or '').strip()}).")
        say(f"It will start when you sign in ({path}), but won't come back by itself if it stops.")
    else:
        say(f"Done. Every {WATCH_MINUTES} minutes while you're signed in, Windows checks that the glasses are running")
        say("and starts them if they aren't (after a restart, a crash or a sign-in). `glasses stop` keeps it stopped")
        say("until Windows restarts or you run `glasses start` again.")
    # A PC that falls asleep can't answer calls. The screen may still turn off.
    for setting in ("standby-timeout-ac", "hibernate-timeout-ac"):
        run(["powercfg", "/change", setting, "0"], capture_output=True, text=True)
    say("Also set: never sleep while plugged in (the screen can still turn off).")
    say("To also come back after a restart with nobody there, turn on automatic sign-in:")
    say("press Windows+R, type  netplwiz,  untick 'Users must enter a user name and password'.")
    return 0


REFRESH_TASK = "Claude Glasses Refresh"
REFRESH_TIME = "06:40"


def refresh_command(args: list[str], launcher: Launcher, run=subprocess.run, say=print, runner=None,
                    windows: bool | None = None, claude_home: Path | None = None) -> int:
    """`glasses refresh`: Claude Code finds out how each business is doing and writes the notes the assistant reads.
    `glasses refresh schedule on|off` does it by itself every morning."""
    import asyncio

    import knowledge

    if args[:1] == ["schedule"]:
        if not (os.name == "nt" if windows is None else windows) or not args[1:2] or args[1] not in ("on", "off"):
            say("Use: glasses refresh schedule on | off (Windows only)")
            return 1
        if args[1] == "off":
            run(["schtasks", "/Delete", "/TN", REFRESH_TASK, "/F"], capture_output=True, text=True)
            say("The morning refresh is off.")
            return 0
        command = f'"{background_python()}" "{ROOT / "glasses.py"}" refresh --quiet'
        made = run(["schtasks", "/Create", "/TN", REFRESH_TASK, "/TR", command, "/SC", "DAILY", "/ST", REFRESH_TIME, "/F"],
                   capture_output=True, text=True)
        if made.returncode != 0:
            say("Windows wouldn't set that up: " + ((made.stderr or made.stdout or "").strip() or "no reason given"))
            return 1
        say(f"Done. Every morning at {REFRESH_TIME} (while you're signed in) Claude Code refreshes the notes on your")
        say("businesses. It uses your Claude subscription: a few minutes of Opus a day. Turn it off with: glasses refresh schedule off")
        return 0

    quiet = "--quiet" in args
    talk = (lambda _t: None) if quiet else say
    persona_file = launcher.data_dir / "persona.md"
    persona = persona_file.read_text(encoding="utf-8") if persona_file.exists() else ""
    if not persona.strip():
        talk("You have no profile yet, so I don't know which businesses to look at. Run: glasses profile")
        return 1
    saved = launcher._saved_launch()
    from folders import real_folder

    project = real_folder(saved.get("project") or Path.home() / "Documents") or str(Path.home())
    extra = [d for d in (real_folder(x) for x in saved.get("extra_dirs", [])) if d]
    if (launcher.data_dir / "sessions").is_dir():
        extra.append(str(launcher.data_dir / "sessions"))
    python = venv_python(launcher.data_dir)
    mcp = None
    try:
        from refresh import email_mcp_config

        mcp = email_mcp_config(launcher.data_dir, str(python) if python.exists() else sys.executable)
    except OSError:
        pass
    local, mac = sync_sessions(launcher, talk, claude_home=claude_home)
    if local or mac:
        talk(f"Brought in {local} new session(s) from this PC and {mac} from the Mac first.")
    if (launcher.data_dir / "sessions").is_dir() and str(launcher.data_dir / "sessions") not in extra:
        extra.append(str(launcher.data_dir / "sessions"))
    talk("Looking into every business with everything this PC can reach. It takes several minutes; nothing is changed.")
    if runner is None:
        from refresh import run_refresh as runner  # noqa: F811
    result = asyncio.run(runner(
        launcher.data_dir, persona, project, extra, claude=os.environ.get("CLAUDE_BIN", "claude"),
        model=os.environ.get("GLASSES_REFRESH_MODEL", "opus") or None,
        effort=os.environ.get("GLASSES_REFRESH_EFFORT", "medium") or None, mcp_config=mcp, say=talk))
    if not result.ok:
        talk(f"✗ The notes weren't updated: {result.problem}")
        return 1
    talk(f"✓ Notes updated ({', '.join(result.written)}) after {result.seconds / 60:.1f} minutes and "
         f"{result.tools} lookups.")
    if result.summary:
        talk(result.summary)
    talk("Read them with: glasses knowledge. What it couldn't reach is in capabilities.md.")
    return 0


IMPROVE_TASK = "Claude Glasses Nightly"
IMPROVE_TIME = "03:20"


def _self_python(launcher: Launcher) -> str:
    python = venv_python(launcher.data_dir)
    return str(python) if python.exists() else sys.executable


def _lock(launcher: Launcher, name: str, hours: float = 3.0) -> Path | None:
    """One nightly run at a time. Returns the lock file to delete afterwards, or None if one is already running."""
    import json
    import time

    from launcher import pid_alive

    path = launcher.data_dir / "self" / f"{name}.lock"
    try:
        held = json.loads(path.read_text(encoding="utf-8"))
        if pid_alive(int(held.get("pid", 0))) and time.time() - float(held.get("at", 0)) < hours * 3600:
            return None
    except (OSError, ValueError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": os.getpid(), "at": time.time()}), encoding="utf-8")
    return path


def _log_to(path: Path, also=None):
    """A say() that writes each line, with the time, to a log file (and to `also`)."""
    import time

    def say(text: str) -> None:
        if also is not None:
            also(text)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
        except OSError:
            pass

    return say


SELF_LOCK = "busy"  # one update or review at a time: both change the program
REVIEW_GAP_S = 15 * 60  # at most one review this often: each uses a few minutes of Opus
QUIET_AFTER_CALL_S = 3 * 60  # a call counts as over once it has been quiet this long (you may call straight back)


def _busy(launcher: Launcher) -> bool:
    """An update or review is running in another process."""
    import json
    import time

    from launcher import pid_alive

    try:
        held = json.loads((launcher.data_dir / "self" / f"{SELF_LOCK}.lock").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (int(held.get("pid", 0)) != os.getpid() and pid_alive(int(held.get("pid", 0)))
            and time.time() - float(held.get("at", 0)) < 3 * 3600)


def run_in_background(args: list[str], spawn=subprocess.Popen) -> None:
    """Runs `glasses <args>` on its own, hidden, after this command has ended."""
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe" and python.with_name("python.exe").exists():
        python = python.with_name("python.exe")  # a hidden console its own programs share, so none opens a window
    # No window, its own group, and below normal priority, so a call always comes first (the programs it starts,
    # the tests and Claude Code, inherit the priority).
    options: dict = ({"creationflags": 0x08000000 | 0x00000200 | 0x00004000} if os.name == "nt"
                     else {"start_new_session": True, "preexec_fn": lambda: os.nice(10)})
    spawn([str(python), str(ROOT / "glasses.py"), *args], cwd=str(ROOT), stdin=subprocess.DEVNULL,
          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, **options)


def review_due(launcher: Launcher, settings: dict, now: float) -> bool:
    """A call ended a few minutes ago and hasn't been gone over yet."""
    import improve
    import selfcode

    if settings.get("GLASSES_REVIEW_AFTER_CALLS") == "0" or selfcode.call_active(launcher.data_dir):
        return False
    try:
        newest = max((p.stat().st_mtime for p in (launcher.data_dir / "calls").glob("*.md")), default=0.0)
    except OSError:
        return False
    if not newest or now - newest < QUIET_AFTER_CALL_S:
        return False
    return newest > improve.since_last(launcher.data_dir, now)


def automatic(launcher: Launcher, now: float | None = None, git=None, spawn=None) -> str | None:
    """After every five-minute check: get a new version as soon as there is one, and go over a call soon after it
    ends, each in the background and never during a call. Returns what was started."""
    import json
    import time

    import envfile
    import improve
    import selfcode

    now = time.time() if now is None else now
    if launcher.stopped_on_purpose() or _busy(launcher) or selfcode.call_active(launcher.data_dir):
        return None
    settings = envfile.read(launcher.data_dir / "voice.env")
    state_file = launcher.data_dir / "self" / "auto.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    started = None
    git = git or selfcode.Git(launcher.root)
    gap = 2 * 3600 if improve.last_review(launcher.data_dir).get("problem") else REVIEW_GAP_S  # broken: try less often
    if settings.get("GLASSES_AUTO_UPDATE") != "0" and git.available() and selfcode.update_waiting(git, launcher.data_dir):
        started = "update"
        (spawn or run_in_background)(["update", "--quiet", "--background"])
    elif now - float(state.get("review", 0)) >= gap and review_due(launcher, settings, now):
        started = "review"
        (spawn or run_in_background)(["improve", "--quiet"])
    if started:
        state[started] = now
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(state), encoding="utf-8")
    return started


def improve_command(args: list[str], launcher: Launcher, run=subprocess.run, say=print, reviewer=None,
                    windows: bool | None = None, git=None) -> int:
    """`glasses improve`: the assistant looks after itself. See improve.py and self.md."""
    import asyncio

    import selfcode

    git = git or selfcode.Git(launcher.root)
    python = _self_python(launcher)
    sub = args[0] if args and not args[0].startswith("-") else ""
    if sub == "schedule":
        if not (os.name == "nt" if windows is None else windows) or args[1:2] not in (["on"], ["off"]):
            say("Use: glasses improve schedule on | off (Windows only)")
            return 1
        if args[1] == "off":
            run(["schtasks", "/Delete", "/TN", IMPROVE_TASK, "/F"], capture_output=True, text=True)
            say("The nightly review is off.")
            return 0
        command = f'"{background_python()}" "{ROOT / "glasses.py"}" improve --nightly --quiet'
        made = run(["schtasks", "/Create", "/TN", IMPROVE_TASK, "/TR", command, "/SC", "DAILY", "/ST", IMPROVE_TIME,
                    "/F"], capture_output=True, text=True)
        if made.returncode != 0:
            say("Windows wouldn't set that up: " + ((made.stderr or made.stdout or "").strip() or "no reason given"))
            return 1
        say(f"Done. Besides going over each call a few minutes after it ends, at {IMPROVE_TIME} every night the glasses")
        say("get the newest version and go over anything that was missed. On your next call they tell you what changed;")
        say("a fix to their code is only applied if you say \"apply the fix\". Turn the night run off with:")
        say("glasses improve schedule off")
        return 0
    if sub in ("save", "discard", "undo", "apply") and _busy(launcher) and os.environ.get("GLASSES_SELF_NIGHTLY") != "1":
        say("I'm in the middle of updating or going over my calls, which changes the same files. Try again in a few "
            "minutes.")
        return 1
    if sub == "save":
        held = os.environ.get("GLASSES_SELF_NIGHTLY") == "1"
        return selfcode.save_change(git, python, launcher.data_dir, " ".join(args[1:]), say=say, held=held)
    if sub == "discard":
        return selfcode.discard_change(git, launcher.data_dir, say=say)
    if sub == "undo":
        return selfcode.undo_last(git, launcher.data_dir, say=say)
    if sub == "apply":
        return selfcode.apply_proposal(git, python, launcher.data_dir, say=say)
    if sub == "drop":
        return selfcode.drop_proposal(launcher.data_dir, say=say)
    if sub == "history":
        history = selfcode.read_history(launcher.data_dir, int(args[1]) if args[1:2] and args[1].isdigit() else 20)
        if not history:
            say("It hasn't changed anything in itself yet.")
        for h in history:
            say(f"{str(h.get('at', ''))[:16].replace('T', ' ')}  {h.get('kind', '')}: {h.get('summary', '')}")
        proposal = selfcode.read_proposal(launcher.data_dir)
        if proposal:
            say(f"Waiting for your yes: {proposal['summary']} (glasses improve apply, or drop)")
        return 0
    if sub == "report":
        folder = launcher.data_dir / "self" / "reports"
        reports = sorted(folder.glob("*.md")) if folder.is_dir() else []
        if not reports:
            say("There's no nightly report yet. Run: glasses improve")
            return 1
        say(reports[-1].read_text(encoding="utf-8"))
        return 0
    if sub == "tests":
        # The same check a change has to pass, on the program as it is now, with where it stopped if it did.
        say("Running the program's tests (a minute or two)...")
        result = selfcode.run_tests(python, launcher.root / "voice" / "tests", run=run,
                                    save_to=launcher.data_dir / "self" / "tests-output.txt")
        if result is None:
            say("✗ The tests couldn't be started at all.")
        elif result.stopped_at:
            say(f"✗ The tests stopped part way, at {result.stopped_at}: {result.detail}")
            say(f"  ({result.ran} had started; {len(result.failed)} failed before that.)")
        else:
            say(f"Ran {result.ran} tests: {len(result.failed)} failed." if result.failed else f"✓ All {result.ran} tests passed.")
        for line in selfcode.describe_failures(result.failed if result else {}, limit=15):
            say(line)
        say(f"Everything they printed: {launcher.data_dir / 'self' / 'tests-output.txt'}")
        return 0 if result and not result.stopped_at and not result.failed else 1
    if sub == "evidence":
        import time

        from improve import evidence, since_last

        now = time.time()
        text, calls = evidence(launcher.data_dir, since_last(launcher.data_dir, now), now)
        say(text)
        return 0
    if sub:
        say(f"I don't know 'improve {sub}'. Use: glasses improve [schedule on|off | history | report | apply | undo]")
        return 1

    nightly = "--nightly" in args
    quiet = "--quiet" in args
    talk = _log_to(launcher.data_dir / "self" / "auto.log", None if quiet else say)
    lock = _lock(launcher, SELF_LOCK)
    if lock is None:
        talk("An update or review is already running.")
        return 1
    try:
        if nightly:
            talk("Nightly: getting the newest version first.")
            update_command(["--no-restart"], launcher, say=talk, git=git, run=run)
        persona_file = launcher.data_dir / "persona.md"
        persona = persona_file.read_text(encoding="utf-8") if persona_file.exists() else ""
        talk("Going over the calls since the last review. It takes a few minutes.")
        if reviewer is None:
            from improve import run_review as reviewer  # noqa: F811
        try:
            result = asyncio.run(reviewer(launcher.data_dir, persona, python, root=launcher.root, git=git,
                                          claude=os.environ.get("CLAUDE_BIN", "claude"),
                                          model=os.environ.get("GLASSES_IMPROVE_MODEL", "opus") or None,
                                          effort=os.environ.get("GLASSES_IMPROVE_EFFORT", "high") or None,
                                          say=talk, force="--force" in args))
        except Exception as err:  # noqa: BLE001  (at night nobody sees a traceback: keep the reason in the log)
            talk(f"✗ The review failed: {type(err).__name__}: {err}")
            return 1
        if result.skipped:
            talk(f"Nothing to review: {result.skipped}. (Add --force to review anyway.)")
        else:
            if result.problem:
                talk(f"✗ The review didn't finish: {result.problem}")
            if result.learned:
                talk("Learned or changed by itself: " + ", ".join(result.learned))
            if result.put_back:
                talk("Put back, because it may not change them by itself: " + ", ".join(result.put_back))
            if result.proposal:
                talk(f"Fix prepared, waiting for your yes: {result.proposal['summary']}")
                talk("Say \"apply the fix\" on a call, or run: glasses improve apply")
            if result.rejected:
                talk(f"A fix was thrown away: {result.rejected}")
            if result.say:
                talk(f"It will tell you on the next call: {result.say}")
            talk("The full report: glasses improve report")
        if selfcode.restart_pending(launcher.data_dir) and not selfcode.call_active(launcher.data_dir):
            launcher.start(watch=True)  # restarts the voice program so what changed takes effect (unless you stopped it)
        return 1 if result.problem else 0
    finally:
        lock.unlink(missing_ok=True)


def update_command(args: list[str], launcher: Launcher, say=print, git=None, run=subprocess.run) -> int:
    """`glasses update`: the newest version from GitHub, tested first, restarting between calls.
    --quiet: into self/auto.log. --background: started by itself, so it tells you on the next call."""
    import selfcode

    git = git or selfcode.Git(launcher.root)
    if "--quiet" in args:
        say = _log_to(launcher.data_dir / "self" / "auto.log")

    def pause_voice() -> bool:
        if selfcode.call_active(launcher.data_dir):
            return False
        info = launcher.info("voice")
        if info:
            launcher.kill(int(info["pid"]))
            launcher.pid_file("voice").unlink(missing_ok=True)
        return True

    code = selfcode.update(git, _self_python(launcher), launcher.data_dir, say=say, run=run, pause_voice=pause_voice)
    if code == 0 and "--background" in args:
        last = (selfcode.read_history(launcher.data_dir, 1) or [{}])[-1]
        if last.get("kind") == "update":
            what = str(last.get("summary", "")).split("; ")[0][:160].rstrip(".")
            selfcode.add_news(launcher.data_dir, "I updated myself to the newest version" + (f": {what}." if what else "."))
    if code == 0 and "--no-restart" not in args and selfcode.restart_pending(launcher.data_dir) \
            and not selfcode.call_active(launcher.data_dir):
        launcher.start(watch=True)
        if launcher.info("voice"):
            say("Restarted with the new version.")
    return code


def settings_command(args: list[str], launcher: Launcher, say=print) -> int:
    """`glasses settings [NAME VALUE | NAME --clear]`: the voice program's settings, keys never shown."""
    import envfile
    import selfcode

    env_file = launcher.data_dir / "voice.env"
    values = envfile.read(env_file)
    if not args:
        say("Settings (in " + str(env_file) + "):")
        for line in selfcode.shown_settings(values) or ["(none: everything is at its default)"]:
            say("  " + line)
        say("")
        say("Ones the assistant may tune by itself:")
        for name, (help_text, allowed) in selfcode.TUNABLE.items():
            say(f"  {name}: {help_text}. Allowed: {' to '.join(map(str, allowed)) if not isinstance(allowed[0], str) else ' or '.join(allowed)}")
        say("Change one with: glasses settings NAME VALUE (restart to use it: glasses restart --when-free)")
        return 0
    name = args[0].strip().upper()
    if args[1:2] == ["--clear"]:
        if selfcode.SECRET.search(name):
            say(f"{name} is a key; change keys with: glasses key {name}")
            return 1
        envfile.unset(env_file, name)
        say(f"{name} is back to its default. Restart to use it: glasses restart --when-free")
        return 0
    if len(args) < 2:
        say("Use: glasses settings NAME VALUE, or glasses settings NAME --clear")
        return 1
    value = " ".join(args[1:]).strip()
    problem = selfcode.setting_problem(name, value)
    if problem:
        say(f"✗ {problem}.")
        return 1
    envfile.set_value(env_file, name, value)
    say(f"✓ {name}={value}. Restart to use it: glasses restart --when-free")
    return 0


def sync_sessions(launcher: Launcher, say=print, claude_home: Path | None = None) -> tuple[int, int]:
    """Bring the session summaries up to date: this PC's own sessions, and the Mac's from the synced folder if one is
    set (glasses sessions from <folder>). Returns (new from this PC, new from the Mac)."""
    import envfile
    import sessions

    home = claude_home or Path.home() / ".claude"
    folder = launcher.data_dir / "sessions"
    local = sessions.export(home / "projects", folder).written if (home / "projects").is_dir() else 0
    source = envfile.read(launcher.data_dir / "voice.env").get("GLASSES_SESSIONS_FROM", "").strip()
    mac = 0
    if source:
        try:
            mac = sessions.import_digests(Path(source).expanduser(), folder, claude_dir=home).written
        except (FileNotFoundError, OSError) as err:
            say(f"  (couldn't read the Mac's synced folder {source}: {err})")
    return local, mac


SYNC_EVERY_S = 1800


def maybe_sync_sessions(launcher: Launcher, now: float | None = None, claude_home: Path | None = None) -> bool:
    """Called by the five-minute check: bring sessions up to date if the last sync was over half an hour ago.
    Quiet, and never lets a problem here stop the glasses from starting."""
    import time

    stamp = launcher.data_dir / "sessions" / ".last-sync"
    now = time.time() if now is None else now
    try:
        if stamp.exists() and now - stamp.stat().st_mtime < SYNC_EVERY_S:
            return False
        sync_sessions(launcher, say=lambda _t: None, claude_home=claude_home)
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(str(now))
        import os as _os

        _os.utime(stamp, (now, now))
        return True
    except Exception:  # noqa: BLE001
        return False


def sessions_command(args: list[str], launcher: Launcher, say=print, claude_home: Path | None = None) -> int:
    """`glasses sessions`: the Claude Code sessions from this PC and the Mac that the assistant can search.
      glasses sessions                     list them
      glasses sessions sync                bring in new ones from this PC and from the Mac's synced folder
      glasses sessions from <folder>|off   the folder the Mac exports into (one that syncs, like Google Drive)
      glasses sessions import <zip|folder> bring in a one-off export from the Mac"""
    import envfile
    import sessions

    home = claude_home or Path.home() / ".claude"
    folder = launcher.data_dir / "sessions"
    env_file = launcher.data_dir / "voice.env"
    verb = args[0] if args else "list"
    if verb == "import":
        if not args[1:]:
            say("Use: glasses sessions import <the folder or zip from the Mac>")
            return 1
        try:
            stats = sessions.import_digests(Path(args[1].strip('"')).expanduser(), folder, claude_dir=home)
        except (FileNotFoundError, OSError, ValueError) as err:
            say(f"I couldn't read that: {err}")
            return 1
        say(f"Added {stats.written} session summaries ({stats.skipped} were already here, {stats.empty} files skipped).")
        for project, count in sorted(stats.projects.items(), key=lambda kv: -kv[1])[:15]:
            say(f"  {project}: {count}")
        if stats.config_installed or stats.config_skipped:
            say(f"Installed {stats.config_installed} agent, skill and command files from the Mac into {home} "
                f"({stats.config_skipped} were already here and were left as they are).")
        say("The assistant can search them right away. Run glasses refresh to fold them into the notes.")
        return 0
    if verb == "from":
        if not args[1:]:
            say("Use: glasses sessions from <folder the Mac exports into>   (or: glasses sessions from off)")
            return 1
        if args[1].lower() == "off":
            launcher.data_dir.mkdir(parents=True, exist_ok=True)
            envfile.set_value(env_file, "GLASSES_SESSIONS_FROM", "")
            say("Stopped reading the Mac's sessions from a synced folder.")
            return 0
        source = Path(args[1].strip('"')).expanduser()
        if not source.is_dir():
            say(f"{source} isn't a folder on this PC. Use the folder the Mac's export syncs into.")
            return 1
        launcher.data_dir.mkdir(parents=True, exist_ok=True)
        envfile.set_value(env_file, "GLASSES_SESSIONS_FROM", str(source))
        say(f"From now on, sessions from the Mac are read from {source} (on every glasses refresh, or glasses sessions sync).")
        verb = "sync"
    if verb == "sync":
        local, mac = sync_sessions(launcher, say, claude_home=home)
        say(f"Brought in {local} new session(s) from this PC and {mac} from the Mac.")
        return 0
    if verb != "list":
        say(sessions_command.__doc__ or "")
        return 1
    rows = sessions.listing(folder)
    if not rows:
        say("No sessions yet. Run: glasses sessions sync   (this PC's own)")
        say("For the Mac's: on the Mac run ~/claude-glasses-bridge/bin/glasses-export-sessions, then here: glasses sessions import <the zip>")
        return 1
    total = sum(n for _p, n, _d in rows)
    say(f"{total} Claude Code sessions across {len(rows)} projects, from this PC and the Mac:")
    for project, count, newest in sorted(rows, key=lambda r: r[2], reverse=True):
        say(f"  {project:<30} {count:>4} sessions, newest {newest}")
        for title in sessions.titles(folder, project, 2):
            say(f"      {title}")
    source = envfile.read(env_file).get("GLASSES_SESSIONS_FROM", "").strip()
    say("")
    say(f"The Mac's sessions come from: {source}" if source else "The Mac's sessions only come in when you import an export (or set: glasses sessions from <folder>).")
    return 0


def knowledge_command(args: list[str], launcher: Launcher, say=print) -> int:
    """`glasses knowledge [name]`: what the assistant knows about your businesses."""
    import knowledge

    folder = knowledge.folder(launcher.data_dir)
    if args:
        path = folder / (args[0] if args[0].endswith(".md") else args[0] + ".md")
        if not path.is_file() or path.parent != folder:
            say(f"There is no note called {args[0]}. Run glasses knowledge to see them.")
            return 1
        say(path.read_text(encoding="utf-8"))
        return 0
    rows = knowledge.listing(folder)
    if not rows:
        say("No notes yet. Run: glasses refresh")
        return 1
    for name, age, chars in rows:
        say(f"  {name:<28} updated {knowledge.age_text(age):<16} {chars:>6} characters")
    overview = folder / knowledge.ORDER_FIRST
    if overview.exists():
        say("")
        say(overview.read_text(encoding="utf-8"))
    say("")
    say("Read one with: glasses knowledge acme   (use a note's name)")
    return 0


NOISE_HELP = {
    "off": "no noise cancellation (the default)",
    "nc": "noise cancellation: removes background noise (a LiveKit Cloud feature that LiveKit may bill for)",
    "bvc": "voice isolation: also removes other people's voices, for a crowded bar (a LiveKit Cloud feature that LiveKit bills for)",
}


def noise_command(args: list[str], launcher: Launcher, run=subprocess.run, say=print) -> int:
    """`glasses noise [off|nc|bvc]`: show or change the noise cancellation setting."""
    import envfile
    from noise import SETTINGS, noise_setting

    env_file = launcher.data_dir / "voice.env"
    current = noise_setting(envfile.read(env_file))
    if not args:
        say(f"Noise cancellation is: {current}, {NOISE_HELP[current]}.")
        say("Change it with: glasses noise off | nc | bvc")
        say("Separately from this, a turn that background noise keeps open is always ended for you after a few seconds.")
        return 0
    choice = args[0].lower()
    if choice not in SETTINGS:
        say(f"I don't know '{args[0]}'. Use: glasses noise off | nc | bvc")
        return 1
    if choice != "off":
        python = venv_python(launcher.data_dir)
        if not python.exists():
            say("The voice program isn't installed yet. Run: glasses setup")
            return 1
        have = run([str(python), "-c", "import livekit.plugins.noise_cancellation"], capture_output=True, text=True)
        if have.returncode != 0:
            say("Installing the noise cancellation part (about 75 MB, once)...")
            got = run([str(python), "-m", "pip", "install", "--quiet", "livekit-plugins-noise-cancellation>=0.3,<0.4"],
                      capture_output=True, text=True)
            if got.returncode != 0:
                say("It didn't install: " + ((got.stderr or got.stdout or "").strip().splitlines() or ["no reason given"])[-1])
                return 1
    launcher.data_dir.mkdir(parents=True, exist_ok=True)
    envfile.set_value(env_file, "GLASSES_NOISE", choice)
    say(f"Noise cancellation is now: {choice}, {NOISE_HELP[choice]}.")
    say("Restart so it takes effect: glasses stop, then glasses start")
    return 0


def live_command(args: list[str], launcher: Launcher, say=print, run=subprocess.run, open_page=None,
                 tailscale=None) -> int:
    """`glasses live`: open the live page here, and share it with your own devices through Tailscale."""
    from livepage import PHONE_PORT, PORT, access_codes

    codes = access_codes(launcher.visionclaw)
    if not codes:
        say("There's no access code yet, and the page needs one. Run: glasses setup")
        return 1
    if not launcher.info("voice"):
        say("The voice program isn't running, and it's what shows the page. Run: glasses start")
        return 1
    say(f"On this PC: http://127.0.0.1:{PORT}")
    if open_page is None:
        import webbrowser

        open_page = webbrowser.open
    try:
        open_page(f"http://127.0.0.1:{PORT}/#code={codes[0]}")  # signed in already; the code isn't printed
    except Exception:  # noqa: BLE001
        say("(Open that address in your browser; it asks for your access code.)")
    if tailscale is None:
        from pcdoctor import tailscale_address, tailscale_exe

        info, exe = tailscale_address(), tailscale_exe() or "tailscale"
    else:
        info, exe = tailscale
    if not info.get("installed") or info.get("state") != "Running" or not info.get("https"):
        say("To see it on your phone too, set up Tailscale first: glasses phone")
        return 0
    shared = run([exe, "serve", "--bg", f"--https={PHONE_PORT}", f"http://127.0.0.1:{PORT}"], capture_output=True,
                 text=True, timeout=90)
    if shared.returncode != 0:
        say("Couldn't share it with your phone: " + ((shared.stderr or shared.stdout or "").strip() or "no reason given"))
        return 1
    say(f"On your phone (with Tailscale on): {info['https']}:{PHONE_PORT}")
    say("It asks for the access code you use in the Vision Claw app, once. Only your own devices can open it.")
    return 0


def phone(launcher: Launcher, say=print) -> int:
    from pcdoctor import tailscale_address, tailscale_exe

    info = tailscale_address()
    if not info.get("installed"):
        say("Tailscale isn't installed. Run: glasses setup")
        return 1
    if info.get("state") != "Running":
        say(f"Tailscale isn't signed in yet (it says {info.get('state')}). Open Tailscale from the system tray")
        say("(the little icons near the clock), click Log in, and sign in. Then run this again.")
        return 1
    if not info.get("serving"):
        say(f"Sharing the login service (port {GATEWAY_PORT}) with your own devices through Tailscale...")
        result = subprocess.run([tailscale_exe() or "tailscale", "serve", "--bg", str(GATEWAY_PORT)],
                                capture_output=True, text=True, timeout=90)
        say((result.stdout or "").strip() + (result.stderr or "").strip())
        if result.returncode != 0:
            say("")
            say("If it printed a link, open it and approve HTTPS for your Tailscale network, then run this again.")
            return 1
        info = tailscale_address()
    address = info.get("https")
    say("")
    say("On your iPhone: install Tailscale from the App Store and sign in with the same account as here.")
    say("In the VisionClaw app, set the Gateway URL (on the login screen, or in Settings) to:")
    say(f"    {address}")
    say("and log in with your access code (it's the GATEWAY_TOKENS value before the colon in")
    say(f"{launcher.visionclaw / 'gateway' / '.env'}).")
    return 0


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    command, rest = argv[0], argv[1:]
    launcher = Launcher()

    if command in VENV_COMMANDS:
        return in_venv("email_accounts.py" if command == "email" else "pickvoice.py", rest)
    if command == "setup":
        from setup_pc import setup

        return setup(launcher)
    if command == "start":
        quiet, watch = "--quiet" in rest, "--watch" in rest
        folders = [str(Path(f).expanduser().resolve()) for f in rest if f not in ("--quiet", "--watch")]
        code = launcher.start(folders[0] if folders else None, folders[1:] if folders else None, quiet=quiet or watch,
                              watch=watch)
        if watch:
            maybe_sync_sessions(launcher)  # sessions from the Mac and this PC, every half hour
            automatic(launcher)  # a new version as soon as there is one; a review soon after each call
        return code
    if command == "stop":
        return launcher.stop()
    if command == "status":
        for name, info in launcher.status().items():
            print(f"  {name}: {'running' if info else 'not running'}")
        return 0
    if command == "doctor":
        from pcdoctor import check

        report = check(launcher, quick="--quick" in rest)
        print(report.render())
        return 1 if report.problems else 0
    if command == "key":
        from keys import save

        return save(rest[0] if rest else "")
    if command == "phone":
        return phone(launcher)
    if command == "livekit":
        from setup_pc import set_livekit

        return set_livekit(launcher.visionclaw / "gateway" / ".env")
    if command == "newcode":
        from setup_pc import new_access_code

        env_file = launcher.visionclaw / "gateway" / ".env"
        code = new_access_code(env_file)
        if code is None:
            print(f"I can't change the code in {env_file}: it isn't the simple one-code kind. Edit GATEWAY_TOKENS there.")
            return 1
        print(f"Your new access code is: {code}")
        print("Write it down; it's what you type into the phone app. The old one no longer works.")
        if launcher.status()["gateway"]:
            print("The login service is running, so restart it to use the new code: glasses stop, then glasses start")
        return 0
    if command == "profile":
        import datetime

        from profile_setup import run as run_profile

        def notepad(path: Path) -> None:
            if os.name == "nt":
                subprocess.Popen(["notepad", str(path)])

        zone = datetime.datetime.now().astimezone().tzname() or ""
        return run_profile(launcher.data_dir / "persona.md", open_in_notepad=notepad, zone=zone)
    if command == "logs":
        name = rest[0] if rest else "voice"
        count = int(rest[1]) if len(rest) > 1 and rest[1].isdigit() else 40
        # voice: the voice program's own log; console: what it printed as it started, where start-up errors are
        files = {"voice": "voice.log", "console": "voice-console.log", "gateway": "gateway.log",
                 "problems": "voice-console.log"}
        log = default_data_dir() / files.get(name, f"{name}.log")
        if name == "problems":
            from logsummary import problem_lines

            try:
                found = problem_lines(log.read_text(encoding="utf-8", errors="replace"), limit=count)
            except OSError:
                print(f"No log yet at {log}")
                return 0
            print("\n".join(found) if found else "No warnings or errors in the log.")
            return 0
        try:
            print("".join(log.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[-count:]))
        except OSError:
            print(f"No log yet at {log}")
        return 0
    if command == "refresh":
        return refresh_command(rest, launcher)
    if command == "knowledge":
        return knowledge_command(rest, launcher)
    if command == "sessions":
        return sessions_command(rest, launcher)
    if command == "lastlook":
        picture = launcher.data_dir / "camera" / "last.jpg"
        if not picture.exists():
            print("The camera hasn't sent a picture yet. Ask it to look at something, then run this again.")
            return 1
        print(f"The last picture the glasses camera sent (this is what Claude saw): {picture}")
        if os.name == "nt":
            os.startfile(str(picture))  # type: ignore[attr-defined]
        return 0
    if command == "noise":
        return noise_command(rest, launcher)
    if command == "transcripts":
        from hearing import recent_transcripts, render_transcripts

        count = int(rest[0]) if rest and rest[0].isdigit() else 30
        print(render_transcripts(recent_transcripts(launcher.data_dir / "transcripts", count)))
        return 0
    if command == "autostart":
        return autostart(rest[:1] == ["on"])
    if command == "improve":
        return improve_command(rest, launcher)
    if command == "live":
        return live_command(rest, launcher)
    if command == "update":
        lock = _lock(launcher, SELF_LOCK)
        if lock is None:
            print("An update or review is already running; try again in a few minutes.")
            return 1
        try:
            return update_command(rest, launcher)
        finally:
            lock.unlink(missing_ok=True)
    if command == "restart":
        return launcher.restart(when_free="--when-free" in rest, quiet="--quiet" in rest)
    if command == "settings":
        return settings_command(rest, launcher)
    print(f"I don't know '{command}'.\n")
    print(USAGE)
    return 1
