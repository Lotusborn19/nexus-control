"""
escalate.py - letting the robot phone a bigger brain.

Your 3B runs offline and handles chatting, moving, and simple tools. It is
not going to reason about a tricky question or pick correctly from twenty
tools. When it's out of its depth it calls ask_claude(), which goes out to
a cloud model, gets an answer, and hands it back for the robot to say in
his own voice.

Offline-first still holds: with no key set and no network, ask_claude()
returns a plain "I can't reach my big brain right now" and the robot keeps
running on local only. Nothing else breaks.

Set whichever you have:
    export GEMINI_API_KEY=...        free tier, from aistudio.google.com
    export ANTHROPIC_API_KEY=...     paid, from console.anthropic.com
"""

import json
import os
import time
import urllib.error
import urllib.request
from typing import Dict, List, Optional, Tuple

from hands import Tier, registry

TIMEOUT = 45
RETRIES = 3
_budget = {"calls": 0, "day": time.strftime("%j")}
DAILY_CAP = int(os.environ.get("ESCALATE_CAP", "60"))


def _provider() -> Tuple[str, str]:
    forced = os.environ.get("BIG_BRAIN", "").lower()
    gem = os.environ.get("GEMINI_API_KEY", "")
    ant = os.environ.get("ANTHROPIC_API_KEY", "")
    if forced == "gemini" or (not forced and gem):
        return "gemini", gem
    if forced == "anthropic" or (not forced and ant):
        return "anthropic", ant
    return "none", ""


def _post(url: str, body: Dict, headers: Dict) -> Dict:
    data = json.dumps(body).encode()
    for attempt in range(RETRIES):
        try:
            req = urllib.request.Request(url, data, headers)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and attempt < RETRIES - 1:
                time.sleep(2 ** attempt)
                continue
            if e.code == 429:
                return {"_error": "rate limited - free tier quota used up"}
            return {"_error": f"HTTP {e.code}"}
        except urllib.error.URLError:
            return {"_error": "no network"}
        except Exception as e:                                  # noqa: BLE001
            return {"_error": repr(e)}
    return {"_error": "gave up after retries"}


def _spent() -> bool:
    today = time.strftime("%j")
    if _budget["day"] != today:
        _budget.update(calls=0, day=today)
    return _budget["calls"] >= DAILY_CAP


SYSTEM = """You are the big brain a small robot calls when it is stuck.

The robot runs a 3B model on a phone. It handles chatting and simple actions
itself; it calls you for things it cannot work out. Lotus is the person who
built it.

Answer in two sentences at most, in plain language the robot can repeat out
loud. No preamble, no lists, no markdown. If you don't know, say so plainly -
a confident wrong answer is worse than an admission, because the robot will
say it out loud as fact."""


def _ask(question: str, context: str = "") -> str:
    provider, key = _provider()
    if provider == "none":
        return ("no big brain configured - set GEMINI_API_KEY "
                "(free, aistudio.google.com) to turn this on")
    if _spent():
        return (f"big-brain budget used up for today ({DAILY_CAP} calls). "
                f"resets at midnight")

    prompt = question if not context else f"{context}\n\nQuestion: {question}"
    _budget["calls"] += 1

    if provider == "gemini":
        model = os.environ.get("BIG_MODEL", "gemini-flash-latest")
        out = _post(
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={key}",
            {"system_instruction": {"parts": [{"text": SYSTEM}]},
             "contents": [{"role": "user", "parts": [{"text": prompt}]}],
             "generationConfig": {"maxOutputTokens": 200}},
            {"content-type": "application/json"})
        if "_error" in out:
            return f"couldn't reach big brain: {out['_error']}"
        try:
            return "".join(
                p.get("text", "")
                for p in out["candidates"][0]["content"]["parts"]).strip()
        except (KeyError, IndexError):
            return "big brain replied with something I couldn't read"

    model = os.environ.get("BIG_MODEL", "claude-haiku-5-5")
    out = _post("https://api.anthropic.com/v1/messages",
                {"model": model, "max_tokens": 300, "system": SYSTEM,
                 "messages": [{"role": "user", "content": prompt}]},
                {"content-type": "application/json", "x-api-key": key,
                 "anthropic-version": "2023-06-01"})
    if "_error" in out:
        return f"couldn't reach big brain: {out['_error']}"
    try:
        return "\n".join(b.get("text", "") for b in out["content"]).strip()
    except (KeyError, TypeError):
        return "big brain replied with something I couldn't read"


# ─── the tool the robot calls ─────────────────────────────────────────────

_voice = None


def attach_memory(voice) -> None:
    """
    Give the big brain the robot's memory, so its answers fit what it
    already knows about Lotus instead of starting cold every time.
    """
    global _voice
    _voice = voice


@registry.tool(
    Tier.DO,
    "Ask your big brain when something is too hard for you - a real "
    "question, something to look up, or a decision you can't make. "
    "Use your own knowledge first; this costs a call and needs internet.",
    question="the question, in full, as you'd ask a person")
def ask_claude(question: str) -> str:
    context = ""
    if _voice is not None:
        try:
            context = _voice.context_block(question)
        except Exception:                                       # noqa: BLE001
            context = ""
    answer = _ask(question, context)

    # Remember what it was told, so the same question doesn't cost twice.
    if _voice is not None and answer and not answer.startswith(("couldn't",
                                                                "no big",
                                                                "big brain",
                                                                "big-brain")):
        try:
            key = "learned_" + "_".join(question.lower().split()[:4])
            _voice.remember(key, f"Q: {question} A: {answer}")
        except Exception:                                       # noqa: BLE001
            pass
    return answer


def budget() -> Dict:
    p, k = _provider()
    return {"provider": p, "configured": bool(k),
            "calls_today": _budget["calls"], "cap": DAILY_CAP}
