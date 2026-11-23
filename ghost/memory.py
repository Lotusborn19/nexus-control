"""memory.py - the memory brain.py expects, stored in voice.py's memory.json.

One memory for everything: brain.py, escalate.py (ask_claude) and the voice
facts all read and write the same file, so GHOST never has two versions of you.
"""
import re

from voice import Voice

# "remember that I work Tuesdays"  /  "forget about the old job"
REMEMBER = re.compile(r"^\s*(?:hey\s+ghost[,\s]+)?(?:please\s+)?remember(?:\s+that)?\s+(.+)$", re.I)
FORGET = re.compile(r"^\s*(?:hey\s+ghost[,\s]+)?(?:please\s+)?forget(?:\s+(?:that|about))?\s+(.+)$", re.I)


def _key(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return "_".join(words[:5]) or "note"


class Memory:
    def __init__(self, voice: Voice):
        self.voice = voice

    def add(self, content: str, kind: str = "fact") -> str:
        if kind == "chat":            # conversation turns are logged by voice.exchange()
            return ""
        return self.voice.remember(_key(content), content)

    def search(self, query: str, k: int = 6) -> list:
        hits = self.voice.recall(query, k) or self.voice.top_facts(min(k, 4))
        return [{"id": h["key"], "content": h["value"]} for h in hits]

    def delete(self, mem_id: str) -> bool:
        return self.voice.forget(mem_id)

    def all(self) -> list:
        facts = self.voice.data.get("facts", {})
        return [{"id": k, "content": v["value"], "t": v["t"]}
                for k, v in sorted(facts.items(), key=lambda kv: -kv[1]["t"])]
