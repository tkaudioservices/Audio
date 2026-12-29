#!/bin/bash
# Drive Backup: installer.  Double-click to install, with both drives connected.
# Created by tk Audio Services.
#
#   install.command                      asks which drive to back up and which drive takes the copy
#   install.command Brown Red            backs up the drive "Brown" into "Brown backup" on "Red"
#   install.command Brown Red "Folder"   ... into a folder of your choice on "Red"
#
# Puts the tool in ~/Library/Application Support/Drive Backup, remembers the two drives by
# their volume UUIDs, and starts a LaunchAgent that backs up whenever both are connected.
# Nothing here needs admin. Re-runnable: running it again for the same source drive replaces
# that pair's settings. Undo with uninstall.command.

set -u

if [ "$(uname)" != "Darwin" ]; then
  echo "Drive Backup is macOS-only."; exit 1
fi

SRC="$(cd "$(dirname "$0")" && pwd)"
SUPPORT="$HOME/Library/Application Support/Drive Backup"
LABEL="com.tkaudioservices.drivebackup"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGS="$HOME/Library/Logs/Drive Backup"
PY="/usr/bin/python3"

say() { printf '%s\n' "$*"; }
hr()  { say "------------------------------------------------------------"; }
pause() { [ -t 0 ] && { printf '\nPress return to close.'; read -r _ || true; }; }

hr
say "  Installing Drive Backup"
hr

if ! xcode-select -p >/dev/null 2>&1; then
  say "Drive Backup runs on the Python in Apple's command line tools, which aren't installed."
  say "Install them with:  xcode-select --install   then run this again."
  pause; exit 1
fi

SOURCE="${1:-}"; DEST="${2:-}"; FOLDER="${3:-}"
if [ -z "$SOURCE" ] || [ -z "$DEST" ]; then
  say "Connected drives:"
  for v in /Volumes/*; do
    [ "$v" = "/Volumes/Macintosh HD" ] && continue
    [ -d "$v" ] && say "    $(basename "$v")"
  done
  printf 'Drive to back up (the one you work off): '; read -r SOURCE
  printf 'Drive that takes the copy: '; read -r DEST
fi
[ -z "$FOLDER" ] && FOLDER="$SOURCE backup"

uuid() { diskutil info -plist "/Volumes/$1" 2>/dev/null | plutil -extract VolumeUUID raw -o - - 2>/dev/null; }
SUUID="$(uuid "$SOURCE")"; DUUID="$(uuid "$DEST")"
if [ -z "$SUUID" ] || [ -z "$DUUID" ]; then
  say "Both drives need to be connected: couldn't find \"$SOURCE\" and \"$DEST\" in /Volumes."
  pause; exit 1
fi
if [ "$SUUID" = "$DUUID" ]; then
  say "\"$SOURCE\" and \"$DEST\" are the same drive."; pause; exit 1
fi

# 1) the program, in a stable home ------------------------------------------------
mkdir -p "$SUPPORT" "$LOGS"
for f in drive_backup.py launcher.c README.md uninstall.command "Back up now.command"; do
  [ -e "$SRC/$f" ] && cp -f "$SRC/$f" "$SUPPORT/$f"
done
chmod +x "$SUPPORT/drive_backup.py" "$SUPPORT/uninstall.command" "$SUPPORT/Back up now.command" 2>/dev/null
say "• Installed to:  $SUPPORT"

# 1b) the small app the LaunchAgent runs, so macOS can ask whether "Drive Backup" may read
#     external drives (a bare python3 started by launchd is refused without asking). Rebuilt
#     only when launcher.c changes: a rebuilt app would have to be allowed again.
APPDIR="$SUPPORT/Drive Backup.app"
EXE="$APPDIR/Contents/MacOS/drive-backup"
SUM="$(shasum -a 256 "$SRC/launcher.c" | cut -d' ' -f1)"
if [ ! -x "$EXE" ] || [ "$(cat "$APPDIR/Contents/Resources/launcher.sha256" 2>/dev/null)" != "$SUM" ]; then
  rm -rf "$APPDIR"
  mkdir -p "$APPDIR/Contents/MacOS" "$APPDIR/Contents/Resources"
  if ! clang -O2 -Wall -o "$EXE" "$SRC/launcher.c"; then
    say "Couldn't build the Drive Backup app (clang failed)."; pause; exit 1
  fi
  cat > "$APPDIR/Contents/Info.plist" <<APPEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleIdentifier</key>
	<string>com.tkaudioservices.drivebackup</string>
	<key>CFBundleName</key>
	<string>Drive Backup</string>
	<key>CFBundleDisplayName</key>
	<string>Drive Backup</string>
	<key>CFBundleExecutable</key>
	<string>drive-backup</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>1.0</string>
	<key>CFBundleVersion</key>
	<string>1</string>
	<key>LSUIElement</key>
	<true/>
	<key>NSRemovableVolumesUsageDescription</key>
	<string>Drive Backup copies the drive you work off onto your backup drive.</string>
</dict>
</plist>
APPEOF
  printf '%s\n' "$SUM" > "$APPDIR/Contents/Resources/launcher.sha256"
  codesign --force --sign - "$APPDIR" >/dev/null 2>&1
  say "• Built the Drive Backup app (macOS will ask once whether it may use your drives)."
else
  say "• The Drive Backup app is unchanged (macOS keeps its permission)."
fi

# 2) the pair of drives -------------------------------------------------------------
"$PY" - "$SUPPORT/config.json" "$SOURCE" "$SUUID" "$DEST" "$DUUID" "$FOLDER" <<'PYEOF'
import json, os, sys
path, source, suuid, dest, duuid, folder = sys.argv[1:]
try:
    cfg = json.load(open(path, encoding="utf-8"))
except (OSError, ValueError):
    cfg = {}
pairs = [p for p in cfg.get("pairs", []) if p.get("source_uuid") != suuid]
pairs.append({"source": source, "source_uuid": suuid,
              "dest": dest, "dest_uuid": duuid, "folder": folder})
cfg["pairs"] = pairs
tmp = path + ".tmp"
json.dump(cfg, open(tmp, "w", encoding="utf-8"), indent=2)
os.replace(tmp, path)
PYEOF
say "• Backs up:      $SOURCE  →  \"$FOLDER\" on $DEST"
say "• Old versions:  \"$FOLDER history\" on $DEST (never deleted by this tool)"

# 3) the LaunchAgent: on every mount, every 30 minutes, and at login -------------------
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>$LABEL</string>
	<key>ProgramArguments</key>
	<array>
		<string>$EXE</string>
		<string>--notify</string>
	</array>
	<key>StartOnMount</key>
	<true/>
	<key>StartInterval</key>
	<integer>1800</integer>
	<key>RunAtLoad</key>
	<true/>
	<key>ProcessType</key>
	<string>Background</string>
	<key>LowPriorityIO</key>
	<true/>
	<key>StandardOutPath</key>
	<string>$LOGS/launchd.log</string>
	<key>StandardErrorPath</key>
	<string>$LOGS/launchd.log</string>
</dict>
</plist>
PLISTEOF
GUI="gui/$(id -u)"
launchctl bootout "$GUI/$LABEL" >/dev/null 2>&1
if launchctl bootstrap "$GUI" "$PLIST" >/dev/null 2>&1; then
  say "• Running: it backs up now, whenever a drive is connected, every 30 minutes and at login."
else
  say "• Couldn't start the LaunchAgent now; it will start at your next login."
fi

hr
say "  Done."
hr
say "  • You'll get a notification when a backup starts and when it's finished."
say "  • The first time, macOS asks whether \"Drive Backup\" can access files on a"
say "    removable volume: click Allow, or the backup can't read the drive."
say "  • \"Back up now\" in $SUPPORT runs one straight away and shows what it does."
say "  • Log: $LOGS"
hr
pause
