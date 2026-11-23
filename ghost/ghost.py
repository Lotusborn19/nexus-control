#!/usr/bin/env python3
"""
GHOST - Lotus's AI agent, running in Termux. Part of NEXUS // GRID.

    python ghost.py            start the server (127.0.0.1:8790)
    python ghost.py token      print the token to paste into NEXUS > GHOST
    python ghost.py selftest   run the offline checks

What it is made of (all real files in this folder):
    brain.py     talks to Gemini, Claude, OpenAI, OpenRouter, Ollama or any OpenAI-style server
    voice.py     memory.json: facts about you, recent talk, vocabulary
    memory.py    the memory brain.py expects, stored in that same memory.json
    hands.py     tools with permission tiers (SEE runs, DO logs, ASK waits for your yes)
    escalate.py  ask_claude(): a small local model asks a big cloud one when stuck
    life.py      sleep schedule, your shifts, mood, ideas while you're out
    games.py     tic-tac-toe, connect 4, nim, 20 questions, chess - rules in code, not the model
    llm.py       pulls JSON out of messy model replies

Security: listens on 127.0.0.1 only, every call needs your token.
Standard library only. Optional: pip install chess (for the chess game).
"""
import http.server
import json
import os
import secrets
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from settings import HOME, Settings  # noqa: E402

# Every store lives in ~/.ghost, so updating the code never touches your data.
HOME.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("VOICE_STORE", str(HOME / "memory.json"))
os.environ.setdefault("LIFE_STORE", str(HOME / "life.json"))
os.environ.setdefault("LIFE_CONFIG", str(HOME / "life_config.json"))
os.environ.setdefault("HANDS_DB", str(HOME / "hands.db"))

import escalate  # noqa: E402,F401  (registers the ask_claude tool)
import hands  # noqa: E402
from brain import Brain, BrainError, speakable  # noqa: E402
from life import Life, idle_think  # noqa: E402
from llm import LLMError, extract  # noqa: E402
from memory import FORGET, REMEMBER, Memory  # noqa: E402
from voice import Voice, apply_learning  # noqa: E402

VERSION = "1.0.0"
HOST, PORT = "127.0.0.1", int(os.environ.get("GHOST_PORT", "8790"))
TOKEN_FILE = HOME / "token"
STATE_FILE = HOME / "state.json"
LOCAL_PROVIDERS = ("ollama", "custom")
NEVER_OFFER = {"listen"}            # blocks ~40s waiting for speech; the app has its own mic

REPLY_RULES = """
HOW TO REPLY
Reply with one JSON object and nothing else:
  "say"     - what you tell Lotus. Required.
  "tool"    - optional: a tool name from the list, only when you actually need it
  "args"    - the tool's arguments, as an object
  "learned" - optional: {"short_key": "fact"} when Lotus tells you something durable about himself
If you use a tool, "say" is a short line about what you're doing; you'll get the result back."""


def load_token() -> str:
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text().strip()
    tok = secrets.token_urlsafe(18)
    TOKEN_FILE.write_text(tok)
    os.chmod(TOKEN_FILE, 0o600)
    return tok


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(d: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d))
    tmp.replace(STATE_FILE)


class Ghost:
    def __init__(self):
        self.settings = Settings()
        self.voice = Voice()
        self.memory = Memory(self.voice)
        self.brain = Brain(self.settings, self.memory)
        self.life = Life()
        self.guard = hands.Guard(dry_run=bool(self.settings.get("dry_run")))
        escalate.attach_memory(self.voice)
        self.lock = threading.Lock()
        self.traces = []
        self.started = time.time()

    # ---- what the brain is allowed to use ---------------------------------
    def configured(self) -> bool:
        p = self.settings.get("provider")
        return p in LOCAL_PROVIDERS or bool(self.settings.api_key(p))

    def tool_names(self) -> list:
        if self.settings.get("provider") in LOCAL_PROVIDERS:
            # small local models choose well from ~8 tools; the rest go through ask_claude
            return list(hands.SMALL_BRAIN_TOOLS)
        return [n for n in hands.registry.names() if n not in NEVER_OFFER and n != "ask_claude"]

    def context(self, text: str) -> str:
        now = datetime.now()
        bits = [f"Right now it is {now:%A %I:%M %p}."]
        if self.life.at_work():
            bits.append("Lotus is at work.")
        favs = self.life.favorites(3)
        if favs:
            bits.append("He keeps talking about: " + ", ".join(favs) + ".")
        q = self.guard.queue()
        if q:
            bits.append(f"{len(q)} action(s) are waiting for his approval.")
        mems = self.memory.search(text, int(self.settings.get("memory_top_k", 6)))
        out = " ".join(bits)
        if mems:
            out += "\n\nThings you know about Lotus:\n" + "\n".join(f"- {m['content']}" for m in mems)
        return out, mems

    def history(self, text: str) -> list:
        msgs = []
        for t in self.voice.recent(6):
            if t.get("heard"):
                msgs.append({"role": "user", "content": t["heard"]})
            if t.get("said"):
                msgs.append({"role": "assistant", "content": t["said"]})
        msgs.append({"role": "user", "content": text})
        return msgs

    # ---- one conversation turn --------------------------------------------
    def turn(self, text: str) -> dict:
        text = (text or "").strip()[:2000]
        if not text:
            raise BrainError("Say something first.")
        with self.lock:
            t0 = time.time()
            trace = {"t": int(t0), "heard": text, "provider": self.settings.get("provider"),
                     "model": self.settings.get("model"), "steps": []}
            if not self.life.is_awake():
                self.life.wake_up(60)
                trace["steps"].append("was asleep - woke up for an hour")
            hello = self.life.welcome_back()

            m, f = REMEMBER.match(text), FORGET.match(text)
            if m or f:
                if m:
                    fact = m.group(1).strip().rstrip(".")
                    self.memory.add(fact)
                    say = f"Saved: {fact}."
                else:
                    hits = self.memory.search(f.group(1), 1)
                    if hits and self.memory.delete(hits[0]["id"]):
                        say = f"Forgot: {hits[0]['content']}"
                    else:
                        say = "I don't have anything like that saved."
                trace["steps"].append("memory command, no model call")
                return self._finish(text, say, hello, trace, t0, mems=[])

            if not self.configured():
                raise BrainError("No brain connected. Open NEXUS > GHOST > Brain and add a key, or pick Ollama.")

            ctx, mems = self.context(text)
            tools = self.tool_names()
            system = (self.settings.get("personality") + "\n" + REPLY_RULES + "\n" +
                      hands.tools_prompt(tools) + "\n\n" + ctx)
            msgs = self.history(text)
            trace["memories"] = [x["content"] for x in mems]
            trace["tools_offered"] = tools
            trace["prompt_chars"] = len(system) + sum(len(x["content"]) for x in msgs)

            raw = self.brain._call(system, msgs, max_tokens=700)
            trace["raw"] = raw[:2000]
            try:
                plan = extract(raw)
                trace["steps"].append("model replied with JSON")
            except LLMError:
                plan = {"say": raw}
                trace["steps"].append("model replied in plain text (no JSON) - used as-is")

            learned = apply_learning(self.voice, plan)
            if learned:
                trace["learned"] = learned
                trace["steps"].append("saved to memory: " + ", ".join(learned))

            say = speakable(str(plan.get("say") or ""))
            note, pending = hands.run_plan(self.guard, plan)
            if note:
                trace["tool"] = {"name": plan.get("tool"), "args": plan.get("args"), "result": note}
                trace["steps"].append(note)
            if pending:
                trace["pending"] = pending
                say = (say + f" I need your OK first: {pending['summary']}").strip()
            elif note and " -> " in note:
                # A tool ran: give the result back so the answer uses real data.
                follow = msgs + [{"role": "assistant", "content": raw},
                                 {"role": "user", "content":
                                  f"Tool result: {note}\nNow answer Lotus in plain text (no JSON). "
                                  "Use only what the result says, and say where it came from."}]
                say = speakable(self.brain._call(self.settings.get("personality"), follow, 500))
                trace["steps"].append("second call to answer with the tool result")
            return self._finish(text, say or "I don't have an answer for that.", hello, trace, t0, mems)

    def _finish(self, text, say, hello, trace, t0, mems):
        self.voice.absorb(text)
        self.voice.exchange(text, say)
        milestone = self.life.note_exchange(text)
        trace["said"] = say
        trace["ms"] = int((time.time() - t0) * 1000)
        self.traces = (self.traces + [trace])[-30:]
        reply = (hello + "\n\n" + say) if hello else say
        return {"reply": reply, "trace": trace, "milestone": milestone,
                "memories_used": [m["content"] for m in mems]}

    # ---- status -----------------------------------------------------------
    def status(self) -> dict:
        return {"name": "GHOST", "version": VERSION, "uptime_s": int(time.time() - self.started),
                "provider": self.settings.get("provider"), "model": self.settings.get("model"),
                "configured": self.configured(), "dry_run": self.guard.dry_run,
                "life": self.life.stats(), "memory": self.voice.stats(),
                "approvals_waiting": len(self.guard.queue()), "big_brain": escalate.budget(),
                "tools": hands.registry.names()}

    def checkin_text(self) -> str:
        bits = []
        try:
            bits.append(hands.battery())
        except Exception:                                        # noqa: BLE001
            pass
        q = self.guard.queue()
        if q:
            bits.append(f"{len(q)} action(s) waiting for your OK")
        ideas = self.life.pending()
        if ideas:
            bits.append(f"{len(ideas)} idea(s) for later")
        return " | ".join(b for b in bits if b) or "All quiet."

    # ---- background: sleep, ideas while you're out, daily check-in ---------
    def background(self):
        while True:
            try:
                self.life.tick_sleep()
                self.guard.sweep()
                if self.configured():
                    idle_think(self.life, lambda p: speakable(
                        self.brain._call(self.settings.get("personality"),
                                         [{"role": "user", "content": p}], 150)))
                hour = int(self.settings.get("checkin_hour", 9))
                st = load_state()
                today = datetime.now().strftime("%Y-%m-%d")
                if hour >= 0 and datetime.now().hour == hour and st.get("checkin") != today:
                    hands.notify("GHOST check-in", self.checkin_text())
                    st["checkin"] = today
                    save_state(st)
            except Exception as e:                               # noqa: BLE001
                print("[ghost] background:", e, flush=True)
            time.sleep(60)


G = None
TOKEN = ""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "X-Ghost-Token, Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def _authed(self) -> bool:
        got = self.headers.get("X-Ghost-Token", "")
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            got = got or auth[7:]
        return secrets.compare_digest(got, TOKEN)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 200_000:
            raise ValueError("request too large")
        try:
            d = json.loads(self.rfile.read(n) or b"{}")
            return d if isinstance(d, dict) else {}
        except ValueError:
            return {}

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/ping":
            return self._send({"ok": True, "name": "GHOST", "version": VERSION})
        if not self._authed():
            return self._send({"error": "bad or missing token"}, 401)
        if path == "/status":
            return self._send(G.status())
        if path == "/settings":
            return self._send(G.settings.public())
        if path == "/trace":
            return self._send({"traces": G.traces})
        if path == "/queue":
            return self._send({"queue": G.guard.queue()})
        if path == "/memory":
            return self._send({"facts": G.memory.all(), "stats": G.voice.stats()})
        if path == "/audit":
            rows = hands.audit(60)
            return self._send({"audit": [{"ts": r[0], "tool": r[1], "tier": r[2], "outcome": r[3],
                                          "result": (r[4] or "")[:200]} for r in rows]})
        if path == "/ideas":
            return self._send({"ideas": G.life.pending()})
        return self._send({"error": "not found"}, 404)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if not self._authed():
            return self._send({"error": "bad or missing token"}, 401)
        try:
            b = self._body()
            if path == "/chat":
                return self._send(G.turn(b.get("text", "")))
            if path == "/v1/chat/completions":            # OpenAI-style, for Wire-Pod / BYTE / scripts
                msgs = [m for m in b.get("messages", []) if m.get("role") == "user"]
                out = G.turn(msgs[-1]["content"] if msgs else "")
                return self._send({"id": "ghost-" + secrets.token_hex(4), "object": "chat.completion",
                                   "model": "ghost", "choices": [{"index": 0, "finish_reason": "stop",
                                   "message": {"role": "assistant", "content": out["reply"]}}]})
            if path == "/settings":
                G.settings.update(b)
                G.guard.dry_run = bool(G.settings.get("dry_run"))
                return self._send(G.settings.public())
            if path == "/test":
                return self._send({"ok": True, "reply": G.brain.test().strip()})
            if path == "/confirm":
                status, result = G.guard.confirm(str(b.get("id", "")))
                return self._send({"status": status, "result": str(result)[:500]})
            if path == "/deny":
                return self._send({"status": G.guard.deny(str(b.get("id", "")))})
            if path == "/memory/add":
                return self._send({"saved": G.memory.add(str(b.get("text", ""))[:200])})
            if path == "/memory/delete":
                return self._send({"deleted": G.memory.delete(str(b.get("id", "")))})
            if path == "/wake":
                G.life.wake_up(int(b.get("minutes", 60)))
                return self._send({"ok": True, "life": G.life.stats()})
            if path == "/checkin":
                text = G.checkin_text()
                hands.notify("GHOST check-in", text)
                return self._send({"ok": True, "text": text})
            return self._send({"error": "not found"}, 404)
        except BrainError as e:
            return self._send({"error": str(e)}, 502)
        except ValueError as e:
            return self._send({"error": str(e)}, 400)
        except Exception as e:                                   # noqa: BLE001
            return self._send({"error": f"{type(e).__name__}: {e}"}, 500)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    global G, TOKEN
    TOKEN = load_token()
    G = Ghost()
    threading.Thread(target=G.background, daemon=True).start()
    print(f"GHOST {VERSION} online at http://{HOST}:{PORT}")
    print(f"brain: {G.settings.get('provider')} / {G.settings.get('model')}"
          f"{'' if G.configured() else '  (no key yet - add one in NEXUS > GHOST)'}")
    print(f"token: {TOKEN}")
    print("paste the token into NEXUS > GHOST. Ctrl+C stops.", flush=True)
    Server((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "token":
        print(load_token())
    elif cmd == "selftest":
        import selftest
        sys.exit(selftest.run())
    else:
        main()
