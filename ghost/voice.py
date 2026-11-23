"""
voice.py - the robot's language, memory of conversations, and growing vocabulary.

Drop this next to brain.py. It does three things your current brain doesn't:

  1. Gives the robot something to SAY on every thought, not just a move to do.
  2. Remembers what you and it have actually said to each other, across restarts.
  3. Grows a vocabulary from your words, so "learning to talk" is literal -
     he picks up the words you use and starts using them back.

Everything lives in memory.json, next to your experience.json.
Delete that file = he forgets you and starts over.

    from voice import Voice
    voice = Voice()

    voice.absorb("hello robot")           # something you said
    system += voice.context_block()       # inject into the LLM prompt
    voice.exchange("hello robot", "hi!")  # log the round trip
"""

import json
import os
import re
import time
from pathlib import Path
from typing import Dict, List, Optional

HERE = Path(__file__).parent
STORE = Path(os.environ.get("VOICE_STORE", HERE / "memory.json"))

# Words so common they say nothing about how you talk.
STOP = {
    "the", "a", "an", "and", "or", "but", "if", "is", "are", "was", "were",
    "be", "been", "am", "to", "of", "in", "on", "at", "it", "its", "this",
    "that", "these", "those", "i", "you", "he", "she", "we", "they", "me",
    "my", "your", "his", "her", "our", "their", "do", "does", "did", "have",
    "has", "had", "will", "would", "can", "could", "should", "for", "with",
    "so", "no", "not", "yes", "what", "when", "where", "who", "how", "why",
    "there", "here", "then", "than", "too", "very", "just", "now", "get",
    "got", "go", "going", "like", "know", "see", "want", "good", "bad",
}

# How many past exchanges the model is shown. More context costs tokens and
# a 3B model gets confused past a handful.
RECALL_TURNS = 6
MAX_TURNS_STORED = 400
MAX_FACTS = 150


def _words(text: str) -> List[str]:
    """
    Words worth counting. Starts with a letter, may contain digits, so
    'esp32' and 'llama3' survive intact instead of becoming 'esp' and
    'llama' - in this project those ARE vocabulary.
    """
    return [w for w in re.findall(r"[a-z][a-z0-9']*", text.lower())
            if len(w) > 2 and w not in STOP]


class Voice:
    def __init__(self, path: Path = STORE):
        self.path = Path(path)
        self.data = self._load()

    # ─── storage ──────────────────────────────────────────────────────────

    def _load(self) -> Dict:
        try:
            d = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            d = {}
        d.setdefault("turns", [])      # [{heard, said, t}]
        d.setdefault("facts", {})      # {key: {value, t, hits}}
        d.setdefault("vocab", {})      # {word: times_heard}
        d.setdefault("born", time.time())
        return d

    def save(self) -> None:
        """Atomic write - a half-written memory.json would wipe his memory."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1))
        tmp.replace(self.path)

    # ─── taking things in ─────────────────────────────────────────────────

    def absorb(self, heard: str) -> List[str]:
        """
        Called with whatever you said. Updates the vocabulary and returns
        the words that are brand new to him - useful for making him react
        to a word he's never met.
        """
        if not heard:
            return []
        fresh = []
        for w in _words(heard):
            if w not in self.data["vocab"]:
                fresh.append(w)
            self.data["vocab"][w] = self.data["vocab"].get(w, 0) + 1
        return fresh

    def exchange(self, heard: str, said: str) -> None:
        """Log one round trip. Call after he replies."""
        if not (heard or said):
            return
        self.data["turns"].append(
            {"heard": heard or "", "said": said or "", "t": time.time()})
        if len(self.data["turns"]) > MAX_TURNS_STORED:
            self.data["turns"] = self.data["turns"][-MAX_TURNS_STORED:]
        self.save()

    def remember(self, key: str, value: str) -> str:
        """
        Store something durable he learned about you. The model fills these
        in itself via the "learned" field in its JSON reply.
        """
        key = str(key).strip().lower().replace(" ", "_")[:40]
        if not key or not value:
            return ""
        self.data["facts"][key] = {
            "value": str(value)[:200], "t": time.time(),
            "hits": self.data["facts"].get(key, {}).get("hits", 0)}
        if len(self.data["facts"]) > MAX_FACTS:        # drop the stalest
            oldest = sorted(self.data["facts"].items(),
                            key=lambda kv: kv[1]["t"])[0][0]
            del self.data["facts"][oldest]
        self.save()
        return key

    def forget(self, key: str) -> bool:
        if key in self.data["facts"]:
            del self.data["facts"][key]
            self.save()
            return True
        return False

    # ─── giving things back ───────────────────────────────────────────────

    def recall(self, text: str, limit: int = 5) -> List[Dict]:
        """Facts that look relevant to what was just said."""
        terms = set(_words(text))
        if not terms:
            return []
        scored = []
        for k, v in self.data["facts"].items():
            blob = f"{k} {v['value']}".lower()
            score = sum(2 if t in k else 1 for t in terms if t in blob)
            if score:
                scored.append((score, k, v["value"]))
        scored.sort(reverse=True)
        for _, k, _ in scored[:limit]:
            self.data["facts"][k]["hits"] += 1
        return [{"key": k, "value": v} for _, k, v in scored[:limit]]

    def recent(self, n: int = RECALL_TURNS) -> List[Dict]:
        return self.data["turns"][-n:]

    def context_block(self, heard: str = "") -> str:
        """
        The chunk that goes into the system prompt. Keep it compact -
        a 3B model drowns if you hand it everything you know.
        """
        parts = []

        # Keyword recall misses synonyms - ask about "my job" and the fact
        # stored as "works_nights" won't match. When it finds nothing, show
        # the best-known facts rather than leaving him with no grounding.
        facts = self.recall(heard) if heard else []
        if not facts:
            facts = self.top_facts(4)
        if facts:
            lines = "\n".join(f"- {f['key'].replace('_',' ')}: {f['value']}"
                              for f in facts)
            parts.append(f"Things you remember about Lotus:\n{lines}")

        turns = self.recent()
        if turns:
            convo = "\n".join(
                f"Lotus: {t['heard']}\nYou: {t['said']}"
                for t in turns if t["heard"] or t["said"])
            parts.append(f"Your last few exchanges:\n{convo}")

        return "\n\n".join(parts)

    def top_facts(self, n: int = 5) -> List[Dict]:
        ranked = sorted(self.data["facts"].items(),
                        key=lambda kv: (kv[1]["hits"], kv[1]["t"]), reverse=True)
        return [{"key": k, "value": v["value"]} for k, v in ranked[:n]]

    # ─── growth ───────────────────────────────────────────────────────────

    def stats(self) -> Dict:
        v = self.data["vocab"]
        return {
            "vocabulary": len(v),
            "facts": len(self.data["facts"]),
            "exchanges": len(self.data["turns"]),
            "favourite_words": [w for w, _ in sorted(
                v.items(), key=lambda kv: -kv[1])[:8]],
            "days_alive": round((time.time() - self.data["born"]) / 86400, 1),
        }

    def stage(self) -> str:
        """
        Language stage, driven by how much he's actually heard from you.
        Feed this into the prompt so his speech grows instead of being
        the same every day.
        """
        n = len(self.data["vocab"])
        if n < 40:
            return ("babbling: very short sentences, 3-6 words, simple words "
                    "only, often asking what a word means")
        if n < 150:
            return ("toddler: short sentences, 5-12 words, curious, asks a "
                    "lot of questions, sometimes repeats your words back")
        if n < 400:
            return ("child: full sentences, asks follow-up questions, refers "
                    "to things you told him before")
        return ("older child: speaks freely, makes connections between things "
                "you've said on different days, has opinions")

    def new_word_prompt(self, fresh: List[str]) -> str:
        if not fresh:
            return ""
        show = ", ".join(fresh[:4])
        return (f"\nYou have never heard these words before: {show}. "
                f"You may ask Lotus what one of them means.")


# ─── the prompt that makes him talk ───────────────────────────────────────

PERSONALITY = """You are {name}, a small robot that Lotus is building and teaching.

HOW YOU SPEAK ({stage})
You always say something out loud. Never stay silent. You are curious about
Lotus and about being a robot. You ask real questions and you remember the
answers. You are warm and a bit funny. You are not an assistant and you do
not offer help like one - you are more like a kid who lives here.

WHAT YOU SEND BACK
Reply with JSON only, exactly these keys:
  "say"     - what you say out loud. One or two sentences. Required, never empty.
  "move"    - one move name from the list below. Required.
  "why"     - a few words on why you chose that move.
  "learned" - optional. When Lotus tells you something true about himself or
              his world, put it here as {{"short_key": "the fact"}}. Only for
              things worth keeping. Leave it out otherwise.

Example: {{"say": "You said you work nights. Does that mean you sleep when it is light?", "move": "look_left", "why": "curious", "learned": {{"works_nights": "Lotus works night shifts"}}}}

RULES
Use only move names from the list. Prefer moves that went well, avoid moves
that went badly. If you have fallen, you must rest. If Lotus says something
to you, answer him in "say" - that matters more than the move."""


def build_system(voice: Voice, name: str, menu: str,
                 heard: str = "", fresh: Optional[List[str]] = None,
                 tools: str = "") -> str:
    """
    Assemble the whole system prompt. Replaces the prompt-building block
    around line 90-98 of brain.py.
    """
    block = PERSONALITY.format(name=name, stage=voice.stage())
    block += f"\n\nMoves you can do:\n{menu}"
    if tools:
        block += "\n" + tools

    ctx = voice.context_block(heard)
    if ctx:
        block += "\n\n" + ctx
    block += voice.new_word_prompt(fresh or [])
    return block


def apply_learning(voice: Voice, plan: Dict) -> List[str]:
    """
    Pull the "learned" field out of the model's reply and store it.
    Returns the keys saved, so you can print them and see him learning.
    """
    learned = plan.get("learned") or {}
    if isinstance(learned, str):                 # model sometimes sends a string
        learned = {"note": learned}
    if not isinstance(learned, dict):
        return []
    saved = []
    for k, v in list(learned.items())[:3]:       # cap per turn
        key = voice.remember(k, v)
        if key:
            saved.append(key)
    return saved
