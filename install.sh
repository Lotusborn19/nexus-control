#!/data/data/com.termux/files/usr/bin/bash
# CTRLZERO NEXUS installer for Termux. Safe to run again: it updates instead of duplicating.
#   curl -fsSL https://raw.githubusercontent.com/Lotusborn19/nexus-grid/main/install.sh | bash
set -e
APP="$HOME/nexus-grid"
echo "== CTRLZERO NEXUS // install =="
echo "[1/4] Termux packages (python, git, termux-api)"
pkg update -y >/dev/null && pkg install -y python git termux-api >/dev/null
echo "[2/4] Getting the code"
if [ -d "$APP/.git" ]; then git -C "$APP" pull --ff-only
elif [ -f "$APP/ghost/ghost.py" ]; then echo "  using the copy already in $APP (from the zip)"
else git clone --depth 1 https://github.com/Lotusborn19/nexus-grid "$APP"; fi
echo "[3/4] Installing the 'nexus' command"
install -m 755 "$APP/termux/nexus" "$PREFIX/bin/nexus"
echo "[4/4] Auto-start on boot"
mkdir -p "$HOME/.termux/boot"
install -m 755 "$APP/termux/boot-nexus.sh" "$HOME/.termux/boot/start-nexus"
echo ""
echo "Done. Start it now with:   nexus open"
echo "Auto-start also needs the Termux:Boot app from F-Droid, opened once."
