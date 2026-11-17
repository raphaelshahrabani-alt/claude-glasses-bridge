"""The transcript record, the 'are we sure?' check, the timing lines, and rewording answers for the ear."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import hearing  # noqa: E402
import speech  # noqa: E402
from hearing import Hearing  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def heard(h, text, confidence):
    h.record(text, confidence, "en")
    return h.verdict(text)


class HearingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.h = Hearing(Path(self.tmp.name), now=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_clear_sentence_goes_through(self):
        v = heard(self.h, "check my email from the accountant", 0.97)
        self.assertEqual((v.action, v.text), ("go", "check my email from the accountant"))

    def test_a_sentence_the_service_is_unsure_of_is_read_back_not_acted_on(self):
        v = heard(self.h, "send the invoice to bill at acme dot com", 0.52)
        self.assertEqual(v.action, "say")
        self.assertIn("Did you say: send the invoice to bill at acme dot com?", v.say)
        self.clock.advance(5)
        self.h.record("yes", 0.9)
        again = self.h.verdict("yes")
        self.assertEqual((again.action, again.text), ("go", "send the invoice to bill at acme dot com"))  # the original request goes ahead

    def test_saying_no_to_the_read_back_asks_for_it_again(self):
        heard(self.h, "send the invoice to bill at acme dot com", 0.52)
        self.h.record("no", 0.9)
        v = self.h.verdict("no")
        self.assertEqual(v.action, "say")
        self.assertIn("say it again", v.say)

    def test_a_new_request_instead_of_an_answer_drops_the_read_back(self):
        heard(self.h, "send the invoice to bill at acme dot com", 0.52)
        v = heard(self.h, "what is on my calendar today", 0.95)
        self.assertEqual((v.action, v.text), ("go", "what is on my calendar today"))
        again = heard(self.h, "yes", 0.95)  # nothing is waiting to be confirmed any more
        self.assertEqual((again.action, again.text), ("go", "yes"))

    def test_mostly_garbage_asks_to_repeat_without_reading_it_back(self):
        v = heard(self.h, "uh the check mail ax count tent", 0.40)
        self.assertEqual(v.action, "say")
        self.assertNotIn("Did you say", v.say)
        self.assertIn("?", v.say)

    def test_a_short_burst_of_noise_is_ignored(self):
        v = heard(self.h, "the", 0.2)
        self.assertEqual(v.action, "ignore")

    def test_stop_and_yes_always_get_through(self):
        for word in ("stop", "cancel that", "yes", "no", "wait"):
            v = heard(self.h, word, 0.1)
            self.assertEqual(v.action, "go", word)

    def test_unknown_confidence_is_trusted(self):
        for unknown in (None, 0, 0.0):
            v = heard(self.h, "check my email please", unknown)
            self.assertEqual(v.action, "go")

    def test_it_never_loops_asking_again(self):
        first = heard(self.h, "uh the check mail ax count tent", 0.40)
        self.assertEqual(first.action, "say")
        self.clock.advance(6)
        second = heard(self.h, "check my mail account", 0.50)  # asked a moment ago: less strict now
        self.assertEqual(second.action, "go")
        self.clock.advance(60)
        third = heard(self.h, "check my mail account", 0.50)  # long ago: strict again
        self.assertEqual(third.action, "say")

    def test_several_pieces_of_one_sentence_are_judged_together(self):
        self.h.record("check my email", 0.99)
        self.h.record("and then call the garage tomorrow morning", 0.50)
        v = self.h.verdict("check my email and then call the garage tomorrow morning")
        # weighted by length: 3 words at .99 and 7 at .50 -> about .62, which is enough
        self.assertEqual(v.action, "go")
        self.assertAlmostEqual(v.confidence, (3 * 0.99 + 7 * 0.50) / 10, places=2)

    def test_events_from_the_speech_service_are_recorded(self):
        word = type("W", (str,), {})("axe")
        word.confidence = 0.3
        event = SimpleNamespace(type="final_transcript", alternatives=[
            SimpleNamespace(text="check the axe account", confidence=0.88, language="en", words=[word])])
        interim = SimpleNamespace(type="interim_transcript", alternatives=[SimpleNamespace(text="che", confidence=0.1, language="en", words=[])])
        self.h.on_event(interim)
        self.h.on_event(event)
        v = self.h.verdict("check the axe account")
        self.assertEqual(v.action, "go")
        records = [json.loads(line) for line in next(Path(self.tmp.name).glob("*.jsonl")).read_text().splitlines()]
        self.assertEqual([r["kind"] for r in records], ["heard", "turn"])
        self.assertEqual(records[0]["doubtful_words"], ["axe"])  # which word it wasn't sure of is kept for diagnosis

    def test_the_record_reads_back_newest_last_and_marks_what_was_not_acted_on(self):
        heard(self.h, "check my email", 0.97)
        self.clock.advance(5)
        heard(self.h, "uh the check mail ax count tent", 0.40)
        text = hearing.render_transcripts(hearing.recent_transcripts(Path(self.tmp.name)))
        lines = text.splitlines()
        self.assertIn("0.97", lines[0])
        self.assertIn("check my email", lines[0])
        self.assertIn("!", lines[1].split("0.40")[1][:4])
        self.assertIn("asked to repeat", lines[1])
        self.assertIn("Nothing has been heard", hearing.render_transcripts([]))

    def test_without_a_folder_nothing_is_written_and_nothing_breaks(self):
        quiet = Hearing(None, now=self.clock)
        self.assertEqual(heard(quiet, "check my email please", 0.9).action, "go")

    def test_timing_lines(self):
        self.assertEqual(hearing.timing_line("user", {"transcription_delay": 0.31, "end_of_turn_delay": 0.52}),
                         "timing, you: transcript came 0.31s, turn ended after 0.52s")
        self.assertEqual(hearing.timing_line("assistant", {"llm_node_ttft": 1.2, "tts_node_ttfb": 0.8}),
                         "timing, agent: first words from Claude 1.20s, first sound after 0.80s")
        self.assertIsNone(hearing.timing_line("user", {}))
        self.assertIsNone(hearing.timing_line("assistant", None))


class SpeakableTest(unittest.TestCase):
    def test_paths_links_addresses_and_ids_become_speech(self):
        said = speech.speakable("I changed C:\\Users\\me\\Documents\\kiosk\\notes.txt and ~/Desktop/app/src/page.ts, see "
                                "https://example-site.vercel.app/dashboard?x=1 or mail bill.smith@acme.com about "
                                "commit 9f90252a1b3c4d5e6f7a.")
        self.assertEqual(said, "I changed the file notes dot txt and the file page dot ts, see a link to example site dot "
                               "vercel dot app or mail bill dot smith at acme dot com about commit a long ID.")

    def test_code_names_are_split_but_brand_names_are_left_alone(self):
        said = speech.speakable("send_email_now in config.py calls useState on your iPhone with macOS, GitHub and ComplainAI.")
        self.assertEqual(said, "send email now in config dot py calls use state on your iPhone with macOS, GitHub and ComplainAI.")

    def test_money_percent_and_symbols(self):
        self.assertEqual(speech.speakable("It cost $1,200 and then $12 million, $3.5M, $45k, $9.99."),
                         "It cost 1,200 dollars and then 12 million dollars, 3.5 million dollars, 45 thousand dollars, 9.99 dollars.")
        self.assertEqual(speech.speakable("Up 50% & growing -> good #12, about ~5 minutes."),
                         "Up 50 percent and growing to good number 12, about about 5 minutes.")

    def test_plain_prose_is_untouched(self):
        for text in ("Hey Raph, your inbox has two new emails. Nothing urgent, e.g. nothing from clients.",
                     "Call 24/7 and/or Dr. Smith at 3.5 percent.", "Okay, going ahead."):
            self.assertEqual(speech.speakable(text), text)

    def test_the_stream_holds_each_sentence_whole_and_flushes_the_end(self):
        async def chunks():
            for piece in ["Look at C:\\a\\b\\notes", ".txt now. Then see ", "https://x.example.com/p for more", " info"]:
                yield piece

        async def collect():
            return [piece async for piece in speech.speakable_stream(chunks())]

        out = asyncio.run(collect())
        self.assertEqual(out, ["Look at the file notes dot txt now. ", "Then see a link to x dot example dot com for more info"])

    def test_a_very_long_sentence_is_not_held_for_ever(self):
        async def chunks():
            yield "word " * 100  # 500 characters and no full stop

        async def collect():
            return [piece async for piece in speech.speakable_stream(chunks())]

        out = asyncio.run(collect())
        self.assertGreater(len(out), 1)
        self.assertEqual("".join(out).split(), ["word"] * 100)


if __name__ == "__main__":
    unittest.main()
