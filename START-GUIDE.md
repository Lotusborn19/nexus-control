# CTRLZERO NEXUS: start guide

## If your phone just turned on

Nothing to do. **Termux:Boot starts everything about 15 seconds after the phone boots.**
To check it worked, open Termux and type:

```
nexus status
```

Green dots mean it is running. Then open the app: **http://localhost:8080** in Chrome (or your home-screen icon).

## If you stopped it and want it back

Open Termux and type:

```
nexus start
```

Wait for three green lines (`bridge started`, `ghost started`, `web started`). Then open the app.

## If something looks wrong

| You see | Type this |
|---|---|
| A red line saying something failed | `nexus logs` (the last lines say why) |
| The app says GHOST or Bridge is offline | `nexus restart` |
| The app asks for a token | `nexus token`, then paste the right one (Bridge or GHOST) |
| It never starts after a reboot | open the **Termux:Boot** app once, and set Termux's battery use to *Unrestricted* |
| You want the newest version | `nexus update`, then `nexus restart` |

## Turning it off

```
nexus stop
```

This also lets the phone sleep normally again. It still starts by itself on the next reboot. To stop that: `nexus boot-off` (turn back on: `nexus boot-on`).

## What runs, and where

| Part | Address | What it does |
|---|---|---|
| App | http://localhost:8080 | the CTRLZERO NEXUS interface |
| Bridge | 127.0.0.1:8787 | real phone control (torch, battery, shell) for the Device apps |
| GHOST | 127.0.0.1:8790 | your AI agent: brain, memory, tools, approvals |
| G1 deck | 127.0.0.1:8788 | only after `nexus g1`: terminal on your Even G1 glasses |

Everything listens on your phone only (127.0.0.1) and needs your token. Your data lives in `~/.ghost` and `~/.nexus`. Updates never touch it.
