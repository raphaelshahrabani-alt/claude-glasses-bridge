"""Making written answers easy to listen to.

Claude writes for the eye. File paths, links, code names, long ids and symbols turn into mumbling when a voice
reads them out, so they are reworded before they reach the voice: "the file notes dot txt", "a link to example
dot com", "snake case name". Plain prose passes through untouched.
"""
from __future__ import annotations

import re
from typing import AsyncIterable, AsyncIterator

EXTENSIONS = ("py", "js", "ts", "tsx", "jsx", "json", "md", "txt", "csv", "pdf", "png", "jpg", "jpeg", "html",
              "css", "yaml", "yml", "toml", "sh", "cmd", "exe", "swift", "sql", "env", "log", "xlsx", "docx", "zip")

PATH = re.compile(r"(?<![\w/:.\\])(?:[A-Za-z]:[\\/]|~[\\/]|/)(?:[\w.@+-]+[\\/])+([\w.@+-]+)")
URL = re.compile(r"https?://(?:www\.)?([^\s/?#]+)(?:[/?#]\S*)?")
EMAIL = re.compile(r"\b([\w.+-]+)@([\w-]+(?:\.[\w-]+)+)\b")
LONG_ID = re.compile(r"\b(?=[0-9a-f-]*\d)(?=[0-9a-f-]*[a-f])[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b|\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{12,}\b", re.I)
FILENAME = re.compile(r"\b([\w-]+(?:\.[\w-]+)*)\.(" + "|".join(EXTENSIONS) + r")\b", re.I)
SNAKE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
CAMEL = re.compile(r"\b[a-z]{3,}(?:[A-Z][a-z0-9]+)+\b")
MONEY = re.compile(r"\$(\d[\d,]*(?:\.\d+)?)(?:\s?([kKmMbB])\b|\s+(thousand|million|billion)\b)?")
SCALE = {"k": "thousand", "m": "million", "b": "billion"}
SENTENCE_END = re.compile(r"[.!?]+[\"')\]]*\s+|\n+")
MAX_HOLD = 240  # characters held back waiting for the end of a sentence


def _dotted(name: str) -> str:
    return name.replace("-", " ").replace("_", " ").replace(".", " dot ")


def _split_camel(word: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", word).lower()


def _money(match: re.Match[str]) -> str:
    amount = match.group(1)
    scale = SCALE.get((match.group(2) or "").lower()) or match.group(3)
    return f"{amount} {scale} dollars" if scale else f"{amount} dollars"


def speakable(text: str) -> str:
    """The same words, reworded where reading them aloud would mumble."""
    text = text.replace("`", "")
    text = URL.sub(lambda m: "a link to " + _dotted(m.group(1)), text)
    text = EMAIL.sub(lambda m: f"{m.group(1).replace('.', ' dot ')} at {_dotted(m.group(2))}", text)
    text = PATH.sub(lambda m: "the file " + _dotted(m.group(1)) if "." in m.group(1) else "the folder " + _dotted(m.group(1)), text)
    text = LONG_ID.sub("a long ID", text)
    text = FILENAME.sub(lambda m: _dotted(m.group(0)), text)
    text = SNAKE.sub(lambda m: m.group(0).replace("_", " "), text)
    text = CAMEL.sub(lambda m: _split_camel(m.group(0)), text)
    text = MONEY.sub(_money, text)
    text = re.sub(r"(\d)\s?%", r"\1 percent", text)
    text = re.sub(r"#(\d+)\b", r"number \1", text)
    text = re.sub(r"\s*(?:->|=>|→)\s*", " to ", text)
    text = re.sub(r"\s*&\s*", " and ", text)
    text = re.sub(r"\s+\+\s+", " plus ", text)
    text = re.sub(r"\s*[×]\s*", " times ", text)
    text = re.sub(r"[≈~](?=\s?\d)", "about ", text)
    return re.sub(r"[ \t]{2,}", " ", text)


async def speakable_stream(text: AsyncIterable[str]) -> AsyncIterator[str]:
    """For the voice's text pipeline: holds each sentence until it is whole, then rewords it."""
    buffer = ""
    async for chunk in text:
        buffer += chunk
        while True:
            boundary = SENTENCE_END.search(buffer)
            if boundary:
                cut = boundary.end()
            elif len(buffer) > MAX_HOLD and " " in buffer[:MAX_HOLD]:
                cut = buffer.rfind(" ", 0, MAX_HOLD) + 1
            else:
                break
            sentence, buffer = buffer[:cut], buffer[cut:]
            yield speakable(sentence)
    if buffer:
        yield speakable(buffer)
