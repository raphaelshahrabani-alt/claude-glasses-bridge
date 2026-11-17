"""Looking through the glasses: upright pictures, the sharpest frame, what gets saved, and the camera's on/off."""
import asyncio
import base64
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image, ImageDraw  # noqa: E402

import vision  # noqa: E402


def sharp(size=(320, 180)):
    """A busy picture with lots of edges."""
    img = Image.new("RGB", size, (200, 200, 200))
    draw = ImageDraw.Draw(img)
    for x in range(0, size[0], 8):
        draw.rectangle([x, 0, x + 3, size[1]], fill=(20, 20, 20))
    return img


def blurry(size=(320, 180)):
    from PIL import ImageFilter

    return sharp(size).filter(ImageFilter.GaussianBlur(12))


def dark(size=(320, 180)):
    return Image.new("RGB", size, (5, 5, 5))


class PictureTest(unittest.TestCase):
    def test_rotation_codes_mean_ninety_degree_steps_not_degrees(self):
        self.assertEqual([vision.rotation_degrees(n) for n in (0, 1, 2, 3)], [0, 90, 180, 270])
        self.assertEqual(vision.rotation_degrees("VIDEO_ROTATION_90"), 90)
        self.assertEqual(vision.rotation_degrees(None), 0)

    def test_a_rotated_frame_is_turned_upright(self):
        # A picture whose top-left corner is red. Code 1 means "turn this 90 degrees clockwise to see it upright",
        # so the camera sends the picture turned 90 degrees counter-clockwise.
        upright_picture = Image.new("RGB", (40, 20), (0, 0, 255))
        upright_picture.putpixel((0, 0), (255, 0, 0))
        sideways = upright_picture.transpose(Image.Transpose.ROTATE_90)
        fixed = vision.upright(sideways, 1)
        self.assertEqual(fixed.size, (40, 20))
        self.assertEqual(fixed.getpixel((0, 0)), (255, 0, 0))
        upside_down = upright_picture.transpose(Image.Transpose.ROTATE_180)
        self.assertEqual(vision.upright(upside_down, 2).getpixel((0, 0)), (255, 0, 0))
        three = upright_picture.transpose(Image.Transpose.ROTATE_270)  # code 3: 270 clockwise to upright
        self.assertEqual(vision.upright(three, 3).getpixel((0, 0)), (255, 0, 0))
        self.assertEqual(vision.upright(upright_picture, 0).getpixel((0, 0)), (255, 0, 0))

    def test_the_sharp_bright_frame_wins(self):
        self.assertEqual(vision.pick_best([dark(), blurry(), sharp(), blurry()]), 2)
        self.assertEqual(vision.pick_best([sharp(), dark()]), 0)

    def test_notes_warn_about_poor_pictures(self):
        self.assertEqual(vision.note_for(*vision.score(sharp())), "")
        self.assertIn("very dark", vision.note_for(*vision.score(dark())))
        self.assertIn("blurry", vision.note_for(*vision.score(blurry())))

    def test_encoding_shrinks_big_pictures(self):
        data, size = vision.encode(Image.new("RGB", (4000, 3000), (10, 120, 200)))
        picture = Image.open(io.BytesIO(base64.b64decode(data)))
        self.assertLessEqual(max(picture.size), 1280)
        self.assertEqual(len(base64.b64decode(data)), size)


class LookerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.commands = []
        self.clock = [1000.0]
        self.frames_to_send = []  # (delay in fake seconds after "on", image, rotation)
        self.track = True
        self.looker = vision.Looker(send=self.send, to_image=lambda data: data, has_track=lambda: self.track,
                                    now=lambda: self.clock[0], sleep=self.sleep, wake_s=3.0, settle_s=1.0, keep_s=0.05,
                                    directory=Path(self.tmp.name) / "camera")
        self.turned_on_at = None

    async def asyncTearDown(self):
        await self.looker.close()
        self.tmp.cleanup()

    async def send(self, on):
        self.commands.append(on)
        if on:
            self.turned_on_at = self.clock[0]

    async def sleep(self, seconds):
        self.clock[0] += seconds
        if self.turned_on_at is not None:
            for delay, image, rotation in list(self.frames_to_send):
                if self.clock[0] >= self.turned_on_at + delay:
                    self.looker.add(image, rotation)
                    self.frames_to_send.remove((delay, image, rotation))
        await asyncio.sleep(0)

    async def test_it_wakes_the_camera_picks_the_sharpest_frame_and_saves_it(self):
        self.frames_to_send = [(0.5, dark(), 0), (0.9, blurry(), 0), (1.2, sharp(), 0), (1.5, blurry(), 0)]
        look = await self.looker.look()
        self.assertIsNotNone(look)
        self.assertEqual(self.commands, [True])
        self.assertGreaterEqual(look.frames, 3)
        self.assertEqual(look.note, "")  # a good picture needs no warning
        saved = Path(self.tmp.name) / "camera" / "last.jpg"
        self.assertEqual(look.path, str(saved))
        self.assertTrue(Image.open(saved).size[0] > 0)
        # the chosen frame is the sharp one: its edges are strong
        self.assertGreater(look.sharpness, 60)

    async def test_the_camera_stays_on_for_a_follow_up_then_goes_off(self):
        self.frames_to_send = [(0.5, sharp(), 0)]
        await self.looker.look()
        self.looker.add(sharp(), 0)  # frames keep arriving while it is on
        again = await self.looker.look()
        self.assertIsNotNone(again)
        self.assertEqual(self.commands, [True])  # no second wake-up
        await asyncio.sleep(0.2)  # the keep-on wait passes
        self.assertEqual(self.commands, [True, False])
        self.assertFalse(self.looker.on)

    async def test_a_poor_picture_comes_with_a_warning(self):
        self.frames_to_send = [(0.5, dark(), 0), (1.0, dark(), 0)]
        look = await self.looker.look()
        self.assertIn("very dark", look.note)

    async def test_no_picture_in_time_says_why_and_turns_the_camera_off(self):
        self.track = False
        look = await self.looker.look()
        self.assertIsNone(look)
        self.assertEqual(self.looker.problem, "track")
        self.assertEqual(self.commands, [True, False])
        self.track = True
        self.looker.problem = ""
        await self.looker.look()
        self.assertEqual(self.looker.problem, "frames")

    async def test_the_phone_not_answering_is_reported(self):
        async def broken(on):
            raise RuntimeError("room closed")

        self.looker.send = broken
        self.assertIsNone(await self.looker.look())
        self.assertEqual(self.looker.problem, "phone")

    async def test_a_rotated_frame_is_delivered_upright(self):
        picture = Image.new("RGB", (60, 30), (0, 0, 255))
        picture.putpixel((0, 0), (255, 0, 0))
        self.frames_to_send = [(0.5, picture.transpose(Image.Transpose.ROTATE_90), 1)]
        look = await self.looker.look()
        self.assertEqual((look.width, look.height), (60, 30))  # landscape again, not sideways

    async def test_ending_the_call_turns_the_camera_off_at_once(self):
        self.frames_to_send = [(0.5, sharp(), 0)]
        self.looker.keep_s = 60
        await self.looker.look()
        await self.looker.close()
        self.assertEqual(self.commands, [True, False])


if __name__ == "__main__":
    unittest.main()
