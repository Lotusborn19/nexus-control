# Wiring — ClawDeck

Read this before the first power-up. Ten metal-gear servos is a lot of current;
most "my ESP32 keeps rebooting" problems are power problems.

## Power

| Rail | Source | Notes |
|---|---|---|
| ESP32 | USB or a separate 5 V feed | Keep it independent of the servo rail |
| PCA9685 logic (VCC) | ESP32 3V3 | Signal side only, a few mA |
| Servos (V+ terminal) | **Dedicated 5–6 V regulated supply** | Size for stall, not idle |

**Current budget.** A hobby metal-gear servo (MG996R class) idles near 10 mA, moves
at 0.5–1 A and stalls near 2.5 A. Ten of them can momentarily ask for far more than
any USB port can give. A 5 V 10 A supply or a 6 V battery pack through a buck
converter rated 10 A+ is the realistic choice. Undersizing the supply is what causes
brownout reboots, twitching, and servos that hum but do not hold.

**Never** power servos from the ESP32 USB port or its 5 V pin. The regulator on a
DevKit board is good for a few hundred milliamps, not amps.

Add a **1000 µF electrolytic** across V+ and GND right at the PCA9685 terminals to
absorb the current spikes at the start of each move.

## Common ground — non-negotiable

```
Servo supply GND ── PCA9685 GND ── ESP32 GND
```

PWM is a voltage referenced to ground. Two separate supplies with no shared ground
means the servos are reading a signal against a reference that does not exist, and
they will behave erratically or not at all.

## Signal wiring

| ESP32 | PCA9685 |
|---|---|
| GPIO21 | SDA |
| GPIO22 | SCL |
| 3V3 | VCC |
| GND | GND |

(Change `I2C_SDA_PIN` / `I2C_SCL_PIN` in `config.h` if you use other pins.)

## Servo channel map

Matches `SERVO_CHANNEL[]` in `firmware/src/config.h`.

| Arm | Joint | PCA9685 channel | App index |
|---|---|---|---|
| Left | Base rotation | 0 | 0 |
| Left | Shoulder | 1 | 1 |
| Left | Elbow | 2 | 2 |
| Left | Wrist | 3 | 3 |
| Left | Claw | 4 | 4 |
| Right | Base rotation | 8 | 5 |
| Right | Shoulder | 9 | 6 |
| Right | Elbow | 10 | 7 |
| Right | Wrist | 11 | 8 |
| Right | Claw | 12 | 9 |

The gap between 4 and 8 is only there to keep the two looms physically separated on
the board. Change the array if you prefer 0–9.

Servo plug orientation on the PCA9685 header: brown/black = GND (bottom row),
red = V+, orange/yellow = signal (top row). Getting this backwards is the other
classic first-build mistake.

## Emergency stop

Fit a **physical** stop. Software E-stop is fast and useful, but it depends on the
software still working.

```
Servo supply (+) ──▶ [ latching E-stop switch or NC relay ] ──▶ PCA9685 V+
```

Cut **only the servo rail**. Leave the ESP32 powered so it stays on Wi-Fi, keeps
serving state, and the app shows you what happened instead of just going dark.

Use a switch or relay rated above your supply's full current — a 10 A DC-rated
latching mushroom switch is the usual part.

Optionally wire a second, normally-closed contact from `ESTOP_PIN` to GND and set
`ESTOP_PIN` in `config.h`. Then hitting the physical stop also latches the software
E-stop, so the app shows the state and the arms will not lurch when power returns.

## Power-up and power-down order

1. ESP32 on → let it join Wi-Fi (status LED / serial monitor).
2. Servo rail on.
3. Connect the app, then move.

Down: release or E-stop first, support the arms, then cut the servo rail, then the
ESP32. Servos boot released by default (`CENTER_ON_BOOT 0`), so nothing snaps to
centre when you switch on.

## Mechanical checks before the first move

- Move every joint by hand through its full range with power off. Note where it
  binds; those angles become your min/max limits.
- Check the horn is on the right spline position — half the "my servo only goes one
  way" reports are a horn fitted 90° out.
- Leave the claw slightly open at rest. A claw that boots closed against an object
  stalls, and a stalled servo is the one that gets hot and dies.
