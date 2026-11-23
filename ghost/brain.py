"""Vector's AI brain: memory-aware chat with any model provider.

Used three ways:
  1. The Chat box in the web app.
  2. Wire-Pod's Knowledge Graph (Custom provider -> http://<server>:8765/v1),
     so "Hey Vector, I have a question" answers with YOUR model + memory.
  3. GHOST / any script through the HTTP API.
Standard library only.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from memory import FORGET, REMEMBER


class BrainError(RuntimeError):
    pass


def _post(url: str, body: dict, headers: dict, timeout: int = 60) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise BrainError(f"{e.code} from model provider: {e.read().decode()[:300]}") from e
    except urllib.error.URLError as e:
        raise BrainError(f"Can't reach model provider at {url}: {e.reason}") from e


def speakable(text: str) -> str:
    """Strip markdown so Vector doesn't read asterisks out loud."""
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = re.sub(r"[*_#`>|]", "", text)
    text = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


class Brain:
    def __init__(self, settings, memory):
        self.settings = settings
        self.memory = memory

    # ---- providers ---------------------------------------------------------
    def _call(self, system: str, messages: list[dict], max_tokens: int = 300) -> str:
        s = self.settings
        provider = s.get("provider")
        model = s.get("model")
        base = s.get("base_url").rstrip("/")
        key = s.api_key(provider)

        if provider == "anthropic":
            if not key:
                raise BrainError("Add your Anthropic API key in AI Models.")
            data = _post(f"{base}/messages",
                         {"model": model, "max_tokens": max_tokens, "system": system,
                          "messages": messages},
                         {"x-api-key": key, "anthropic-version": "2023-06-01"})
            return "".join(b.get("text", "") for b in data.get("content", []))

        if provider == "gemini":
            if not key:
                raise BrainError("Add your Gemini API key in AI Models.")
            contents = [{"role": "model" if m["role"] == "assistant" else "user",
                         "parts": [{"text": m["content"]}]} for m in messages]
            data = _post(f"{base}/models/{model}:generateContent",
                         {"systemInstruction": {"parts": [{"text": system}]},
                          "contents": contents,
                          "generationConfig": {"maxOutputTokens": max_tokens}},
                         {"x-goog-api-key": key})
            cands = data.get("candidates") or [{}]
            parts = cands[0].get("content", {}).get("parts", [])
            return "".join(p.get("text", "") for p in parts)

        # OpenAI-compatible: openai, openrouter, ollama, custom
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if provider == "openrouter":
            headers["X-Title"] = "Vector Studio"
        data = _post(f"{base}/chat/completions",
                     {"model": model, "max_tokens": max_tokens,
                      "messages": [{"role": "system", "content": system}] + messages},
                     headers)
        return data["choices"][0]["message"]["content"] or ""

    # ---- public ------------------------------------------------------------
    def chat(self, messages: list[dict], extra_system: str = "") -> dict:
        """messages: OpenAI-style [{role, content}]. Returns {reply, memories_used}."""
        convo = [m for m in messages if m.get("role") in ("user", "assistant")
                 and isinstance(m.get("content"), str)]
        if not convo or convo[-1]["role"] != "user":
            raise BrainError("Last message must be from the user")
        user_text = convo[-1]["content"]

        m = REMEMBER.match(user_text)
        if m:
            fact = m.group(1).strip().rstrip(".")
            self.memory.add(fact, "fact")
            return {"reply": f"Got it. I'll remember that {fact}.", "memories_used": [],
                    "saved": fact}
        m = FORGET.match(user_text)
        if m:
            hits = self.memory.search(m.group(1), 1)
            if hits:
                self.memory.delete(hits[0]["id"])
                return {"reply": "Okay, I forgot that.", "memories_used": [],
                        "deleted": hits[0]["content"]}
            return {"reply": "I don't remember anything like that.", "memories_used": []}

        mems = self.memory.search(user_text, int(self.settings.get("memory_top_k", 6)))
        system = self.settings.get("personality")
        if mems:
            system += "\n\nThings you remember about your human and your world:\n" + \
                      "\n".join(f"- {x['content']}" for x in mems)
        if extra_system:
            system += "\n\n" + extra_system

        reply = speakable(self._call(system, convo[-12:]))
        try:
            self.memory.add(f"Human said: {user_text[:200]}", "chat")
        except Exception:
            pass  # memory is best-effort; never break the conversation
        return {"reply": reply or "Hmm, I'm not sure.", "memories_used": mems}

    def test(self) -> str:
        return self._call("Reply with exactly: online", [{"role": "user", "content": "status?"}], 20)
