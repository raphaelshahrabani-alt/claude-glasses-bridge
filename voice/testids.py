"""Runs the voice program's tests and prints which ones failed, as one JSON line (for selfcode.py, which checks that a
change to the program breaks nothing before it is kept).

    python testids.py [tests folder]
"""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARK = "@@TESTS@@"


def main(argv: list[str]) -> int:
    if sys.path and Path(sys.path[0] or ".").resolve() == HERE:
        del sys.path[0]  # the tests being checked may be another copy of the program: let them find their own files
    folder = Path(argv[0]) if argv else HERE / "tests"
    suite = unittest.defaultTestLoader.discover(str(folder), top_level_dir=str(folder))
    result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
    failed = {}
    for test, trace in result.failures + result.errors:
        lines = trace.strip().splitlines()
        failed[test.id()] = lines[-1][:300] if lines else ""
    print(MARK + json.dumps({"ran": result.testsRun, "failed": failed}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
