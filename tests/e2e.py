"""End-to-end check of NEXUS CONTROL the way it runs on the phone.

Starts the real app server (8080), the real bridge (8787), real GHOST (8790, with a scripted
stand-in model) and the real Commerce demo (8420) in a throwaway HOME, then drives Chrome:
pairing link, link matrix, GHOST chat, NYX live view, and every app on two screen sizes.

    python3 tests/e2e.py [chrome-path]
"""
import asyncio, base64, json, os, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.request, http.server

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "ghost"))
from selftest import FakeModel  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

CHROME = sys.argv[1] if len(sys.argv) > 1 else "/usr/bin/google-chrome"
SHOTS = os.environ.get("SHOTS", "/tmp/nc-shots")
os.makedirs(SHOTS, exist_ok=True)
failures, passed = [], 0


def check(name, cond, detail=""):
    global passed
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else "   " + str(detail)[:300]), flush=True)
    if cond:
        passed += 1
    else:
        failures.append(name)


def wait_up(url, secs=15):
    for _ in range(secs * 5):
        try:
            urllib.request.urlopen(url, timeout=1)
            return True
        except Exception:
            time.sleep(0.2)
    return False


home = tempfile.mkdtemp(prefix="nc-home-")
# a copy of the repo at ~/nexus-grid, exactly where the installer puts it
shutil.copytree(ROOT, os.path.join(home, "nexus-grid"), ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules"))
app = os.path.join(home, "nexus-grid")
# NYX state as nyx_trader.py writes it (no network here, so we don't run the bot itself)
json.dump({"equity": 503.42, "day": "2026-11-23", "day_start_equity": 500.0, "trades_today": 2, "consecutive_losses": 0,
           "halted": False, "halt_reason": "", "cooldown_until": 0, "position": None,
           "history": [{"opened": 1, "closed": 2, "side": "buy", "entry": 91000.1, "exit": 91950.3, "size": 0.0021, "pnl": 1.48, "why": "target"},
                       {"opened": 3, "closed": 4, "side": "buy", "entry": 92010.0, "exit": 91700.0, "size": 0.0021, "pnl": -0.83, "why": "stop loss"}]},
          open(os.path.join(app, "nyx", "nyx_state.json"), "w"))
open(os.path.join(app, "nyx", "nyx.log"), "w").write("2026-11-23 01:00:00 INFO    NYX online | BTC-USD | FIVE_MINUTE | paper broker | equity $503.42\n")

env = dict(os.environ, HOME=home, GHOST_HOME=os.path.join(home, ".ghost"))
for k in ("VOICE_STORE", "LIFE_STORE", "HANDS_DB", "LIFE_CONFIG", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
    env.pop(k, None)
procs = []
fm = http.server.ThreadingHTTPServer(("127.0.0.1", 8799), FakeModel)
threading.Thread(target=fm.serve_forever, daemon=True).start()
procs.append(subprocess.Popen([sys.executable, "-m", "http.server", "8080", "--bind", "127.0.0.1", "--directory", app], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
procs.append(subprocess.Popen([sys.executable, os.path.join(app, "bridge", "nexus-bridge.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
procs.append(subprocess.Popen([sys.executable, os.path.join(app, "ghost", "ghost.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
procs.append(subprocess.Popen([sys.executable, "shopify_agent.py", "demo"], cwd=os.path.join(app, "commerce"), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
for u in ("http://127.0.0.1:8080/manifest.webmanifest", "http://127.0.0.1:8787/ping", "http://127.0.0.1:8790/ping", "http://127.0.0.1:8420/"):
    check("service up: " + u, wait_up(u))
gtok = open(os.path.join(home, ".ghost", "token")).read().strip()
btok = open(os.path.join(home, ".nexus", "token")).read().strip()
r = urllib.request.Request("http://127.0.0.1:8790/settings", data=json.dumps({"provider": "custom"}).encode(), headers={"X-Ghost-Token": gtok})
urllib.request.urlopen(r)
r = urllib.request.Request("http://127.0.0.1:8790/settings", data=json.dumps({"base_url": "http://127.0.0.1:8799", "model": "stand-in", "keys": {"custom": "x"}}).encode(), headers={"X-Ghost-Token": gtok})
urllib.request.urlopen(r)
# the same pairing link `nexus open` builds
pair = base64.urlsafe_b64encode(json.dumps({"b": btok, "g": gtok}).encode()).decode().rstrip("=")


async def run():
    async with async_playwright() as pw:
        br = await pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        for label, vp in (("mobile", {"width": 400, "height": 860}), ("desktop", {"width": 1366, "height": 900})):
            ctx = await br.new_context(viewport=vp, device_scale_factor=2 if label == "mobile" else 1)
            pg = await ctx.new_page()
            errs = []
            pg.on("pageerror", lambda e: errs.append("pageerror: " + str(e)))
            pg.on("console", lambda m: m.type == "error" and "fonts.g" not in m.text and "ERR_TUNNEL" not in m.text and "ERR_CONNECTION" not in m.text and errs.append("console: " + m.text))
            await pg.goto("http://localhost:8080/#pair=" + pair)
            await pg.wait_for_timeout(4500)
            sk = pg.get_by_text("skip", exact=True)
            if await sk.count():
                await sk.click()
                await pg.wait_for_timeout(600)
            st = await pg.evaluate("[location.hash, localStorage.getItem('grid:bridge'), localStorage.getItem('grid:ghost')]")
            check(f"{label}: pairing link wiped from the address bar", st[0] == "", st[0])
            check(f"{label}: bridge token saved by pairing", btok in (st[1] or ""))
            check(f"{label}: GHOST token saved by pairing", gtok in (st[2] or ""))
            await pg.wait_for_timeout(4500)
            lm = await pg.evaluate("[...document.querySelectorAll('#lmx .node')].map(n=>n.id+':'+n.className.split(' ')[1])")
            check(f"{label}: link matrix shows bridge online", "lmx-bridge:on" in lm, lm)
            check(f"{label}: link matrix shows GHOST online", "lmx-ghost:on" in lm, lm)
            check(f"{label}: link matrix shows Commerce online", "lmx-commerce:on" in lm, lm)
            check(f"{label}: link matrix shows NYX stopped (honest)", "lmx-nyx:off" in lm, lm)
            await pg.screenshot(path=f"{SHOTS}/{label}-home.png")

            ids = await pg.evaluate("[...new Set([...document.querySelectorAll('#icons [data-open]')].map(b=>b.dataset.open))]")
            check(f"{label}: launcher lists apps", len(ids) >= 30, len(ids))
            for aid in ids:
                before = len(errs)
                await pg.evaluate(f"document.querySelector('#icons [data-open=\"{aid}\"]').click()")
                await pg.wait_for_timeout(900)
                body = await pg.evaluate(f"(()=>{{const w=document.querySelector('.win[data-app=\"{aid}\"] .wbody');return w?w.innerText.trim().length:-1}})()")
                if aid in ("nyx", "ghost", "brain", "library", "commerce", "pair"):
                    await pg.wait_for_timeout(1800)
                    await pg.screenshot(path=f"{SHOTS}/{label}-{aid}.png")
                ok = body > 20 and len(errs) == before
                check(f"{label}: app '{aid}' opens and renders, no errors", ok, (body, errs[before:]))
                await pg.evaluate(f"(()=>{{const x=document.querySelector('.win[data-app=\"{aid}\"] .wb.x');x&&x.click()}})()")
                await pg.wait_for_timeout(200)

            # NYX live view through the bridge
            await pg.evaluate("document.querySelector('#icons [data-open=\"nyx\"]').click()")
            await pg.wait_for_timeout(3500)
            t = await pg.evaluate("document.querySelector('.win[data-app=\"nyx\"] .wbody').innerText")
            check(f"{label}: NYX shows real equity from its state file", "$503.42" in t, t[:200])
            check(f"{label}: NYX shows closed trades", "target" in t and "stop loss" in t)
            check(f"{label}: NYX shows its log", "NYX online" in t)
            await pg.screenshot(path=f"{SHOTS}/{label}-nyx-live.png")
            await pg.evaluate("document.querySelector('.win[data-app=\"nyx\"] .wb.x').click()")

            # GHOST chat round trip
            await pg.evaluate("document.querySelector('#icons [data-open=\"ghost\"]').click()")
            await pg.wait_for_timeout(1500)
            await pg.fill("#ghIn", "what time is it")
            await pg.click("#ghGo")
            await pg.wait_for_timeout(2500)
            t = await pg.evaluate("document.querySelector('.win[data-app=\"ghost\"] .wbody').innerText")
            check(f"{label}: GHOST answers using a real tool", "Per the phone clock" in t, t[-300:])
            await pg.screenshot(path=f"{SHOTS}/{label}-ghost-chat.png")
            check(f"{label}: zero page/console errors overall", not errs, errs[:5])
            await ctx.close()
        await br.close()

try:
    asyncio.run(run())
finally:
    for p in procs:
        p.terminate()
    fm.shutdown()
print(f"\n{passed} passed, {len(failures)} failed")
sys.exit(1 if failures else 0)
