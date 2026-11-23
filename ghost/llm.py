"""
llm.py - one reliable way to talk to llama-server, with the failure modes
your brain.py currently hits.

Three things it fixes:

  1. The 404. Not every llama.cpp build accepts response_format
     {"type":"json_object"}. When yours doesn't, the request 404s and the
     brain dies after 5 tries with no clue which call failed. This tries
     the structured form once, remembers if it isn't supported, and falls
     back to plain chat for the rest of the run.

  2. Errors that name the URL. "HTTP Error 404" tells you nothing when the
     brain talks to two servers. Every error here says which one.

  3. JSON that survives a 3B model. Small models wrap JSON in prose, use
     single quotes, trail commas, and sometimes emit two objects. extract()
     digs the object out instead of throwing.
"""

import json
import re
import urllib.error
import urllib.request
from typing import Dict, Optional, Tuple

_structured_ok: Optional[bool] = None          # None = not tried yet


class LLMError(RuntimeError):
    pass


def http_json(url: str, body: Optional[Dict] = None, timeout: int = 60) -> Dict:
    """POST (or GET when body is None) and parse JSON. Errors name the URL."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode()[:200]
        except Exception:                                   # noqa: BLE001
            pass
        raise LLMError(f"HTTP {e.code} from {url}  {detail}") from None
    except urllib.error.URLError as e:
        raise LLMError(f"cannot reach {url} - {e.reason}. Is it running?") from None
    except json.JSONDecodeError:
        raise LLMError(f"{url} replied with something that isn't JSON") from None


def chat(base_url: str, messages, temperature: float = 0.8,
         max_tokens: int = 200, timeout: int = 300) -> str:
    """
    One chat completion against llama-server. Returns the raw text.

    Asks for JSON mode on the first call. If the server 404s or 400s on it,
    gives up on JSON mode permanently and relies on the prompt instead -
    which works, because extract() below can handle untidy output.
    """
    global _structured_ok
    url = base_url.rstrip("/") + "/v1/chat/completions"
    payload = {"messages": messages, "temperature": temperature,
               "max_tokens": max_tokens}

    if _structured_ok is not False:
        try:
            out = http_json(
                url, dict(payload, response_format={"type": "json_object"}),
                timeout)
            _structured_ok = True
            return out["choices"][0]["message"]["content"]
        except LLMError as e:
            if _structured_ok is None and ("404" in str(e) or "400" in str(e)):
                _structured_ok = False
                print("  [llm] this llama-server build has no JSON mode - "
                      "falling back to prompt-only JSON")
            else:
                raise

    out = http_json(url, payload, timeout)
    return out["choices"][0]["message"]["content"]


# ─── making sense of small-model output ───────────────────────────────────

_TRAILING_COMMA = re.compile(r",\s*([}\]])")


def extract(raw: str) -> Dict:
    """
    Pull the first JSON object out of whatever the model said.

    Handles: prose before the JSON, ```json fences, trailing commas,
    single-quoted keys, and a second object tacked on the end.
    Raises LLMError with the raw text if there's genuinely nothing usable.
    """
    if not raw or not raw.strip():
        raise LLMError("model returned empty text")

    text = raw.strip()
    if "```" in text:                                  # strip code fences
        parts = text.split("```")
        for p in parts:
            p = p.lstrip()
            if p.startswith("json"):
                p = p[4:]
            if "{" in p:
                text = p
                break

    start = text.find("{")
    if start == -1:
        raise LLMError(f"no JSON object in model output: {raw[:160]!r}")
    text = text[start:]

    # first attempt: straight decode, ignoring anything after the object
    try:
        obj, _ = json.JSONDecoder().raw_decode(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    # second: clean the mistakes small models make most
    cleaned = _TRAILING_COMMA.sub(r"\1", text)
    cleaned = re.sub(r"'([A-Za-z_][A-Za-z0-9_]*)'\s*:", r'"\1":', cleaned)
    try:
        obj, _ = json.JSONDecoder().raw_decode(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    # third: a model that used single quotes throughout. Only safe when
    # there are no double quotes to collide with - otherwise an apostrophe
    # inside a value ("don't") would wreck it.
    if '"' not in text:
        swapped = _TRAILING_COMMA.sub(r"\1", text.replace("'", '"'))
        try:
            obj, _ = json.JSONDecoder().raw_decode(swapped)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    raise LLMError(f"could not parse model output: {raw[:200]!r}")


def plan_from(raw: str, moves, fallback_move: str = "idle") -> Tuple[Dict, list]:
    """
    Turn raw model text into a usable plan, and tell you what was wrong
    with it. Never raises for a bad move or a missing field - a robot that
    stops because the model forgot a key is worse than one that idles.

    Returns (plan, problems).
    """
    problems = []
    try:
        plan = extract(raw)
    except LLMError as e:
        return ({"say": "", "move": fallback_move, "why": "unparsable"},
                [str(e)])

    move = str(plan.get("move", "")).strip()
    if move not in moves:
        problems.append(f"move {move!r} not in menu, using {fallback_move!r}")
        plan["move"] = fallback_move

    say = str(plan.get("say", "")).strip()
    if not say:
        problems.append("no 'say' field - robot stayed silent")
    plan["say"] = say

    return plan, problems
