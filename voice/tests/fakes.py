"""Helpers the tests share (not tests themselves)."""
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def fake_claude() -> str:
    """How to start fake_claude.py as if it were `claude`. Linux and the Mac run the script itself; Windows can't
    start a .py file, so it gets a .cmd that runs it with this Python (kept out of the program's folder)."""
    script = HERE / "fake_claude.py"
    if os.name != "nt":
        return str(script)
    folder = Path(tempfile.gettempdir()) / "glasses-fake-claude"
    folder.mkdir(parents=True, exist_ok=True)
    wrapper = folder / f"claude-{os.getpid()}.cmd"
    wrapper.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    return str(wrapper)
