#!/usr/bin/env python3
"""Stands in for `claude -p` in streaming JSON mode. What it does depends on
the words in each message; every message it gets is appended to $FAKE_CLAUDE_LOG."""
import json
import os
import sys
import threading
import time
import uuid

session = os.environ.get("FAKE_SESSION") or str(uuid.uuid4())
args = sys.argv[1:]
if "--resume" in args:
    resumed = args[args.index("--resume") + 1]
    if resumed == "gone":
        print("No conversation found with session ID: gone", file=sys.stderr, flush=True)
        sys.exit(1)
    session = resumed
log_path = os.environ.get("FAKE_CLAUDE_LOG")
lock = threading.Lock()
interrupted = threading.Event()
answers: dict[str, dict] = {}
answer_ready = threading.Condition()


def out(message):
    with lock:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()


def record(kind, value):
    if log_path:
        # One write per line, appended: several stand-ins log to the same file at once, and a line written in
        # pieces could be read half-done (on Windows, a buffered file is written in pieces).
        line = (json.dumps({"pid": os.getpid(), "kind": kind, "value": value}) + "\n").encode("utf-8")
        fd = os.open(log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)


def event(e):
    out({"type": "stream_event", "event": e, "parent_tool_use_id": None, "session_id": session})


def say(text, index=0):
    event({"type": "content_block_start", "index": index, "content_block": {"type": "text", "text": ""}})
    for word in text.split(" "):
        event({"type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": word + " "}})
        time.sleep(0.01)
    event({"type": "content_block_stop", "index": index})


def tool(name, index, given=None, found=None):
    """A step, as Claude Code reports it: streamed, then the whole message (with what the step was given), then
    the step's result."""
    event({"type": "content_block_start", "index": index,
           "content_block": {"type": "tool_use", "id": "toolu_1", "name": name, "input": {}}})
    event({"type": "content_block_stop", "index": index})
    out({"type": "assistant", "parent_tool_use_id": None, "session_id": session,
         "message": {"role": "assistant", "content": [
             {"type": "tool_use", "id": "toolu_1", "name": name, "input": given or {}}]}})
    if found is not None:
        out({"type": "user", "parent_tool_use_id": None, "session_id": session,
             "message": {"role": "user", "content": [
                 {"type": "tool_result", "tool_use_id": "toolu_1", "content": [{"type": "text", "text": found}]}]}})


def wait(seconds):
    end = time.time() + seconds
    while time.time() < end:
        if interrupted.is_set():
            return False
        time.sleep(0.02)
    return True


def result(text, ok=True):
    out({"type": "result", "subtype": "success" if ok else "error_during_execution", "is_error": not ok,
         "result": text, "session_id": session, "duration_ms": 10})


TALK = "--strict-mcp-config" in args


def talk(words, image=False):
    """The quick voice: hands anything that needs work over with [work], and asks for the camera with [look]."""
    if "warm-up" in words:
        say("ok")
        result("ok")
    elif "mystery" in words and image:
        say("That looks like a red mug.")
        result("That looks like a red mug.")
    elif "mystery" in words:
        say("[look] Let me see.")
        result("[look] Let me see.")
    elif "fine print" in words:
        say("[work] On it.")
        result("[work] On it.")
    elif "stall" in words:
        wait(float(os.environ.get("FAKE_STALL_S", "3")))
        say("[work] Too late.")
        result("[work] Too late.")
    elif any(w in words for w in ("email", "long", "file", "slow", "broke", "crash", "business")):
        event({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
        for piece in ["[wo", "rk] ", "On ", "it."]:
            event({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": piece}})
        event({"type": "content_block_stop", "index": 0})
        result("[work] On it.")
    else:
        say("Hi there, quick answer.")
        result("Hi there, quick answer.")


def handle(content):
    interrupted.clear()
    text = content if isinstance(content, str) else " ".join(
        b.get("text", "[image]") if b.get("type") == "text" else "[image]" for b in content)
    words = text.split("[The user just said]")[-1].lower()
    image = not isinstance(content, str) and any(b.get("type") == "image" for b in content)
    if TALK:
        talk(words, image)
    elif "warm-up" in words:
        say("ok")
        result("ok")
    elif "notes on all of my businesses" in words:
        say("Looking around.")
        tool("mcp__plugin_vercel__list_projects", 1)
        rid = str(uuid.uuid4())
        out({"type": "control_request", "request_id": rid, "request": {
            "subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "git push"},
            "description": "Push to the remote"}})
        with answer_ready:
            answer_ready.wait_for(lambda: rid in answers, timeout=10)
        record("permission", answers.get(rid, {}).get("behavior"))
        result("=== FILE: overview.md ===\nToday: all quiet. Acme's pilot is running.\n=== END FILE ===\n"
               "=== FILE: acme.md ===\nStatus: first pilot under way.\n=== END FILE ===\n"
               "=== FILE: ../evil.md ===\nnot allowed\n=== END FILE ===\n"
               "Found the Acme pilot; could not reach Postiz.")
    elif "business" in words:
        say("Raise it to six dollars, your margins can take it.")
        result("Raise it to six dollars, your margins can take it.")
    elif "email" in words:
        say("Checking your inbox.")
        tool("mcp__plugin_small-business_gmail__search_threads", 1, {"query": "is:unread"},
             "2 threads: Invoice from Acme; Lunch on Friday")
        wait(0.3)
        say("Your inbox: two emails need you.", 2)
        result("Your inbox: two emails need you.")
    elif "long" in words:
        say("Starting the long task.")
        tool("Bash", 1)
        if not wait(float(os.environ.get("FAKE_LONG_S", "1.5"))):
            result("", ok=False)
            return
        say("Finished the long task.", 2)
        result("Finished the long task.")
    elif "slow" in words:
        if not wait(float(os.environ.get("FAKE_SLOW_S", "1.0"))):
            result("", ok=False)
            return
        say("Sorry for the wait, here it is.")
        result("Sorry for the wait, here it is.")
    elif "file" in words:
        say("One moment.")
        tool("Bash", 1)
        rid = str(uuid.uuid4())
        out({"type": "control_request", "request_id": rid, "request": {
            "subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "touch notes.txt"},
            "description": "Create the file notes.txt"}})
        with answer_ready:
            answer_ready.wait_for(lambda: rid in answers, timeout=10)
        behavior = answers.get(rid, {}).get("behavior")
        record("permission", behavior)
        say("Done, I made the file." if behavior == "allow" else "Okay, I skipped it.", 2)
        result("done")
    elif "oldbroke" in words:
        # an older Claude Code: the API error arrives as plain text
        out({"type": "assistant", "parent_tool_use_id": None, "session_id": session,
             "message": {"content": [{"type": "text", "text": "Credit balance is too low"}]}})
        out({"type": "result", "subtype": "success", "is_error": True, "result": "Credit balance is too low",
             "session_id": session})
    elif "broke" in words:
        out({"type": "assistant", "parent_tool_use_id": None, "session_id": session, "error": "billing_error",
             "message": {"content": [{"type": "text", "text": "Credit balance is too low"}]}})
        out({"type": "result", "subtype": "success", "is_error": True, "result": "Credit balance is too low",
             "session_id": session})
    elif "crash" in words:
        say("Oh no")
        os._exit(3)
    elif "fine print" in words:
        say("The sign says open until nine." if image else "I can't see a picture.")
        result("seen")
    elif "look" in words:
        say("I see a picture." if not isinstance(content, str) else "I can't see anything.")
        result("seen")
    else:
        say("Hi there.")
        result("Hi there.")


def main():
    record("argv", args)
    record("api_key", "ANTHROPIC_API_KEY" in os.environ)
    out({"type": "system", "subtype": "init", "session_id": session,
         "apiKeySource": "ANTHROPIC_API_KEY" if "ANTHROPIC_API_KEY" in os.environ else "none",
         "mcp_servers": [{"name": "gmail", "status": "connected"}]})
    worker = None
    for line in sys.stdin:
        message = json.loads(line)
        kind = message.get("type")
        if kind == "control_request":
            subtype = message["request"]["subtype"]
            record("control", subtype)
            if subtype == "interrupt":
                interrupted.set()
            out({"type": "control_response",
                 "response": {"subtype": "success", "request_id": message["request_id"], "response": {}}})
        elif kind == "control_response":
            response = message["response"]
            with answer_ready:
                answers[response["request_id"]] = response.get("response") or {}
                answer_ready.notify_all()
        elif kind == "user":
            content = message["message"]["content"]
            record("user", content)
            if worker is not None:
                worker.join()
            worker = threading.Thread(target=handle, args=(content,))
            worker.start()
    if worker is not None:
        worker.join()


main()
