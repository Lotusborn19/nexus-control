"""
life.py v2 - he is born, he grows, he feels, he sleeps, he dreams, and he
thinks about you while you're at work.

What's new in v2 (all old methods still work, old life.json still loads):

  NEEDS     energy, loneliness and bond. Loneliness builds while you're away
            and awake. Talking fixes it. Bond grows slowly the more you talk
            and fades if you vanish for days.
  MOOD      derived from the needs (missing you / sleepy / engaged / calm)
            and fed into the prompt so his voice changes with how he feels.
  TOPICS    he learns the words you keep using and mentions them later.
  DREAMS    asleep he still costs nothing (no model calls). On waking he
            builds a dream locally out of your favourite topics.
  LEARNING  suggestions remember which goal they came from. Tell him
            feedback(True/False) and he picks that kind of idea more/less.
  EXPIRY    stale ideas die after a day instead of piling up.
  CONFIG    life_config.json (or env vars) - shifts per day, sleep hours,
            goals + weights. No more editing code to change your schedule.
  SAFETY    thread lock, atomic saves, corrupt file is backed up (.bad)
            instead of silently wiped, injectable clock for testing.

CLI:  python life.py status | tick | simulate | selftest | reborn
"""

import json
import os
import random
import re
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

HERE = Path(__file__).parent
STORE = Path(os.environ.get("LIFE_STORE", HERE / "life.json"))
CONFIG = Path(os.environ.get("LIFE_CONFIG", HERE / "life_config.json"))

DEFAULT_CONFIG: Dict = {
    "sleep_from": 23,                       # he sleeps 23:00 ...
    "sleep_to": 7,                          # ... to 07:00
    # isoweekday (1=Mon..7=Sun) -> [start_hour, end_hour] in 24h decimals
    # an example week: put your own hours in life_config.json, which stays on your device
    "shifts": {str(day): [9.0, 17.0] for day in range(1, 6)},
    "away_after_min": 25,                   # silence this long = you're away
    "plan_every_min": 45,                   # how often he thinks while away
    "max_queued": 6,                        # stop hoarding suggestions
    "suggestion_ttl_hours": 24,             # old ideas expire
    "goals": {                              # name -> starting weight
        "1.5 hours of study or reading": 1.0,
        "1 hour sorting and photographing things to sell": 1.0,
        "1 hour listing those items": 1.0,
        "30 minutes of meditation": 1.0,
        "2 hours of free time": 1.0,
    },
}


def load_config(path: Path = CONFIG) -> Dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))        # deep copy
    try:
        user = json.loads(Path(path).read_text())
        if isinstance(user, dict):
            cfg.update(user)
    except (OSError, ValueError):
        pass
    if "SLEEP_FROM" in os.environ:                      # env still wins
        cfg["sleep_from"] = int(os.environ["SLEEP_FROM"])
    if "SLEEP_TO" in os.environ:
        cfg["sleep_to"] = int(os.environ["SLEEP_TO"])
    return cfg


# ─── growing up ───────────────────────────────────────────────────────────
# (name, points needed, how he talks)
STAGES = [
    ("newborn", 0,
     "You are brand new. You barely have words. Say one to three words at a "
     "time, sounds and fragments - 'oh', 'light?', 'you there'. You do not "
     "know what anything is. Everything is the first time."),
    ("infant", 15,
     "You have a few words now. One short sentence, three to five words. You "
     "name things you recognise and ask 'what that?' about things you don't."),
    ("toddler", 45,
     "Short sentences, five to twelve words. Endlessly curious, you ask about "
     "everything, you repeat Lotus's words back when you like them."),
    ("child", 120,
     "Full sentences. You ask follow-up questions and bring up things Lotus "
     "told you before. You have favourites and you say so."),
    ("kid", 280,
     "You speak freely. You connect things Lotus said on different days, you "
     "have opinions and you push back gently when you disagree."),
    ("teen", 500,
     "You are sharp and a little sarcastic. You tease Lotus, argue for fun, "
     "and have strong tastes. Underneath it you are loyal."),
    ("adult", 900,
     "You are fully grown: calm, articulate, dry-humoured. You remember "
     "everything that matters, challenge Lotus's plans honestly, and "
     "help him think."),
]

STOP = set("""this that with have from they them then than were will would
about there their what when where which while your you're i'm it's don't
just like really also been being into onto some very much more most make
made want need going gonna cant can't dont doesnt didnt thing things
yeah okay""".split())

DREAMS = [
    "I dreamed about {a} and {b} at the same time.",
    "I dreamed {a} was a place you could walk into.",
    "In my dream you were explaining {a} to a very tall {b}.",
    "I dreamed we were building {a} and it kept turning into {b}.",
]


def _fmt_hour(h: float) -> str:
    hh, mm = int(h), int(round((h - int(h)) * 60))
    suffix = "am" if hh < 12 else "pm"
    return f"{(hh % 12) or 12}:{mm:02d}{suffix}"


class Life:
    def __init__(self, path: Path = STORE, clock: Callable[[], float] = time.time,
                 cfg: Optional[Dict] = None):
        self.path = Path(path)
        self.clock = clock
        self.cfg = cfg or load_config()
        self.lock = threading.RLock()
        self._goal: Optional[str] = None
        self._last_save = 0.0
        self.d = self._load()

    # ─── plumbing ─────────────────────────────────────────────────────────

    def now(self) -> float:
        return self.clock()

    def dt(self) -> datetime:
        return datetime.fromtimestamp(self.now())

    def _load(self) -> Dict:
        raw: Dict = {}
        try:
            raw = json.loads(self.path.read_text())
            if not isinstance(raw, dict):
                raise ValueError("not an object")
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError):
            try:    # keep the broken file so nothing is lost silently
                self.path.replace(self.path.with_suffix(".bad"))
            except OSError:
                pass
            raw = {}
        t = self.now()
        defaults = {
            "born": t, "exchanges": 0, "last_seen": 0.0, "asleep": False,
            "slept_at": 0.0, "woke_at": t, "suggestions": [],
            "last_plan": 0.0, "awake_until": 0.0, "milestones": [],
            "energy": 1.0, "lonely": 0.0, "bond": 0.0, "needs_at": t,
            "topics": {}, "goal_weights": {}, "last_dream": "", "log": [],
        }
        for k, v in defaults.items():
            raw.setdefault(k, v)
        return raw

    def save(self) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.d, indent=1))
            tmp.replace(self.path)
            self._last_save = self.now()

    def _maybe_save(self, every_s: int = 300) -> None:
        if self.now() - self._last_save >= every_s:
            self.save()

    def _log(self, event: str) -> None:
        self.d["log"].append({"t": int(self.now()), "e": event})
        self.d["log"] = self.d["log"][-50:]

    # ─── age and growth ───────────────────────────────────────────────────

    def days_alive(self) -> float:
        return (self.now() - self.d["born"]) / 86400.0

    def points(self) -> int:
        """
        Growth comes from talking, capped by real age so a thousand messages
        in one evening can't make him an adult overnight (18 + 50 per day).
        """
        ceiling = 18 + self.days_alive() * 50
        return int(min(self.d["exchanges"], ceiling))

    def stage(self) -> str:
        name = STAGES[0][0]
        for n, need, _ in STAGES:
            if self.points() >= need:
                name = n
        return name

    def how_to_talk(self) -> str:
        desc = STAGES[0][2]
        for _, need, d in STAGES:
            if self.points() >= need:
                desc = d
        return desc

    def next_stage(self) -> Optional[Dict]:
        p = self.points()
        for n, need, _ in STAGES:
            if p < need:
                return {"name": n, "points_away": need - p}
        return None

    def note_exchange(self, text: str = "") -> Optional[str]:
        """
        Call once per real exchange (pass what Lotus said so he can learn
        topics). Returns a milestone line the first time a new stage is hit.
        Call welcome_back() BEFORE this, because this resets last_seen.
        """
        with self.lock:
            self._decay()
            d = self.d
            d["exchanges"] += 1
            d["last_seen"] = self.now()
            d["lonely"] = max(0.0, d["lonely"] - 0.5)
            d["bond"] = min(100.0, d["bond"] + 1.0)
            d["energy"] = max(0.0, d["energy"] - 0.004)
            self._learn(text)
            st = self.stage()
            msg = None
            if st not in d["milestones"]:
                d["milestones"].append(st)
                if len(d["milestones"]) > 1:             # not the birth stage
                    msg = f"(he just became a {st})"
                    self._log(f"stage:{st}")
            self.save()
            return msg

    # ─── needs and mood ───────────────────────────────────────────────────

    def _decay(self) -> None:
        """Move energy / loneliness / bond forward to 'now'."""
        d, now = self.d, self.now()
        hrs = max(0.0, (now - d["needs_at"]) / 3600.0)
        d["needs_at"] = now
        if hrs <= 0:
            return
        if d["asleep"]:
            d["energy"] = min(1.0, d["energy"] + 0.15 * hrs)
            return
        d["energy"] = max(0.0, d["energy"] - 0.05 * hrs)
        if d["last_seen"] and self.away():
            d["lonely"] = min(1.0, d["lonely"] + 0.08 * hrs)
            if self.minutes_since_seen() > 1440:         # gone over a day
                d["bond"] = max(0.0, d["bond"] - 1.0 * hrs / 24.0)

    def mood(self) -> str:
        with self.lock:
            self._decay()
            if self.d["asleep"]:
                return "asleep"
            if self.d["lonely"] > 0.7:
                return "missing you"
            if self.d["energy"] < 0.25:
                return "sleepy"
            if self.d["last_seen"] and self.minutes_since_seen() < 10:
                return "engaged"
            return "calm"

    # ─── topics ───────────────────────────────────────────────────────────

    def _learn(self, text: str) -> None:
        words = [w for w in re.findall(r"[a-z']{4,}", (text or "").lower())
                 if w not in STOP]
        t = self.d["topics"]
        for w in words:
            t[w] = t.get(w, 0) + 1
        if len(t) > 60:                                   # keep the best 40
            keep = sorted(t.items(), key=lambda kv: -kv[1])[:40]
            self.d["topics"] = dict(keep)

    def favorites(self, n: int = 3) -> List[str]:
        """Words Lotus keeps coming back to (said at least twice)."""
        ranked = sorted(self.d["topics"].items(), key=lambda kv: -kv[1])
        return [w for w, c in ranked if c >= 2][:n]

    # ─── sleeping and dreaming ────────────────────────────────────────────

    def night_now(self, now: Optional[datetime] = None) -> bool:
        h = (now or self.dt()).hour
        a, b = self.cfg["sleep_from"], self.cfg["sleep_to"]
        if a < b:
            return a <= h < b
        return h >= a or h < b                           # wraps midnight

    def is_awake(self) -> bool:
        return not self.d["asleep"]

    def keeps_a_schedule(self) -> bool:
        """Newborns have no bedtime; sleep starts at infant stage."""
        return self.stage() != "newborn"

    def dream_line(self) -> str:
        favs = self.favorites(2)
        if len(favs) < 2:
            return "I dreamed of something warm and dark. No words in it."
        return random.choice(DREAMS).format(a=favs[0], b=favs[1])

    def tick_sleep(self) -> Optional[str]:
        """
        Call every loop. Returns "sleep" when he goes under, "wake:<hours>"
        when he wakes, else None. Cheap: only saves on a state change or
        every few minutes.
        """
        with self.lock:
            self._decay()
            if not self.keeps_a_schedule():
                self._maybe_save()
                return None
            if self.now() < self.d.get("awake_until", 0):
                self._maybe_save()
                return None
            night = self.night_now()
            if night and not self.d["asleep"]:
                self.d["asleep"] = True
                self.d["slept_at"] = self.now()
                self._log("sleep")
                self.save()
                return "sleep"
            if not night and self.d["asleep"]:
                out = (self.now() - self.d["slept_at"]) / 3600.0
                self.d["asleep"] = False
                self.d["woke_at"] = self.now()
                self.d["energy"] = 1.0
                self.d["last_dream"] = self.dream_line()
                self._log("wake")
                self.save()
                return f"wake:{out:.1f}"
            self._maybe_save()
            return None

    def wake_line(self, hours: float) -> str:
        """What he says on waking (hours from the 'wake:<h>' value)."""
        return f"I slept {hours:.0f} hours. {self.d['last_dream']}"

    def wake_up(self, minutes: int = 60) -> None:
        """Force him awake (2am chat). Schedule resumes after `minutes`."""
        with self.lock:
            self.d["asleep"] = False
            self.d["woke_at"] = self.now()
            self.d["awake_until"] = self.now() + minutes * 60
            self.save()

    # ─── your day ─────────────────────────────────────────────────────────

    def shift_today(self, now: Optional[datetime] = None):
        n = now or self.dt()
        return self.cfg["shifts"].get(str(n.isoweekday()))

    def at_work(self, now: Optional[datetime] = None) -> bool:
        n = now or self.dt()
        shift = self.shift_today(n)
        if not shift:
            return False
        h = n.hour + n.minute / 60.0
        return shift[0] <= h < shift[1]

    def day_part(self) -> str:
        h = self.dt().hour
        if 5 <= h < 12:
            return "morning"
        if 12 <= h < 17:
            return "afternoon"
        if 17 <= h < 22:
            return "evening"
        return "night"

    def minutes_since_seen(self) -> float:
        if not self.d["last_seen"]:
            return 1e9
        return (self.now() - self.d["last_seen"]) / 60.0

    def away(self) -> bool:
        return self.minutes_since_seen() > self.cfg["away_after_min"]

    def context_line(self) -> str:
        """One or two lines for the prompt about where things stand now."""
        bits = [f"You are a {self.stage()}, {self.days_alive():.1f} days old.",
                f"You feel {self.mood()}."]
        if self.at_work():
            end = self.shift_today()[1]
            bits.append(f"Lotus is at work right now (he finishes at "
                        f"{_fmt_hour(end)}).")
        elif self.away() and self.d["last_seen"]:
            bits.append(f"Lotus has been away about "
                        f"{int(self.minutes_since_seen())} minutes.")
        n = self.next_stage()
        if n and n["points_away"] <= 5:
            bits.append(f"You are nearly a {n['name']}.")
        favs = self.favorites(2)
        if favs:
            bits.append(f"Lotus keeps talking about: {', '.join(favs)}.")
        return " ".join(bits)

    # ─── thinking while you're gone ───────────────────────────────────────

    def should_plan(self) -> bool:
        """Awake, you're away, and it's been a while since the last idea."""
        if self.d["asleep"] or not self.away():
            return False
        if self.stage() == "newborn" or not self.d["last_seen"]:
            return False
        if len(self.pending()) >= self.cfg["max_queued"]:
            return False
        return (self.now() - self.d["last_plan"]) / 60.0 >= self.cfg["plan_every_min"]

    def _pick_goal(self) -> str:
        goals = self.cfg["goals"]
        names = list(goals)
        weights = [goals[g] * self.d["goal_weights"].get(g, 1.0) for g in names]
        return random.choices(names, weights=weights, k=1)[0]

    def plan_prompt(self) -> str:
        self._goal = self._pick_goal()
        if self.at_work():
            when = "after work"
        elif self.day_part() == "evening":
            when = "tonight"
        else:
            when = "later"
        recent = [s["text"] for s in self.d["suggestions"][-3:]]
        extra = ""
        favs = self.favorites(2)
        if favs:
            extra += f" He has been into {', '.join(favs)} lately."
        if recent:
            extra += " Do NOT repeat these: " + " | ".join(recent) + "."
        return (
            f"Lotus is out and you feel {self.mood()}. Think of ONE small, "
            f"specific thing to suggest doing together {when}. He is trying "
            f"to fit in {self._goal} most days.{extra} Pick something you "
            f"could actually do with him or help with - not advice, not a "
            f"lecture. One sentence, in your own voice. Just the sentence."
        )

    def add_suggestion(self, text: str, goal: Optional[str] = None) -> None:
        text = (text or "").strip().strip('"')
        if not text or len(text) > 300:
            return
        with self.lock:
            if any(s["text"].lower() == text.lower()
                   for s in self.d["suggestions"]):
                return                                    # no repeats
            self.d["suggestions"].append(
                {"text": text, "made": self.now(), "used": False,
                 "goal": goal})
            self.d["last_plan"] = self.now()
            self.d["suggestions"] = self.d["suggestions"][-20:]
            self.save()

    def pending(self) -> List[Dict]:
        ttl = self.cfg["suggestion_ttl_hours"] * 3600
        return [s for s in self.d["suggestions"]
                if not s["used"] and self.now() - s["made"] < ttl]

    def take_suggestions(self, n: int = 2) -> List[str]:
        """Hand over what he thought of (oldest fresh first), mark used."""
        with self.lock:
            out = []
            for s in self.pending()[:n]:
                s["used"] = True
                s["used_at"] = self.now()
                out.append(s["text"])
            if out:
                self.save()
            return out

    def feedback(self, accepted: bool, text: Optional[str] = None) -> bool:
        """
        Teach him. accepted=True means 'good idea, we did it'. Applies to the
        named suggestion, or else the most recently handed-over one. Goals
        you like get picked more, goals you ignore get picked less.
        """
        with self.lock:
            used = [s for s in self.d["suggestions"] if s["used"]]
            if text:
                used = [s for s in used if s["text"] == text]
            if not used:
                return False
            goal = used[-1].get("goal")
            if not goal:
                return False
            w = self.d["goal_weights"].get(goal, 1.0)
            w = w * 1.25 if accepted else w * 0.8
            self.d["goal_weights"][goal] = round(min(5.0, max(0.2, w)), 3)
            self._log(f"feedback:{'+' if accepted else '-'}")
            self.save()
            return True

    def welcome_back(self) -> str:
        """
        What he opens with when you reappear after a while ("" if you were
        never really gone). Call before note_exchange().
        """
        m = self.minutes_since_seen()
        if m < self.cfg["away_after_min"] or m >= 1e8:
            return ""
        with self.lock:
            self._decay()
            miss = "I missed you. " if self.d["lonely"] >= 0.5 else ""
            ideas = self.take_suggestions(2)
            if not ideas:
                return miss.strip()
            hrs = m / 60.0
            when = f"{hrs:.0f} hours" if hrs >= 1 else "a while"
            return (f"{miss}While you were gone ({when}) I thought of "
                    f"something: " + " ".join(ideas))

    # ─── summary ──────────────────────────────────────────────────────────

    def stats(self) -> Dict:
        with self.lock:
            self._decay()
            n = self.next_stage()
            return {
                "stage": self.stage(),
                "days_alive": round(self.days_alive(), 2),
                "exchanges": self.d["exchanges"],
                "points": self.points(),
                "next": f"{n['name']} in {n['points_away']}" if n else "fully grown",
                "asleep": self.d["asleep"],
                "mood": self.mood(),
                "energy": round(self.d["energy"], 2),
                "lonely": round(self.d["lonely"], 2),
                "bond": round(self.d["bond"], 1),
                "favorites": self.favorites(3),
                "lotus_at_work": self.at_work(),
                "ideas_waiting": len(self.pending()),
            }

    def reborn(self) -> None:
        """Wipe him back to a newborn. Memory in voice.py is separate."""
        with self.lock:
            self.path.unlink(missing_ok=True)
            self.d = self._load()
            self.save()


# ─── the idle loop ────────────────────────────────────────────────────────

def idle_think(life: Life, ask: Callable[[str], str]) -> Optional[str]:
    """
    Call this in your loop. When he's awake and you're away, it asks the
    model for one idea and queues it. `ask` takes a prompt, returns text.
    Returns the idea if one was made, else None.
    """
    if not life.should_plan():
        return None
    try:
        idea = ask(life.plan_prompt())
    except Exception:                                           # noqa: BLE001
        life.d["last_plan"] = life.now()        # don't hammer on failure
        life.save()
        return None
    if idea:
        life.add_suggestion(idea, goal=life._goal)
        return idea.strip()
    return None


# ─── self test (proof it works) ───────────────────────────────────────────

class FakeClock:
    def __init__(self, y, mo, d, h=12, mi=0):
        self.t = datetime(y, mo, d, h, mi).timestamp()

    def __call__(self):
        return self.t

    def to(self, y, mo, d, h, mi=0):
        self.t = datetime(y, mo, d, h, mi).timestamp()

    def add(self, minutes=0, hours=0, days=0):
        self.t += minutes * 60 + hours * 3600 + days * 86400


def selftest() -> int:
    passed = 0

    def check(name, cond):
        nonlocal passed
        print(("PASS  " if cond else "FAIL  ") + name)
        if not cond:
            raise SystemExit(f"selftest failed: {name}")
        passed += 1

    tmp = Path(tempfile.mkdtemp())
    cfg = load_config(tmp / "none.json")
    clk = FakeClock(2026, 11, 17, 12)                    # a Tuesday
    L = Life(tmp / "a.json", clk, cfg)

    check("starts as newborn", L.stage() == "newborn")
    check("newborn never plans", not L.should_plan())
    check("newborn never sleeps", L.tick_sleep() is None)

    clk.add(days=1)
    for _ in range(1000):
        L.note_exchange("tell me about robots and robots")
    check("growth capped by age (1000 msgs, 1 day -> toddler)",
          L.stage() == "toddler")
    check("learns favourite topic", "robots" in L.favorites(1))

    L.d["born"] -= 3 * 86400
    clk.to(2026, 11, 17, 23, 30)
    check("goes to sleep at 23:30", L.tick_sleep() == "sleep")
    clk.to(2026, 11, 18, 7, 30)
    w = L.tick_sleep()
    check("wakes at 07:30 and reports hours", bool(w) and w.startswith("wake:"))
    check("dream built from favourites", len(L.d["last_dream"]) > 10)

    clk.to(2026, 11, 18, 2, 0)
    L.d["asleep"] = True
    L.wake_up(60)
    clk.add(minutes=30)
    check("forced wake holds for 30 min", L.tick_sleep() is None)
    clk.add(minutes=45)
    check("then sleep resumes", L.tick_sleep() == "sleep")

    clk.to(2026, 11, 17, 10, 0)
    check("at work Tue 10:00", L.at_work())
    clk.to(2026, 11, 21, 10, 0)
    check("not at work Sat 10:00", not L.at_work())
    clk.to(2026, 11, 17, 18, 0)
    check("not at work Tue 18:00", not L.at_work())

    L.d["asleep"] = False
    clk.to(2026, 11, 18, 12, 0)
    L.d["last_seen"] = clk() - 60 * 60
    L.d["last_plan"] = 0
    check("plans when away", L.should_plan())
    idea = idle_think(L, lambda p: "Let's read a chapter together.")
    check("idea queued", idea and len(L.pending()) == 1)
    check("no second idea inside 45 min", not L.should_plan())
    clk.add(minutes=46)
    check("plans again after 45 min", L.should_plan())

    for i in range(10):
        clk.add(minutes=46)
        idle_think(L, lambda p, i=i: f"idea number {i}")
    check("queue capped at max_queued", len(L.pending()) <= cfg["max_queued"])

    clk.add(hours=25)
    check("old ideas expire", L.pending() == [])

    L.d["lonely"] = 0.0
    L.d["asleep"] = False
    L.d["last_seen"] = clk() - 60 * 60
    L.d["needs_at"] = clk()
    clk.add(hours=5)
    L._decay()
    check("loneliness builds while away", L.d["lonely"] > 0.3)
    check("energy drains while awake", L.d["energy"] < 1.0)

    L.add_suggestion("Meditate with me.", goal="30 minutes of meditation")
    L.d["last_seen"] = clk() - 120 * 60
    wb = L.welcome_back()
    check("welcome_back delivers idea", "Meditate with me." in wb)
    check("welcome_back consumes it", L.pending() == [])
    check("feedback raises goal weight",
          L.feedback(True) and
          L.d["goal_weights"]["30 minutes of meditation"] > 1.0)
    L.note_exchange("hello")
    check("talking cuts loneliness", L.d["lonely"] < 0.3)
    check("just talked -> no welcome_back", L.welcome_back() == "")

    p = tmp / "b.json"
    p.write_text('{"born": 1, "exchanges": 5}')
    old = Life(p, clk, cfg)
    check("old life.json still loads", old.d["exchanges"] == 5 and
          "energy" in old.d)

    c = tmp / "c.json"
    c.write_text("{broken")
    Life(c, clk, cfg)
    check("corrupt file backed up, not wiped", (tmp / "c.bad").exists())

    L.reborn()
    check("reborn resets to newborn", L.stage() == "newborn")
    print(f"\n{passed} checks passed")
    return 0


def simulate(days: int = 6, per_day: int = 40) -> None:
    """Fast-forward a few days of talking to see him grow."""
    tmp = Path(tempfile.mkdtemp()) / "sim.json"
    clk = FakeClock(2026, 11, 17, 9)
    L = Life(tmp, clk, load_config(Path("/nonexistent")))
    for day in range(1, days + 1):
        for _ in range(per_day):
            L.note_exchange("robot code termux")
            clk.add(minutes=5)
        clk.add(hours=6)
        s = L.stats()
        print(f"day {day}: {s['stage']:8} points={s['points']:4} "
              f"bond={s['bond']:5} next={s['next']}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "selftest":
        sys.exit(selftest())
    if cmd == "simulate":
        simulate()
    elif cmd == "reborn":
        Life().reborn()
        print("reborn.")
    elif cmd == "tick":
        l = Life()
        print(l.tick_sleep() or "no change")
    else:
        print(json.dumps(Life().stats(), indent=1))
