# NEXUS CONTROL

**One console for your Android phone: an AI agent that knows you, real device control, a crypto bot, a Shopify agent and a lab to learn in.** (Formerly NEXUS // GRID.)

Free, open source, no ads, no accounts, no tracking. One HTML page that runs in any browser, installs to your home screen, and works offline. Nothing in it is simulated to look busy: if a screen is empty, it is because nobody has used it yet.

**Try it:** https://lotusborn19.github.io/nexus-control/

<p align="center"><img src="docs/home.jpg" width="250" alt="Home screen with the start-here steps"> <img src="docs/sandbox.jpg" width="250" alt="Sandbox practice shell running a mission"> <img src="docs/algo-lab.jpg" width="250" alt="Algo Lab sorting visualizer"></p>

> This is an early build looking for honest feedback. Open an issue and tell me what is confusing, broken, or pointless.

## What is in it

| | What it does |
|---|---|
| **Academy** | 16 short courses: Termux, Linux, Python, web security basics, computer science, electronics, robotics. |
| **Sandbox** | A practice shell with missions and flags, plus a four-stage story operation. It is a training jail: it never touches a real system. |
| **Algo Lab** | Six sorting algorithms running step by step, with compare counts, Big-O and code. |
| **Glass Brain** | A real neural network you can watch learn: every neuron, weight and calculation on screen, plus its own source. |
| **GHOST** | Your AI agent. Chat, switch its brain, approve its actions, edit what it remembers. |
| **Radar** | Scans new pump.fun launches and scores holder risk from live chain data. Read-only. |
| **Object Cam** | Real-time object detection with your camera, running on the phone. |
| **BYTE** | A small robot pet that walks around the screen; can use GHOST as its brain. |
| **G1 Deck** | Your Termux terminal on Even G1 glasses. |
| **NYX** | Crypto day-trading bot for Coinbase. Paper money by default; the strategy opens trades, AI can only veto. Live view of equity, position and log. |
| **Commerce** | Autonomous Shopify operations agent with caps, approvals and a kill switch. Demo store built in. |
| **Library** | Guides, robot-arm manuals, the Cyber/CS/Robotics roadmap and two master prompts. |
| **Pair** | Connects the console to your phone with one command: `nexus open`. |
| **Arcade** | Five small drills: trivia, a logic breach game, timing, memory, and binary. |
| **Shell, Control, System, Automation** | A real shell, device controls, process and file views, and scheduled jobs on **your own phone**, through the Termux bridge below. |
| **ORACLE** | A companion that runs on **your own** local model (Ollama). With no model connected it says so. It can open apps, switch themes, and drive a hobby robot. |
| **Blueprints** | Build guides from breadboard to a servo robot. |
| **Community** | Feed, crews, ideas board. These are local-only until a shared backend exists, and the app tells you that. |

## Install on your phone (Termux)

```sh
curl -fsSL https://raw.githubusercontent.com/Lotusborn19/nexus-control/main/install.sh | bash
nexus open
```

That installs the `nexus` command and turns on auto-start (needs the **Termux:Boot** app from F-Droid, opened once). See **[START-GUIDE.md](START-GUIDE.md)** for starting it again after you turn it off.

## GHOST: the AI agent

`ghost/` is a Python server (standard library only) that runs in Termux on `127.0.0.1:8790`.

- **Switchable brain:** Gemini, Claude, OpenAI, OpenRouter, Ollama or any OpenAI-style server. Change it in the GHOST app.
- **Memory:** remembers what you tell it (`~/.ghost/memory.json`). Say "remember that…" or "forget…", or manage it in the app.
- **Tools with permission tiers:** looking things up runs immediately; alarms and timers run and are logged; texts, calls and deletes **wait for your OK**. Banking, payment, crypto and health apps are refused outright.
- **Life:** sleeps at night, knows your shifts, thinks of ideas while you're out, sends one check-in notification a day.
- **Games** with the rules in code: tic-tac-toe, connect 4, nim, 20 questions, chess (`pip install chess`).
- **See its thinking:** every reply has a trace (what it recalled, what it sent, which tool ran). Glass Brain's GHOST tab shows them all.
- `python ghost/ghost.py selftest` runs 23 checks offline with no API key.

## Tests

```sh
python ghost/ghost.py selftest     # GHOST, 23 checks
python ghost/life.py selftest      # life, 29 checks
python tests/test_agents.py        # NYX + Commerce, 26 checks (no keys, no money)
```

## Install it as an app

**Easiest (any phone):** open the link above in Chrome, then menu **⋮ → Add to Home screen** (or **Install app**). It then opens full screen and works offline.

**Android APK:** download `NEXUS-GRID-v7.1.apk` from [Releases](https://github.com/Lotusborn19/nexus-control/releases/latest). It is a debug build signed with a throwaway key, so Android will ask you to allow installing it.

## Real device control: the Termux bridge

The Device apps do nothing until you run the bridge on your own phone.

1. Install **Termux** and **Termux:API** from [F-Droid](https://f-droid.org) (not the Play Store version).
2. In Termux:
   ```sh
   pkg update && pkg upgrade -y
   pkg install python termux-api -y
   curl -O https://raw.githubusercontent.com/Lotusborn19/nexus-control/main/bridge/nexus-bridge.py
   python nexus-bridge.py
   ```
3. It prints a **token**. In NEXUS open **Bridge**, paste the token, and run the connection test.

The bridge listens on `127.0.0.1` only and every request needs your token. The Shell app can run any command as your Termux user; set `ALLOW_SHELL = False` in the file to turn that off. Read the file before you run it. It is under 200 lines.

## Local AI and robot (optional)

- **ORACLE on your own model:** run [Ollama](https://ollama.com) on the phone or another machine, then set its URL in ORACLE → setup.
- **Robot:** `robot/robot-server.py` (Raspberry Pi + PCA9685) and `robot/robot-esp32.py` (MicroPython) accept the actions ORACLE sends. Both run in mock mode with no hardware attached.
- From the hosted `https://` page, browsers only allow plain-`http` connections to the phone itself (`127.0.0.1`). To reach a robot or model elsewhere on your Wi-Fi, use the Android APK.

## Ground rules

Use the device tools on **your own** phone and **your own** network. The Sandbox is the place to practice; nothing here is built to target systems you do not own.

## Privacy

Everything you do is stored in your browser's local storage on your device. There is no server, no analytics and no account. **Config → export my data** shows all of it.

## Build from source

The app is assembled from the part files in `src/`:

```sh
node src/build.js     # rewrites index.html
```

After changing the page, bump `VERSION` in `sw.js` so installed copies update.

## Feedback

Inside the app, open **Feedback** (in the You group); it goes straight to me. Or open an issue with the **Feedback** template. The most useful thing you can tell me is which part you would actually come back for.

## License

MIT. See `LICENSE`.
