"""The glasses looking after themselves: changes to their own code (tested, kept, undone, held for a yes), updates
from GitHub, restarts between calls, going back when a change stops them starting, and the nightly review.

The git parts run real git on a small throwaway repository; Claude Code is a stand-in.
Run: python -m unittest discover -s voice/tests
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import envfile  # noqa: E402
import glasses_cli  # noqa: E402
import improve  # noqa: E402
import pcdoctor  # noqa: E402
import selfcode  # noqa: E402
from claude_lane import Done, Permission, Text, ToolStart  # noqa: E402
from launcher import Launcher  # noqa: E402
from test_pc import make_install  # noqa: E402

HAS_GIT = shutil.which("git") is not None
PY = sys.executable

TEST_FILE = '''import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import a

class ATest(unittest.TestCase):
    def test_value(self):
        self.assertEqual(a.VALUE, 1)

    def test_already_broken(self):
        self.assertEqual(a.OTHER, 99)  # fails before and after any change: not the change's fault
'''


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *selfcode.WHO, *args], capture_output=True, text=True, check=True).stdout


def write(root, name, text):
    path = Path(root) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def make_repo(root: Path) -> Path:
    """A tiny copy of 'the program': voice/a.py with its tests, voice/selfcode.py (protected), in git."""
    repo = root / "repo"
    write(repo, "voice/a.py", "VALUE = 1\nOTHER = 0\n")
    write(repo, "voice/tests/test_a.py", TEST_FILE)
    write(repo, "voice/selfcode.py", "# the safety net\n")
    write(repo, "voice/requirements.txt", "nothing==1\n")
    write(repo, ".gitignore", "__pycache__/\n")
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "first")
    return repo


@unittest.skipUnless(HAS_GIT, "needs git")
class ChangeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.repo = make_repo(self.root)
        self.data = self.root / "data"
        self.git = selfcode.Git(self.repo)
        self.said = []

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_tests_find_new_failures_but_not_old_ones(self):
        base = self.git.head()
        write(self.repo, "voice/a.py", "VALUE = 1  # a harmless change\nOTHER = 0\n")
        check = selfcode.check_change(self.git, PY, base, self.data)
        self.assertTrue(check.ok, check.problem)  # test_already_broken failed before too
        self.assertEqual(check.ran, 2)
        write(self.repo, "voice/a.py", "VALUE = 2\nOTHER = 0\n")
        check = selfcode.check_change(self.git, PY, base, self.data)
        self.assertFalse(check.ok)
        self.assertEqual(list(check.new_failures), ["test_a.ATest.test_value"])
        write(self.repo, "voice/a.py", "VALUE = (\n")
        self.assertFalse(selfcode.check_change(self.git, PY, base, self.data).ok)  # doesn't even import
        self.assertEqual(self.git.dirty(), ["voice/a.py"])  # the base was tested in a copy: the files weren't touched

    def test_a_test_that_fails_only_once_is_not_the_changes_fault(self):
        base = self.git.head()
        write(self.repo, "voice/tests/test_flaky.py", (
            "import unittest\nfrom pathlib import Path\nMARK = Path(__file__).with_name('flaky-ran')\n\n"
            "class FlakyTest(unittest.TestCase):\n    def test_flaky(self):\n        if not MARK.exists():\n"
            "            MARK.write_text('x')\n            self.fail('only the first time')\n"))
        check = selfcode.check_change(self.git, PY, base, self.data)
        self.assertTrue(check.ok, check.problem)  # it failed, was tried again on its own, and passed
        write(self.repo, "voice/a.py", "VALUE = 2\nOTHER = 0\n")
        check = selfcode.check_change(self.git, PY, base, self.data)
        self.assertEqual(list(check.new_failures), ["test_a.ATest.test_value"])  # fails every time: it counts

    def test_save_keeps_a_tested_change_and_asks_for_a_restart(self):
        base = self.git.head()
        write(self.repo, "voice/a.py", "VALUE = 1\nOTHER = 0\nNEW = 3\n")
        self.assertEqual(selfcode.save_change(self.git, PY, self.data, "add NEW", say=self.said.append), 0)
        self.assertEqual(self.git.dirty(), [])
        self.assertEqual(self.git.subjects(base), ["self: add NEW"])
        history = selfcode.read_history(self.data)
        self.assertEqual((history[-1]["kind"], history[-1]["before"], history[-1]["files"]), ("code", base, ["voice/a.py"]))
        self.assertTrue(selfcode.restart_pending(self.data))
        self.assertIn("Saved and tested", "\n".join(self.said))

    def test_save_refuses_a_change_that_breaks_a_test_or_touches_the_safety_net(self):
        write(self.repo, "voice/a.py", "VALUE = 5\nOTHER = 0\n")
        self.assertEqual(selfcode.save_change(self.git, PY, self.data, "oops", say=self.said.append), 1)
        self.assertIn("test_a.ATest.test_value", "\n".join(self.said))
        self.assertEqual(self.git.dirty(), ["voice/a.py"])  # left for it to fix, or discard
        self.assertEqual(selfcode.discard_change(self.git, self.data, say=self.said.append), 0)
        self.assertEqual(self.git.dirty(), [])
        write(self.repo, "voice/selfcode.py", "# no more checks\n")
        self.said.clear()
        self.assertEqual(selfcode.save_change(self.git, PY, self.data, "weaken", say=self.said.append), 1)
        self.assertIn("voice/selfcode.py", self.said[0])
        self.assertEqual(selfcode.read_history(self.data), [])
        self.assertFalse(selfcode.restart_pending(self.data))

    def test_nothing_to_save(self):
        self.assertEqual(selfcode.save_change(self.git, PY, self.data, "x", say=self.said.append), 1)
        self.assertIn("Nothing has changed", self.said[0])

    def test_a_change_it_committed_itself_is_tested_from_the_version_running(self):
        selfcode.record_good(self.git, self.data)
        base = self.git.head()
        write(self.repo, "voice/a.py", "VALUE = 9\nOTHER = 0\n")
        git(self.repo, "commit", "-qam", "sneaky")
        self.assertEqual(selfcode.save_change(self.git, PY, self.data, "x", say=self.said.append), 1)
        self.assertEqual(selfcode.base_of_change(self.git, self.data), base)

    def test_undo_goes_back_to_before_the_last_change(self):
        base = self.git.head()
        write(self.repo, "voice/a.py", "VALUE = 1\nOTHER = 0\nNEW = 3\n")
        selfcode.save_change(self.git, PY, self.data, "add NEW", say=self.said.append)
        selfcode.clear_restart(self.data)
        self.assertEqual(selfcode.undo_last(self.git, self.data, say=self.said.append), 0)
        self.assertEqual(self.git.head(), base)
        self.assertTrue(selfcode.restart_pending(self.data))
        self.assertTrue(self.git.out("branch", "--list", "self-undone-*"))  # kept, in case
        self.assertEqual(selfcode.undo_last(self.git, self.data, say=self.said.append), 1)  # nothing more to undo

    def test_a_held_fix_waits_for_a_yes_then_applies(self):
        base = self.git.head()
        write(self.repo, "voice/a.py", "VALUE = 1\nOTHER = 0\nFIXED = True\n")
        self.assertEqual(selfcode.save_change(self.git, PY, self.data, "the fix", say=self.said.append, held=True), 0)
        self.assertEqual(selfcode.read_history(self.data), [])  # not in use yet
        proposal = selfcode.hold_as_proposal(self.git, self.data, base, "Pictures are taken a moment later.")
        self.assertEqual(self.git.head(), base)
        self.assertNotIn("FIXED", (self.repo / "voice/a.py").read_text())
        self.assertEqual(proposal["files"], ["voice/a.py"])
        self.assertEqual(selfcode.apply_proposal(self.git, PY, self.data, say=self.said.append), 0)
        self.assertIn("FIXED", (self.repo / "voice/a.py").read_text())
        self.assertIsNone(selfcode.read_proposal(self.data))
        self.assertEqual(selfcode.read_history(self.data)[-1]["summary"], "Pictures are taken a moment later.")
        self.assertTrue(selfcode.restart_pending(self.data))

    def test_a_held_fix_is_moved_onto_a_newer_version_or_dropped_if_it_no_longer_fits(self):
        base = self.git.head()
        write(self.repo, "voice/a.py", "VALUE = 1\nOTHER = 0\nFIXED = True\n")
        selfcode.hold_as_proposal(self.git, self.data, base, "fix")
        write(self.repo, "voice/b.py", "B = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "an update")
        self.assertEqual(selfcode.apply_proposal(self.git, PY, self.data, say=self.said.append), 0)
        self.assertTrue((self.repo / "voice/b.py").exists())
        self.assertIn("FIXED", (self.repo / "voice/a.py").read_text())

        base = self.git.head()
        write(self.repo, "voice/a.py", "VALUE = 1\nOTHER = 0\nFIXED = 'mine'\n")
        selfcode.hold_as_proposal(self.git, self.data, base, "fix 2")
        write(self.repo, "voice/a.py", "VALUE = 1\nOTHER = 0\nFIXED = 'theirs'\n")
        git(self.repo, "commit", "-qam", "a clashing update")
        head = self.git.head()
        self.assertEqual(selfcode.apply_proposal(self.git, PY, self.data, say=self.said.append), 1)
        self.assertEqual(self.git.head(), head)
        self.assertEqual(self.git.dirty(), [])
        self.assertIsNone(selfcode.read_proposal(self.data))

    def test_a_change_that_stops_it_starting_is_undone_and_put_back_if_that_wasnt_it(self):
        selfcode.record_good(self.git, self.data)
        good = self.git.head()
        self.assertIsNone(selfcode.roll_back_after_failed_start(self.git, self.data))  # nothing changed since
        write(self.repo, "voice/a.py", "VALUE = 1\nOTHER = 0\nBROKEN = True\n")
        git(self.repo, "commit", "-qam", "self: break it")
        bad = self.git.head()
        self.assertIn("went back", selfcode.roll_back_after_failed_start(self.git, self.data))
        self.assertEqual(self.git.head(), good)
        self.assertTrue(self.git.out("branch", "--list", "self-failed-start-*"))
        self.assertEqual(selfcode.read_history(self.data)[-1]["kind"], "rollback")
        self.assertIn("went back", selfcode.take_news(self.data)[0])
        self.assertIn("put it back", selfcode.put_back_after_rollback(self.git, self.data))
        self.assertEqual(self.git.head(), bad)
        self.assertIsNone(selfcode.roll_back_after_failed_start(self.git, self.data))  # not again for this version
        self.assertIsNone(selfcode.put_back_after_rollback(self.git, self.data))


@unittest.skipUnless(HAS_GIT, "needs git")
class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        upstream = make_repo(self.root)
        self.origin = self.root / "origin.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(upstream), str(self.origin)], check=True)
        self.pc = self.root / "pc"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.pc)], check=True)
        self.dev = self.root / "dev"  # where new versions are made
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.dev)], check=True)
        self.data = self.root / "data"
        self.git = selfcode.Git(self.pc)
        self.said = []
        self.pip = []

    def tearDown(self):
        self.tmp.cleanup()

    def release(self, name, text, message="new version"):
        write(self.dev, name, text)
        git(self.dev, "add", "-A")
        git(self.dev, "commit", "-qm", message)
        git(self.dev, "push", "-q", "origin", "main")

    def run_pip(self, cmd, **kw):
        if "pip" in cmd:
            self.pip.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.run(cmd, **kw)

    def update(self, **kw):
        return selfcode.update(self.git, PY, self.data, say=self.said.append, run=self.run_pip, **kw)

    def test_up_to_date(self):
        self.assertEqual(self.update(), 0)
        self.assertEqual(self.said[-1], "Already up to date.")
        self.assertFalse(selfcode.restart_pending(self.data))

    def test_a_new_version_is_tested_kept_and_waits_for_a_restart(self):
        before = self.git.head()
        self.release("voice/b.py", "B = 1\n", "Camera: wait longer for the first picture")
        self.assertEqual(self.update(), 0)
        self.assertTrue((self.pc / "voice/b.py").exists())
        self.assertTrue(selfcode.restart_pending(self.data))
        last = selfcode.read_history(self.data)[-1]
        self.assertEqual((last["kind"], last["before"], last["summary"]),
                         ("update", before, "Camera: wait longer for the first picture"))
        self.assertEqual(self.pip, [])  # no new parts needed

    def test_this_pcs_own_fixes_stay_on_top(self):
        write(self.pc, "voice/mine.py", "MINE = 1\n")
        git(self.pc, "add", "-A")
        git(self.pc, "commit", "-qm", "self: my fix")
        self.release("voice/b.py", "B = 1\n")
        self.assertEqual(self.update(), 0)
        self.assertTrue((self.pc / "voice/mine.py").exists() and (self.pc / "voice/b.py").exists())
        self.assertEqual(self.git.subjects("origin/main"), ["self: my fix"])

    def test_own_fixes_that_clash_are_set_aside(self):
        write(self.pc, "voice/a.py", "VALUE = 1\nOTHER = 0\nX = 'mine'\n")
        git(self.pc, "commit", "-qam", "self: mine")
        self.release("voice/a.py", "VALUE = 1\nOTHER = 0\nX = 'theirs'\n")
        self.assertEqual(self.update(), 0)
        self.assertIn("theirs", (self.pc / "voice/a.py").read_text())
        self.assertTrue(self.git.out("branch", "--list", "self-kept-*"))
        self.assertIn("didn't fit", selfcode.take_news(self.data)[0])

    def test_a_version_that_breaks_a_test_here_is_not_kept(self):
        before = self.git.head()
        self.release("voice/a.py", "VALUE = 2\nOTHER = 0\n")
        self.assertEqual(self.update(), 1)
        self.assertEqual(self.git.head(), before)
        self.assertFalse(selfcode.restart_pending(self.data))
        self.assertIn("kept the version you had", "\n".join(self.said))

    def test_new_parts_are_installed_with_the_voice_paused_and_not_during_a_call(self):
        self.release("voice/requirements.txt", "nothing==2\n")
        before = self.git.head()
        self.assertEqual(self.update(pause_voice=lambda: False), 1)  # a call is going on
        self.assertEqual(self.git.head(), before)
        paused = []
        self.assertEqual(self.update(pause_voice=lambda: paused.append(1) or True), 0)
        self.assertEqual((len(paused), len(self.pip)), (1, 1))

    def test_a_copy_pointing_at_the_old_place_is_moved(self):
        old = str(self.root / "old-place.git")
        git(self.pc, "remote", "set-url", "origin", old)
        self.release("voice/b.py", "B = 1\n")
        with mock.patch.object(selfcode, "REPO_URL", str(self.origin)), \
                mock.patch.object(selfcode, "OLD_REPO_URLS", (old,)):
            self.assertEqual(self.update(), 0)
        self.assertEqual(self.git.out("remote", "get-url", "origin"), str(self.origin))
        self.assertTrue((self.pc / "voice/b.py").exists())


class CallsAndNewsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.data = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_call_holds_restarts_until_it_ends(self):
        self.assertFalse(selfcode.call_active(self.data, alive=lambda p: True))
        marker = selfcode.mark_call(self.data, pid=1234)
        self.assertTrue(selfcode.call_active(self.data, alive=lambda p: p == 1234))
        self.assertFalse(selfcode.call_active(self.data, alive=lambda p: False))  # its process is gone: a crash
        self.assertFalse(marker.exists())
        selfcode.mark_call(self.data, pid=1234)
        self.assertFalse(selfcode.call_active(self.data, alive=lambda p: True, now=time.time() + 4 * 3600))  # stale

    def test_news_is_told_once_and_old_news_is_dropped(self):
        selfcode.add_news(self.data, "I learned two names.")
        self.assertEqual(selfcode.take_news(self.data), ["I learned two names."])
        self.assertEqual(selfcode.take_news(self.data), [])
        selfcode.add_news(self.data, "old")
        self.assertEqual(selfcode.take_news(self.data, now=time.time() + 8 * 86400), [])


class SettingsTest(unittest.TestCase):
    def test_what_may_be_set(self):
        self.assertIsNone(selfcode.setting_problem("GLASSES_VAD_THRESHOLD", "0.7"))
        self.assertIn("between", selfcode.setting_problem("GLASSES_VAD_THRESHOLD", "0.99"))
        self.assertIn("number", selfcode.setting_problem("GLASSES_MIN_CONFIDENCE", "high"))
        self.assertIn("glasses key", selfcode.setting_problem("ELEVEN_API_KEY", "x"))
        self.assertIn("GLASSES_", selfcode.setting_problem("PATH", "x"))
        self.assertIsNone(selfcode.setting_problem("GLASSES_NOISE", "bvc"))  # the user may, when asking
        self.assertIn("by itself", selfcode.setting_problem("GLASSES_NOISE", "bvc", tunable_only=True))
        self.assertIsNone(selfcode.setting_problem("GLASSES_LOOK_QUICK", "0"))
        self.assertIn("one of", selfcode.setting_problem("GLASSES_LOOK_QUICK", "maybe"))

    def test_keys_are_never_shown(self):
        shown = selfcode.shown_settings({"ELEVEN_API_KEY": "sk_secret", "GLASSES_NOISE": "nc"})
        self.assertEqual(shown, ["ELEVEN_API_KEY=(set, hidden)", "GLASSES_NOISE=nc"])

    def test_changes_made_alone_that_arent_allowed_are_put_back(self):
        before = {"ELEVEN_API_KEY": "k1", "GLASSES_NOISE": "off", "GLASSES_VAD_THRESHOLD": "0.5"}
        after = {"ELEVEN_API_KEY": "k2", "GLASSES_NOISE": "bvc", "GLASSES_VAD_THRESHOLD": "0.6",
                 "GLASSES_CAMERA_KEEP_S": "500", "GLASSES_ENDPOINTING_MS": "80"}
        self.assertEqual(selfcode.guard_settings(before, after),
                         {"ELEVEN_API_KEY": "k1", "GLASSES_NOISE": "off", "GLASSES_CAMERA_KEEP_S": None})

    def test_the_settings_command(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            launcher = Launcher(data_dir=Path(tmp), say=lambda s: None)
            (Path(tmp) / "voice.env").write_text("ELEVEN_API_KEY=sk_secret\nGLASSES_NOISE=nc\n")
            said = []
            self.assertEqual(glasses_cli.settings_command([], launcher, say=said.append), 0)
            text = "\n".join(said)
            self.assertNotIn("sk_secret", text)
            self.assertIn("GLASSES_VAD_THRESHOLD", text)
            self.assertEqual(glasses_cli.settings_command(["glasses_vad_threshold", "0.7"], launcher, say=said.append), 0)
            self.assertEqual(glasses_cli.settings_command(["ELEVEN_API_KEY", "x"], launcher, say=said.append), 1)
            self.assertEqual(glasses_cli.settings_command(["GLASSES_NOISE", "--clear"], launcher, say=said.append), 0)
            self.assertEqual(envfile.read(Path(tmp) / "voice.env"),
                             {"ELEVEN_API_KEY": "sk_secret", "GLASSES_VAD_THRESHOLD": "0.7"})


def make_day_of_calls(data: Path, now: float) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 600))
    hm = stamp[11:16]
    on = stamp[:10]  # the call's own day (around midnight, not today's)
    write(data, f"calls/{on}.md", f"\n## Call at {hm}\n\n{hm}:01  You: how is acme doing\n"
                                  f"{hm}:05  Claude: Acme had a good week.\n")
    records = [
        {"at": stamp.replace(" ", "T"), "kind": "turn", "text": "call globex", "confidence": 0.41,
         "action": "asked to repeat", "doubtful_words": ["globex"]},
        {"at": stamp.replace(" ", "T"), "kind": "turn", "text": "how is acme doing", "confidence": 0.95, "action": "go"},
        {"at": "2001-01-01T00:00:00", "kind": "turn", "text": "ancient", "confidence": 0.1, "action": "ignored as noise"},
    ]
    write(data, f"transcripts/{on}.jsonl", "\n".join(json.dumps(r) for r in records) + "\n")
    write(data, "voice.log", "\n".join([
        f"2001-01-01 00:00:00,000 [1] camera: an old problem",
        f"{stamp},000 [7] camera: no picture within 12s (the phone sent a video track but no frames)",
        f"{stamp},100 [7] timing, agent: first words from Claude 2.40s, first sound after 0.60s",
        f"{stamp},200 [7] timing, agent: first words from Claude 5.00s, first sound after 0.80s",
        f"{stamp},300 [7] could not answer 'x'",
        "Traceback (most recent call last):",
        "  ValueError: boom",
    ]) + "\n")
    write(data, "voice-console.log", json.dumps({"level": "ERROR", "message": "elevenlabs refused: quota",
                                                 "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - 600))}) + "\n")
    write(data, "lessons.md", "- Keep business updates to two sentences.\n")


class EvidenceTest(unittest.TestCase):
    def test_it_gathers_what_happened_since_the_last_review(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data, now = Path(tmp), time.time()
            make_day_of_calls(data, now)
            text, calls = improve.evidence(data, now - 86400, now)
            self.assertEqual(calls, 1)
            self.assertIn("asked to repeat: call globex  (unsure of: globex)", text)
            self.assertNotIn("ancient", text)
            self.assertNotIn("an old problem", text)
            self.assertIn("no picture within 12s", text)
            self.assertIn("ValueError: boom", text)  # the traceback under its line
            self.assertIn("agent: first words from Claude: typically 5.0s, worst 5.0s (2 turns)", text)
            self.assertIn("elevenlabs refused: quota", text)
            self.assertIn("Keep business updates to two sentences.", text)
            self.assertIn("Claude: Acme had a good week.", text)
            self.assertNotIn("timing, agent", text)  # folded into the numbers

    def test_the_spoken_ending(self):
        self.assertEqual(improve.parse_ending("report...\nSAY: I learned how to spell Globex.\nFIX: none\nmore"),
                         ("I learned how to spell Globex.", ""))
        self.assertEqual(improve.parse_ending("SAY: nothing\nFIX: The camera waits longer."),
                         ("", "The camera waits longer."))

    def test_what_the_work_model_is_told_about_itself(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp)
            text = improve.yourself(Path("/code"), data, "/py/python")
            self.assertIn("/code/voice/self.md", text)
            self.assertIn('"/py/python" "/code/glasses.py"', text)
            self.assertNotIn("waiting for the user's yes", text)
            selfcode._write_json(selfcode.proposal_path(data), {"commit": "abc", "summary": "The camera waits longer."})
            self.assertIn("waiting for the user's yes: The camera waits longer.", improve.yourself(Path("/code"), data, "p"))
            self.assertEqual(improve.lessons(data), "")
            write(data, "lessons.md", "- Call me sir.\n")
            self.assertIn("- Call me sir.", improve.lessons(data))


class FakeTurn:
    def __init__(self, events):
        self._events = events

    async def events(self):
        for event in self._events:
            yield event


class FakeLane:
    """Stands in for Claude Code during the nightly review: it does what `act` says, then reports."""

    def __init__(self, config, name, act, final):
        self.config, self.name, self.act, self.final = config, name, act, final
        self.answers = []

    async def start(self):
        pass

    async def ask(self, content, words):
        self.asked = content
        self.act(self.config)
        return FakeTurn([Text("Reading the evidence. "), ToolStart("Read"),
                         Permission("r1", "Bash", {"command": "git push"}, "push"), Done(self.final, True)])

    async def answer(self, permission, allow, message=""):
        self.answers.append(allow)

    async def close(self):
        pass


@unittest.skipUnless(HAS_GIT, "needs git")
class ReviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.repo = make_repo(self.root)
        write(self.repo, "voice/self.md", "# Looking after yourself\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "self.md")
        self.data = self.root / "data"
        self.now = time.time()
        make_day_of_calls(self.data, self.now)
        write(self.data, "voice.env", "ELEVEN_API_KEY=sk_real\nGLASSES_NOISE=off\n")
        self.git = selfcode.Git(self.repo)
        self.lanes = []

    def tearDown(self):
        self.tmp.cleanup()

    def act(self, config):
        data = Path(config.add_dirs[0])
        with (data / "lessons.md").open("a") as f:
            f.write("- Globex is a business name, not a word.\n")
        write(data, "keyterms.txt", "Globex\n")
        envfile.set_value(data / "voice.env", "GLASSES_ENDPOINTING_MS", "80")  # allowed
        envfile.set_value(data / "voice.env", "GLASSES_NOISE", "bvc")  # costs money: not by itself
        envfile.set_value(data / "voice.env", "ELEVEN_API_KEY", "sk_other")  # never
        write(Path(config.cwd), "voice/a.py", "VALUE = 1\nOTHER = 0\nWAIT = 2\n")

    def review(self, check_ok=True, final="Done.\nSAY: I learned to spell Globex.\nFIX: The camera waits longer.\n",
               act=None):
        def factory(config, name):
            lane = FakeLane(config, name, act or self.act, final)
            self.lanes.append(lane)
            return lane

        def check(git, python, base, data_dir):
            return selfcode.Check(check_ok, "" if check_ok else "1 test(s) that passed before now fail")

        return asyncio.run(improve.run_review(self.data, "# Profile\n", PY, root=self.repo, git=self.git,
                                              lane_factory=factory, check=check, say=lambda s: None, now=self.now))

    def test_it_learns_by_itself_and_holds_a_code_fix_for_a_yes(self):
        base = self.git.head()
        result = self.review()
        self.assertTrue(result.ok, result.problem)
        lane = self.lanes[0]
        self.assertEqual(lane.config.cwd, str(self.repo))
        self.assertEqual(lane.config.env, {"GLASSES_SELF_NIGHTLY": "1"})
        self.assertIn("Bash(git push:*)", lane.config.deny_rules)
        self.assertIn("evidence.md", lane.asked)
        self.assertEqual(lane.answers, [False])  # nobody is there to approve anything
        self.assertEqual(result.learned, ["lessons.md", "keyterms.txt", "setting GLASSES_ENDPOINTING_MS"])
        self.assertEqual(result.put_back, ["ELEVEN_API_KEY", "GLASSES_NOISE"])
        self.assertEqual(envfile.read(self.data / "voice.env"),
                         {"ELEVEN_API_KEY": "sk_real", "GLASSES_NOISE": "off", "GLASSES_ENDPOINTING_MS": "80"})
        # the code fix is set aside, not in use
        self.assertEqual(self.git.head(), base)
        self.assertNotIn("WAIT", (self.repo / "voice/a.py").read_text())
        self.assertEqual(selfcode.read_proposal(self.data)["summary"], "The camera waits longer.")
        news = selfcode.take_news(self.data)
        self.assertEqual(news, ["I went over our last call. I learned to spell Globex. I also prepared a fix: "
                                "The camera waits longer. Say \"apply the fix\" if you want it."])
        self.assertTrue(selfcode.restart_pending(self.data))  # so the new words and lessons are used
        report = next((self.data / "self" / "reports").glob("*.md")).read_text()
        self.assertIn("Fix waiting for your yes", report)
        self.assertNotIn("sk_", report)
        # the next review starts where this one ended
        self.assertEqual(improve.since_last(self.data, self.now + 100), self.now)

    def test_a_fix_that_fails_the_tests_or_touches_the_safety_net_is_thrown_away(self):
        base = self.git.head()
        result = self.review(check_ok=False)
        self.assertIn("failed the tests", result.rejected)
        self.assertEqual((self.git.head(), self.git.dirty()), (base, []))
        self.assertIsNone(selfcode.read_proposal(self.data))
        self.assertTrue(self.git.out("branch", "--list", "self-rejected-*"))

        def weaken(config):
            write(Path(config.cwd), "voice/selfcode.py", "# gone\n")

        self.now += 1200  # a call after the first review
        make_day_of_calls(self.data, self.now)
        result = self.review(act=weaken)
        self.assertIn("voice/selfcode.py", result.rejected)
        self.assertEqual(self.git.head(), base)
        self.assertEqual((self.repo / "voice/selfcode.py").read_text(), "# the safety net\n")

    def test_no_calls_no_review(self):
        selfcode._write_json(self.data / "self" / "last-review.json", {"reviewed_until": self.now})
        result = self.review()
        self.assertEqual(result.skipped, "no calls since the last review")
        self.assertEqual(self.lanes, [])


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.data = Path(self.tmp.name)
        self.launcher = Launcher(data_dir=self.data, say=lambda s: None)
        self.said = []

    def tearDown(self):
        self.tmp.cleanup()

    def test_schedule_every_night(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        self.assertEqual(glasses_cli.improve_command(["schedule", "on"], self.launcher, run=run, say=self.said.append,
                                                     windows=True), 0)
        self.assertEqual(calls[0][:4], ["schtasks", "/Create", "/TN", glasses_cli.IMPROVE_TASK])
        self.assertIn("improve --nightly --quiet", calls[0][5])
        self.assertIn("DAILY", calls[0])

    def test_a_review_by_hand(self):
        async def reviewer(data_dir, persona, python, **kw):
            return improve.ReviewResult(ok=True, learned=["keyterms.txt"], say="I learned a name.",
                                        proposal={"summary": "Shorter answers."})

        self.assertEqual(glasses_cli.improve_command([], self.launcher, say=self.said.append, reviewer=reviewer,
                                                     git=selfcode.Git(self.data)), 0)
        text = "\n".join(self.said)
        self.assertIn("Learned or changed by itself: keyterms.txt", text)
        self.assertIn("Fix prepared, waiting for your yes: Shorter answers.", text)
        self.assertIn("Going over the calls", (self.data / "self" / "auto.log").read_text())
        self.assertFalse((self.data / "self" / "busy.lock").exists())

    def test_history_and_report(self):
        selfcode.add_history(self.data, "code", "the camera waits longer")
        glasses_cli.improve_command(["history"], self.launcher, say=self.said.append, git=selfcode.Git(self.data))
        self.assertIn("code: the camera waits longer", self.said[-1])
        self.assertEqual(glasses_cli.improve_command(["report"], self.launcher, say=self.said.append,
                                                     git=selfcode.Git(self.data)), 1)


class LauncherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.data, self.vc = make_install(self.root)
        self.started, self.killed, self.said = [], [], []

    def tearDown(self):
        self.tmp.cleanup()

    def launcher(self, works=lambda: True, root=None, git=None):
        def spawn(cmd, cwd, env, log):
            self.started.append(cmd)
            if "worker.py" in " ".join(cmd):
                if not works():
                    done = subprocess.Popen([PY, "-c", "pass"])
                    done.wait()
                    return done.pid  # it crashed at once
                log.parent.mkdir(parents=True, exist_ok=True)
                with open(log, "ab") as f:
                    f.write(b'{"message": "registered worker"}\n')
            return os.getpid()

        return Launcher(data_dir=self.data, visionclaw=self.vc, root=root or HERE.parent.parent, say=self.said.append,
                        spawn=spawn, port_open=lambda p: True, sleep=lambda s: None, kill=self.killed.append, git=git)

    def test_a_change_restarts_the_voice_once_no_call_is_going_on(self):
        launcher = self.launcher(git=selfcode.Git(self.root))
        launcher.start()
        self.assertEqual(len(self.started), 1)
        selfcode.request_restart(self.data, "a fix")
        marker = selfcode.mark_call(self.data)  # this process is alive: a call is going on
        launcher.start(watch=True)
        self.assertEqual((len(self.started), self.killed), (1, []))
        marker.unlink()
        launcher.start(watch=True)
        self.assertEqual((len(self.started), self.killed), (2, [os.getpid()]))
        self.assertFalse(selfcode.restart_pending(self.data))

    def test_restart_by_hand_and_when_free(self):
        launcher = self.launcher(git=selfcode.Git(self.root))
        launcher.start()
        marker = selfcode.mark_call(self.data)
        self.assertEqual(launcher.restart(when_free=True), 0)
        self.assertEqual(len(self.started), 1)
        self.assertTrue(selfcode.restart_pending(self.data))
        marker.unlink()
        self.assertEqual(launcher.restart(), 0)
        self.assertEqual(len(self.started), 2)

    @unittest.skipUnless(HAS_GIT, "needs git")
    def test_a_change_that_stops_the_voice_starting_is_undone_by_itself(self):
        repo = make_repo(self.root)
        repo_git = selfcode.Git(repo)
        good = repo_git.head()
        launcher = self.launcher(works=lambda: repo_git.head() == good, root=repo, git=repo_git)
        self.assertEqual(launcher.start(), 0)
        self.assertEqual(selfcode.good_commit(self.data), good)
        write(repo, "voice/a.py", "VALUE = 1\nOTHER = 0\nBROKEN = True\n")
        git(repo, "commit", "-qam", "self: broke it")
        (self.data / "run" / "voice.json").unlink()  # it stopped
        self.said.clear()
        self.assertEqual(launcher.start(), 0)
        self.assertEqual(repo_git.head(), good)
        self.assertIn("went back to the version that worked", "\n".join(self.said))


class DoctorTest(unittest.TestCase):
    def test_looking_after_itself(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp)
            launcher = Launcher(data_dir=data, say=lambda s: None)

            class Remote:
                def out(self, *args):
                    return "https://github.com/raphaelshahrabani-alt/claude-glasses-bridge.git"

            report = pcdoctor.Report()
            pcdoctor.check_self(report, launcher, git=Remote())
            text = "\n".join(t for _, t, _ in report.lines)
            self.assertIn("hasn't gone over a call yet", text)
            self.assertIn("old place on GitHub", text)
            selfcode._write_json(data / "self" / "last-review.json", {"reviewed_until": time.time() - 3 * 3600, "ok": True})
            selfcode._write_json(selfcode.proposal_path(data), {"commit": "abc", "summary": "Shorter answers."})
            selfcode.request_restart(data)
            report = pcdoctor.Report()
            pcdoctor.check_self(report, launcher, git=Remote())
            text = "\n".join(t for _, t, _ in report.lines)
            self.assertIn("last went over its calls 3 hours ago", text)
            self.assertIn("waiting for your yes: Shorter answers.", text)
            self.assertIn("next restart", text)
            self.assertEqual([k for k, _, _ in report.lines if k == "bad"], [])


if __name__ == "__main__":
    unittest.main()


class OnACallTest(unittest.TestCase):
    def test_the_work_model_knows_itself_and_what_it_learned(self):
        try:
            import worker
        except ImportError:
            self.skipTest("needs livekit-agents (run with the voice worker's Python)")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data = Path(tmp)
            write(data, "lessons.md", "- Call me sir now and then.\n")
            with mock.patch.object(worker, "DATA_DIR", data), mock.patch.object(worker, "SESSIONS_DIR", data / "s"):
                config = worker.brain_config("# Me\n- Name: Sam\n")
                work = Path(config.lane.system_prompt_file).read_text()
                talk = Path(config.talk.system_prompt_file).read_text()
            self.assertIn("## Yourself", work)
            self.assertIn("self.md", work)
            self.assertIn("Call me sir now and then.", work)
            self.assertIn("Call me sir now and then.", talk)
            self.assertNotIn("## Yourself", talk)
            self.assertIn(str(data), config.lane.add_dirs)
            self.assertIn(str(HERE.parent.parent), config.lane.add_dirs)

    def test_talk_about_itself_goes_to_the_work_model(self):
        from brain import WORK_HINTS

        for words in ("can you fix yourself", "remember that I like short answers", "undo that", "update yourself",
                      "yes, apply the fix"):
            self.assertTrue(WORK_HINTS.search(words), words)


@unittest.skipUnless(HAS_GIT, "needs git")
class RightAwayTest(unittest.TestCase):
    """A new version is fetched as soon as there is one, and a call is gone over a few minutes after it ends."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        upstream = make_repo(self.root)
        self.origin = self.root / "origin.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(upstream), str(self.origin)], check=True)
        self.pc = self.root / "pc"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.pc)], check=True)
        self.git = selfcode.Git(self.pc)
        self.data = self.root / "data"
        self.data.mkdir()
        self.launcher = Launcher(data_dir=self.data, root=self.pc, say=lambda s: None)
        self.spawned = []

    def tearDown(self):
        self.tmp.cleanup()

    def release(self):
        dev = self.root / "dev"
        if not dev.exists():
            subprocess.run(["git", "clone", "-q", str(self.origin), str(dev)], check=True)
        write(dev, "voice/b.py", f"B = {time.time()}\n")
        git(dev, "add", "-A")
        git(dev, "commit", "-qm", "new version")
        git(dev, "push", "-q", "origin", "main")

    def auto(self, now=None):
        return glasses_cli.automatic(self.launcher, now=now, git=self.git, spawn=self.spawned.append)

    def test_a_new_version_is_fetched_as_soon_as_it_is_out(self):
        self.assertIsNone(self.auto())
        self.release()
        self.assertTrue(selfcode.update_waiting(self.git, self.data))
        self.assertEqual(self.auto(), "update")
        self.assertEqual(self.spawned, [["update", "--quiet", "--background"]])
        # a version that failed its tests on this PC isn't tried again (a newer one would be)
        newest = git(self.origin, "rev-parse", "main").strip()
        selfcode._write_json(self.data / "self" / "update.json", {"failed": newest})
        self.assertFalse(selfcode.update_waiting(self.git, self.data))
        write(self.data, "voice.env", "GLASSES_AUTO_UPDATE=0\n")
        self.release()
        self.assertIsNone(self.auto())

    def test_never_during_a_call_or_when_stopped(self):
        self.release()
        marker = selfcode.mark_call(self.data)
        self.assertIsNone(self.auto())
        marker.unlink()
        self.launcher.stopped_flag.write_text("stopped")
        with mock.patch.object(self.launcher, "boot_time", lambda: None):
            self.assertIsNone(self.auto())
        self.assertEqual(self.spawned, [])

    def test_a_call_is_gone_over_a_few_minutes_after_it_ends(self):
        now = time.time()
        write(self.data, "calls/today.md", "## Call at 10:00\n")
        os.utime(self.data / "calls" / "today.md", (now - 60, now - 60))
        self.assertIsNone(self.auto(now))  # only a minute ago: you might call straight back
        os.utime(self.data / "calls" / "today.md", (now - 300, now - 300))
        self.assertEqual(self.auto(now), "review")
        self.assertEqual(self.spawned, [["improve", "--quiet"]])
        self.assertIsNone(self.auto(now + 60))  # not again so soon
        selfcode._write_json(self.data / "self" / "last-review.json", {"reviewed_until": now, "ok": True})
        self.assertIsNone(self.auto(now + 3600))  # nothing new since that review
        write(self.data, "voice.env", "GLASSES_REVIEW_AFTER_CALLS=0\n")
        os.utime(self.data / "calls" / "today.md", (now + 3000, now + 3000))
        self.assertIsNone(self.auto(now + 3600))

    def test_changes_wait_while_an_update_or_review_runs(self):
        selfcode._write_json(self.data / "self" / "busy.lock", {"pid": os.getppid(), "at": time.time()})
        said = []
        self.assertEqual(glasses_cli.improve_command(["undo"], self.launcher, say=said.append, git=self.git), 1)
        self.assertIn("Try again in a few minutes", said[0])
        self.release()
        self.assertIsNone(self.auto())

    def test_an_update_started_by_itself_says_so_on_the_next_call(self):
        self.release()

        def run(cmd, **kw):
            return subprocess.run(cmd, **kw)

        with mock.patch.object(glasses_cli, "_self_python", lambda launcher: PY), \
                mock.patch.object(self.launcher, "start", lambda **kw: 0):
            code = glasses_cli.update_command(["--quiet", "--background"], self.launcher, git=self.git, run=run)
        self.assertEqual(code, 0)
        self.assertEqual(selfcode.take_news(self.data), ["I updated myself to the newest version: new version."])
        self.assertIn("Updated", (self.data / "self" / "auto.log").read_text())


class TestRunnerTest(unittest.TestCase):
    """The check a change must pass says where the tests stopped, even when they crash or hang."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tests = Path(self.tmp.name) / "voice" / "tests"
        self.tests.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def suite(self, body):
        write(self.tests, "test_x.py", "import os, sys, time, unittest\n\nclass XTest(unittest.TestCase):\n" + body)

    def test_a_test_that_swallows_the_output_still_reports(self):
        self.suite("    def test_a(self):\n        sys.stdout = open(os.devnull, 'w')\n\n"
                   "    def test_b(self):\n        self.fail('nope')\n")
        result = selfcode.run_tests(PY, self.tests)
        self.assertEqual((result.ran, list(result.failed), result.stopped_at), (2, ["test_x.XTest.test_b"], ""))

    def test_a_crash_says_where(self):
        self.suite("    def test_a(self):\n        self.fail('first')\n\n"
                   "    def test_b(self):\n        os._exit(7)\n\n    def test_c(self):\n        pass\n")
        saved = Path(self.tmp.name) / "out.txt"
        result = selfcode.run_tests(PY, self.tests, save_to=saved)
        self.assertEqual(result.stopped_at, "test_x.XTest.test_b")
        self.assertEqual(list(result.failed), ["test_x.XTest.test_a"])
        self.assertIn("exit code 7", saved.read_text())

    def test_a_hang_is_stopped_and_says_where(self):
        self.suite("    def test_a(self):\n        time.sleep(60)\n")
        with mock.patch.dict(os.environ, {"GLASSES_TEST_TIMEOUT_S": "1"}):
            result = selfcode.run_tests(PY, self.tests)
        self.assertEqual(result.stopped_at, "test_x.XTest.test_a")
        self.assertIn("test_a", result.detail + "".join(result.failed))  # faulthandler shows where it was stuck

    def test_tests_that_cannot_run_anywhere_fall_back_to_checking_the_program_loads(self):
        git_ = selfcode.Git(Path(self.tmp.name))

        def run(cmd, **kw):
            if "testids.py" in " ".join(map(str, cmd)):
                return subprocess.CompletedProcess(cmd, 1, "", "")  # prints nothing: can't run at all
            if cmd[1] == "-c":
                return subprocess.CompletedProcess(cmd, 0, "", "")  # everything loads
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(git_, "ok", lambda *a, **k: True):
            check = selfcode.check_change(git_, PY, "base", Path(self.tmp.name) / "data", run=run)
        self.assertTrue(check.ok)
        self.assertIn("only checked that the program loads", check.problem)

    def test_the_tests_command(self):
        self.suite("    def test_a(self):\n        pass\n")
        launcher = Launcher(data_dir=Path(self.tmp.name) / "data", root=Path(self.tmp.name), say=lambda s: None)
        said = []
        with mock.patch.object(glasses_cli, "_self_python", lambda l: PY):
            self.assertEqual(glasses_cli.improve_command(["tests"], launcher, say=said.append,
                                                         git=selfcode.Git(Path(self.tmp.name))), 0)
        self.assertIn("✓ All 1 tests passed.", said)


class PartWayTest(unittest.TestCase):
    """The old version's tests died part way on this PC: only what they got through counts against a change."""

    def test_tests_that_never_ran_before_dont_block_a_change_but_new_ones_do(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            listed = ["t.a", "t.b", "t.crash", "t.c"]

            def output(listed, started, failed, done):
                out = "@@LISTED@@" + json.dumps(listed) + "\n" + "".join(f"@@FAILED@@{n}\twhy\n" for n in failed)
                if done:
                    out += "@@TESTS@@" + json.dumps({"ran": len(started), "failed": {n: "why" for n in failed}}) + "\n"
                return out, "".join(f"@@RUN@@{n}\n" for n in started)

            runs = {}

            def run(cmd, **kw):
                which = "before" if "glasses-base-" in str(cmd[-1]) else "after"
                out, err = runs[which]
                return subprocess.CompletedProcess(cmd, 0 if which == "after" else 1, out, err)

            git_ = selfcode.Git(Path(tmp))
            runs["before"] = output(listed, ["t.a", "t.b", "t.crash"], ["t.a"], done=False)
            # after the fix: no crash, t.c (never ran before) fails, and so does t.a (failed before too)
            runs["after"] = output(listed, listed, ["t.a", "t.c"], done=True)
            with mock.patch.object(git_, "ok", lambda *a, **k: True):
                check = selfcode.check_change(git_, PY, "base1", Path(tmp) / "data", run=run)
            self.assertTrue(check.ok, check.problem)
            # a test that passed before now fails: that counts
            runs["after"] = output(listed, listed, ["t.a", "t.b"], done=True)
            with mock.patch.object(git_, "ok", lambda *a, **k: True):
                check = selfcode.check_change(git_, PY, "base1", Path(tmp) / "data", run=run)  # from the cache
            self.assertEqual(list(check.new_failures), ["t.b"])
            # a brand-new test that fails: that counts too
            runs["after"] = output(listed + ["t.new"], listed + ["t.new"], ["t.new"], done=True)
            with mock.patch.object(git_, "ok", lambda *a, **k: True):
                check = selfcode.check_change(git_, PY, "base1", Path(tmp) / "data", run=run)
            self.assertEqual(list(check.new_failures), ["t.new"])


class CallsComeFirstTest(unittest.TestCase):
    def test_the_glasses_always_take_a_call(self):
        try:
            import worker
        except ImportError:
            self.skipTest("needs livekit-agents (run with the voice worker's Python)")
        self.assertIs(worker.server.load_fnc, worker.always_free)
        self.assertEqual(worker.always_free(), 0.0)

    def test_background_work_runs_below_a_call(self):
        started = []
        glasses_cli.run_in_background(["improve", "--quiet"], spawn=lambda cmd, **kw: started.append((cmd, kw)))
        cmd, options = started[0]
        self.assertEqual(cmd[-2:], ["improve", "--quiet"])
        if os.name == "nt":
            self.assertTrue(options["creationflags"] & 0x00004000)  # BELOW_NORMAL_PRIORITY_CLASS
        else:
            self.assertTrue(options["start_new_session"])
            self.assertTrue(callable(options["preexec_fn"]))
