"""The live page: what the glasses are saying and doing, on your PC or your phone, as it happens.

The voice program serves it while it runs, on this PC only (http://127.0.0.1:8791). `glasses live` opens it here and
shares it with your own devices through Tailscale (https://<your-pc>:8443). Every request for the conversation needs
the access code you type into the phone app, so nobody else can read it.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import envfile  # noqa: E402
import livelog  # noqa: E402

log = logging.getLogger("glasses.voice")

PORT = int(os.environ.get("GLASSES_LIVE_PORT", "8791"))
PHONE_PORT = 8443  # Tailscale shares HTTPS on 443 (the phone app's login service), 8443 or 10000


def access_codes(visionclaw: Path) -> list[str]:
    """The access codes the phone app logs in with (GATEWAY_TOKENS="code:name,code2:name2")."""
    tokens = envfile.read(visionclaw / "gateway" / ".env").get("GATEWAY_TOKENS", "")
    codes = [item.split(":", 1)[0].strip() for item in tokens.split(",")]
    return [c for c in codes if c and not c.startswith("paste-")]


def make_handler(data_dir: Path, visionclaw: Path, on_call: Callable[[], bool]) -> type[BaseHTTPRequestHandler]:
    live_dir = data_dir / "live"

    class Handler(BaseHTTPRequestHandler):
        server_version = "glasses-live"

        def log_message(self, *args: Any) -> None:  # the page asks every second: keep it out of the logs
            pass

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; img-src data:; base-uri 'none'; "
                             "form-action 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, value: Any) -> None:
            self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _allowed(self) -> bool:
            given = self.headers.get("X-Access-Code", "")
            codes = access_codes(visionclaw)  # read each time, so a new code (glasses newcode) works at once
            if given and any(hmac.compare_digest(given.encode(), c.encode()) for c in codes):
                return True
            time.sleep(0.5)  # guessing codes is slow
            self._json(401, {"error": "access code needed"})
            return False

        def do_GET(self) -> None:  # noqa: N802 (the name http.server calls)
            url = urlparse(self.path)
            if url.path in ("/", "/index.html"):
                self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
                return
            if url.path == "/api/feed":
                if not self._allowed():
                    return
                query = parse_qs(url.query)
                today = datetime.now().strftime("%Y-%m-%d")
                day = (query.get("day") or [today])[0]
                try:
                    after = int((query.get("after") or ["0"])[0])
                except ValueError:
                    after = 0
                events, next_at = livelog.read(live_dir, day, after)
                try:
                    calling = bool(on_call())
                except Exception:  # noqa: BLE001
                    calling = False
                self._json(200, {"day": day, "today": today, "events": events, "next": next_at, "on_call": calling})
                return
            if url.path == "/api/days":
                if not self._allowed():
                    return
                self._json(200, {"days": livelog.days(live_dir)})
                return
            self._json(404, {"error": "not found"})

    return Handler


def serve(data_dir: Path, visionclaw: Path, port: int = PORT, host: str = "127.0.0.1",
          on_call: Callable[[], bool] | None = None) -> ThreadingHTTPServer:
    """Starts the page in the background and returns its server (server.shutdown() stops it)."""
    if on_call is None:
        import selfcode

        def on_call() -> bool:
            return selfcode.call_active(data_dir)

    server = ThreadingHTTPServer((host, port), make_handler(data_dir, visionclaw, on_call))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="live-page", daemon=True).start()
    return server


def serve_in_background(data_dir: Path, visionclaw: Path, port: int = PORT) -> ThreadingHTTPServer | None:
    """For the voice program: the page runs while it does. Never stops it from starting."""
    try:
        server = serve(data_dir, visionclaw, port)
    except OSError as err:
        log.warning("the live page couldn't start on port %s (%s); everything else works without it", port, err)
        return None
    log.info("the live page is at http://127.0.0.1:%s (glasses live opens it)", port)
    return server


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark">
<title>Glasses, live</title>
<style>
  :root {
    --bg: #0e1014; --panel: #171a21; --line: #262a33; --text: #e9eaee; --dim: #8b919e;
    --you: #2f6bf2; --claude: #1f232b; --work: #e0a93b; --ok: #3fbf7f; --bad: #e0605a;
  }
  * { box-sizing: border-box; }
  [hidden] { display: none !important; }
  html, body { margin: 0; background: var(--bg); color: var(--text);
    font: 15px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
  header { position: sticky; top: 0; z-index: 2; background: rgba(14,16,20,.92); backdrop-filter: blur(8px);
    border-bottom: 1px solid var(--line); padding: max(10px, env(safe-area-inset-top)) 16px 10px; }
  .bar { max-width: 760px; margin: 0 auto; display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  h1 { font-size: 16px; margin: 0 auto 0 0; font-weight: 650; letter-spacing: .2px; }
  .pill { font-size: 13px; padding: 3px 10px; border-radius: 999px; background: var(--panel);
    border: 1px solid var(--line); color: var(--dim); display: inline-flex; align-items: center; gap: 6px; }
  .pill .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--dim); }
  .pill.on { color: var(--text); } .pill.on .dot { background: var(--ok); box-shadow: 0 0 0 3px rgba(63,191,127,.2); }
  .pill.busy { color: var(--text); } .pill.busy .dot { background: var(--work); animation: pulse 1.2s infinite; }
  select { background: var(--panel); color: var(--text); border: 1px solid var(--line); border-radius: 8px;
    padding: 4px 6px; font: inherit; font-size: 13px; }
  main { max-width: 760px; margin: 0 auto; padding: 12px 14px 90px; }
  .divider { text-align: center; color: var(--dim); font-size: 12px; margin: 22px 0 10px; text-transform: uppercase;
    letter-spacing: .08em; }
  .row { display: flex; margin: 6px 0; }
  .row.you { justify-content: flex-end; }
  .bubble { max-width: 82%; padding: 8px 12px; border-radius: 16px; white-space: pre-wrap; overflow-wrap: anywhere; }
  .you .bubble { background: var(--you); color: #fff; border-bottom-right-radius: 5px; }
  .claude .bubble { background: var(--claude); border: 1px solid var(--line); border-bottom-left-radius: 5px; }
  .time { font-size: 11px; color: var(--dim); margin: 2px 6px 0; }
  .row.you .time { text-align: right; }
  .stack { display: flex; flex-direction: column; max-width: 82%; }
  .row.you .stack { align-items: flex-end; }
  .stack .bubble { max-width: 100%; }
  .note { text-align: center; color: var(--dim); font-size: 13px; margin: 8px 0; font-style: italic; }
  .job { background: var(--panel); border: 1px solid var(--line); border-left: 3px solid var(--work);
    border-radius: 10px; margin: 10px 0; padding: 10px 12px; }
  .job.ok { border-left-color: var(--ok); } .job.bad { border-left-color: var(--bad); }
  .job .head { display: flex; gap: 8px; align-items: baseline; }
  .job .what { font-weight: 600; flex: 1; overflow-wrap: anywhere; }
  .job .state { font-size: 12px; color: var(--dim); white-space: nowrap; }
  .job.working .state { color: var(--work); }
  .steps { list-style: none; margin: 8px 0 0; padding: 0; }
  .steps li { position: relative; padding: 4px 0 4px 16px; color: #c9ccd4; font-size: 14px; cursor: pointer;
    border-top: 1px solid rgba(255,255,255,.04); }
  .steps li::before { content: ""; position: absolute; left: 2px; top: 12px; width: 6px; height: 6px;
    border-radius: 50%; background: var(--dim); }
  .steps li.ask { color: var(--work); }
  .steps li.failed::before { background: var(--bad); }
  .steps .more { display: none; margin-top: 4px; font: 12px/1.4 ui-monospace, Consolas, monospace; color: var(--dim);
    white-space: pre-wrap; overflow-wrap: anywhere; }
  .steps li.open .more { display: block; }
  .empty { color: var(--dim); text-align: center; margin-top: 18vh; }
  .gate { max-width: 360px; margin: 18vh auto 0; background: var(--panel); border: 1px solid var(--line);
    border-radius: 14px; padding: 20px; }
  .gate p { margin: 0 0 12px; color: var(--dim); }
  .gate input { width: 100%; padding: 10px 12px; border-radius: 10px; border: 1px solid var(--line);
    background: var(--bg); color: var(--text); font: inherit; }
  .gate button { margin-top: 10px; width: 100%; padding: 10px; border-radius: 10px; border: 0; background: var(--you);
    color: #fff; font: inherit; font-weight: 600; }
  .gate .err { color: var(--bad); margin-top: 8px; min-height: 1em; font-size: 13px; }
  #jump { position: fixed; right: 16px; bottom: max(16px, env(safe-area-inset-bottom)); display: none;
    background: var(--you); color: #fff; border: 0; border-radius: 999px; padding: 8px 14px; font: inherit;
    box-shadow: 0 4px 14px rgba(0,0,0,.4); }
  @keyframes pulse { 50% { opacity: .35; } }
</style>
</head>
<body>
<header><div class="bar">
  <h1>Glasses, live</h1>
  <span id="call" class="pill"><span class="dot"></span><span>Not on a call</span></span>
  <span id="busy" class="pill" hidden><span class="dot"></span><span></span></span>
  <select id="day" aria-label="Day" hidden></select>
</div></header>
<main id="feed"></main>
<button id="jump" type="button">New activity ↓</button>
<script>
(() => {
  const feed = document.getElementById("feed");
  const daySel = document.getElementById("day");
  const jump = document.getElementById("jump");
  let code = localStorage.getItem("glassesCode") || "";
  const fromLink = new URLSearchParams(location.hash.slice(1)).get("code");
  if (fromLink) { code = fromLink; localStorage.setItem("glassesCode", code); history.replaceState(null, "", location.pathname); }

  let day = "", today = "", offset = 0, jobs = {}, timer = null, gated = false, lastCall = null;

  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text; return e; };
  const hhmm = (at) => new Date(at * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
  const nearBottom = () => window.innerHeight + window.scrollY >= document.body.scrollHeight - 120;

  function gate(message) {
    gated = true; clearTimeout(timer); feed.textContent = ""; daySel.hidden = true;
    const box = el("div", "gate");
    box.append(el("p", "", "Type the access code you use in the Vision Claw app."));
    const input = el("input"); input.type = "password"; input.autocomplete = "current-password";
    input.placeholder = "Access code";
    const go = el("button", "", "Open"); go.type = "button";
    const err = el("div", "err", message || "");
    const submit = () => { code = input.value.trim(); if (!code) return; localStorage.setItem("glassesCode", code);
      gated = false; reset(); };
    go.onclick = submit; input.onkeydown = (e) => { if (e.key === "Enter") submit(); };
    box.append(input, go, err); feed.append(box); input.focus();
  }

  function reset() { feed.textContent = ""; offset = 0; jobs = {}; lastCall = null; poll(); }

  function bubble(kind, text, at) {
    const row = el("div", "row " + kind); const stack = el("div", "stack");
    stack.append(el("div", "bubble", text), el("div", "time", hhmm(at))); row.append(stack); feed.append(row);
  }

  function jobCard(lane, text, at) {
    const card = el("div", "job working");
    const head = el("div", "head");
    const what = el("div", "what", text || "Working");
    const state = el("div", "state", "working…");
    head.append(what, state);
    const steps = el("ul", "steps");
    card.append(head, steps); feed.append(card);
    const job = {card, state, steps, started: at, lastStep: null, open: true};
    jobs[lane] = job; return job;
  }

  function jobFor(lane, at) { const j = jobs[lane]; return j && j.open ? j : jobCard(lane, "Working", at); }

  function show(ev) {
    const at = ev.at || 0, lane = ev.lane || "";
    switch (ev.kind) {
      case "call": feed.append(el("div", "divider", "Call at " + hhmm(at) + (ev.text ? " · " + ev.text : ""))); lastCall = at; break;
      case "you": bubble("you", ev.text, at); break;
      case "claude": bubble("claude", ev.text, at); break;
      case "said": feed.append(el("div", "note", (ev.who ? ev.who + ": " : "") + ev.text)); break;
      case "note": feed.append(el("div", "note", ev.text)); break;
      case "job": jobCard(lane, ev.text, at); break;
      case "step": case "ask": {
        const job = jobFor(lane, at);
        const li = el("li", ev.kind === "ask" ? "ask" : "", ev.kind === "ask" ? "Asked you: " + ev.text : ev.text);
        if (ev.detail && ev.detail !== "{}") { li.append(el("div", "more", ev.detail)); }
        li.onclick = () => li.classList.toggle("open");
        job.steps.append(li); job.lastStep = li; break;
      }
      case "result": {
        const job = jobs[lane]; if (!job || !job.lastStep) break;
        if (ev.ok === false) job.lastStep.classList.add("failed");
        if (ev.text) {
          let more = job.lastStep.querySelector(".more");
          if (!more) { more = el("div", "more"); job.lastStep.append(more); }
          more.append(document.createTextNode("\n→ " + ev.text));
        }
        break;
      }
      case "done": {
        const job = jobs[lane]; if (!job || !job.open) break;
        job.open = false; job.card.classList.remove("working");
        job.card.classList.add(ev.ok ? "ok" : "bad");
        const steps = ev.steps ? " · " + ev.steps + " step" + (ev.steps === 1 ? "" : "s") : "";
        job.state.textContent = (ev.stopped ? "stopped" : ev.ok ? "done in " + ev.seconds + "s" : "didn't finish") + steps;
        break;
      }
    }
  }

  function tick() {
    const now = Date.now() / 1000; let working = 0;
    for (const lane in jobs) { const j = jobs[lane]; if (!j.open) continue;
      if (day !== today || now - j.started > 3600) { j.open = false; j.card.classList.remove("working"); j.state.textContent = ""; continue; }
      working++; j.state.textContent = "working · " + Math.round(now - j.started) + "s"; }
    const busy = document.getElementById("busy");
    busy.hidden = working === 0; busy.className = "pill busy";
    busy.lastElementChild.textContent = working + (working === 1 ? " job" : " jobs") + " working";
  }

  async function loadDays() {
    try {
      const r = await fetch("api/days", {headers: {"X-Access-Code": code}});
      if (!r.ok) return;
      const {days} = await r.json(); const keep = daySel.value;
      daySel.textContent = "";
      for (const d of (days.length ? days : [today])) { const o = el("option", "", d === today ? "Today" : d); o.value = d; daySel.append(o); }
      daySel.value = keep || day;
      daySel.hidden = false;
    } catch (e) {}
  }
  daySel.onchange = () => { day = daySel.value; reset(); };

  async function poll() {
    clearTimeout(timer); if (gated) return;
    if (!code) { gate(); return; }
    try {
      const r = await fetch("api/feed?day=" + encodeURIComponent(day) + "&after=" + offset, {headers: {"X-Access-Code": code}});
      if (r.status === 401) { localStorage.removeItem("glassesCode"); code = ""; gate("That code didn't work."); return; }
      const data = await r.json();
      const firstLoad = offset === 0;
      if (!day) day = data.day;
      if (today && data.today !== today && day === today) { today = data.today; day = today; loadDays(); return reset(); }
      today = data.today;
      if (firstLoad) { feed.textContent = ""; loadDays(); }
      const stick = firstLoad || nearBottom();
      for (const ev of data.events) show(ev);
      offset = data.next;
      if (firstLoad && !feed.childElementCount) feed.append(el("div", "empty", "Nothing yet today. Start a call and it shows up here as it happens."));
      else if (data.events.length && feed.querySelector(".empty")) feed.querySelector(".empty").remove();
      const call = document.getElementById("call");
      call.className = "pill" + (data.on_call ? " on" : "");
      call.lastElementChild.textContent = data.on_call ? "On a call" : "Not on a call";
      tick();
      if (data.events.length) { if (stick) window.scrollTo(0, document.body.scrollHeight); else jump.style.display = "block"; }
    } catch (e) {}
    timer = setTimeout(poll, document.hidden ? 5000 : 1200);
  }
  jump.onclick = () => { window.scrollTo({top: document.body.scrollHeight, behavior: "smooth"}); jump.style.display = "none"; };
  window.addEventListener("scroll", () => { if (nearBottom()) jump.style.display = "none"; });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
  setInterval(tick, 1000);
  poll();
})();
</script>
</body>
</html>
"""


if __name__ == "__main__":  # to try it on its own: python livepage.py
    from launcher import default_data_dir, default_visionclaw_dir

    logging.basicConfig(level=logging.INFO)
    serve(default_data_dir(), default_visionclaw_dir())
    print(f"http://127.0.0.1:{PORT}  (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
