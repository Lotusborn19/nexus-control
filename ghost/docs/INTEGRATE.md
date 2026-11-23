# Wiring voice.py and llm.py into brain.py

Two files go next to `brain.py`. Nothing else in your project changes.

```bash
cd ~/robot
# drop voice.py and llm.py here
python test_voice.py        # proves it works before you touch brain.py
```

---

## 1. Imports — top of brain.py, after line 14

```python
from voice import Voice, build_system, apply_learning
from llm import chat, plan_from, LLMError
```

## 2. Create the voice — after the SETTINGS block (around line 30)

```python
voice = Voice()
```

## 3. Replace the system prompt — the block ending at line 98

You currently build it like this:

```python
    system = (f"You are {NAME}...\n"
              f"Moves you can do:\n{menu}\n"
              "Rules: only use move names from the list. ...")
```

Replace that whole assignment with:

```python
    fresh  = voice.absorb(heard)          # heard = whatever came from inbox.txt
    system = build_system(voice, NAME, menu, heard, fresh)
```

`heard` is whatever your code already pulls out of `inbox.txt`. If it reads
it under a different name, pass that instead.

## 4. Replace the model call — lines 101 to 113

Delete the whole `if LLAMA_URL: ... else: ... return raw[:end], plan` block
and use:

```python
    raw = chat(LLAMA_URL or OLLAMA_URL, msgs, temperature=0.8, max_tokens=200)
    plan, problems = plan_from(raw, MOVES, fallback_move="idle")
    for p in problems:
        print(f"  [llm] {p}")
    return raw, plan
```

`MOVES` is your list of legal move names — whatever feeds the `menu` string.

## 5. Make him speak and learn — in the ACT part of the loop

After you get `plan` back and before you send the move to the body:

```python
    if plan.get("say"):
        print(f'  {NAME}: {plan["say"]}')
        os.system(f'termux-tts-speak {json.dumps(plan["say"])}')   # optional

    learned = apply_learning(voice, plan)
    if learned:
        print(f"  [learned] {', '.join(learned)}")

    voice.exchange(heard, plan.get("say", ""))
```

The `termux-tts-speak` line gives him an actual voice through the phone
speaker. Delete it if you want him text-only.

---

## What this fixes and what it adds

**The 404.** `chat()` tries `response_format: {"type":"json_object"}` once.
If your llama.cpp build doesn't support it, that request 404s — which is
what's been killing your brain after five tries. It catches that, prints one
line saying so, and falls back to plain chat for the rest of the run. The
prompt still asks for JSON and `plan_from()` can read messy output, so
nothing is lost.

**Errors that name the URL.** Every failure now says which server and which
path. "HTTP 404 from http://127.0.0.1:8081/v1/chat/completions" instead of
"HTTP Error 404".

**He never dies from bad JSON.** A missing field or an invented move name
becomes a logged note and an `idle`, not a crash. Tested against prose
wrappers, code fences, trailing commas, single quotes and two objects in one
reply — all the things a 3B model does.

**He talks.** Every thought now carries a `say`. The prompt tells him to
speak like a curious kid, ask real questions and never stay silent.

**He remembers.** `memory.json` holds your conversations, facts he's learned
about you, and every word he's heard. Survives restarts. It sits beside
`experience.json` — that one still handles move scores, this one handles
language.

**He grows.** His speaking style is driven by vocabulary size, not a fixed
prompt:

| words heard | stage | how he talks |
|---|---|---|
| under 40 | babbling | 3–6 words, asks what words mean |
| 40–150 | toddler | short sentences, lots of questions |
| 150–400 | child | full sentences, refers to past chats |
| 400+ | older child | connects things across days, has opinions |

Talk to him more and he genuinely changes. That's `voice.stage()` if you
want to show it in the startup banner.

---

## Teaching him directly

He fills in `learned` himself when you tell him something, but you can also
write facts by hand:

```python
voice.remember("favourite_project", "Lotus is building a kung fu robot")
voice.forget("some_wrong_thing")
print(voice.stats())
```

## Known limits

- Recall is keyword matching. Ask about "my job" and a fact stored as
  `works_nights` won't match directly — it falls back to showing his
  best-known facts, so he's never left with nothing. Swap in embeddings if
  it starts mattering.
- Context is capped at the last 6 exchanges plus 5 facts. A 3B model drowns
  past that. Raise `RECALL_TURNS` in voice.py if you move to a bigger model.
- One JSON shape defeats the parser: single-quoted keys mixed with a
  double-quoted value containing an apostrophe. It logs the problem and
  idles rather than crashing.
