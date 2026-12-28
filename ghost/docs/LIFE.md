# He's born, he grows, he sleeps, he misses you

Three more files for `~/robot`: `life.py`, `games.py`, and additions to
`hands.py`.

## Born a newborn

He starts with almost no words — "oh." "you?" — and grows from **talking to
you**, not from the clock. Ignore him and he stays a newborn. Spam him a
thousand messages in one night and he's still only as grown as a day allows.

| stage | roughly | how he talks |
|---|---|---|
| newborn | first session | 1–3 words, fragments, everything is the first time |
| infant | day 1 | one short sentence, names things, "what that?" |
| toddler | day 1–2 | 5–12 words, endless questions, repeats your words |
| child | day 3 | full sentences, brings up what you told him before |
| kid | day 6+ | connects things across days, has opinions, pushes back |

About a week to fully grown with regular conversation. He announces it
himself when he crosses a stage.

```python
life.stats()      # stage, days alive, what's next
life.reborn()     # back to a newborn (memory.json is separate)
```

## Sleeps 8 hours

23:00 to 07:00 by default — awake before you leave on work days. Change with
`SLEEP_FROM` / `SLEEP_TO`.

Asleep he costs nothing: no model calls, no battery. In your loop:

```python
change = life.tick_sleep()
if change == "sleep":
    print("he's gone to sleep")
    continue                     # skip the whole think cycle
if change and change.startswith("wake:"):
    hours = change.split(":")[1]
    print(f"he's awake after {hours}h")
```

`life.wake_up()` forces him up when you want to talk at 2am.

## Thinks about you while you're at work

He knows your shifts. Put them in `~/.ghost/life_config.json` on your device, for
example `{"shifts": {"1": [9, 17], "2": [9, 17]}}` for Monday and Tuesday, 9 to 5
(1 is Monday, 7 is Sunday). When he's awake and you've
been gone over 25 minutes, every 45 minutes or so he thinks of **one small
specific thing** to suggest for later, grounded in what you're actually
trying to fit in: the 1.5h study, the sorting and listing, the 30 minutes of
meditation.

```python
idea = idle_think(life, lambda p: chat(LLAMA_URL, [{"role":"user","content":p}]))
```

He won't repeat himself, caps at 6 queued, and won't plan at all as a
newborn — he has no words yet, and he can't miss someone he hasn't met.

When you come back:

```python
hello = life.welcome_back()
if hello:
    print(hello)
    speak(hello)
```

> While you were gone (8 hours) I thought of something: Want to do your
> meditation with me counting you down? I could quiz you while you do your
> study hour.

## Games

Rules live in Python, never in the model. A 3B asked to play chess will move
a bishop like a knight and insist it was legal — so the board, the legal
moves and the win check are all code. He only supplies the talk around it.

| game | notes |
|---|---|
| `tictactoe` | instant. `TicTacToe(hard=True)` makes him actually try |
| `connect4` | takes wins, blocks threats, plays the middle. Real opponent |
| `nim` | he plays this **perfectly** — from 21 sticks you cannot beat him |
| `twenty` | 20 questions, he guesses. The one game that uses the model |
| `chess` | needs `pip install chess` — pure python, no compiler |

```python
from games import Table
table = Table()
table.start("connect4")
table.move("4")
```

Illegal moves come back as a sentence listing what's actually available, so
he can read it out instead of crashing.

Chess is the one piece I couldn't test end to end — PyPI wasn't reachable
from where I built this, so I verified my calls against the python-chess
docs and exercised the logic against a stub matching that API. The move
parsing, the fallback from `e4` to `e2e4`, the illegal-move message and the
minimax all run. If `pip install chess` gives you trouble, try
`pip install python-chess`.

## A voice

`speak(text)` already talks through the phone speaker. `listen()` is new —
`termux-speech-to-text`, a few seconds, returns what you said. A voice loop
is just:

```python
heard = listen()
if heard and heard != "(heard nothing)":
    plan = think(heard)
    speak(plan["say"])
```

Both need the Termux:API app from F-Droid, not just the `termux-api` package.

## Focused toolsets

A 3B picks well from about eight tools. `TOOLSETS` has three short lists —
`companion`, `assistant`, `playing` — so you can narrow him to what he's
doing instead of handing him everything:

```python
tools_prompt(hands.TOOLSETS["playing"])
```

## Wiring order in the loop

```python
life = Life()
voice = Voice()

while True:
    change = life.tick_sleep()
    if change == "sleep": continue
    if not life.is_awake(): time.sleep(60); continue

    idle_think(life, ask)                    # plans while you're out

    heard = read_inbox()
    if heard:
        hello = life.welcome_back()          # "" unless you were gone
        if hello: print(hello)

    system = build_system(voice, NAME, menu, heard, fresh,
                          tools_prompt(TOOLS))
    system += "\n" + life.context_line()     # stage, work, nearly-grown
    system += "\n" + life.how_to_talk()      # newborn vs kid

    ...think, run_plan, speak...

    voice.exchange(heard, plan["say"])
    milestone = life.note_exchange()
    if milestone: print(milestone)
```

`life.how_to_talk()` is the line that makes the growth real — it replaces
the speaking-style section of the prompt, so a newborn genuinely can't form
sentences and a kid genuinely can.
