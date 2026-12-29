#!/bin/bash
# Drive Backup: run a backup now and watch it.  Double-click.
# Created by tk Audio Services.
# Extra options pass through, e.g. --dry-run (show what would happen) or --status.
HERE="$(cd "$(dirname "$0")" && pwd)"
/usr/bin/python3 "$HERE/drive_backup.py" --verbose "$@"
echo
/usr/bin/python3 "$HERE/drive_backup.py" --status
[ -t 0 ] && { printf '\nPress return to close.'; read -r _ || true; }
