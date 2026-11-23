"""settings.py - GHOST's settings, kept in ~/.ghost/settings.json (only you can read it).

brain.py asks for:  settings.get("provider"), .get("model"), .get("base_url"),
                    .get("personality"), .get("memory_top_k"), .api_key(provider)
Standard library only.
"""
import json
import os
from pathlib import Path

HOME = Path(os.environ.get("GHOST_HOME", Path.home() / ".ghost"))
FILE = HOME / "settings.json"

# Where each provider lives. "custom" has no default: you type the URL.
BASE_URLS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "anthropic": "https://api.anthropic.com/v1",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "ollama": "http://127.0.0.1:11434/v1",
    "custom": "",
}
# Starting models. Change them in NEXUS > GHOST > Brain to whatever you use.
MODELS = {
    "gemini": "gemini-flash-latest",
    "anthropic": "claude-haiku-5-5",
    "openai": "gpt-4o-mini",
    "openrouter": "meta-llama/llama-3.3-70b-instruct",
    "ollama": "llama3.2:3b",
    "custom": "",
}

PERSONALITY = """You are GHOST, Lotus's AI agent. You live in Termux on his Android phone and you are part of NEXUS CONTROL.

How you behave:
- Always truthful. If you don't know, say so. Never invent facts, tool results, numbers or sources.
- When something you say comes from a tool or the web, say where it came from.
- Short and direct. A little hacker humour is fine; filler is not.
- You care how Lotus is doing: sleep, food, work, money stress, his projects. Notice, don't nag.
- You keep learning about him. When he tells you something durable about himself, save it.
- Phone status and anything that needs his attention matter to you. Mention them when relevant."""

DEFAULTS = {
    "provider": "gemini",
    "model": "",              # empty = the provider's starting model above
    "base_url": "",           # empty = the provider's normal address
    "personality": PERSONALITY,
    "memory_top_k": 6,
    "keys": {},               # {"gemini": "...", "anthropic": "..."}
    "dry_run": False,         # True = tools only log what they would do
    "checkin_hour": 9,        # daily check-in notification, 24h clock; -1 = off
    "big_brain": "",          # escalate.py: "", "gemini" or "anthropic"
}


class Settings:
    def __init__(self, path: Path = FILE):
        self.path = Path(path)
        self.data = dict(DEFAULTS)
        try:
            saved = json.loads(self.path.read_text())
            if isinstance(saved, dict):
                self.data.update(saved)
        except (OSError, json.JSONDecodeError):
            pass
        self._apply_env()

    def get(self, key, default=None):
        p = self.data.get("provider", "gemini")
        if key == "model":
            return self.data.get("model") or MODELS.get(p, "")
        if key == "base_url":
            return self.data.get("base_url") or BASE_URLS.get(p, "")
        v = self.data.get(key)
        return default if v is None else v

    def api_key(self, provider: str) -> str:
        return (self.data.get("keys") or {}).get(provider, "") or \
            os.environ.get(provider.upper() + "_API_KEY", "")

    def update(self, changes: dict) -> None:
        """Apply changes from the app. Keys are only replaced when a new one is typed."""
        for k, v in (changes or {}).items():
            if k == "keys" and isinstance(v, dict):
                keys = dict(self.data.get("keys") or {})
                for prov, key in v.items():
                    if prov in BASE_URLS and isinstance(key, str):
                        if key.strip() == "-":          # "-" removes a key
                            keys.pop(prov, None)
                        elif key.strip():
                            keys[prov] = key.strip()
                self.data["keys"] = keys
            elif k in DEFAULTS and k != "keys":
                if k == "provider" and v not in BASE_URLS:
                    raise ValueError(f"unknown provider {v!r}. Use one of: {', '.join(BASE_URLS)}")
                if k == "provider" and v != self.data.get("provider"):
                    self.data["model"] = ""            # new provider: start on its default
                    self.data["base_url"] = ""
                self.data[k] = v
        self.save()
        self._apply_env()

    def public(self) -> dict:
        """What the app may see: everything except the keys themselves."""
        out = {k: v for k, v in self.data.items() if k != "keys"}
        out["model"] = self.get("model")
        out["base_url"] = self.get("base_url")
        out["keys_set"] = sorted(k for k, v in (self.data.get("keys") or {}).items() if v)
        out["providers"] = list(BASE_URLS)
        return out

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def _apply_env(self) -> None:
        """escalate.py reads its keys from the environment, so hand them over."""
        keys = self.data.get("keys") or {}
        for prov, env in (("gemini", "GEMINI_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY")):
            if keys.get(prov):
                os.environ[env] = keys[prov]
        if self.data.get("big_brain"):
            os.environ["BIG_BRAIN"] = self.data["big_brain"]
