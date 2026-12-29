#!/bin/bash
# Drive Backup: uninstaller.  Double-click to remove.
# Created by tk Audio Services.
#
# Stops the automatic backups and removes the LaunchAgent. It never touches the drives:
# your backup folders and their history stay where they are.

set -u
SUPPORT="$HOME/Library/Application Support/Drive Backup"
LABEL="com.tkaudioservices.drivebackup"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

say() { printf '%s\n' "$*"; }
say "------------------------------------------------------------"
say "  Uninstalling Drive Backup"
say "------------------------------------------------------------"
launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1
rm -f "$PLIST" && say "• Stopped the automatic backups."
say "• Your backup folders on the drives are untouched."
printf 'Also remove the program and its settings from "%s"? [y/N] ' "$SUPPORT"
read -r a || a=""
case "$a" in
  y|Y|yes|YES) mv "$SUPPORT" "$HOME/.Trash/Drive Backup $(date +%Y-%m-%d-%H%M%S)" && say "• Moved them to the Bin." ;;
  *) say "• Kept: $SUPPORT" ;;
esac
[ -t 0 ] && { printf '\nPress return to close.'; read -r _ || true; }
