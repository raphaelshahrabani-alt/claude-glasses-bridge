"""The worker's LiveKit side, in LiveKit's text-only mode, with fake_claude.py
as Claude Code. Needs livekit-agents (run it with the voice worker's Python)."""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from fakes import fake_claude  # noqa: E402

try:
    from livekit.agents import Agent, AgentSession
    import worker
except ImportError:  # pragma: no cover
    worker = None

from brain import Brain, BrainConfig  # noqa: E402
from claude_lane import LaneConfig  # noqa: E402


@unittest.skipIf(worker is None, "livekit-agents is not installed")
class WorkerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        os.environ["FAKE_CLAUDE_LOG"] = str(self.dir / "fake.log")
        lane = LaneConfig(cwd=str(self.dir), claude=fake_claude())
        self.brain = Brain(BrainConfig(lane=lane, data_dir=self.dir / "data"))
        await self.brain.start()
        self.session = AgentSession(
            llm=worker.ClaudeCodeLLM(self.brain),
            turn_handling={"preemptive_generation": {"enabled": False}},
        )
        self.spoken = []
        self.brain.speak = self.spoken.append
        await self.session.start(Agent(instructions="unused"))

    async def asyncTearDown(self):
        await self.session.aclose()
        self.brain.config.finish_after_hangup_s = 0.1
        await self.brain.close()
        self.tmp.cleanup()

    def replies(self, result):
        return [
            e.item.text_content for e in result.events
            if getattr(e, "type", "") == "message" and e.item.role == "assistant"
        ]

    async def test_claude_code_answers_through_livekit(self):
        result = await self.session.run(user_input="hello")
        self.assertEqual([r.strip() for r in self.replies(result)], ["Hi there."])

    async def test_tool_result_follows(self):
        result = await self.session.run(user_input="check my email")
        self.assertEqual([r.strip() for r in self.replies(result)], ["Checking your inbox."])
        end = time.monotonic() + 5
        while not self.spoken and time.monotonic() < end:
            await asyncio.sleep(0.05)
        self.assertEqual(self.spoken, ["Your inbox: two emails need you."])

    async def test_quick_voice_hands_over_through_livekit(self):
        await self.session.aclose()
        self.brain.config.finish_after_hangup_s = 0.1
        await self.brain.close()
        lane = LaneConfig(cwd=str(self.dir), claude=fake_claude())
        talk = LaneConfig(cwd=str(self.dir), claude=fake_claude(), talk_only=True)
        self.brain = Brain(BrainConfig(lane=lane, talk=talk, data_dir=self.dir / "data2"))
        await self.brain.start()
        self.spoken = []
        self.brain.speak = self.spoken.append
        self.session = AgentSession(
            llm=worker.ClaudeCodeLLM(self.brain),
            turn_handling={"preemptive_generation": {"enabled": False}},
        )
        await self.session.start(Agent(instructions="unused"))
        result = await self.session.run(user_input="hello")
        self.assertEqual([r.strip() for r in self.replies(result)], ["Hi there, quick answer."])
        result = await self.session.run(user_input="check my email")
        replies = [r.strip() for r in self.replies(result)]
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0].endswith(" Checking your inbox."), replies)
        end = time.monotonic() + 5
        while not self.spoken and time.monotonic() < end:
            await asyncio.sleep(0.05)
        self.assertEqual(self.spoken, ["Your inbox: two emails need you."])

    async def with_hearing(self):
        from hearing import Hearing

        await self.session.aclose()
        hearing = Hearing(self.dir / "transcripts")
        self.session = AgentSession(
            llm=worker.ClaudeCodeLLM(self.brain, hearing=hearing),
            turn_handling={"preemptive_generation": {"enabled": False}},
        )
        await self.session.start(Agent(instructions="unused"))
        return hearing

    async def test_an_unsure_transcript_is_read_back_and_not_acted_on(self):
        hearing = await self.with_hearing()
        hearing.record("check my email please", 0.52, "en")
        result = await self.session.run(user_input="check my email please")
        said = [r.strip() for r in self.replies(result)]
        self.assertEqual(said, ["I want to be sure I heard that right. Did you say: check my email please?"])
        self.assertEqual(self.spoken, [])  # nothing was sent to Claude Code
        hearing.record("yes", 0.95, "en")
        result = await self.session.run(user_input="yes")
        self.assertEqual([r.strip() for r in self.replies(result)], ["Checking your inbox."])  # now the original request runs

    async def test_garbage_asks_to_repeat_and_noise_is_ignored(self):
        hearing = await self.with_hearing()
        hearing.record("uh the check mail ax count tent", 0.40, "en")
        result = await self.session.run(user_input="uh the check mail ax count tent")
        self.assertIn("?", self.replies(result)[0])
        self.assertNotIn("Did you say", self.replies(result)[0])
        hearing.record("the", 0.2, "en")
        result = await self.session.run(user_input="the")
        self.assertEqual(self.replies(result), [])

    async def test_a_clear_transcript_goes_straight_through(self):
        hearing = await self.with_hearing()
        hearing.record("hello", 0.98, "en")
        result = await self.session.run(user_input="hello")
        self.assertEqual([r.strip() for r in self.replies(result)], ["Hi there."])

    def test_models(self):
        keys = ["GLASSES_MODEL", "GLASSES_WORK_MODEL", "GLASSES_TALK", "GLASSES_TALK_MODEL", "GLASSES_WORK_EFFORT"]
        saved = {k: os.environ.pop(k, None) for k in keys}
        try:
            config = worker.brain_config("")
            self.assertEqual((config.lane.model, config.lane.effort), ("opus", "high"))
            self.assertTrue(config.lane.chrome)
            self.assertIn("email_mcp.py", Path(config.lane.mcp_config).read_text())
            self.assertEqual((config.talk.model, config.talk.effort, config.talk.talk_only), ("haiku", "low", True))
            self.assertTrue(config.warm_up)
            os.environ["GLASSES_MODEL"] = "sonnet"
            self.assertEqual(worker.brain_config("").lane.model, "sonnet")
            os.environ["GLASSES_WORK_MODEL"] = "opus"
            self.assertEqual(worker.brain_config("").lane.model, "opus")
            os.environ["GLASSES_TALK"] = "0"
            self.assertIsNone(worker.brain_config("").talk)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_profile_bits(self):
        persona = (
            "## About me\n\n- Name: Alexandra Martin (Alex)\n\n## My projects\n\n"
            "- Harbor: `~/Desktop/harbor`. Community app.\n- **QuickQuote**: quotes.\n\n## Other\n- Nope: x\n"
        )
        self.assertEqual(worker.first_name(persona), "Alex")
        self.assertEqual(worker.first_name("- Name: Dana Smith\n"), "Dana")
        self.assertEqual(worker.first_name("- Name: <your name>\n"), "")
        terms = worker.keyterms(persona)
        self.assertIn("Harbor", terms)
        self.assertIn("QuickQuote", terms)
        self.assertNotIn("Nope", terms)


if __name__ == "__main__":
    unittest.main()


class PluginsOnTheMainThreadTest(unittest.TestCase):
    def test_voices_can_be_made_from_a_call_thread(self):
        """Windows runs each call in a thread; LiveKit refuses to load a plugin there for the first time."""
        import subprocess

        voice = Path(__file__).resolve().parent.parent
        code = f"""
import os, sys, threading
sys.path.insert(0, {str(voice)!r})
os.environ["DEEPGRAM_API_KEY"] = "dg-not-a-real-key-0000000000"
os.environ["ELEVEN_API_KEY"] = "sk_" + "0" * 48
import worker
errors = []
def call():
    try:
        worker.make_stt([])  # no profile yet, so no names to listen for
        worker.make_stt(["Acme"])
        worker.make_tts()
    except Exception as error:
        errors.append(repr(error))
thread = threading.Thread(target=call)
thread.start()
thread.join()
print("ERRORS:", errors)
"""
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                             env={**os.environ, "GLASSES_DATA_DIR": tempfile.mkdtemp()})
        self.assertIn("ERRORS: []", out.stdout, out.stderr[-800:])


@unittest.skipIf(worker is None, "livekit-agents is not installed")
class RewordingInLiveKitTest(unittest.TestCase):
    def test_the_rewording_works_inside_livekits_own_text_pipeline(self):
        from livekit.agents.voice.transcription.text_transforms import _apply_text_transforms

        async def source():
            for piece in ["**Done.** I changed C:\\Users\\me\\kiosk\\notes", ".txt and it cost $1.2M. ", "Want the details? "]:
                yield piece

        async def run():
            stream = _apply_text_transforms(source(), ["filter_markdown", "filter_emoji", worker.speakable_stream])
            return "".join([piece async for piece in stream])

        spoken = asyncio.run(run())
        self.assertIn("the file notes dot txt", spoken)
        self.assertIn("1.2 million dollars", spoken)
        self.assertNotIn("*", spoken)
        self.assertNotIn("C:", spoken)


@unittest.skipIf(worker is None, "livekit-agents is not installed")
class SessionSettingsTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_noise_settings_are_accepted_by_livekits_session(self):
        from livekit.agents import inference

        session = AgentSession(
            vad=inference.VAD(model="silero", activation_threshold=0.7),
            turn_handling={"preemptive_generation": {"enabled": False}, "interruption": {"min_words": 1}},
            tts_text_transforms=["filter_markdown", "filter_emoji", worker.speakable_stream],
        )
        self.assertEqual(session.options.turn_handling["interruption"]["min_words"], 1)
        self.assertTrue(callable(session.commit_user_turn))  # what the stuck-turn watchdog calls
        await session.aclose()
