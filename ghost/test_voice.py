#!/usr/bin/env python3
"""
test_voice.py - run this in ~/robot BEFORE editing brain.py.

It checks three things, in order of how likely they are to be broken:

  1. Can we reach llama-server at all, and does JSON mode work on your build?
     (this is the 404 you've been hitting)
  2. Can we reach the body simulator?
  3. Does the memory/vocabulary layer work?

    python test_voice.py
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from llm import LLMError, chat, http_json, plan_from   # noqa: E402
from voice import Voice, apply_learning, build_system  # noqa: E402

BRAIN = os.environ.get("LLAMA_URL", "http://127.0.0.1:8081")
BODY = os.environ.get("ROBOT_URL", "http://127.0.0.1:8080")
MOVES = ["rest", "wave", "guard", "bow", "idle",
         "look_left", "look_right", "look_center"]

G, R, Y, X = "\033[32m", "\033[31m", "\033[33m", "\033[0m"
ok = lambda m: print(f"  {G}ok{X}   {m}")       # noqa: E731
bad = lambda m: print(f"  {R}FAIL{X} {m}")      # noqa: E731
warn = lambda m: print(f"  {Y}warn{X} {m}")     # noqa: E731


def test_brain() -> bool:
    print(f"\n1. brain  {BRAIN}")
    try:
        models = http_json(BRAIN + "/v1/models", timeout=10)
        name = models.get("data", [{}])[0].get("id", "?")
        ok(f"reachable, serving {name}")
    except LLMError as e:
        bad(str(e))
        print("\n     start it with:")
        print("     nohup ~/llama.cpp/build/bin/llama-server \\")
        print("       -m ~/llama.cpp/llama-3.2-3b-q6k.gguf --port 8081 "
              "-c 2048 > llm.log 2>&1 &")
        return False

    try:
        raw = chat(BRAIN, [{"role": "user",
                            "content": 'Reply with JSON: {"say":"hello"}'}],
                   max_tokens=40, timeout=120)
        ok(f"chat works, said: {raw.strip()[:60]!r}")
    except LLMError as e:
        bad(str(e))
        return False

    import llm
    if llm._structured_ok:
        ok("JSON mode supported by this build")
    else:
        warn("no JSON mode on this build - falling back to prompt-only "
             "(this was your 404)")
    return True


def test_body() -> bool:
    print(f"\n2. body   {BODY}")
    try:
        st = http_json(BODY + "/status", timeout=10)
        ok(f"reachable, status: {json.dumps(st)[:70]}")
    except LLMError as e:
        bad(str(e))
        print("     start it with:  nohup python main.py > body.log 2>&1 &")
        print("     if it exits immediately, port 8080 is still held by an")
        print("     old copy:  pkill -f 'python main.py' ; sleep 2")
        return False

    try:
        http_json(BODY + "/do?a=idle", timeout=10)
        ok("accepts moves")
    except LLMError as e:
        warn(f"/do failed: {e}")
    return True


def test_memory() -> bool:
    print("\n3. memory")
    v = Voice()
    before = len(v.data["vocab"])
    fresh = v.absorb("testing the esp32 and pca9685 wiring")
    ok(f"vocabulary {before} -> {len(v.data['vocab'])} words "
       f"(new: {fresh[:3]})")

    v.remember("_selftest", "this is a test fact")
    ok(f"facts: {len(v.data['facts'])}, stage: {v.stage().split(':')[0]}")
    v.forget("_selftest")

    p, probs = plan_from(
        '```json\n{"say":"hi","move":"wave","why":"test",}\n```', MOVES)
    if p["say"] == "hi" and p["move"] == "wave":
        ok("parses messy model output (fences + trailing comma)")
    else:
        bad(f"parser failed: {p} {probs}")
        return False

    sys_prompt = build_system(v, "Lotus Bot", ", ".join(MOVES), "hello", fresh)
    ok(f"system prompt built, {len(sys_prompt)} chars")
    return True


def live_round() -> None:
    """One real thought, end to end, using the actual model."""
    print("\n4. one real thought")
    v = Voice()
    heard = "hello, who are you?"
    fresh = v.absorb(heard)
    system = build_system(v, "Lotus Bot", ", ".join(MOVES), heard, fresh)
    msgs = [{"role": "system", "content": system},
            {"role": "user", "content": json.dumps(
                {"heard": heard, "fallen": False, "battery": 88})}]
    try:
        raw = chat(BRAIN, msgs, max_tokens=150, timeout=300)
    except LLMError as e:
        bad(str(e))
        return

    plan, probs = plan_from(raw, MOVES)
    print(f"\n     You: {heard}")
    print(f"     Bot: {G}{plan.get('say') or '(silent)'}{X}")
    print(f"     move: {plan['move']}   why: {plan.get('why','')}")
    learned = apply_learning(v, plan)
    if learned:
        print(f"     learned: {learned}")
    for p in probs:
        warn(p)
    v.exchange(heard, plan.get("say", ""))


if __name__ == "__main__":
    print("=" * 56)
    brain_ok = test_brain()
    test_body()
    mem_ok = test_memory()

    if brain_ok and mem_ok:
        live_round()
        print(f"\n{G}Ready.{X} Follow INTEGRATE.md to wire this into brain.py.")
    else:
        print(f"\n{R}Fix the failures above first.{X}")
    print("=" * 56)
