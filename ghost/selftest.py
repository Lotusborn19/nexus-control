"""selftest.py - proves GHOST works end to end without internet or an API key.

    python ghost.py selftest

Starts a stand-in model server (OpenAI-style, scripted replies) and a real
GHOST in a throwaway folder, then talks to GHOST over HTTP exactly like NEXUS does.
Nothing touches your real ~/.ghost.
"""
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class FakeModel(http.server.BaseHTTPRequestHandler):
    """Answers like a model would, so every GHOST code path gets exercised."""
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        last = body["messages"][-1]["content"]
        if "Reply with exactly: online" in body["messages"][0]["content"]:
            text = "online"
        elif last.startswith("Tool result:"):
            text = "Per the phone clock: " + last.split("->", 1)[-1].split("\n")[0].strip()
        elif "time" in last:
            text = json.dumps({"say": "Checking the clock.", "tool": "what_time", "args": {}})
        elif "text mom" in last:
            text = json.dumps({"say": "Drafting it.", "tool": "send_sms",
                               "args": {"number": "5550100", "body": "on my way"}})
        elif "night shift" in last:
            text = json.dumps({"say": "Noted.", "learned": {"works_nights": "Lotus works night shifts"}})
        elif "bank" in last:
            text = json.dumps({"say": "Opening it.", "tool": "open_app", "args": {"package": "com.chase.bank"}})
        else:
            text = "Sure - here is a plain answer with no JSON."
        out = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


def run() -> int:
    passed = 0

    def check(name, cond, detail=""):
        nonlocal passed
        print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"   {detail}"))
        if not cond:
            raise SystemExit(1)
        passed += 1

    mport, gport = free_port(), free_port()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", mport), FakeModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    home = tempfile.mkdtemp(prefix="ghost-test-")
    env = dict(os.environ, GHOST_HOME=home, GHOST_PORT=str(gport))
    for k in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "VOICE_STORE", "LIFE_STORE", "HANDS_DB", "LIFE_CONFIG"):
        env.pop(k, None)
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "ghost.py")], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{gport}"
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(base + "/ping", timeout=1)
                break
            except OSError:
                time.sleep(0.2)
        token = open(os.path.join(home, "token")).read().strip()

        def call(path, body=None, tok=token):
            req = urllib.request.Request(base + path, method="POST" if body is not None else "GET",
                                         data=json.dumps(body).encode() if body is not None else None,
                                         headers={"X-Ghost-Token": tok, "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        check("ping answers without a token", call("/ping", tok="")[1].get("name") == "GHOST")
        check("wrong token is refused", call("/status", tok="nope")[0] == 401)
        s = call("/status")[1]
        check("starts with no brain configured", s["configured"] is False)
        code, r = call("/chat", {"text": "hello"})
        check("chat without a brain explains what to do", code == 502 and "NEXUS" in r["error"], r)

        call("/settings", {"provider": "custom"})
        code, r = call("/settings", {"base_url": f"http://127.0.0.1:{mport}", "model": "fake",
                                     "keys": {"custom": "sk-test-123"}})
        check("settings saved", r["provider"] == "custom" and r["model"] == "fake")
        check("keys are never sent back to the app", "keys" not in r and r["keys_set"] == ["custom"])
        mode = oct(os.stat(os.path.join(home, "settings.json")).st_mode & 0o777)
        check("settings file is private (600)", mode == "0o600", mode)

        check("brain test passes", call("/test", {})[1].get("reply") == "online")
        code, r = call("/chat", {"text": "how are you"})
        check("plain-text model reply is used as-is", code == 200 and "plain answer" in r["reply"], r)
        code, r = call("/chat", {"text": "what time is it"})
        check("tool runs and result comes back", "Per the phone clock" in r["reply"], r)
        check("trace records the tool", r["trace"].get("tool", {}).get("name") == "what_time")

        code, r = call("/chat", {"text": "I just started the night shift"})
        check("model's 'learned' fact is saved", "works_nights" in (r["trace"].get("learned") or []), r)
        facts = call("/memory")[1]["facts"]
        check("fact is in memory", any("night" in f["content"] for f in facts))

        code, r = call("/chat", {"text": "remember that my robot is called Kai"})
        check("remember command saves without a model call", r["reply"].startswith("Saved"), r)
        code, r = call("/chat", {"text": "forget my robot is called Kai"})
        check("forget command removes it", r["reply"].startswith("Forgot"), r)

        code, r = call("/chat", {"text": "text mom I'm on my way"})
        q = call("/queue")[1]["queue"]
        check("ASK-tier action waits for approval", len(q) == 1 and "send_sms" in q[0]["summary"], q)
        check("reply tells you it needs your OK", "OK" in r["reply"], r)
        call("/deny", {"id": q[0]["id"]})
        check("deny clears it", call("/queue")[1]["queue"] == [])

        code, r = call("/chat", {"text": "open my bank app"})
        check("banking apps are refused outright", "refused" in json.dumps(r["trace"]), r["trace"])

        code, r = call("/v1/chat/completions", {"messages": [{"role": "user", "content": "how are you"}]})
        check("OpenAI-style endpoint works", r["choices"][0]["message"]["content"] != "")
        check("trace list keeps history", len(call("/trace")[1]["traces"]) >= 6)
        check("audit log has entries", len(call("/audit")[1]["audit"]) >= 2)
        st = call("/status")[1]
        check("status shows life + memory", "stage" in st["life"] and st["memory"]["exchanges"] >= 6)
    finally:
        proc.terminate()
        srv.shutdown()
    print(f"\n{passed} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(run())
