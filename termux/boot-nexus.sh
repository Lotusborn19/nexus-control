#!/data/data/com.termux/files/usr/bin/sh
# Termux:Boot runs this when the phone finishes starting.
# Installed to ~/.termux/boot/start-nexus by install.sh (turn off: nexus boot-off)
termux-wake-lock
sleep 15        # give Wi-Fi and storage a moment after boot
mkdir -p "$HOME/.nexus/logs"
echo "== boot $(date) ==" >> "$HOME/.nexus/logs/boot.log"
NO_COLOR=1 "$PREFIX/bin/nexus" start >> "$HOME/.nexus/logs/boot.log" 2>&1
