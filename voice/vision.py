"""Looking through the glasses.

The phone only streams the glasses camera while it is asked to. A look wakes it, collects a few frames as the
camera settles, keeps the sharpest, turns it upright, saves it where you can see it (`glasses lastlook`), and
hands it to Claude. The camera stays on for a few more seconds, so "and what about the one on the left?" is
instant, and then goes off.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

log = logging.getLogger("glasses.voice")

# LiveKit reports a frame's rotation as a code, not as degrees: 0, 1, 2 and 3 mean 0, 90, 180 and 270 degrees
# clockwise. (Reading the code as degrees turned a rotated picture by one degree instead of upright.)
ROTATION_DEGREES = {0: 0, 1: 90, 2: 180, 3: 270}

DARK = 40.0  # average brightness (0-255) below this: too dark to see much
BLURRY = 60.0  # edge strength below this (on a 320 pixel wide copy): too blurry to read small text
MAX_SIDE = 1280


def rotation_degrees(value: Any) -> int:
    """Clockwise degrees (0, 90, 180, 270) for LiveKit's rotation code, which may also arrive as a name."""
    try:
        return ROTATION_DEGREES.get(int(value), 0)
    except (TypeError, ValueError):
        text = str(value)
        for degrees in (90, 180, 270):
            if str(degrees) in text:
                return degrees
        return 0


def upright(image: Any, rotation: Any) -> Any:
    """The picture turned so that up is up."""
    from PIL import Image

    degrees = rotation_degrees(rotation)
    if degrees == 90:
        return image.transpose(Image.Transpose.ROTATE_270)  # PIL turns counter-clockwise; this is 90 clockwise
    if degrees == 180:
        return image.transpose(Image.Transpose.ROTATE_180)
    if degrees == 270:
        return image.transpose(Image.Transpose.ROTATE_90)
    return image


def score(image: Any) -> tuple[float, float]:
    """(brightness, sharpness) of a picture. Sharpness is the strength of its edges, measured on a small copy."""
    from PIL import ImageFilter, ImageStat

    gray = image.convert("L")
    gray.thumbnail((320, 320))
    brightness = ImageStat.Stat(gray).mean[0]
    sharpness = ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).var[0] ** 0.5
    return brightness, sharpness


def quality(brightness: float, sharpness: float) -> float:
    """One number to rank frames by: sharp counts most, and a dark or blown-out frame is marked down."""
    exposure = min(1.0, brightness / 70.0) * min(1.0, (255.0 - brightness) / 40.0)
    return sharpness * max(exposure, 0.05)


def pick_best(images: list[Any]) -> int:
    """Index of the best frame."""
    scores = [quality(*score(image)) for image in images]
    return max(range(len(images)), key=scores.__getitem__)


def encode(image: Any, max_side: int = MAX_SIDE, quality_percent: int = 85) -> tuple[str, int]:
    """(base64 JPEG, its size in bytes), shrunk so its longest side is at most max_side."""
    image = image.convert("RGB")
    image.thumbnail((max_side, max_side))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=quality_percent)
    data = buffer.getvalue()
    return base64.b64encode(data).decode(), len(data)


@dataclass
class Look:
    """What a look produced. `note` warns Claude when the picture is poor, so it says so instead of guessing."""

    b64: str
    width: int
    height: int
    brightness: float
    sharpness: float
    frames: int
    seconds: float
    note: str = ""
    path: str = ""


def note_for(brightness: float, sharpness: float) -> str:
    problems = []
    if brightness < DARK:
        problems.append("very dark")
    if sharpness < BLURRY:
        problems.append("blurry")
    return "The picture is " + " and ".join(problems) + ". Say so if it stops you answering well; don't guess." if problems else ""


@dataclass
class Shot:
    at: float
    rotation: Any
    data: Any


@dataclass
class Looker:
    """The camera logic, with the phone and the clock passed in so it can be tested."""

    send: Callable[[bool], Awaitable[None]]  # tell the phone to turn the glasses camera on or off
    to_image: Callable[[Any], Any]  # a frame as a PIL image
    has_track: Callable[[], bool] = lambda: True
    now: Callable[[], float] = time.time
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    wake_s: float = 12.0
    settle_s: float = 1.2
    keep_s: float = 15.0
    directory: Path | None = None
    shots: deque[Shot] = field(default_factory=lambda: deque(maxlen=8))
    on: bool = False
    problem: str = ""
    _off: asyncio.Task[None] | None = None

    def add(self, data: Any, rotation: Any = 0) -> None:
        self.shots.append(Shot(self.now(), rotation, data))

    async def look(self) -> Look | None:
        """A picture of what the glasses see now, or None (with `problem` saying why)."""
        self.problem = ""
        asked = self.now()
        started = asked
        self._cancel_off()
        warm = self.on and any(asked - s.at < 1.0 for s in self.shots)
        if not warm:
            try:
                await self.send(True)
            except Exception:
                log.exception("could not ask the phone for the glasses camera")
                self.problem = "phone"
                return None
            self.on = True
            deadline = self.now() + self.wake_s
            while not any(s.at > asked for s in self.shots):
                if self.now() >= deadline:
                    self.problem = "frames" if self.has_track() else "track"
                    log.warning("camera: no picture within %.0fs (%s)", self.wake_s,
                                "the phone sent a video track but no frames" if self.has_track()
                                else "the phone never sent a video track: is Vision Claw open and the glasses connected?")
                    await self._turn_off()
                    return None
                await self.sleep(0.2)
        await self.sleep(0.3 if warm else self.settle_s)  # the first frames after waking are dark while exposure settles
        look = self._best(asked)
        if look is not None and look.brightness < DARK:
            await self.sleep(1.0)  # still dark: give it a moment longer and pick again
            look = self._best(asked) or look
        if look is None:
            self.problem = "frames"
            await self._turn_off()
            return None
        look.seconds = self.now() - started
        self._save(look)
        log.info("camera: picture after %.1fs from %d frame(s), %dx%d, brightness %.0f, sharpness %.0f%s",
                 look.seconds, look.frames, look.width, look.height, look.brightness, look.sharpness,
                 f" ({look.note.split('.')[0].lower()})" if look.note else "")
        self._schedule_off()
        return look

    def _best(self, asked: float) -> Look | None:
        fresh = [s for s in self.shots if s.at > asked - 0.5]
        if not fresh:
            return None
        newest = fresh[-5:]
        images = []
        for shot in newest:
            try:
                images.append(upright(self.to_image(shot.data), shot.rotation))
            except Exception:
                log.exception("camera: could not read a frame")
        if not images:
            return None
        best = images[pick_best(images)]
        brightness, sharpness = score(best)
        b64, _size = encode(best)
        width, height = best.size
        return Look(b64, width, height, brightness, sharpness, len(images), 0.0, note_for(brightness, sharpness))

    def _save(self, look: Look) -> None:
        if self.directory is None:
            return
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            path = self.directory / "last.jpg"
            path.write_bytes(base64.b64decode(look.b64))
            look.path = str(path)
        except OSError:
            log.exception("camera: could not keep the picture")

    # ---- turning the camera off again ---------------------------------------

    def _cancel_off(self) -> None:
        if self._off is not None:
            self._off.cancel()
            self._off = None

    def _schedule_off(self) -> None:
        async def later() -> None:
            try:
                await asyncio.sleep(self.keep_s)  # real time: this is how long the camera stays on
            except asyncio.CancelledError:
                return
            self._off = None
            await self._turn_off()

        if self.keep_s <= 0:
            self._off = asyncio.ensure_future(self._turn_off())
        else:
            self._off = asyncio.ensure_future(later())

    async def _turn_off(self) -> None:
        if not self.on:
            return
        self.on = False
        try:
            await self.send(False)
        except Exception:
            log.exception("could not tell the phone to turn the glasses camera off")

    async def close(self) -> None:
        """The call ended: the camera goes off now, not after the wait."""
        self._cancel_off()
        await self._turn_off()
