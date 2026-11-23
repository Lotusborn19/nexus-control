"""Offline tests for NYX (crypto bot) and NEXUS COMMERCE (Shopify agent).
No keys, no network, no money.   python3 tests/test_agents.py"""
import importlib.util, json, math, os, shutil, sys, tempfile, threading, time, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
passed = 0


def check(name, cond, detail=""):
    global passed
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else "   " + str(detail)))
    if not cond:
        sys.exit(1)
    passed += 1


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


# ---------------------------------------------------------------- NYX
work = tempfile.mkdtemp(prefix="nyx-")
os.chdir(work)
N = load(os.path.join(ROOT, "nyx", "nyx_trader.py"), "nyx_trader")
N.CFG.state_file = os.path.join(work, "state.json")
N.CFG.log_file = os.path.join(work, "nyx.log")
N.CFG.stop_file = os.path.join(work, "STOP")


def candles(n=400, drift=0.0008, amp=0.03, start=50000.0):
    out, px = [], start
    for i in range(n):
        o = px
        px = px * (1 + drift) * (1 + amp * math.sin(i / 9.0) / 9.0)
        hi, lo = max(o, px) * 1.004, min(o, px) * 0.996
        out.append(N.Candle(1_700_000_000 + i * 300, o, hi, lo, px, 10.0))
    return out


C = candles()
check("NYX: EMA of a flat line is flat", N.ema([5.0] * 20, 10)[-1] == 5.0)
r = N.rsi([float(x) for x in range(1, 40)])
check("NYX: RSI of a straight climb is 100", r[-1] == 100.0, r[-1])
a = N.atr([c.high for c in C], [c.low for c in C], [c.close for c in C])
check("NYX: ATR is positive on moving prices", a[-1] > 0)
sig = N.Strategy().evaluate(C[:50])
check("NYX: holds while warming up", sig.action == "hold" and "warming" in sig.reason)
flat = [N.Candle(i, 100, 100.01, 99.99, 100, 1) for i in range(300)]
check("NYX: refuses dead chop", "volatility" in N.Strategy().evaluate(flat).reason)

st = N.AgentState(equity=500, day_start_equity=500)
rm = N.RiskManager(st)
s = N.Signal("buy", 50000.0, stop=49000.0, target=52000.0)
size = rm.size_for(s)
check("NYX: position capped at $200 notional", size * 50000 <= 200.0001, size * 50000)
for _ in range(3):
    rm.record_close(-5)
check("NYX: halts after 3 losses in a row", st.halted and "3 losses" in st.halt_reason)
ok, why = rm.can_open()
check("NYX: halted agent cannot open", not ok and "halted" in why)

adv = N.LLMAdvisor(None)
mult, why = adv.review(s, C, st)
check("NYX: advisor with no key fails CLOSED (veto)", mult == 0.0)


class FakeMD:
    def __init__(self, cs):
        self.cs = cs
    def candles(self, *a):
        return self.cs
    def last_price(self, *a):
        return self.cs[-1].close


agent = N.Agent(N.PaperBroker(), FakeMD(C), None)
agent.tick()
check("NYX: paper tick runs on real-shaped candles", True)
agent.state.position = {"side": "buy", "entry": 50000.0, "size": 0.002, "stop": 1.0, "target": 1e9,
                        "opened_ts": int(time.time()), "order_id": "t"}
open(N.CFG.stop_file, "w").close()
N.CFG.poll_seconds = 0
agent.run()
check("NYX: STOP file closes the open position and exits", agent.state.position is None and len(agent.state.history) == 1)
check("NYX: state saved to disk", os.path.exists(N.CFG.state_file))
os.remove(N.CFG.stop_file)
import io, contextlib
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    N.backtest(C)
check("NYX: backtest prints a report", "BACKTEST" in buf.getvalue() and "win rate" in buf.getvalue())

# ---------------------------------------------------------------- COMMERCE
cdir = tempfile.mkdtemp(prefix="commerce-")
shutil.copy(os.path.join(ROOT, "commerce", "shopify_agent.py"), cdir)
for k in ("ANTHROPIC_API_KEY", "SHOPIFY_TOKEN", "SHOPIFY_STORE", "AGENT_LIVE"):
    os.environ.pop(k, None)
S = load(os.path.join(cdir, "shopify_agent.py"), "shopify_agent")
cfg = S.load_config()
ag = S.Agent(cfg, demo=True)
with contextlib.redirect_stdout(io.StringIO()):
    out = ag.cycle()
check("COMMERCE: demo cycle runs with no keys", out.get("headline") and out["snapshot"]["orders"] > 0)
check("COMMERCE: report file written", os.path.exists(out["path"]))
check("COMMERCE: dry run - nothing executed", all(o["status"] != "executed" for o in out["outcomes"]))
check("COMMERCE: knows every variant price", len(ag.last_prices) == 8)

cfg["policy"]["dry_run"] = False
ex = S.Executor(cfg, None, ag.store, out["snapshot"], ag.last_prices)
vid, pid = "gid://shopify/ProductVariant/5003", "gid://shopify/Product/1003"   # Neural Mesh Beanie $32, NOT low stock
st_, res = ex.execute({"type": "update_price", "params": {"product_id": pid, "variant_id": vid, "price": "48.00"}})
check("COMMERCE: 50% price jump blocked on a normal product (bug fixed)", st_ == "blocked" and "cap" in res["reason"], res)
st_, res = ex.execute({"type": "update_price", "params": {"product_id": pid, "variant_id": "gid://x/unknown", "price": "10"}})
check("COMMERCE: unknown price fails closed", st_ == "blocked", res)
st_, res = ex.execute({"type": "refund_order", "params": {}})
check("COMMERCE: refunds permanently blocked", st_ == "blocked")
st_, res = ex.execute({"type": "create_discount", "params": {"code": "X", "percentage": 60}})
check("COMMERCE: discount over cap blocked", st_ == "blocked")
st_, res = ex.execute({"type": "update_price", "params": {"product_id": pid, "variant_id": vid, "price": "33.00"}})
check("COMMERCE: small price change held for approval", st_ == "awaiting_approval", res)

import socket
sk = socket.socket(); sk.bind(("127.0.0.1", 0)); port = sk.getsockname()[1]; sk.close()
srv = S.ThreadingHTTPServer(("127.0.0.1", port), S.make_handler(ag))
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % port
tok = open(os.path.join(cdir, ".dashboard_token")).read().strip()


def req(path, data=None, headers=None):
    r = urllib.request.Request(base + path, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(r, timeout=10) as x:
            return x.status, x.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


code, page = req("/")
check("COMMERCE: dashboard page loads with its token inside", code == 200 and tok in page)
check("COMMERCE: API refuses no token (bug fixed)", req("/api/state")[0] == 401)
check("COMMERCE: a website can't flip it to LIVE (bug fixed)",
      req("/api/dryrun", b'{"on":false}', {"Content-Type": "text/plain"})[0] == 401)
code, body = req("/api/state", headers={"X-Nexus-Token": tok})
check("COMMERCE: API works with the token", code == 200 and json.loads(body)["mode"] == "demo")
srv.shutdown()
print("\n%d checks passed" % passed)
