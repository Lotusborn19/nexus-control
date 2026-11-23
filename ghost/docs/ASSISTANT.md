# Giving him hands

`hands.py` is the tool registry — same shape as GHOST's, deliberately, so the
two projects merge cleanly later. `escalate.py` is the bridge to a bigger
model when the 3B is out of its depth.

Goes in `~/robot` beside `voice.py` and `llm.py`.

## Permission tiers

| tier | behaviour | tools |
|---|---|---|
| `SEE` | runs immediately | time, battery, notifications, read sms, location, clipboard |
| `DO` | runs, logged, undoable | alarm, timer, speak, notify, open app, web search, clipboard, vibrate, ask_claude |
| `ASK` | **parked until you say yes** | send sms, call, delete file |

`ASK` actions never execute inline. They queue with an id, the robot is told
it's waiting, and it tells you out loud. You clear them yourself:

```python
guard.queue()            # what's waiting
guard.confirm("a3f9c2")  # do it
guard.deny("a3f9c2")     # don't
```

Stale approvals expire after 15 minutes (`guard.sweep()`).

## Hard refusals

Above the tiers there's a block list that nothing can talk its way past.
Banking, payment, crypto and health apps are refused outright — not queued
for approval, because there's no version of a 3B opening your bank that you
want to approve at 2am.

The check runs in `Guard.execute()` before the tier and before dry-run, so a
blocked action reads as blocked in every mode. Every attempt is written to
the audit log.

Edit `BLOCKED_APPS` in hands.py to add your own. Matching is substring, so
`"bank"` catches anything with it in the package name.

Add your own rules — they apply to every tool, not just `open_app`:

```python
from hands import forbid

@forbid
def no_night_texts(tool, args):
    import time
    if tool == "send_sms" and time.localtime().tm_hour in (0,1,2,3,4,5):
        return "refused: no texts between midnight and 6am"
    return None
```

## Only eight tools reach the 3B

`llama-3.2-3b` picks well from about eight options. Past that it starts
choosing plausible-looking wrong tools. `SMALL_BRAIN_TOOLS` is the short
list it sees; everything else stays reachable through `ask_claude()`, which
runs on a model big enough to choose properly.

That's the real architecture here: the small model is a router and a
companion, the big model is the specialist it calls.

## Wiring into brain.py

On top of the voice.py changes in INTEGRATE.md:

```python
import hands
from hands import Guard, tools_prompt, run_plan
import escalate

guard = Guard()                       # Guard(dry_run=True) to watch first
escalate.attach_memory(voice)         # big brain sees what he knows about you
TOOLS = hands.SMALL_BRAIN_TOOLS + ["ask_claude"]
```

Prompt — add the tool menu:

```python
    system = build_system(voice, NAME, menu, heard, fresh, tools_prompt(TOOLS))
```

After you get the plan back:

```python
    note, pending = run_plan(guard, plan)
    if note:
        print(f"  {note}")
        if pending:
            voice_line = f"I need you to okay that first."
            plan["say"] = (plan.get("say","") + " " + voice_line).strip()
```

`run_plan` never raises. An invented tool name, a missing argument, `"7"`
where an int was wanted — all handled and logged.

## The big brain

```bash
export GEMINI_API_KEY=...      # free, aistudio.google.com
# or
export ANTHROPIC_API_KEY=...   # paid, console.anthropic.com
```

With neither set, `ask_claude()` returns "no big brain configured" and
everything else keeps working offline. That's the point — the cloud is an
upgrade, never a dependency.

Capped at 60 calls a day (`ESCALATE_CAP`) so a confused robot in a loop
can't burn your quota overnight. Answers get written into his memory, so
asking the same thing twice costs one call, not two.

What goes out: the question, plus the relevant slice of what he knows about
you. On the Gemini free tier that's training data for Google. Worth knowing
before you let him escalate questions about your life.

## Start in dry-run

```python
guard = Guard(dry_run=True)
```

Nothing executes, everything logs. Run it a day, then read the audit:

```python
from hands import audit
for ts, tool, tier, outcome, result in audit(40):
    print(outcome, tool, result[:60])
```

The gap between what you expected and what he reached for is the whole
reason the tiers exist.
