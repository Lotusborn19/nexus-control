# BYTE — floating screen-pet robot for Android

BYTE floats on top of all your apps, walks, climbs the walls, hangs from the top of the screen, sits, dances and sleeps. Say **"hey robot"** (or tap him) to talk. He can set real alarms and timers in your phone's Clock app.

## Build the app (free, done by GitHub)
1. Push this folder to a GitHub repo.
2. Open the repo's **Actions** tab and wait for **Build BYTE APK** to turn green (about 3–5 min).
3. Open the finished run and download **byte-pet-apk** (a zip with `app-debug.apk` inside).

## Install & set up
1. Unzip and tap `app-debug.apk`. Allow "install unknown apps" for your browser/files app when asked.
2. Open **BYTE**. Allow the microphone and notifications.
3. Tap ⚙ and paste your Anthropic API key (console.anthropic.com). Turn on "Always listen for 'hey robot'". Tap **Save**.
4. Tap ⚙ again, then **Float over apps**. Turn on "Display over other apps" for BYTE, go back, and tap **Float over apps** again.
5. Go to your home screen. BYTE lives there now. Stop him from the notification.

## Commands to try
- "hey robot, set an alarm for 7:30"
- "hey robot, set a 10 minute timer for laundry"
- "hey robot, what alarms do I have?"
- "hey robot, look up the weather"
- "hey robot, dance"

## Good to know
- "Hey robot" uses the phone's built-in speech recognizer in a loop, so some phones play a small beep each time it restarts, and it uses extra battery.
- Alarms BYTE sets live in the Clock app. To delete one, use the Clock app.
- The window around BYTE catches touches, so tap just beside him if you need what's underneath.
- Your API key stays on the phone and is only sent to api.anthropic.com.

`byte-pet.html` in `app/src/main/assets/` is the whole robot (looks, moves, brain). The Java files connect it to Android.
