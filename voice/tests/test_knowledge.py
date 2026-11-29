"""The notes the assistant keeps on your businesses, and the refresh that writes them."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import glasses_cli  # noqa: E402
import knowledge  # noqa: E402
import pcdoctor  # noqa: E402
import refresh  # noqa: E402
from claude_lane import LaneConfig  # noqa: E402
from launcher import Launcher  # noqa: E402

sys.path.insert(0, str(HERE))
from fakes import fake_claude  # noqa: E402

FAKE = fake_claude()


class NotesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "knowledge"

    def tearDown(self):
        self.tmp.cleanup()

    def test_files_in_an_answer_are_found_and_only_plain_names_are_kept(self):
        files = knowledge.parse_files("blah\n=== FILE: overview.md ===\nAll quiet.\n=== END FILE ===\n"
                                      "=== FILE: ../evil.md ===\nx\n=== END FILE ===\n"
                                      "=== FILE: C:\\evil.md ===\nx\n=== END FILE ===\n"
                                      "=== FILE: acme.md ===\nPilot running.\n=== END FILE ===\ndone")
        self.assertEqual(files, {"overview.md": "All quiet.\n", "acme.md": "Pilot running.\n"})

    def test_writing_keeps_the_previous_version_and_skips_empty_or_odd_names(self):
        self.assertEqual(knowledge.write_files(self.dir, {"acme.md": "v1\n", "Bad Name.md": "x\n", "empty.md": "  \n"}), ["acme.md"])
        self.assertEqual(knowledge.write_files(self.dir, {"acme.md": "v2\n"}), ["acme.md"])
        self.assertEqual((self.dir / "acme.md").read_text(), "v2\n")
        self.assertEqual((self.dir / "acme.md.bak").read_text(), "v1\n")
        self.assertFalse((self.dir / "Bad Name.md").exists())

    def test_the_digest_puts_the_overview_first_and_capabilities_last_and_says_how_fresh(self):
        knowledge.write_files(self.dir, {"capabilities.md": "Can't reach Postiz.\n", "acme.md": "Pilot running.\n",
                                         "overview.md": "All quiet.\n", "globex.md": "Slideshows weekly.\n"})
        text = knowledge.digest(self.dir)
        self.assertLess(text.index("### overview"), text.index("### globex"))
        self.assertLess(text.index("### acme"), text.index("### capabilities"))
        self.assertIn("last refreshed just now", text)
        self.assertIn("check anything that can have changed", text.replace("For anything that can have changed (numbers, deployments, the inbox, posts, deals), check live", "check anything that can have changed"))
        self.assertNotIn("THEY ARE OLD", text)

    def test_old_notes_say_so(self):
        knowledge.write_files(self.dir, {"overview.md": "Old news.\n"})
        old = time.time() - 6 * 86400
        os.utime(self.dir / "overview.md", (old, old))
        self.assertIn("THEY ARE OLD", knowledge.digest(self.dir))
        self.assertIn("6 days ago", knowledge.digest(self.dir))

    def test_no_notes_says_what_to_do(self):
        self.assertIn("You have no notes yet", knowledge.digest(self.dir))
        self.assertIsNone(knowledge.newest_age(self.dir))

    def test_long_notes_are_cut_to_fit_and_point_to_the_file(self):
        knowledge.write_files(self.dir, {"overview.md": "short\n", "a.md": "line\n" * 5000, "b.md": "line\n" * 5000})
        text = knowledge.digest(self.dir, max_chars=8000)
        self.assertLessEqual(len(text), 9000)
        self.assertIn("cut short", text)

    def test_age_wording(self):
        self.assertEqual(knowledge.age_text(10), "just now")
        self.assertEqual(knowledge.age_text(30 * 60), "30 minutes ago")
        self.assertEqual(knowledge.age_text(5 * 3600), "5 hours ago")
        self.assertEqual(knowledge.age_text(3 * 86400), "3 days ago")


class RefreshTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.log = Path(self.tmp.name) / "fake.log"
        os.environ["FAKE_CLAUDE_LOG"] = str(self.log)
        os.environ.pop("ANTHROPIC_API_KEY", None)

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def fake_log(self, kind):
        return [json.loads(line) for line in self.log.read_text().splitlines() if json.loads(line)["kind"] == kind]

    async def test_it_gathers_writes_the_notes_and_refuses_anything_that_changes_something(self):
        said = []
        result = await refresh.run_refresh(self.data, "# me\n## My businesses\n- Acme: a CRM.\n", str(self.data), [],
                                           claude=FAKE, model="opus", effort="medium", say=said.append, timeout_s=60)
        self.assertTrue(result.ok, result.problem)
        self.assertEqual(sorted(result.written), ["acme.md", "overview.md"])  # "../evil.md" was refused
        self.assertEqual((self.data / "knowledge" / "acme.md").read_text(), "Status: first pilot under way.\n")
        self.assertFalse((self.data / "evil.md").exists())
        self.assertEqual(result.refused, 1)
        self.assertEqual(self.fake_log("permission")[-1]["value"], "deny")  # it asked to push, and was told no
        self.assertEqual(result.tools, 1)
        self.assertIn("could not reach Postiz", result.summary)
        self.assertNotIn("=== FILE", result.summary)
        record = json.loads((self.data / "knowledge" / ".last-refresh.json").read_text())
        self.assertTrue(record["ok"])
        # and the assistant's next call starts with these notes
        self.assertIn("Acme's pilot is running", knowledge.digest(self.data / "knowledge"))

    async def test_claude_code_runs_read_only_with_everything_but_cannot_write_files(self):
        await refresh.run_refresh(self.data, "# me\n", "C:/proj", ["C:/more"], claude=FAKE, say=lambda s: None, timeout_s=60)
        argv = self.fake_log("argv")[-1]["value"]
        self.assertEqual(argv[argv.index("--disallowedTools") + 1], "Write,Edit,MultiEdit,NotebookEdit")
        self.assertIn("--append-system-prompt-file", argv)
        self.assertNotIn("--chrome", argv)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "auto")
        self.assertEqual(argv.count("--add-dir"), 2)

    async def test_the_instructions_carry_the_profile_and_the_existing_notes(self):
        knowledge.write_files(self.data / "knowledge", {"overview.md": "Yesterday: all quiet.\n"})
        path = Path(refresh.instructions(self.data, "# me\n- Name: Alex\n"))
        text = path.read_text(encoding="utf-8")
        self.assertIn("read-only run", text)
        self.assertIn("- Name: Alex", text)
        self.assertIn("Yesterday: all quiet.", text)
        self.assertIn("=== FILE: overview.md ===", text)

    async def test_an_answer_with_no_notes_is_a_failure_that_says_so(self):
        class Quiet:
            def __init__(self, config, name):
                self.inner = refresh.Lane(config, name)

            def __getattr__(self, item):
                return getattr(self.inner, item)

        async def nothing(*a, **k):
            return None

        # a run whose Claude Code can't be started
        result = await refresh.run_refresh(self.data, "# me\n", "C:/proj", [], claude=str(self.data / "no-such-claude"),
                                           say=lambda s: None, timeout_s=10)
        self.assertFalse(result.ok)
        self.assertIn("couldn't run Claude Code", result.problem)


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir()
        self.launcher = Launcher(data_dir=self.data, say=lambda s: None)
        self.said = []

    def tearDown(self):
        self.tmp.cleanup()

    def test_refresh_needs_a_profile_first(self):
        self.assertEqual(glasses_cli.refresh_command([], self.launcher, say=self.said.append), 1)
        self.assertIn("Run: glasses profile", "\n".join(self.said))

    def test_refresh_runs_with_the_saved_folders_and_reports(self):
        (self.data / "persona.md").write_text("# me\n## My businesses\n- Acme: a CRM.\n", encoding="utf-8")
        proj = Path(self.tmp.name) / "proj"
        proj.mkdir()
        (self.data / "launch.json").write_text(json.dumps({"project": str(proj), "extra_dirs": []}))
        seen = {}

        async def runner(data_dir, persona, project, extra, **kw):
            seen.update(persona=persona, project=project, model=kw["model"], effort=kw["effort"])
            return refresh.RefreshResult(ok=True, written=["overview.md", "acme.md"], summary="Found things.", tools=7, seconds=190)

        self.assertEqual(glasses_cli.refresh_command([], self.launcher, say=self.said.append, runner=runner,
                                                   claude_home=Path(self.tmp.name) / "no-claude"), 0)
        self.assertEqual((seen["project"], seen["model"], seen["effort"]), (str(proj), "opus", "medium"))
        self.assertIn("Acme", seen["persona"])
        text = "\n".join(self.said)
        self.assertIn("✓ Notes updated (overview.md, acme.md) after 3.2 minutes and 7 lookups.", text)
        self.assertIn("Found things.", text)
        self.said.clear()

        async def failing(*a, **k):
            return refresh.RefreshResult(ok=False, problem="it didn't finish within 30 minutes")

        self.assertEqual(glasses_cli.refresh_command(["--quiet"], self.launcher, say=self.said.append, runner=failing,
                                                   claude_home=Path(self.tmp.name) / "no-claude"), 1)
        self.assertEqual(self.said, [])  # quiet means quiet (the scheduled run has nobody to tell)

    def test_the_morning_schedule_is_set_and_removed(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        refresh_command = lambda *args: glasses_cli.refresh_command(list(args), self.launcher, run=run, say=self.said.append, windows=True)
        self.assertEqual(refresh_command("schedule", "on"), 0)
        create = calls[0]
        self.assertEqual(create[create.index("/SC") + 1], "DAILY")
        self.assertIn("06:40", create)
        self.assertTrue(create[create.index("/TR") + 1].endswith("refresh --quiet"))
        self.assertEqual(refresh_command("schedule", "off"), 0)
        self.assertEqual(calls[1][:3], ["schtasks", "/Delete", "/TN"])
        self.assertEqual(refresh_command("schedule", "maybe"), 1)
        self.assertEqual(glasses_cli.refresh_command(["schedule", "on"], self.launcher, run=run, say=self.said.append, windows=False), 1)

    def test_the_knowledge_command_lists_and_shows_notes(self):
        self.assertEqual(glasses_cli.knowledge_command([], self.launcher, say=self.said.append), 1)
        knowledge.write_files(knowledge.folder(self.data), {"overview.md": "All quiet.\n", "acme.md": "Pilot running.\n"})
        self.said.clear()
        self.assertEqual(glasses_cli.knowledge_command([], self.launcher, say=self.said.append), 0)
        text = "\n".join(self.said)
        self.assertIn("overview.md", text)
        self.assertIn("acme.md", text)
        self.assertIn("All quiet.", text)
        self.said.clear()
        self.assertEqual(glasses_cli.knowledge_command(["acme"], self.launcher, say=self.said.append), 0)
        self.assertIn("Pilot running.", "\n".join(self.said))
        self.assertEqual(glasses_cli.knowledge_command(["../persona"], self.launcher, say=self.said.append), 1)

    def test_the_commands_are_listed(self):
        self.assertIn("glasses refresh", glasses_cli.USAGE)
        self.assertIn("glasses knowledge", glasses_cli.USAGE)


class DoctorNotesTest(unittest.TestCase):
    def test_the_doctor_reports_the_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, vc = Path(tmp) / "data", Path(tmp) / "VisionClaw"
            data.mkdir()
            (vc / "gateway").mkdir(parents=True)
            launcher = Launcher(data_dir=data, visionclaw=vc, say=lambda s: None, port_open=lambda p: True)

            def check():
                return pcdoctor.check(launcher, quick=True, gateway_up=lambda: True, tailscale={"installed": False},
                                      reachable=lambda u: True).render()

            self.assertIn("no notes on your businesses yet", check())
            knowledge.write_files(knowledge.folder(data), {"overview.md": "All quiet.\n"})
            self.assertIn("✓ the notes on your businesses were updated just now", check())
            old = time.time() - 5 * 86400
            os.utime(knowledge.folder(data) / "overview.md", (old, old))
            out = check()
            self.assertIn("✗ the notes on your businesses are 5 days old", out)
            self.assertIn("run: glasses refresh", out)


if __name__ == "__main__":
    unittest.main()
