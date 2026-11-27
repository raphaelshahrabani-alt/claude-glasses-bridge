"""Past Claude Code sessions as short summaries: reading them, hiding secrets, moving them to the PC."""
import json
import os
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
        (self.root / ".claude" / "projects").symlink_to(self.root / "projects")
        try:
            self.assertEqual(sessions.main(["export", str(self.root / "pcout"), "--zip"]), 0)
        finally:
            Path.home = real
        self.assertTrue((self.root / "pcout.zip").exists())
        with zipfile.ZipFile(self.root / "pcout.zip") as z:
            self.assertTrue(any(n.endswith("2026-10-20-abc12345.md") for n in z.namelist()))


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
        self.assertEqual(glasses_cli.sessions_command([], self.launcher, say=self.said.append), 1)
        self.assertIn("glasses-export-sessions", "\n".join(self.said))

    def test_import_then_list(self):
        src = self.root / "src" / "shop-site"
        src.mkdir(parents=True)
        (src / "2026-10-20-abc12345.md").write_text("# Fix the checkout bug\n", encoding="utf-8")
        self.assertEqual(glasses_cli.sessions_command(["import", str(self.root / "src")], self.launcher, say=self.said.append), 0)
        self.assertIn("Added 1 session summaries", "\n".join(self.said))
        self.said.clear()
        self.assertEqual(glasses_cli.sessions_command([], self.launcher, say=self.said.append), 0)
        text = "\n".join(self.said)
        self.assertIn("1 past Claude Code sessions across 1 projects", text)
        self.assertIn("shop-site", text)
        self.assertIn("Fix the checkout bug", text)
        self.said.clear()
        self.assertEqual(glasses_cli.sessions_command(["import", str(self.root / "nowhere")], self.launcher, say=self.said.append), 1)
        self.assertIn("couldn't read that", "\n".join(self.said))
        self.assertEqual(glasses_cli.sessions_command(["import"], self.launcher, say=self.said.append), 1)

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
