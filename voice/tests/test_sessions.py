"""Past Claude Code sessions as short summaries: reading them, hiding secrets, moving them to the PC."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import glasses_cli  # noqa: E402
import knowledge  # noqa: E402
import sessions  # noqa: E402
from launcher import Launcher  # noqa: E402


def line(kind, content, **extra):
    record = {"type": kind, "message": {"role": kind, "content": content}, "timestamp": "2026-10-20T14:03:11.000Z",
              "sessionId": "abc", "cwd": "/Users/me/Desktop/shop-site", "gitBranch": "main", "isSidechain": False}
    record.update(extra)
    return json.dumps(record)


def transcript(*lines):
    return "\n".join(lines) + "\n"


GOOD = transcript(
    json.dumps({"type": "summary", "summary": "Fix the checkout bug", "leafUuid": "x"}),
    line("user", "The checkout page crashes when the cart is empty. My api key is sk-live-abcdef1234567890abcdef."),
    line("assistant", [{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "I found it: the total is read before the cart loads."},
                       {"type": "tool_use", "id": "t1", "name": "Edit", "input": {"file_path": "x.ts"}}]),
    line("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "File edited"}]),
    line("assistant", [{"type": "text", "text": "Fixed, and added a test."}], timestamp="2026-10-20T14:09:00.000Z"),
    line("user", "<command-name>/clear</command-name>"),
    line("user", "Great. Now deploy it, token: ghp_abcdefghijklmnopqrstuvwxyz0123456789."),
    line("user", "side conversation", isSidechain=True),
    line("user", "meta note", isMeta=True),
)


class ReadingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text, folder="-Users-me-Desktop-shop-site"):
        path = self.root / "projects" / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_session_is_read_without_tool_noise_and_without_secrets(self):
        session = sessions.read_session(self.write("abc12345-0000.jsonl", GOOD))
        self.assertEqual(session.title, "Fix the checkout bug")
        self.assertEqual(session.project, "shop-site")
        self.assertEqual(session.branch, "main")
        self.assertEqual([who for who, _t in session.turns], ["You", "Claude", "Claude", "You"])  # no tool results, commands, side chats
        text = sessions.render(session)
        self.assertIn("The checkout page crashes when the cart is empty.", text)
        self.assertIn("Fixed, and added a test.", text)
        self.assertNotIn("sk-live", text)
        self.assertNotIn("ghp_", text)
        self.assertIn("[hidden]", text)
        self.assertNotIn("hmm", text)
        self.assertIn("Date: 2026-10-20 14:03\n", text)

    def test_a_one_line_session_is_not_worth_keeping(self):
        self.assertIsNone(sessions.read_session(self.write("short.jsonl", transcript(line("user", "hi")))))
        self.assertIsNone(sessions.read_session(self.write("junk.jsonl", "not json\n{broken")))

    def test_secrets_are_hidden_in_many_shapes(self):
        samples = ["sk-ant-api03-abcdefghijklmnop", "sk_live_abcdefghijklmnopqrstuv", "xoxb-1234567890-abcdef",
                   "AIzaSyA1234567890abcdefghijklmnopqrstu", "password: hunter2hunter", 'API_KEY="abcdef123456"',
                   "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijk"]
        for sample in samples:
            self.assertNotIn(sample.split()[-1].strip('"'), sessions.redact(f"here: {sample} thanks"), sample)
        self.assertEqual(sessions.redact("plain words about tokens and passwords"), "plain words about tokens and passwords")

    def test_a_very_long_conversation_is_shortened_in_the_middle(self):
        lines = [line("user", f"question {n} " + "word " * 100) for n in range(60)]
        path = self.write("long.jsonl", transcript(*lines))
        text = sessions.render(sessions.read_session(path), cap=5000)
        self.assertLessEqual(len(text), 5200)
        self.assertIn("question 0", text)
        self.assertIn("question 59", text)
        self.assertIn("middle of the conversation left out", text)

    def test_export_digests_every_session_once_and_skips_what_is_already_there(self):
        self.write("abc12345-0000.jsonl", GOOD)
        self.write("def67890-1111.jsonl", GOOD.replace("shop-site", "poker-tracker"), folder="-Users-me-Desktop-poker-tracker")
        self.write("tiny.jsonl", transcript(line("user", "hi")))
        out = self.root / "out"
        stats = sessions.export(self.root / "projects", out)
        self.assertEqual((stats.written, stats.empty), (2, 1))
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["poker-tracker", "shop-site"])
        self.assertTrue((out / "shop-site" / "2026-10-20-abc12345.md").exists())
        again = sessions.export(self.root / "projects", out)
        self.assertEqual((again.written, again.skipped), (0, 2))

    def test_projects_about_secrets_are_never_exported(self):
        self.write("aaa11111.jsonl", GOOD.replace("shop-site", "secrets"), folder="-Users-me-secrets")
        self.write("bbb22222.jsonl", GOOD.replace("shop-site", "api-keys"), folder="-Users-me-api-keys")
        self.write("ccc33333.jsonl", GOOD)
        stats = sessions.export(self.root / "projects", self.root / "out")
        self.assertEqual((stats.written, stats.private), (1, 2))
        self.assertEqual([p.name for p in (self.root / "out").iterdir()], ["shop-site"])

    def test_export_can_be_limited_to_recent_sessions(self):
        old = self.write("old11111.jsonl", GOOD)
        os.utime(old, (time.time() - 90 * 86400, time.time() - 90 * 86400))
        self.write("new22222.jsonl", GOOD)
        stats = sessions.export(self.root / "projects", self.root / "out", days=30)
        self.assertEqual(stats.written, 1)

    def test_the_command_line_exports_and_zips(self):
        self.write("abc12345-0000.jsonl", GOOD)
        real = Path.home
        Path.home = classmethod(lambda cls: self.root)  # the "home" of this test
        (self.root / ".claude").mkdir()
        try:
            (self.root / ".claude" / "projects").symlink_to(self.root / "projects")
        except OSError:  # Windows allows folder shortcuts only in developer mode: a copy does as well here
            shutil.copytree(self.root / "projects", self.root / ".claude" / "projects")
        try:
            self.assertEqual(sessions.main(["export", str(self.root / "pcout"), "--zip"]), 0)
        finally:
            Path.home = real
        self.assertTrue((self.root / "pcout.zip").exists())
        with zipfile.ZipFile(self.root / "pcout.zip") as z:
            self.assertTrue(any(n.endswith("2026-10-20-abc12345.md") for n in z.namelist()))


class BothMachinesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, folder, name, text):
        path = self.root / "claude" / "projects" / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_the_assistants_own_housekeeping_is_not_mistaken_for_work(self):
        warm = transcript(line("user", "(Automatic warm-up at the start of a call, not from the user. Reply with just: ok)"),
                          line("assistant", [{"type": "text", "text": "ok"}]), line("user", "x"), line("user", "y"))
        notes = transcript(line("user", "Update the notes on all of my businesses now. Follow your instructions."),
                           line("user", "more"), line("user", "and more"))
        self.assertIsNone(sessions.read_session(self.write("-a", "warm.jsonl", warm)))
        self.assertIsNone(sessions.read_session(self.write("-a", "notes.jsonl", notes)))

    def test_a_request_from_the_glasses_keeps_what_was_said_not_the_background(self):
        call = transcript(
            line("user", "[Context, not said just now]\nEarlier calls: lots of old talk\n\n[The user just said]\nwhat's new with the shop\n\n"
                         "(The user already heard a quick \"on it\", so don't acknowledge again: start with what you're doing or the answer.)"),
            line("assistant", [{"type": "text", "text": "Two new orders today."}]),
            line("user", "[The user just said]\nand the refunds?"))
        session = sessions.read_session(self.write("-C--Users-me-Documents", "call.jsonl", call))
        said = [t for who, t in session.turns if who == "You"]
        self.assertEqual(said, ["what's new with the shop", "and the refunds?"])

    def test_agents_skills_and_commands_travel_but_settings_and_logins_never_do(self):
        claude = self.root / "claude"
        (claude / "agents").mkdir(parents=True)
        (claude / "agents" / "social-media-manager.md").write_text("You manage my socials.\n")
        (claude / "skills" / "slideshows").mkdir(parents=True)
        (claude / "skills" / "slideshows" / "SKILL.md").write_text("Make slideshows.\n")
        (claude / "commands").mkdir()
        (claude / "commands" / "brief.md").write_text("Brief me.\n")
        (claude / "CLAUDE.md").write_text("Be brief.\n")
        (claude / "settings.json").write_text('{"token": "secret"}')
        (claude / ".credentials.json").write_text("secret")
        (claude / "agents" / ".hidden.md").write_text("no")
        out = self.root / "out"
        self.assertEqual(sessions.export_config(claude, out), 4)
        exported = sorted(str(p.relative_to(out)).replace("\\", "/") for p in out.rglob("*") if p.is_file())
        self.assertEqual(exported, ["_claude-config/CLAUDE.md", "_claude-config/agents/social-media-manager.md",
                                    "_claude-config/commands/brief.md", "_claude-config/skills/slideshows/SKILL.md"])
        # on the PC: installed next to what is there, without replacing anything
        pc = self.root / "pc-claude"
        (pc / "commands").mkdir(parents=True)
        (pc / "commands" / "brief.md").write_text("The PC's own brief.\n")
        stats = sessions.import_digests(out, self.root / "sessions", claude_dir=pc)
        self.assertEqual((stats.config_installed, stats.config_skipped), (3, 1))
        self.assertEqual((pc / "agents" / "social-media-manager.md").read_text(), "You manage my socials.\n")
        self.assertEqual((pc / "commands" / "brief.md").read_text(), "The PC's own brief.\n")
        self.assertFalse((pc / "settings.json").exists())

    def test_config_in_a_zip_cannot_escape_the_claude_folder(self):
        archive = self.root / "mac.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("_claude-config/agents/ok.md", "fine")
            z.writestr("_claude-config/../../evil.md", "x")
            z.writestr("_claude-config/settings.json", "x")
            z.writestr("_claude-config/agents/../../../evil2.md", "x")
        pc = self.root / "pc-claude"
        stats = sessions.import_digests(archive, self.root / "sessions", claude_dir=pc)
        self.assertEqual(stats.config_installed, 1)
        self.assertTrue((pc / "agents" / "ok.md").exists())
        self.assertFalse(any(p.name.startswith("evil") for p in self.root.rglob("*")))

    def test_the_mac_job_exports_every_morning(self):
        import plistlib

        data = plistlib.loads(sessions.schedule_plist(Path("/Users/me/Google Drive/claude-sessions"), 120, True,
                                                      "/usr/bin/python3", "/x/sessions.py", Path("/tmp/log")))
        self.assertEqual(data["ProgramArguments"], ["/usr/bin/python3", "/x/sessions.py", "export",
                                                    str(Path("/Users/me/Google Drive/claude-sessions")), "--days", "120",
                                                    "--with-config"])
        self.assertEqual(data["StartInterval"], 1800)  # every half hour while the Mac is on
        self.assertNotIn("StartCalendarInterval", data)
        self.assertTrue(data["RunAtLoad"])
        calls = []
        job = sessions.schedule(self.root / "drive", home=self.root, run=lambda cmd, **k: calls.append(cmd))
        self.assertTrue(job.exists())
        self.assertEqual(calls[-1][:3], ["launchctl", "load", "-w"])
        self.assertTrue(sessions.unschedule(home=self.root, run=lambda cmd, **k: calls.append(cmd)))
        self.assertFalse(job.exists())
        self.assertFalse(sessions.unschedule(home=self.root, run=lambda cmd, **k: None))


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = self.root / "src"
        (self.src / "shop-site").mkdir(parents=True)
        (self.src / "shop-site" / "2026-10-20-abc12345.md").write_text("# Fix the checkout bug\n\nYou: it crashes\n", encoding="utf-8")
        (self.src / "poker").mkdir()
        (self.src / "poker" / "2026-10-25-def67890.md").write_text("# Add hand history\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_folder_is_imported_and_again_is_a_no_op(self):
        dest = self.root / "sessions"
        stats = sessions.import_digests(self.src, dest)
        self.assertEqual(stats.written, 2)
        self.assertTrue((dest / "shop-site" / "2026-10-20-abc12345.md").exists())
        self.assertEqual(sessions.import_digests(self.src, dest).skipped, 2)
        self.assertEqual(sessions.listing(dest), [("poker", 1, "2026-10-25"), ("shop-site", 1, "2026-10-20")])
        self.assertEqual(sessions.titles(dest, "shop-site"), ["2026-10-20  Fix the checkout bug"])

    def test_a_zip_is_imported_and_unsafe_names_are_ignored(self):
        archive = self.root / "mac.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("shop-site/2026-10-20-abc12345.md", "# Fine\n")
            z.writestr("../evil.md", "x")
            z.writestr("shop-site/../../evil2.md", "x")
            z.writestr("shop-site/run.exe", "x")
            z.writestr("loose.md", "x")
            z.writestr("shop-site/.hidden.md", "x")
        dest = self.root / "sessions"
        stats = sessions.import_digests(archive, dest)
        self.assertEqual(stats.written, 1)
        self.assertEqual(sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*.md") if "src" not in p.parts and p.name != "mac.zip"),
                         [str(Path("sessions") / "shop-site" / "2026-10-20-abc12345.md")])
        self.assertFalse((self.root / "evil.md").exists())

    def test_a_secrets_project_in_an_old_export_is_not_brought_in(self):
        (self.src / "secrets").mkdir()
        (self.src / "secrets" / "2026-11-01-aaaa1111.md").write_text("# keys\n", encoding="utf-8")
        stats = sessions.import_digests(self.src, self.root / "sessions")
        self.assertEqual((stats.written, stats.private), (2, 1))
        self.assertFalse((self.root / "sessions" / "secrets").exists())

    def test_a_missing_path_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            sessions.import_digests(self.root / "nope", self.root / "sessions")


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.launcher = Launcher(data_dir=self.data, say=lambda s: None)
        self.said = []

    def tearDown(self):
        self.tmp.cleanup()

    def test_nothing_imported_says_how(self):
        self.assertEqual(glasses_cli.sessions_command([], self.launcher, say=self.said.append, claude_home=self.root / "c"), 1)
        self.assertIn("glasses-export-sessions", "\n".join(self.said))

    def test_sync_brings_in_this_pcs_sessions_and_the_macs_from_the_synced_folder(self):
        pc_projects = self.root / "c" / "projects" / "-C--Users-me-Documents-shop"
        pc_projects.mkdir(parents=True)
        (pc_projects / "aaaa1111.jsonl").write_text(GOOD.replace("shop-site", "shop-pc"), encoding="utf-8")
        drive = self.root / "drive"
        (drive / "poker").mkdir(parents=True)
        (drive / "poker" / "2026-10-25-def67890.md").write_text("# Add hand history\n", encoding="utf-8")
        (drive / "_claude-config" / "agents").mkdir(parents=True)
        (drive / "_claude-config" / "agents" / "social.md").write_text("Socials.\n", encoding="utf-8")
        cmd = lambda *a: glasses_cli.sessions_command(list(a), self.launcher, say=self.said.append, claude_home=self.root / "c")
        self.assertEqual(cmd("from", str(self.root / "missing")), 1)
        self.assertEqual(cmd("from", str(drive)), 0)
        text = "\n".join(self.said)
        self.assertIn("Brought in 1 new session(s) from this PC and 1 from the Mac.", text)
        self.assertTrue((self.root / "c" / "agents" / "social.md").exists())  # the Mac's agent is here now
        self.said.clear()
        self.assertEqual(cmd("sync"), 0)
        self.assertIn("Brought in 0 new session(s) from this PC and 0 from the Mac.", "\n".join(self.said))
        self.said.clear()
        self.assertEqual(cmd(), 0)
        listing = "\n".join(self.said)
        self.assertIn("2 Claude Code sessions across 2 projects", listing)
        self.assertIn(f"The Mac's sessions come from: {drive}", listing)
        self.assertEqual(cmd("from", "off"), 0)
        self.assertEqual(cmd("whatever"), 1)

    def test_import_then_list(self):
        src = self.root / "src" / "shop-site"
        src.mkdir(parents=True)
        (src / "2026-10-20-abc12345.md").write_text("# Fix the checkout bug\n", encoding="utf-8")
        self.assertEqual(glasses_cli.sessions_command(["import", str(self.root / "src")], self.launcher, say=self.said.append,
                                                      claude_home=self.root / "c"), 0)
        self.assertIn("Added 1 session summaries", "\n".join(self.said))
        self.said.clear()
        self.assertEqual(glasses_cli.sessions_command([], self.launcher, say=self.said.append, claude_home=self.root / "c"), 0)
        text = "\n".join(self.said)
        self.assertIn("1 Claude Code sessions across 1 projects", text)
        self.assertIn("shop-site", text)
        self.assertIn("Fix the checkout bug", text)
        self.said.clear()
        self.assertEqual(glasses_cli.sessions_command(["import", str(self.root / "nowhere")], self.launcher, say=self.said.append), 1)
        self.assertIn("couldn't read that", "\n".join(self.said))
        self.assertEqual(glasses_cli.sessions_command(["import"], self.launcher, say=self.said.append), 1)

    def test_the_five_minute_check_syncs_at_most_every_half_hour(self):
        drive = self.root / "drive" / "poker"
        drive.mkdir(parents=True)
        (drive / "2026-10-25-def67890.md").write_text("# Add hand history\n", encoding="utf-8")
        import envfile

        envfile.set_value(self.data / "voice.env", "GLASSES_SESSIONS_FROM", str(self.root / "drive"))
        t = time.time()
        self.assertTrue(glasses_cli.maybe_sync_sessions(self.launcher, now=t, claude_home=self.root / "c"))
        self.assertTrue((self.data / "sessions" / "poker" / "2026-10-25-def67890.md").exists())
        self.assertFalse(glasses_cli.maybe_sync_sessions(self.launcher, now=t + 600, claude_home=self.root / "c"))
        self.assertTrue(glasses_cli.maybe_sync_sessions(self.launcher, now=t + 1900, claude_home=self.root / "c"))

    def test_an_unchanged_file_in_the_synced_folder_is_not_read_again(self):
        src = self.root / "drive" / "poker"
        src.mkdir(parents=True)
        (src / "2026-10-25-def67890.md").write_text("# Add hand history\n", encoding="utf-8")
        dest = self.root / "sessions"
        self.assertEqual(sessions.import_digests(self.root / "drive", dest).written, 1)
        again = sessions.import_digests(self.root / "drive", dest)
        self.assertEqual((again.written, again.skipped), (0, 1))
        (src / "2026-10-25-def67890.md").write_text("# Add hand history, and more\n", encoding="utf-8")
        os.utime(src / "2026-10-25-def67890.md", (time.time() + 10, time.time() + 10))
        self.assertEqual(sessions.import_digests(self.root / "drive", dest).written, 1)  # a changed one comes in

    def test_the_commands_are_listed_and_the_agent_is_told_about_the_sessions(self):
        self.assertIn("glasses sessions", glasses_cli.USAGE)
        folder = self.data / "sessions" / "shop-site"
        folder.mkdir(parents=True)
        (folder / "2026-10-20-abc12345.md").write_text("# Fix\n", encoding="utf-8")
        knowledge.write_files(knowledge.folder(self.data), {"overview.md": "All quiet.\n"})
        text = knowledge.digest(knowledge.folder(self.data), sessions=self.data / "sessions")
        self.assertIn("summaries of the user's past Claude Code sessions", text)
        self.assertIn("shop-site (1)", text)
        self.assertIn("search them (Grep", text)
        self.assertIn("past Claude Code sessions", knowledge.digest(knowledge.folder(self.root / "none"), sessions=self.data / "sessions"))
        self.assertNotIn("past Claude Code sessions", knowledge.digest(knowledge.folder(self.data)))


if __name__ == "__main__":
    unittest.main()
