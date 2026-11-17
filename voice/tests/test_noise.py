"""Ending a turn that noise keeps open, and the noise-cancellation setting."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import envfile  # noqa: E402
import glasses_cli  # noqa: E402
import noise  # noqa: E402
from launcher import Launcher, venv_python  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class WatchdogTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.committed = []
        self.dog = noise.TurnWatchdog(lambda: self.committed.append(self.clock()), stuck_s=2.5, now=self.clock)

    def test_a_turn_noise_keeps_open_is_ended_once_the_words_stop(self):
        self.dog.on_state("speaking")
        self.dog.on_words("check my email")
        self.clock.advance(1.0)
        self.assertFalse(self.dog.tick())  # words came a moment ago
        self.clock.advance(1.6)
        self.assertTrue(self.dog.tick())  # 2.6s with no new words, still "speaking"
        self.assertEqual(len(self.committed), 1)
        self.clock.advance(5)
        self.assertFalse(self.dog.tick())  # nothing new to commit

    def test_a_long_sentence_is_never_cut_while_words_keep_coming(self):
        self.dog.on_state("speaking")
        for _ in range(10):
            self.dog.on_words("and then another part")
            self.clock.advance(2.0)
            self.assertFalse(self.dog.tick())
        self.assertEqual(self.committed, [])

    def test_a_turn_that_ended_by_itself_is_left_alone(self):
        self.dog.on_state("speaking")
        self.dog.on_words("hello")
        self.dog.on_state("listening")
        self.clock.advance(10)
        self.assertFalse(self.dog.tick())

    def test_noise_alone_with_no_words_is_not_a_turn(self):
        self.dog.on_state("speaking")
        self.dog.on_words("   ")
        self.clock.advance(30)
        self.assertFalse(self.dog.tick())

    def test_the_next_thing_you_say_in_the_noise_is_handled_too(self):
        self.dog.on_state("speaking")
        self.dog.on_words("first thing")
        self.clock.advance(3)
        self.assertTrue(self.dog.tick())
        self.dog.on_words("second thing")  # the detector is still stuck on "speaking"
        self.clock.advance(3)
        self.assertTrue(self.dog.tick())
        self.assertEqual(len(self.committed), 2)

    def test_a_failing_commit_is_survived(self):
        def boom():
            raise RuntimeError("session closed")

        dog = noise.TurnWatchdog(boom, now=self.clock)
        dog.on_state("speaking")
        dog.on_words("hello")
        self.clock.advance(5)
        self.assertFalse(dog.tick())


class SettingsTest(unittest.TestCase):
    def test_noise_setting(self):
        self.assertEqual(noise.noise_setting({}), "off")
        self.assertEqual(noise.noise_setting({"GLASSES_NOISE": "BVC"}), "bvc")
        self.assertEqual(noise.noise_setting({"GLASSES_NOISE": "nc"}), "nc")
        self.assertEqual(noise.noise_setting({"GLASSES_NOISE": "loud"}), "off")

    def test_vad_threshold(self):
        self.assertIsNone(noise.vad_threshold({}))
        self.assertEqual(noise.vad_threshold({"GLASSES_VAD_THRESHOLD": "0.65"}), 0.65)
        self.assertIsNone(noise.vad_threshold({"GLASSES_VAD_THRESHOLD": "0.99"}))
        self.assertIsNone(noise.vad_threshold({"GLASSES_VAD_THRESHOLD": "loud"}))

    def test_room_options_off_and_unavailable(self):
        self.assertIsNone(noise.room_options("off"))
        broken = SimpleNamespace(NC=lambda: 1 / 0, BVC=lambda: 1 / 0)
        self.assertIsNone(noise.room_options("bvc", plugin=broken))  # logs, and the call goes on without it

    def test_room_options_turn_the_chosen_cancellation_on(self):
        try:
            from livekit.agents import room_io  # noqa: F401
        except ImportError:
            self.skipTest("livekit-agents is not installed")
        plugin = SimpleNamespace(NC=lambda: "the-nc-model", BVC=lambda: "the-bvc-model")
        self.assertEqual(noise.room_options("nc", plugin=plugin).audio_input.noise_cancellation, "the-nc-model")
        self.assertEqual(noise.room_options("bvc", plugin=plugin).audio_input.noise_cancellation, "the-bvc-model")


class NoiseCommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        py = venv_python(self.data)
        py.parent.mkdir(parents=True)
        py.write_text("")
        self.launcher = Launcher(data_dir=self.data, say=lambda s: None)
        self.said, self.ran = [], []
        self.installed = False

    def tearDown(self):
        self.tmp.cleanup()

    def run_command(self, *args, pip_ok=True):
        def run(cmd, **kw):
            self.ran.append(cmd)
            if cmd[1] == "-c":
                return subprocess.CompletedProcess(cmd, 0 if self.installed else 1, stdout="", stderr="")
            self.installed = pip_ok
            return subprocess.CompletedProcess(cmd, 0 if pip_ok else 1, stdout="", stderr="" if pip_ok else "no network")

        return glasses_cli.noise_command(list(args), self.launcher, run=run, say=self.said.append)

    def test_it_shows_the_setting(self):
        self.assertEqual(self.run_command(), 0)
        self.assertIn("Noise cancellation is: off", self.said[0])
        self.assertIn("always ended for you", "\n".join(self.said))

    def test_turning_it_on_installs_the_part_once_and_saves_the_choice(self):
        self.assertEqual(self.run_command("bvc"), 0)
        self.assertEqual(envfile.read(self.data / "voice.env")["GLASSES_NOISE"], "bvc")
        installs = [c for c in self.ran if "pip" in c]
        self.assertEqual(len(installs), 1)
        self.assertIn("livekit-plugins-noise-cancellation>=0.3,<0.4", installs[0])
        self.assertIn("glasses stop", "\n".join(self.said))
        self.ran.clear()
        self.assertEqual(self.run_command("nc"), 0)  # already installed: nothing to download
        self.assertFalse([c for c in self.ran if "pip" in c])
        self.assertEqual(envfile.read(self.data / "voice.env")["GLASSES_NOISE"], "nc")
        self.assertEqual(self.run_command("off"), 0)
        self.assertEqual(envfile.read(self.data / "voice.env")["GLASSES_NOISE"], "off")

    def test_a_failed_install_changes_nothing(self):
        self.assertEqual(self.run_command("bvc", pip_ok=False), 1)
        self.assertFalse((self.data / "voice.env").exists())
        self.assertIn("It didn't install: no network", "\n".join(self.said))

    def test_unknown_choices_and_no_voice_program(self):
        self.assertEqual(self.run_command("loud"), 1)
        venv_python(self.data).unlink()
        self.assertEqual(self.run_command("bvc"), 1)
        self.assertIn("Run: glasses setup", "\n".join(self.said))

    def test_the_command_is_listed(self):
        self.assertIn("glasses noise", glasses_cli.USAGE)


if __name__ == "__main__":
    unittest.main()
