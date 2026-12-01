"""Starts, stops and checks the glasses on a PC: VisionClaw's login service (gateway) and the voice worker.

Both run hidden in the background, each writing its own log, and are remembered by process id so
`glasses stop` can end them. The Mac keeps using bin/start-glasses, which opens Terminal windows.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import envfile  # noqa: E402
import selfcode  # noqa: E402
from folders import work_folders  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
GATEWAY_PORT = 8788
LIVEKIT_KEYS = ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")
LIVEKIT_SECRET_MIN = 20  # real secrets are about 44 characters; a failed paste leaves one or two


def livekit_problems(env: Mapping[str, str]) -> list[str]:
    """What is wrong with the LiveKit values in VisionClaw's settings, in plain words."""
    problems = []
    absent = [k for k in LIVEKIT_KEYS if not env.get(k) or env[k].startswith("paste-")]
    if absent:
        problems.append(f"the login service's settings are missing {', '.join(absent)}")
    secret = env.get("LIVEKIT_API_SECRET", "")
    if secret and not secret.startswith("paste-") and len(secret) < LIVEKIT_SECRET_MIN:
        problems.append(f"the LiveKit secret is only {len(secret)} character{'' if len(secret) == 1 else 's'}, so LiveKit "
                        "will refuse it (a real one is about 44; a paste probably went wrong)")
    url = env.get("LIVEKIT_URL", "")
    if url and not url.startswith(("wss://", "ws://")):
        problems.append("the LiveKit address should start with wss://")
    return problems


def diagnose_voice_log(text: str) -> str | None:
    """A plain-words reason for a voice program that never registered, from its log."""
    if "failed to connect to livekit" in text and "401" in text:
        return ("LiveKit refused the keys (error 401). The API secret or key is wrong; if the secret is short, a paste "
                "went wrong. Run: glasses livekit")
    if "failed to connect to livekit" in text:
        return "The voice program can't reach LiveKit. Check the internet connection and the LiveKit address."
    return None
CODE_FILES = ("*.py", "*.md")


def default_data_dir() -> Path:
    return Path(os.environ.get("GLASSES_DATA_DIR", Path.home() / ".claude-glasses-bridge")).expanduser()


def default_visionclaw_dir() -> Path:
    return Path(os.environ.get("VISIONCLAW_DIR", Path.home() / "VisionClaw")).expanduser()


def venv_python(data_dir: Path) -> Path:
    sub = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    return data_dir / "voice-venv" / sub[0] / sub[1]


# ---- processes -------------------------------------------------------------


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a finished child nobody has collected yet is not running
        stat = Path(f"/proc/{pid}/stat").read_text()
        return stat.rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return True


def system_boot_time() -> float | None:
    """When Windows last started (seconds since 1970). None where that isn't known."""
    if os.name != "nt":
        return None
    try:
        import ctypes

        function = ctypes.windll.kernel32.GetTickCount64  # type: ignore[attr-defined]
        function.restype = ctypes.c_ulonglong
        return time.time() - function() / 1000.0
    except Exception:
        return None


def kill_tree(pid: int, wait_s: float = 8.0) -> None:
    """Ends a process and everything it started (npm starts node, for one)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    end = time.monotonic() + wait_s
    while time.monotonic() < end and pid_alive(pid):
        time.sleep(0.1)
    if pid_alive(pid):
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def spawn(cmd: list[str], cwd: Path, env: Mapping[str, str], log: Path) -> int:
    """Starts a hidden background process that keeps running after this command ends."""
    log.parent.mkdir(parents=True, exist_ok=True)
    out = open(log, "ab")
    kwargs: dict = {}
    if os.name == "nt":
        # no window, and not tied to the PowerShell window it was started from
        kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, cwd=str(cwd), env=dict(env), stdin=subprocess.DEVNULL, stdout=out, stderr=out, **kwargs)
    out.close()
    return proc.pid


# ---- what to run -----------------------------------------------------------


def worker_env(data_dir: Path, visionclaw: Path, base: Mapping[str, str], project: str,
               extra_dirs: list[str]) -> dict[str, str]:
    """The environment the voice worker starts with: your settings, the LiveKit keys, and the folders."""
    env = dict(base)
    # what's already in the environment wins, as in bin/glasses-voice
    for key, value in envfile.read(data_dir / "voice.env").items():
        env.setdefault(key, value)
    gateway = envfile.read(visionclaw / "gateway" / ".env")
    for key in LIVEKIT_KEYS:
        if key in gateway:
            env.setdefault(key, gateway[key])
    env["GLASSES_PROJECT"] = project
    if extra_dirs:
        env["GLASSES_ADD_DIRS"] = os.pathsep.join(extra_dirs)
    env["GLASSES_DATA_DIR"] = str(data_dir)
    env["GLASSES_VISIONCLAW_DIR"] = str(visionclaw)  # the live page checks the phone app's access code
    env["PYTHONUTF8"] = "1"
    return env


def missing_setup(data_dir: Path, visionclaw: Path) -> list[str]:
    """What `glasses setup` still has to do, in plain words."""
    problems = []
    if not venv_python(data_dir).exists():
        problems.append("the voice program isn't installed yet")
    gateway = visionclaw / "gateway"
    if not gateway.is_dir():
        problems.append(f"VisionClaw isn't downloaded ({visionclaw})")
    elif not (gateway / "node_modules").is_dir():
        problems.append("VisionClaw's login service isn't installed yet")
    if gateway.is_dir():
        problems += livekit_problems(envfile.read(gateway / ".env"))
    return problems


@dataclass
class Launcher:
    data_dir: Path = field(default_factory=default_data_dir)
    visionclaw: Path = field(default_factory=default_visionclaw_dir)
    root: Path = ROOT
    base_env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    say: Callable[[str], None] = print
    # replaceable in tests
    spawn: Callable[..., int] = staticmethod(spawn)
    port_open: Callable[[int], bool] = staticmethod(port_open)
    sleep: Callable[[float], None] = staticmethod(time.sleep)
    boot_time: Callable[[], float | None] = staticmethod(system_boot_time)
    kill: Callable[[int], None] = staticmethod(kill_tree)
    git: selfcode.Git | None = None  # its own copy of the program (None: the folder it runs from)

    @property
    def stopped_flag(self) -> Path:
        """Exists after a `glasses stop`, so the automatic check doesn't bring it back against your wishes."""
        return self.data_dir / "stopped.flag"

    def stopped_on_purpose(self) -> bool:
        """True if you stopped it since Windows last started (a restart starts it again)."""
        try:
            stopped_at = self.stopped_flag.stat().st_mtime
        except OSError:
            return False
        boot = self.boot_time()
        return boot is None or stopped_at > boot

    @property
    def run_dir(self) -> Path:
        return self.data_dir / "run"

    def pid_file(self, name: str) -> Path:
        return self.run_dir / f"{name}.json"

    def info(self, name: str) -> dict | None:
        """{"pid", "started"} for a process this launcher started and that is still running."""
        try:
            info = json.loads(self.pid_file(name).read_text())
        except (OSError, ValueError):
            return None
        return info if pid_alive(int(info.get("pid", 0))) else None

    def remember(self, name: str, pid: int) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.pid_file(name).write_text(json.dumps({"pid": pid, "started": time.time()}))

    def log(self, name: str) -> Path:
        return self.data_dir / ("voice-console.log" if name == "voice" else f"{name}.log")

    def wait_for(self, check: Callable[[], bool], seconds: float) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check():
                return True
            self.sleep(0.5)
        return check()

    # ---- commands -----------------------------------------------------

    def start(self, project: str | None = None, extra_dirs: list[str] | None = None, quiet: bool = False,
              wait_s: float = 60.0, watch: bool = False) -> int:
        """watch=True is the automatic check: it starts what is missing, unless you stopped it on purpose."""
        say = (lambda _t: None) if quiet or watch else self.say
        if watch and self.stopped_on_purpose():
            return 0
        self.stopped_flag.unlink(missing_ok=True)
        problems = missing_setup(self.data_dir, self.visionclaw)
        if problems:
            for p in problems:
                self.say(f"✗ {p}")
            self.say("  Run: glasses setup")
            return 1
        saved = self._saved_launch()
        project = project or saved.get("project") or str(Path.home() / "Desktop")
        extra_dirs = extra_dirs if extra_dirs is not None else saved.get("extra_dirs", [])
        project, extra_dirs = work_folders(project, extra_dirs, self.say, env=self.base_env or None)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "launch.json").write_text(json.dumps({"project": project, "extra_dirs": extra_dirs}))

        code = 0
        if self.port_open(GATEWAY_PORT):
            say("login service: already running")
        else:
            npm = shutil.which("npm") or "npm"
            pid = self.spawn([npm, "start"], self.visionclaw / "gateway", self._gateway_env(), self.log("gateway"))
            self.remember("gateway", pid)
            if self.wait_for(lambda: self.port_open(GATEWAY_PORT), 40):
                say("login service: started")
            else:
                self.say(f"✗ the login service didn't start. The end of {self.log('gateway')}:")
                self.say(self._tail(self.log("gateway"), 15))
                code = 1

        self._restart_if_due(say)
        if self.info("voice"):
            say("voice: already running")
        elif self._start_voice(project, extra_dirs, wait_s, say):
            selfcode.record_good(self._self_git(), self.data_dir)
        elif self.info("voice"):
            code = 1  # still starting (a slow PC, a slow network): leave it be
        else:
            # It crashed. If a change to its own code did that, go back to the version that started, and try again.
            git = self._self_git()
            note = selfcode.roll_back_after_failed_start(git, self.data_dir)
            if note:
                self.say(f"→ {note}. Trying again...")
                if self._start_voice(project, extra_dirs, wait_s, say):
                    selfcode.record_good(git, self.data_dir)
                else:
                    back = selfcode.put_back_after_rollback(git, self.data_dir)
                    if back:
                        self.say(f"→ {back}.")
                    code = 1
            else:
                code = 1
        if code == 0:
            say("Ready. Start a call from the phone.")
        return code

    def _self_git(self) -> selfcode.Git:
        return self.git or selfcode.Git(self.root)

    def _start_voice(self, project: str, extra_dirs: list[str], wait_s: float, say: Callable[[str], None]) -> bool:
        env = worker_env(self.data_dir, self.visionclaw, self.base_env, project, extra_dirs)
        cmd = [str(venv_python(self.data_dir)), str(self.root / "voice" / "worker.py"), "start"]
        log = self.log("voice")
        size = log.stat().st_size if log.exists() else 0
        pid = self.spawn(cmd, self.root, env, log)
        self.remember("voice", pid)
        # Stop waiting as soon as it is up, or has crashed.
        self.wait_for(lambda: self._registered(log, size) or not self.info("voice"), wait_s)
        if self._registered(log, size):
            say(f"voice: started. Claude Code works in {project}")
            return True
        self.say(f"✗ the voice program didn't finish starting. The end of {log}:")
        self.say(self._tail(log, 15))
        try:
            reason = diagnose_voice_log(log.read_text(encoding="utf-8", errors="replace")[size:])
        except OSError:
            reason = None
        if reason:
            self.say(f"→ {reason}")
        return False

    def _restart_if_due(self, say: Callable[[str], None]) -> None:
        """A change is waiting for a restart (glasses restart --when-free): do it now if no call is going on."""
        if not selfcode.restart_pending(self.data_dir) or selfcode.call_active(self.data_dir):
            return
        info = self.info("voice")
        if info:
            say("voice: restarting so the latest change takes effect")
            self.kill(int(info["pid"]))
            self.pid_file("voice").unlink(missing_ok=True)
        selfcode.clear_restart(self.data_dir)

    def restart(self, when_free: bool = False, quiet: bool = False) -> int:
        """`glasses restart`: the voice program starts again (and picks up changes). when_free waits for no call."""
        if when_free and selfcode.call_active(self.data_dir):
            selfcode.request_restart(self.data_dir, "asked for")
            self.say("A call is going on, so the voice program restarts as soon as it's over (within five minutes).")
            return 0
        info = self.info("voice")
        if info:
            self.kill(int(info["pid"]))
            self.pid_file("voice").unlink(missing_ok=True)
        selfcode.clear_restart(self.data_dir)
        return self.start(quiet=quiet)

    def stop(self) -> int:
        stopped = []
        for name in ("voice", "gateway"):
            info = self.info(name)
            if info:
                self.kill(int(info["pid"]))
                stopped.append(name)
            self.pid_file(name).unlink(missing_ok=True)
        if self.port_open(GATEWAY_PORT) and "gateway" not in stopped:
            self.say("(something else is serving the login service port; it was not started by glasses start, so I left it)")
        self.say("Stopped: " + ", ".join(stopped) if stopped else "Nothing was running.")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.stopped_flag.write_text("stopped on purpose\n")
        return 0

    def status(self) -> dict[str, dict | None]:
        return {"gateway": self.info("gateway") or ({"pid": None, "started": None} if self.port_open(GATEWAY_PORT) else None),
                "voice": self.info("voice")}

    # ---- helpers ------------------------------------------------------

    def _saved_launch(self) -> dict:
        try:
            return json.loads((self.data_dir / "launch.json").read_text())
        except (OSError, ValueError):
            return {}

    def _gateway_env(self) -> dict[str, str]:
        env = dict(self.base_env)
        env["PYTHONUTF8"] = "1"
        return env

    @staticmethod
    def _tail(log: Path, lines: int) -> str:
        """The end of a log, indented, for showing when something didn't start."""
        try:
            text = log.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
        except OSError:
            return "    (no log was written)"
        return "\n".join("    " + line[:300] for line in text) or "    (the log is empty)"

    @staticmethod
    def _registered(log: Path, from_byte: int) -> bool:
        try:
            with open(log, "rb") as f:
                f.seek(from_byte)
                return b"registered worker" in f.read()
        except OSError:
            return False


def code_changed_at(root: Path = ROOT) -> float:
    """When the voice program's own files last changed."""
    newest = 0.0
    for pattern in CODE_FILES:
        for path in (root / "voice").glob(pattern):
            newest = max(newest, path.stat().st_mtime)
    return newest
