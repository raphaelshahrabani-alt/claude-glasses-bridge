"""The live page: the conversation and every step of the work, written as it happens and shown on a page that
needs the access code.

Run: python -m unittest discover -s voice/tests
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import glasses_cli  # noqa: E402
import livelog  # noqa: E402
import livepage  # noqa: E402
from claude_lane import LaneConfig  # noqa: E402
from fakes import fake_claude  # noqa: E402
from launcher import Launcher  # noqa: E402


class LiveLogTest(unittest.TestCase):
    def test_written_and_read_from_where_it_left_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            log = livelog.LiveLog(folder)
            log.write("call")
            log.write("you", "check my  email\n please")
            day = log.path().stem
            events, after = livelog.read(folder, day)
            self.assertEqual([(e["kind"], e["text"]) for e in events], [("call", ""), ("you", "check my  email\n please")])
            self.assertEqual(livelog.read(folder, day, after), ([], after))
            log.step("line 1", "WebSearch", {"query": "acme news"})
            with log.path().open("ab") as f:
                f.write(b'{"kind": "claude", "text": "half writ')  # still being written
            events, later = livelog.read(folder, day, after)
            self.assertEqual([e["text"] for e in events], ["Searching the web: acme news"])
            self.assertEqual(events[0]["lane"], "line 1")
            self.assertEqual(livelog.read(folder, day, later), ([], later))  # the half line waits
            self.assertEqual(livelog.days(folder), [day])
            self.assertEqual(livelog.read(folder, "../../etc/passwd"), ([], 0))

    def test_keys_are_blanked_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = livelog.LiveLog(Path(tmp))
            log.step("line 1", "Bash", {"command": "curl -H 'Authorization: Bearer sk-ant-api03-abcdefghijklmnopqrstuvwx' x"})
            log.result("line 1", True, "token: ghp_abcdefghijklmnopqrstuvwxyz0123456789")
            text = log.path().read_text()
            self.assertNotIn("abcdefghijklmnopqrstuvwx", text)
            self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz0123456789", text)

    def test_steps_in_plain_words(self):
        cases = [
            ("mcp__email__search_email", {"query": "invoice from Acme"}, "Searching email: invoice from Acme"),
            ("mcp__email__read_email", {"id": "1"}, "Reading an email"),
            ("mcp__email__draft_email", {"to": "bob@example.com"}, "Drafting an email to bob@example.com"),
            ("mcp__claude_ai_Gmail__search_threads", {}, "Checking email"),
            ("mcp__claude_ai_Google_Calendar__list_events", {}, "Checking the calendar"),
            ("mcp__claude-in-chrome__navigate", {"url": "https://example.com/a"}, "Using Chrome: navigate (example.com)"),
            ("mcp__claude_ai_Stripe__list_customers", {}, "Stripe: list customers"),
            ("WebSearch", {"query": "weather Montreal"}, "Searching the web: weather Montreal"),
            ("WebFetch", {"url": "https://news.example.com/story"}, "Opening news.example.com"),
            ("Read", {"file_path": "C:\\Users\\me\\Documents\\budget.xlsx"}, "Reading budget.xlsx"),
            ("Edit", {"file_path": "/home/me/app/main.py"}, "Editing main.py"),
            ("Bash", {"command": "git status", "description": "Check the repo"}, "Running: Check the repo"),
            ("Grep", {"pattern": "TODO"}, "Searching files for: TODO"),
            ("Task", {"description": "Research competitors"}, "Asking a helper: Research competitors"),
            ("ToolSearch", {}, "Finding the right tool"),
            ("SomethingNew", {}, "SomethingNew"),
        ]
        for name, given, said in cases:
            self.assertEqual(livelog.describe(name, given), said, name)


class PageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data, self.vc = root / "data", root / "VisionClaw"
        (self.vc / "gateway").mkdir(parents=True)
        (self.vc / "gateway" / ".env").write_text("GATEWAY_TOKENS=abc123:me,second:other\n")
        self.server = livepage.serve(self.data, self.vc, port=0, on_call=lambda: True)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def get(self, path, code=None):
        request = urllib.request.Request(self.base + path, headers={"X-Access-Code": code} if code else {})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as err:
            return err.code, err.read(), err.headers

    def test_the_page_and_its_feed(self):
        status, body, headers = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Glasses, live", body)
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.get("/api/feed")[0], 401)
        self.assertEqual(self.get("/api/feed", "wrong")[0], 401)
        log = livelog.LiveLog(self.data / "live")
        log.write("you", "hello")
        status, body, _ = self.get("/api/feed", "second")
        feed = json.loads(body)
        self.assertEqual((status, [e["text"] for e in feed["events"]], feed["on_call"]), (200, ["hello"], True))
        log.write("claude", "hi there")
        feed2 = json.loads(self.get(f"/api/feed?day={feed['day']}&after={feed['next']}", "abc123")[1])
        self.assertEqual([e["text"] for e in feed2["events"]], ["hi there"])
        self.assertEqual(json.loads(self.get("/api/days", "abc123")[1])["days"], [feed["day"]])
        # a new access code works at once, and the old one stops
        (self.vc / "gateway" / ".env").write_text("GATEWAY_TOKENS=newcode:me\n")
        self.assertEqual(self.get("/api/days", "abc123")[0], 401)
        self.assertEqual(self.get("/api/days", "newcode")[0], 200)


class CallTest(unittest.IsolatedAsyncioTestCase):
    """A real brain with the stand-in Claude Code: the call and the work show up in the live log."""

    async def test_the_work_is_written_down_step_by_step(self):
        from brain import Brain, BrainConfig

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            os.environ["FAKE_CLAUDE_LOG"] = str(folder / "fake.log")
            spoken = []
            brain = Brain(BrainConfig(lane=LaneConfig(cwd=str(folder), claude=fake_claude(), model="sonnet"),
                                      data_dir=folder), speak=spoken.append)
            await brain.start()
            try:
                said = "".join([p async for p in brain.handle("check my email")])
                self.assertIn("Checking your inbox.", said)
                for _ in range(100):
                    if spoken:
                        break
                    await asyncio.sleep(0.05)
            finally:
                await brain.close()
            events, _ = livelog.read(folder / "live", livelog.LiveLog(folder).path().stem)
            kinds = [e["kind"] for e in events]
            self.assertEqual(kinds[0], "call")
            self.assertIn("you", kinds)
            job = next(e for e in events if e["kind"] == "job")
            self.assertEqual(job["text"], "check my email")
            step = next(e for e in events if e["kind"] == "step")
            self.assertEqual((step["text"], step["lane"]), ("Searching email: is:unread", job["lane"]))
            result = next(e for e in events if e["kind"] == "result")
            self.assertIn("Invoice from Acme", result["text"])
            done = next(e for e in events if e["kind"] == "done")
            self.assertEqual((done["ok"], done["steps"]), (True, 1))
            self.assertIn("Your inbox: two emails need you.", [e["text"] for e in events if e["kind"] == "claude"])
            self.assertLess(kinds.index("job"), kinds.index("step"))
            self.assertLess(kinds.index("step"), kinds.index("done"))


class CommandTest(unittest.TestCase):
    def test_glasses_live_opens_it_here_and_shares_it_with_the_phone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vc = root / "VisionClaw"
            (vc / "gateway").mkdir(parents=True)
            launcher = Launcher(data_dir=root / "data", visionclaw=vc, say=lambda s: None)
            said, opened, ran = [], [], []
            run = lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", "")  # noqa: E731
            ts = ({"installed": True, "state": "Running", "https": "https://pc.tail1.ts.net"}, "tailscale")
            self.assertEqual(glasses_cli.live_command([], launcher, say=said.append, run=run, open_page=opened.append,
                                                      tailscale=ts), 1)
            self.assertIn("no access code", said[0])
            (vc / "gateway" / ".env").write_text("GATEWAY_TOKENS=abc123:me\n")
            said.clear()
            self.assertEqual(glasses_cli.live_command([], launcher, say=said.append, run=run, open_page=opened.append,
                                                      tailscale=ts), 1)
            self.assertIn("glasses start", said[0])  # the voice program serves it
            launcher.remember("voice", os.getpid())
            said.clear()
            self.assertEqual(glasses_cli.live_command([], launcher, say=said.append, run=run, open_page=opened.append,
                                                      tailscale=ts), 0)
            self.assertEqual(opened, [f"http://127.0.0.1:{livepage.PORT}/#code=abc123"])
            self.assertNotIn("abc123", "\n".join(said))  # the code is never printed
            self.assertEqual(ran[-1], ["tailscale", "serve", "--bg", "--https=8443", f"http://127.0.0.1:{livepage.PORT}"])
            self.assertIn("https://pc.tail1.ts.net:8443", "\n".join(said))


if __name__ == "__main__":
    unittest.main()
