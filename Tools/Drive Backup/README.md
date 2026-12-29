# Drive Backup

Keeps a copy of the external drive you work off on a second external drive, automatically,
whenever both are plugged in. macOS, no installs beyond Apple's command line tools.

_by tk Audio Services_

## Why

Big projects live on a portable drive rather than the Mac or the cloud: backing up hundreds of
gigabytes over a hotel or ship connection doesn't work. So you travel with two drives: the one
you work off, and a second you plug in now and then to take a copy. Drive Backup does the copy
for you the moment the second drive goes in, tells you when it's safe to eject, and never
throws anything away.

## What it does

- **When:** any time a drive is connected, every 30 minutes, and at login. It does nothing
  unless both drives of a pair are there.
- **Which drives:** the ones you set up, recognised by their volume UUID as well as their name.
  A different drive that happens to have the same name is left alone (and you're told).
- **Where:** into a folder on the backup drive, `<drive> backup` unless you choose another name.
  That folder is an exact copy of the drive you work off, the same folders and files.
- **Nothing is deleted.** A file you change on your working drive has its older copy moved into
  `<drive> backup history/<date time>/` on the backup drive, at the same path, before the new
  copy goes in. A file you delete or move goes there too. Clearing old history is up to you.
- **Safe copies:** each file is copied under a temporary name and swapped in only when it's
  complete and the right size, so pulling a drive mid-copy never leaves a broken file in the
  backup. A file changed in the last minute (a recording in progress, say) waits for the next run.
- **Gentle:** it runs at background priority, so it doesn't fight a session playing off the drive.
- **Tells you:** a notification when a backup starts, and when it's done ("You can eject"),
  or what went wrong. Each run that changed something adds a line to
  `<drive> backup history/backup log.txt` on the backup drive.
- **Leaves out** system clutter: `.DS_Store`, `._` files (the copy keeps those attributes
  properly), Spotlight and Trash folders, and Windows' `$RECYCLE.BIN` and
  `System Volume Information`.

## Install

With both drives connected, double-click `install.command`, or from Terminal:

```bash
"./install.command" Brown Red
```

That backs up the drive **Brown** into **Brown backup** on the drive **Red**. A third argument
names the folder. Running it again for another working drive adds a second pair; running it
again for the same drive replaces its settings.

The installer builds a small **Drive Backup** app (in the same folder) for the LaunchAgent to
run: macOS won't let a background job read an external drive unless an app it can name asks. The
first time it runs, macOS asks whether **Drive Backup** can access files on a removable volume:
click **Allow**, or the backup can't read the drive. If you missed it, turn on Removable
Volumes for Drive Backup in System Settings > Privacy & Security > Files & Folders. The app is
rebuilt only when `launcher.c` changes, so updating the script keeps the permission.

## Using it

Nothing to do: plug the backup drive in and wait for the "You can eject" notification.

In `~/Library/Application Support/Drive Backup/`:

- `Back up now.command` runs one straight away and shows each file as it goes.
  `"Back up now.command" --dry-run` shows what it would copy without changing anything.
- `drive_backup.py --status` gives the last backup of each pair.
- `config.json` holds the pairs.

The log is in `~/Library/Logs/Drive Backup/`.

## Getting files back

The backup folder is ordinary folders and files: copy what you need back. Older versions are in
the history folder, under the date and time they were replaced.

## Remove

`uninstall.command` stops the automatic backups and removes the LaunchAgent. It never touches
the drives.

## Notes

- If the drive you work off ever looks empty (no files at all), the backup is left alone and you
  get a notification, in case the drive was mounted wrongly. If you cleared it on purpose, run
  `"Back up now.command" --allow-empty`.
- It needs room on the backup drive for everything it's about to copy plus 1 GB, and stops
  before starting if there isn't.
- Changes are spotted by size and modification time, as most backup tools do.
