"""Runs the voice program's tests and prints which ones failed, as one JSON line (for selfcode.py, which checks that a
change to the program breaks nothing before it is kept).

    python testids.py [tests folder] [--only test.id ...]

As it goes it also writes, so that a run that dies part way still says where:
- to stderr, a line before each test (which test was running when it stopped);
- to stdout, a line for each test that fails, as it fails.
A test that hangs is stopped after a few minutes with a traceback of where it was stuck.
"""
from __future__ import annotations

import faulthandler
import io
import json
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARK = "@@TESTS@@"
RUN = "@@RUN@@"
FAILED = "@@FAILED@@"
LISTED = "@@LISTED@@"
PER_TEST_S = float(os.environ.get("GLASSES_TEST_TIMEOUT_S", "180"))


def _reason(err) -> str:
    try:
        lines = "".join(__import__("traceback").format_exception(*err)).strip().splitlines()
    except Exception:  # noqa: BLE001
        return str(err[1])[:300]
    return lines[-1][:300] if lines else ""


class Result(unittest.TextTestResult):
    def startTest(self, test):
        sys.__stderr__.write(f"{RUN}{test.id()}\n")
        sys.__stderr__.flush()
        faulthandler.dump_traceback_later(PER_TEST_S, exit=True)  # a hang: where it was stuck, then stop
        super().startTest(test)

    def stopTest(self, test):
        faulthandler.cancel_dump_traceback_later()
        super().stopTest(test)

    def _note(self, test, err):
        sys.__stdout__.write(f"{FAILED}{test.id()}\t{_reason(err)}\n")
        sys.__stdout__.flush()

    def addError(self, test, err):
        self._note(test, err)
        super().addError(test, err)

    def addFailure(self, test, err):
        self._note(test, err)
        super().addFailure(test, err)


def _each(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _each(item)
        else:
            yield item


def main(argv: list[str]) -> int:
    faulthandler.enable(sys.__stderr__)  # a hard crash still says where
    if sys.path and Path(sys.path[0] or ".").resolve() == HERE:
        del sys.path[0]  # the tests being checked may be another copy of the program: let them find their own files
    only = argv[argv.index("--only") + 1:] if "--only" in argv else []
    argv = argv[:argv.index("--only")] if "--only" in argv else argv
    folder = Path(argv[0]) if argv else HERE / "tests"
    if only:  # just these tests, by name (a failure tried once more)
        sys.path.insert(0, str(folder))
        suite = unittest.defaultTestLoader.loadTestsFromNames(only)
    else:
        suite = unittest.defaultTestLoader.discover(str(folder), top_level_dir=str(folder))
    sys.__stdout__.write(LISTED + json.dumps([test.id() for test in _each(suite)]) + "\n")
    sys.__stdout__.flush()
    result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0, resultclass=Result).run(suite)
    failed = {}
    for test, trace in result.failures + result.errors:
        lines = trace.strip().splitlines()
        failed[test.id()] = lines[-1][:300] if lines else ""
    sys.__stdout__.write(MARK + json.dumps({"ran": result.testsRun, "failed": failed}) + "\n")
    sys.__stdout__.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
