"""
hands.py - what the robot can actually DO, beyond moving.

Same registry + permission-tier pattern as GHOST. Deliberately identical, so
if you merge the two projects later the tools just slot together.

    from hands import registry, Guard
    guard = Guard()
    status, result = guard.execute("set_alarm", {"hour": 7, "minute": 30})

Three tiers:
    SEE   runs immediately          battery, time, notifications, status
    DO    runs, logged, undoable    alarm, timer, speak, open app, clipboard
    ASK   parked for your yes       sms, call, delete

A 3B model hallucinates. It WILL eventually try to text someone at 4am.
The ASK tier is what stands between a confused model and a sent message.
"""

import inspect
import json
import os
import shutil
import sqlite3
import subprocess
import time
import uuid
from enum import IntEnum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

DB = Path(os.environ.get("HANDS_DB", Path.home() / ".robot" / "hands.db"))
TIMEOUT = 25


class Tier(IntEnum):
    SEE = 0
    DO = 1
    ASK = 2


_PY_TO_JSON = {str: "string", int: "integer", float: "number",
               bool: "boolean", list: "array", dict: "object"}


# ═══ registry ═════════════════════════════════════════════════════════════

class Registry:
    def __init__(self) -> None:
        self._tools: Dict[str, Dict[str, Any]] = {}

    def tool(self, tier: Tier, desc: str, **param_docs: str) -> Callable:
        def wrap(fn: Callable) -> Callable:
            sig = inspect.signature(fn)
            props, required = {}, []
            for pname, p in sig.parameters.items():
                ann = (p.annotation if p.annotation is not inspect.Parameter.empty
                       else str)
                props[pname] = {"type": _PY_TO_JSON.get(ann, "string"),
                                "description": param_docs.get(pname, "")}
                if p.default is inspect.Parameter.empty:
                    required.append(pname)

            self._tools[fn.__name__] = {
                "fn": fn, "tier": tier, "desc": desc,
                "schema": {"name": fn.__name__, "description": desc,
                           "input_schema": {"type": "object",
                                            "properties": props,
                                            "required": required}},
            }
            return fn
        return wrap

    def schemas(self, max_tier: Tier = Tier.ASK,
                only: Optional[List[str]] = None) -> List[Dict]:
        out = []
        for name, t in self._tools.items():
            if t["tier"] > max_tier:
                continue
            if only and name not in only:
                continue
            out.append(t["schema"])
        return out

    def menu(self, only: Optional[List[str]] = None) -> str:
        """
        A plain-text tool list for the prompt. A 3B model handles this far
        better than a JSON tool-calling schema.
        """
        lines = []
        for name, t in self._tools.items():
            if only and name not in only:
                continue
            args = list(t["schema"]["input_schema"]["properties"])
            sig = f"({', '.join(args)})" if args else "()"
            lines.append(f"  {name}{sig} - {t['desc']}")
        return "\n".join(lines)

    def tier_of(self, name: str) -> Tier:
        if name not in self._tools:
            raise KeyError(f"no such tool: {name}")
        return self._tools[name]["tier"]

    def call(self, name: str, args: Dict) -> Any:
        if name not in self._tools:
            raise KeyError(f"no such tool: {name}")
        return self._tools[name]["fn"](**args)

    def names(self) -> List[str]:
        return sorted(self._tools)


registry = Registry()


# ═══ guard ════════════════════════════════════════════════════════════════

def _db() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.execute("""CREATE TABLE IF NOT EXISTS audit(
        id TEXT PRIMARY KEY, ts REAL, tool TEXT, args TEXT,
        tier INTEGER, outcome TEXT, result TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS pending(
        id TEXT PRIMARY KEY, ts REAL, tool TEXT, args TEXT, summary TEXT)""")
    return c


def _log(cid, tool, args, tier, outcome, result) -> None:
    c = _db()
    c.execute("INSERT OR REPLACE INTO audit VALUES(?,?,?,?,?,?,?)",
              (cid, time.time(), tool, json.dumps(args), int(tier),
               outcome, str(result)[:2000]))
    c.commit()
    c.close()


# Hard refusals, checked before anything else - before the tier, before
# dry-run. A blocked action must read as blocked in every mode, or a dry
# run tells you something would have worked when it would have been
# refused. Each rule takes (tool, args) and returns a reason, or None.
FORBID: List[Callable[[str, Dict], Optional[str]]] = []


def forbid(fn: Callable[[str, Dict], Optional[str]]) -> Callable:
    FORBID.append(fn)
    return fn


class Guard:
    def __init__(self, dry_run: bool = False, auto_do: bool = True) -> None:
        self.dry_run = dry_run
        self.auto_do = auto_do          # False => DO tier also needs a yes

    def execute(self, tool: str, args: Dict) -> Tuple[str, Any]:
        cid = uuid.uuid4().hex[:10]

        for rule in FORBID:
            reason = rule(tool, args)
            if reason:
                _log(cid, tool, args, Tier.SEE, "forbidden", reason)
                return "refused", reason

        try:
            tier = registry.tier_of(tool)
        except KeyError as e:
            _log(cid, tool, args, Tier.SEE, "rejected", str(e))
            return "error", str(e)

        if tier == Tier.ASK or (tier == Tier.DO and not self.auto_do):
            summary = f"{tool}({', '.join(f'{k}={v!r}' for k, v in args.items())})"
            c = _db()
            c.execute("INSERT INTO pending VALUES(?,?,?,?,?)",
                      (cid, time.time(), tool, json.dumps(args), summary))
            c.commit()
            c.close()
            _log(cid, tool, args, tier, "pending", summary)
            return "pending", {"id": cid, "summary": summary}

        if self.dry_run:
            _log(cid, tool, args, tier, "dry_run", None)
            return "ok", f"[dry-run] would run {tool}({args})"

        try:
            out = registry.call(tool, args)
            _log(cid, tool, args, tier, "ok", out)
            return "ok", out
        except Exception as e:                                  # noqa: BLE001
            _log(cid, tool, args, tier, "error", repr(e))
            return "error", repr(e)

    def confirm(self, cid: str) -> Tuple[str, Any]:
        c = _db()
        row = c.execute("SELECT tool,args FROM pending WHERE id=?",
                        (cid,)).fetchone()
        if not row:
            c.close()
            return "error", "nothing pending with that id"
        tool, args = row[0], json.loads(row[1])
        c.execute("DELETE FROM pending WHERE id=?", (cid,))
        c.commit()
        c.close()
        try:
            out = registry.call(tool, args)
            _log(cid, tool, args, registry.tier_of(tool), "confirmed", out)
            return "ok", out
        except Exception as e:                                  # noqa: BLE001
            _log(cid, tool, args, registry.tier_of(tool), "error", repr(e))
            return "error", repr(e)

    def deny(self, cid: str) -> str:
        c = _db()
        c.execute("DELETE FROM pending WHERE id=?", (cid,))
        c.commit()
        c.close()
        _log(cid, "-", {}, Tier.ASK, "denied", None)
        return "denied"

    def queue(self) -> List[Dict]:
        c = _db()
        rows = c.execute("SELECT id,summary,ts FROM pending ORDER BY ts").fetchall()
        c.close()
        return [{"id": r[0], "summary": r[1], "ts": r[2]} for r in rows]

    def sweep(self, max_age_s: int = 900) -> int:
        c = _db()
        cur = c.execute("DELETE FROM pending WHERE ts < ?",
                        (time.time() - max_age_s,))
        n = cur.rowcount
        c.commit()
        c.close()
        return n


def audit(n: int = 25) -> List:
    c = _db()
    rows = c.execute("SELECT ts,tool,tier,outcome,result FROM audit "
                     "ORDER BY ts DESC LIMIT ?", (n,)).fetchall()
    c.close()
    return rows


# ═══ shell helper ═════════════════════════════════════════════════════════

def _run(cmd: List[str], timeout: int = TIMEOUT) -> str:
    if not shutil.which(cmd[0]):
        return (f"error: '{cmd[0]}' not installed. "
                f"try: pkg install termux-api  (and the Termux:API app)")
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "error: timed out"
    return (p.stdout or p.stderr or "").strip() or "done"


# ═══ SEE ══════════════════════════════════════════════════════════════════

@registry.tool(Tier.SEE, "What time and date is it right now.")
def what_time() -> str:
    return time.strftime("%A %d %B %Y, %I:%M %p")


@registry.tool(Tier.SEE, "Check the phone's battery level and charging state.")
def battery() -> str:
    return _run(["termux-battery-status"])


@registry.tool(Tier.SEE, "List notifications currently in the status bar.")
def notifications() -> str:
    return _run(["termux-notification-list"])


@registry.tool(Tier.SEE, "Read recent text messages in the inbox.",
               limit="how many to read")
def read_sms(limit: int = 5) -> str:
    return _run(["termux-sms-list", "-l", str(limit), "-t", "inbox"])


@registry.tool(Tier.SEE, "Where the phone is right now.")
def where_am_i() -> str:
    return _run(["termux-location", "-p", "network"], timeout=45)


@registry.tool(Tier.SEE, "Read whatever is on the clipboard.")
def read_clipboard() -> str:
    return _run(["termux-clipboard-get"])


# ═══ DO ═══════════════════════════════════════════════════════════════════

@registry.tool(Tier.DO, "Set an alarm on the phone for a time today or tomorrow.",
               hour="hour, 0-23", minute="minute, 0-59",
               label="what the alarm is for")
def set_alarm(hour: int, minute: int, label: str = "") -> str:
    if not (0 <= int(hour) <= 23 and 0 <= int(minute) <= 59):
        return f"error: {hour}:{minute} isn't a real time"
    return _run(["am", "start", "-a", "android.intent.action.SET_ALARM",
                 "-e", "android.intent.extra.alarm.HOUR", str(int(hour)),
                 "-e", "android.intent.extra.alarm.MINUTES", str(int(minute)),
                 "-e", "android.intent.extra.alarm.MESSAGE", label or "robot",
                 "--ez", "android.intent.extra.alarm.SKIP_UI", "true"])


@registry.tool(Tier.DO, "Start a countdown timer.",
               seconds="how long, in seconds", label="what it's for")
def set_timer(seconds: int, label: str = "") -> str:
    if int(seconds) < 1:
        return "error: timer needs at least 1 second"
    return _run(["am", "start", "-a", "android.intent.action.SET_TIMER",
                 "-e", "android.intent.extra.alarm.LENGTH", str(int(seconds)),
                 "-e", "android.intent.extra.alarm.MESSAGE", label or "robot",
                 "--ez", "android.intent.extra.alarm.SKIP_UI", "true"])


@registry.tool(Tier.DO, "Say something out loud through the phone speaker.",
               text="what to say")
def speak(text: str) -> str:
    return _run(["termux-tts-speak", text], timeout=60)


@registry.tool(Tier.DO, "Put a notification in the status bar.",
               title="heading", body="the message")
def notify(title: str, body: str) -> str:
    return _run(["termux-notification", "-t", title, "-c", body])


# Apps the robot may never touch. Matched as substrings of the package
# name, so "bank" catches com.chase.bank, com.bankofamerica.* and anything
# else with it in the name. A 3B model should not be anywhere near money,
# and this is a hard block rather than a confirmation prompt - there is no
# good reason for it to open these, so there's nothing to approve.
BLOCKED_APPS = [
    "bank", "chase", "wellsfargo", "citi", "capitalone", "usbank",
    "discover", "amex", "americanexpress", "schwab", "fidelity",
    "vanguard", "robinhood", "etrade", "sofi", "ally", "navyfederal",
    "creditunion", "paypal", "venmo", "cashapp", "squareup", "zelle",
    "coinbase", "binance", "kraken", "crypto", "wallet", "metamask",
    "wise", "revolut", "chime", "varo", "creditkarma", "turbotax",
    "irs", "healthcare", "mychart",
]


def _blocked(package: str) -> Optional[str]:
    low = package.lower()
    for word in BLOCKED_APPS:
        if word in low:
            return word
    return None


@forbid
def _no_money_apps(tool: str, args: Dict) -> Optional[str]:
    """Applies to any tool that names a package, now or later."""
    pkg = str(args.get("package") or args.get("app") or "")
    if not pkg:
        return None
    hit = _blocked(pkg)
    if hit:
        return (f"refused: {pkg} looks like a banking, payment or health app "
                f"(matched '{hit}'). I'm not allowed to open those.")
    return None


@registry.tool(Tier.DO, "Open an app by its package name, eg com.spotify.music. "
                        "Banking, payment and health apps are off limits.",
               package="android package name")
def open_app(package: str) -> str:
    hit = _blocked(package)
    if hit:
        return (f"refused: {package} looks like a banking, payment or health "
                f"app (matched '{hit}'). I'm not allowed to open those.")
    return _run(["monkey", "-p", package,
                 "-c", "android.intent.category.LAUNCHER", "1"])


@registry.tool(Tier.DO, "Search the web in the phone's browser.",
               query="what to search for")
def search_web(query: str) -> str:
    from urllib.parse import quote
    return _run(["am", "start", "-a", "android.intent.action.VIEW",
                 "-d", f"https://duckduckgo.com/?q={quote(query)}"])


@registry.tool(Tier.DO, "Copy text to the clipboard.", text="what to copy")
def set_clipboard(text: str) -> str:
    return _run(["termux-clipboard-set", text])


@registry.tool(Tier.DO, "Buzz the phone.", ms="how long in milliseconds")
def vibrate(ms: int = 400) -> str:
    return _run(["termux-vibrate", "-d", str(int(ms))])


# ═══ ASK - parked until Lotus says yes ════════════════════════════════════

@registry.tool(Tier.ASK, "Send a text message to someone.",
               number="phone number", body="the message")
def send_sms(number: str, body: str) -> str:
    return _run(["termux-sms-send", "-n", number, body])


@registry.tool(Tier.ASK, "Call a phone number.", number="phone number")
def call(number: str) -> str:
    return _run(["termux-telephony-call", number])


@registry.tool(Tier.ASK, "Delete a file.", path="full path to the file")
def delete_file(path: str) -> str:
    os.remove(path)
    return f"deleted {path}"


# ═══ which tools the small brain gets ═════════════════════════════════════
# llama-3.2-3b handles roughly eight choices well. Past that it starts
# picking plausible-looking wrong tools. Everything else stays reachable
# through ask_claude(), which runs on a model big enough to choose properly.

SMALL_BRAIN_TOOLS = [
    "what_time", "set_alarm", "set_timer", "speak",
    "play_game", "game_move", "ask_claude",
]

# Swap in a different short list when you want him focused on one thing.
# Fewer tools = better choices from a 3B.
TOOLSETS = {
    "companion": ["what_time", "speak", "play_game", "game_move",
                  "ask_claude"],
    "assistant": ["what_time", "set_alarm", "set_timer", "notify",
                  "search_web", "battery", "ask_claude"],
    "playing":   ["game_move", "game_board", "stop_game", "speak"],
}


# ═══ turning a model's reply into an action ═══════════════════════════════

TOOL_PROMPT = """
THINGS YOU CAN DO
Besides moving, you can use a tool. To use one, add these to your JSON:
  "tool" - the tool name, exactly as listed
  "args" - an object of its arguments

{menu}

Use a tool only when it's actually needed. Most turns you just talk and move.
Some tools need Lotus to approve them first - if that happens, say so out
loud and carry on; don't try again.
"""


def tools_prompt(only: Optional[List[str]] = None) -> str:
    return TOOL_PROMPT.format(menu=registry.menu(only))


def run_plan(guard: "Guard", plan: Dict) -> Tuple[str, Optional[Dict]]:
    """
    Execute the tool named in a model's plan, if any.

    Returns (what_happened, pending_or_None). Never raises - a 3B model
    inventing a tool name should cost you a log line, not the brain.
    """
    name = str(plan.get("tool") or "").strip()
    if not name:
        return "", None

    args = plan.get("args") or {}
    if isinstance(args, str):                 # model sent a bare string
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    if not isinstance(args, dict):
        args = {}

    # Drop arguments the tool doesn't take, and coerce the numeric ones -
    # small models hand you "7" where you wanted 7.
    if name in registry._tools:
        props = registry._tools[name]["schema"]["input_schema"]["properties"]
        clean = {}
        for k, v in args.items():
            if k not in props:
                continue
            want = props[k]["type"]
            try:
                if want == "integer":
                    v = int(float(v))
                elif want == "number":
                    v = float(v)
                elif want == "string":
                    v = str(v)
            except (TypeError, ValueError):
                continue
            clean[k] = v
        missing = [r for r in registry._tools[name]["schema"]["input_schema"]
                   ["required"] if r not in clean]
        if missing:
            return f"[tool] {name} needs {', '.join(missing)} - skipped", None
        args = clean

    status, result = guard.execute(name, args)
    if status == "pending":
        return (f"[tool] {name} is waiting for you to approve: "
                f"{result['summary']}"), result
    if status == "error":
        return f"[tool] {name} failed: {result}", None
    return f"[tool] {name} -> {str(result)[:160]}", None


# ═══ games and voice ══════════════════════════════════════════════════════

from games import Table as _Table          # noqa: E402

table = _Table()


@registry.tool(Tier.DO, "Start a game with Lotus. Games: tictactoe, connect4, "
                        "nim, twenty, chess.",
               game="which game")
def play_game(game: str) -> str:
    return table.start(game)


@registry.tool(Tier.DO, "Make your move in the game, or pass on what Lotus "
                        "said his move was.",
               move="the move, eg a number or a chess move like e4")
def game_move(move: str) -> str:
    return table.move(move)


@registry.tool(Tier.SEE, "Look at the game board as it stands.")
def game_board() -> str:
    return table.state()


@registry.tool(Tier.DO, "Stop the game you're playing.")
def stop_game() -> str:
    return table.stop()


@registry.tool(Tier.SEE, "Listen to what Lotus says out loud and get it back "
                         "as text. Takes a few seconds.")
def listen() -> str:
    out = _run(["termux-speech-to-text"], timeout=40)
    return out or "(heard nothing)"
