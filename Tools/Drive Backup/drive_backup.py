#!/usr/bin/env python3
"""Drive Backup: keep a copy of one external drive on another, automatically.

Created by tk Audio Services.

You work off one drive (the source) and plug in a second one (the backup drive) now and then.
Whenever both are connected, this copies the source into a folder on the backup drive, so that
folder is an exact copy of the source. It never deletes anything: a file you change or remove on
the source is moved into a dated "history" folder on the backup drive before the new copy goes
in. Clearing old history is left to you.

Runs from a LaunchAgent (see install.command) when any drive is mounted, every 30 minutes, and
at login. It does nothing unless both drives of a pair are connected, and it recognises them by
their volume UUID, not only by name, so a different drive with the same name is left alone.

    drive_backup.py              back up every pair whose drives are connected
    drive_backup.py --dry-run    say what would be copied and kept, change nothing
    drive_backup.py --status     the last backup of each pair
    drive_backup.py --notify     also show macOS notifications (the LaunchAgent uses this)

Standard library only, and written for the /usr/bin/python3 that ships with Apple's command
line tools (Python 3.9).
"""
import ctypes
import fcntl
import json
import logging
import logging.handlers
import os
import plistlib
import shutil
import subprocess
import sys
import time
import unicodedata

APP = "Drive Backup"
SUPPORT = os.path.expanduser("~/Library/Application Support/" + APP)
CONFIG = os.path.join(SUPPORT, "config.json")
STATE = os.path.join(SUPPORT, "state.json")
LOCK = os.path.join(SUPPORT, "lock")
LOG_DIR = os.path.expanduser("~/Library/Logs/" + APP)
LOG_FILE = os.path.join(LOG_DIR, "drive-backup.log")

PARTIAL = ".drive-backup-partial-"   # a copy in progress; renamed into place when complete
SETTLE = 60                          # a file changed less than this many seconds ago is skipped
MARGIN = 1_000_000_000               # free space to leave on the backup drive (bytes)
NEW_CONNECTION_GAP = 75 * 60         # no sighting of the backup drive for this long = newly plugged in

# Never copied, and never treated as extra files in the backup folder.
EXCLUDE = {
    ".DS_Store", ".fseventsd", ".Spotlight-V100", ".Trashes", ".TemporaryItems",
    ".DocumentRevisions-V100", ".VolumeIcon.icns", ".com.apple.timemachine.donotpresent",
    "$RECYCLE.BIN", "System Volume Information", "Thumbs.db", "desktop.ini",
}

log = logging.getLogger("drive-backup")


# ---------------------------------------------------------------------------- helpers

def excluded(name):
    # "._name" files are how macOS keeps extended attributes on exFAT and FAT drives; the copy
    # carries those attributes natively, so the files themselves are not copied.
    return name in EXCLUDE or name.startswith("._") or name.startswith(PARTIAL)


def key(name):
    """Compare names as the drives do: case-insensitive, either Unicode form."""
    return unicodedata.normalize("NFD", name).casefold()


def gb(n):
    if n >= 1e9:
        return "%.1f GB" % (n / 1e9)
    if n >= 1e6:
        return "%.0f MB" % (n / 1e6)
    return "%.0f KB" % max(n / 1e3, 1 if n else 0)


def plural(n, word, words=None):
    return "%d %s" % (n, word if n == 1 else (words or word + "s"))


def same_file(a, b):
    """Same size and modification time. exFAT keeps times to 10 ms; allow 2 s, and allow
    exactly one hour either way, which is how a daylight-saving change can show up on a drive
    whose times were written without a UTC offset."""
    if a.st_size != b.st_size:
        return False
    d = abs(a.st_mtime - b.st_mtime)
    return d <= 2 or abs(d - 3600) <= 2


def notify(enabled, text):
    log.info("notice: %s", text)
    if not enabled:
        return
    script = 'display notification %s with title %s' % (
        json.dumps(text), json.dumps("Drive backup"))
    try:
        subprocess.run(["/usr/bin/osascript", "-e", script], timeout=15,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------- volumes

def volume_uuid(path, tries=3):
    """The volume's UUID, or None if diskutil couldn't say (it can stall while a drive is busy)."""
    for attempt in range(tries):
        why = None
        try:
            out = subprocess.run(["/usr/sbin/diskutil", "info", "-plist", path],
                                 capture_output=True, timeout=60)
            if out.returncode == 0:
                uuid = plistlib.loads(out.stdout).get("VolumeUUID")
                if uuid:
                    return uuid
                why = "no VolumeUUID in its answer"
            else:
                why = "exit code %d" % out.returncode
        except subprocess.TimeoutExpired:
            why = "no answer in 60 s"
        except Exception as e:
            why = str(e)
        log.warning("diskutil couldn't identify %s (%s), try %d of %d", path, why, attempt + 1, tries)
        if attempt + 1 < tries:
            time.sleep(10)
    return None


def find_volume(name, uuid):
    """Return (mount point or None, problem).

    problem is None, "other" (a drive with this name is there but it isn't ours), or
    "unchecked" (a drive with this name is there but diskutil couldn't say which it is)."""
    problem = None
    candidates = ["/Volumes/" + name]
    try:
        # A second drive with the same name mounts as "Name 1"
        candidates += sorted("/Volumes/" + e for e in os.listdir("/Volumes")
                             if e != name and e.startswith(name + " "))
    except OSError:
        pass
    for p in candidates:
        if os.path.ismount(p):
            found = volume_uuid(p)
            if found == uuid:
                return p, None
            if found is None:
                problem = problem or "unchecked"
            else:
                problem = "other"
    return None, problem


# ---------------------------------------------------------------------------- copying

try:
    _libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    _copyfile = _libc.copyfile
    _copyfile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint32]
    _copyfile.restype = ctypes.c_int
except Exception:
    _copyfile = None
COPYFILE_XATTR = 1 << 2
COPYFILE_DATA = 1 << 3


def copy_data(src, dst):
    """The file's data and its extended attributes (Finder tags, resource forks)."""
    if _copyfile is not None:
        if _copyfile(os.fsencode(src), os.fsencode(dst), None, COPYFILE_DATA | COPYFILE_XATTR) == 0:
            return
        err = ctypes.get_errno()
        if err in (28, 5, 6):   # no space, I/O error, device gone: no point trying again
            raise OSError(err, os.strerror(err), src)
        log.info("copied without extended attributes (%s): %s", os.strerror(err), src)
    shutil.copyfile(src, dst)


class History:
    """Where replaced and removed files go: <folder> history/<date time>/<same path>."""

    def __init__(self, root, dry):
        self.root = root
        self.dry = dry
        self.stamp_dir = None
        self.files = 0
        self.bytes = 0

    def _dir(self):
        if self.stamp_dir is None:
            stamp = time.strftime("%Y-%m-%d %H.%M")
            d = os.path.join(self.root, stamp)
            n = 2
            while os.path.exists(d):
                d = os.path.join(self.root, "%s (%d)" % (stamp, n))
                n += 1
            self.stamp_dir = d
        return self.stamp_dir

    def keep(self, path, rel):
        files, size = tree_size(path)
        self.files += files
        self.bytes += size
        if self.dry:
            return
        target = os.path.join(self._dir(), rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        base, n = target, 2
        while os.path.lexists(target):
            target = "%s (%d)" % (base, n)
            n += 1
        os.rename(path, target)


def tree_size(path):
    if not os.path.isdir(path) or os.path.islink(path):
        try:
            return 1, os.lstat(path).st_size
        except OSError:
            return 1, 0
    files = size = 0
    for d, _, names in os.walk(path):
        for n in names:
            if excluded(n):
                continue
            files += 1
            try:
                size += os.lstat(os.path.join(d, n)).st_size
            except OSError:
                pass
    return files, size


# ---------------------------------------------------------------------------- the plan

class Plan:
    def __init__(self):
        self.actions = []      # ("keep", rel) ("rename", old_rel, new_rel) ("mkdir", rel) ("copy", rel, size, replace)
        self.partials = []     # our own unfinished copies from a run that was cut short
        self.copy_files = 0
        self.copy_bytes = 0
        self.keep_count = 0
        self.busy = []         # changed too recently, left for next time
        self.unreadable = []
        self.source_files = 0


def plan_dir(src_root, dst_root, rel, plan, now):
    src_dir = os.path.join(src_root, rel)
    dst_dir = os.path.join(dst_root, rel)
    try:
        src_entries = list(os.scandir(src_dir))
    except OSError as e:
        if rel == "":
            raise
        log.warning("can't read %s: %s", src_dir, e)
        plan.unreadable.append(rel)
        return
    dst_entries = []
    if os.path.isdir(dst_dir):
        for e in os.scandir(dst_dir):
            if e.name.startswith(PARTIAL):
                plan.partials.append(os.path.join(rel, e.name))
            elif not excluded(e.name):
                dst_entries.append(e)

    smap = {key(e.name): e for e in src_entries
            if not excluded(e.name) and not e.is_symlink()}
    dmap = {key(e.name): e for e in dst_entries}

    # In the backup but no longer on the source: keep in history.
    for k in sorted(dmap):
        if k not in smap:
            plan.actions.append(("keep", os.path.join(rel, dmap[k].name)))
            plan.keep_count += 1

    for k in sorted(smap):
        s = smap[k]
        d = dmap.get(k)
        srel = os.path.join(rel, s.name)
        if d is not None and d.name != s.name:   # renamed on the source by case only
            plan.actions.append(("rename", os.path.join(rel, d.name), srel))
        if s.is_dir(follow_symlinks=False):
            if d is not None and not d.is_dir(follow_symlinks=False):
                plan.actions.append(("keep", srel))
                plan.keep_count += 1
                d = None
            if d is None:
                plan.actions.append(("mkdir", srel))
            plan_dir(src_root, dst_root, srel, plan, now)
        elif s.is_file(follow_symlinks=False):
            try:
                st = s.stat(follow_symlinks=False)
            except OSError as e:
                log.warning("can't read %s: %s", s.path, e)
                plan.unreadable.append(srel)
                continue
            plan.source_files += 1
            if d is not None and d.is_dir(follow_symlinks=False):
                plan.actions.append(("keep", srel))
                plan.keep_count += 1
                d = None
            if d is not None and same_file(st, d.stat(follow_symlinks=False)):
                continue
            if now - st.st_mtime < SETTLE:
                plan.busy.append(srel)
                continue
            plan.actions.append(("copy", srel, st.st_size, d is not None))
            plan.copy_files += 1
            plan.copy_bytes += st.st_size
            if d is not None:
                plan.keep_count += 1


def copy_one(src, dst, rel, history):
    """Copy to a temporary name beside the target, check it, then swap it in. Returns False if
    the source changed while it was being copied (it goes next time)."""
    st = os.stat(src)
    tmp = os.path.join(os.path.dirname(dst), PARTIAL + os.path.basename(dst))
    if os.path.lexists(tmp):
        os.remove(tmp)
    try:
        copy_data(src, tmp)
        os.chmod(tmp, 0o644)
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        after = os.stat(src)
        if after.st_size != st.st_size or after.st_mtime_ns != st.st_mtime_ns:
            os.remove(tmp)
            return False
        if os.path.getsize(tmp) != st.st_size:
            raise OSError("the copy came out a different size")
    except BaseException:
        if os.path.lexists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise
    if os.path.lexists(dst):
        history.keep(dst, rel)
    os.rename(tmp, dst)
    return True


# ---------------------------------------------------------------------------- one pair

def back_up(pair, args, state):
    name, dest_name = pair["source"], pair["dest"]
    label = "%s to %s" % (name, dest_name)
    pstate = state.setdefault(label, {})
    notify_on = args.notify

    src, src_problem = find_volume(name, pair["source_uuid"])
    dst, dst_problem = find_volume(dest_name, pair["dest_uuid"])
    now = time.time()
    if dst:
        new_connection = now - pstate.get("dest_seen", 0) > NEW_CONNECTION_GAP
        pstate["dest_seen"] = now
    for vol, problem in ((name, src_problem), (dest_name, dst_problem)):
        if problem == "other":
            log.warning("%s is connected but isn't the %s this backup was set up for", vol, vol)
            if now - pstate.get("impostor_told", 0) > 6 * 3600:
                notify(notify_on, "A drive called %s is connected, but it isn't the %s this backup "
                                  "was set up for, so nothing was copied." % (vol, vol))
                pstate["impostor_told"] = now
        elif problem == "unchecked":
            # Not worth a notice: it happens while a drive is busy, and the next run tries again
            log.warning("%s: couldn't check which drive %s is, so nothing was copied; "
                        "trying again next time", label, vol)
    if not (src and dst):
        return 0

    mirror = os.path.join(dst, pair["folder"])
    history = History(os.path.join(dst, pair["folder"] + " history"), args.dry_run)

    try:
        plan = Plan()
        plan_dir(src, mirror, "", plan, now)
    except PermissionError:
        log.error("macOS isn't letting Drive Backup read %s", src)
        notify(notify_on, "Drive Backup can't read %s: macOS hasn't allowed it to use external "
                          "drives. In System Settings > Privacy & Security > Files & Folders, turn "
                          "on Removable Volumes for Drive Backup." % name)
        return 1

    if plan.source_files == 0 and os.path.isdir(mirror) and any(
            not excluded(n) for n in os.listdir(mirror)) and not args.allow_empty:
        log.warning("%s has no files: backup to %s left alone", name, dest_name)
        notify(notify_on, "%s looks empty, so its backup on %s was left as it is. If you cleared "
                          "%s on purpose, run Back up now with --allow-empty." % (name, dest_name, name))
        return 1

    changes = plan.copy_files or plan.keep_count
    if args.dry_run:
        print("%s: %s to copy (%s), %s to keep in history, %s still changing"
              % (label, plural(plan.copy_files, "file"), gb(plan.copy_bytes),
                 plural(plan.keep_count, "item"), plural(len(plan.busy), "file")))
        for a in plan.actions:
            if a[0] == "copy":
                print("  copy  %s (%s)%s" % (a[1], gb(a[2]), ", older copy kept" if a[3] else ""))
            elif a[0] == "keep":
                print("  keep  %s (gone from %s)" % (a[1], name))
            elif a[0] == "rename":
                print("  name  %s -> %s" % (a[1], a[2]))
        for b in plan.busy:
            print("  later %s (changed in the last minute)" % b)
        return 0

    free = shutil.disk_usage(dst).free
    if plan.copy_bytes + MARGIN > free:
        msg = ("%s needs %s free for this backup and has %s, so nothing was copied."
               % (dest_name, gb(plan.copy_bytes + MARGIN), gb(free)))
        log.error(msg)
        notify(notify_on, msg)
        return 1

    if not changes:
        log.info("%s: up to date%s", label,
                 "; %s still changing" % plural(len(plan.busy), "file") if plan.busy else "")
        pstate.update(last_run=now, last_ok=now, last_result="up to date")
        if new_connection:
            extra = (" %s still changing and will go next time." % plural(len(plan.busy), "file")
                     if plan.busy else "")
            notify(notify_on, "%s was already backed up to %s.%s You can eject %s."
                   % (name, dest_name, extra, dest_name))
        return 0

    if plan.copy_bytes > 0:
        notify(notify_on, "Backing up %s to %s: %s, %s. Leave %s plugged in."
               % (name, dest_name, plural(plan.copy_files, "file"), gb(plan.copy_bytes), dest_name))
    log.info("%s: %s to copy (%s), %s to keep in history",
             label, plural(plan.copy_files, "file"), gb(plan.copy_bytes), plural(plan.keep_count, "item"))

    started = time.time()
    copied = copied_bytes = 0
    failed = []
    gone = None
    os.makedirs(mirror, exist_ok=True)
    for p in plan.partials:
        try:
            os.remove(os.path.join(mirror, p))   # our own unfinished copy from an interrupted run
        except OSError:
            pass
    for a in plan.actions:
        if not (os.path.ismount(src) and os.path.ismount(dst)):
            gone = name if not os.path.ismount(src) else dest_name
            break
        try:
            if a[0] == "keep":
                history.keep(os.path.join(mirror, a[1]), a[1])
            elif a[0] == "rename":
                old, new = os.path.join(mirror, a[1]), os.path.join(mirror, a[2])
                tmp = os.path.join(os.path.dirname(new), PARTIAL + "rename")
                os.rename(old, tmp)
                os.rename(tmp, new)
            elif a[0] == "mkdir":
                os.makedirs(os.path.join(mirror, a[1]), exist_ok=True)
            elif a[0] == "copy":
                if args.verbose:
                    print("copying %s (%s)" % (a[1], gb(a[2])), flush=True)
                if copy_one(os.path.join(src, a[1]), os.path.join(mirror, a[1]), a[1], history):
                    copied += 1
                    copied_bytes += a[2]
                else:
                    plan.busy.append(a[1])
        except OSError as e:
            log.error("%s %s: %s", a[0], a[1], e)
            failed.append(a[1])
            if not (os.path.ismount(src) and os.path.ismount(dst)):
                gone = name if not os.path.ismount(src) else dest_name
                break

    mins = (time.time() - started) / 60
    summary = "%s copied (%s), %s kept in history" % (
        plural(copied, "file"), gb(copied_bytes), plural(history.files, "older file"))
    if plan.busy:
        summary += ", %s still changing" % plural(len(plan.busy), "file")
    if failed:
        summary += ", %s" % plural(len(failed), "problem")
    log.info("%s: %s in %.1f min", label, summary, mins)
    try:
        os.makedirs(history.root, exist_ok=True)
        with open(os.path.join(history.root, "backup log.txt"), "a", encoding="utf-8") as f:
            f.write("%s  %s%s\n" % (time.strftime("%Y-%m-%d %H:%M"), summary,
                                    ", stopped: %s was disconnected" % gone if gone else ""))
    except OSError:
        pass

    pstate.update(last_run=now, last_result=summary + (" (stopped: %s disconnected)" % gone if gone else ""))
    if gone:
        notify(notify_on, "%s was disconnected during the backup of %s. The rest will go the next "
                          "time both drives are plugged in." % (gone, name))
        return 1
    if failed:
        notify(notify_on, "%s backed up to %s with problems: %s couldn't be copied. Details are in "
                          "the log (Library > Logs > Drive Backup)."
               % (name, dest_name, plural(len(failed), "file")))
        return 1
    pstate["last_ok"] = now
    text = "%s is backed up to %s. %s copied (%s)" % (name, dest_name, plural(copied, "file"), gb(copied_bytes))
    if history.files:
        text += ", %s kept" % plural(history.files, "older version")
    text += "."
    if plan.busy:
        text += " %s still changing and will go next time." % plural(len(plan.busy), "file")
    notify(notify_on, text + " You can eject %s." % dest_name)
    return 0


# ---------------------------------------------------------------------------- main

class Args:
    def __init__(self, argv):
        self.dry_run = "--dry-run" in argv
        self.status = "--status" in argv
        self.notify = "--notify" in argv
        self.allow_empty = "--allow-empty" in argv
        self.verbose = "--verbose" in argv or sys.stdout.isatty()
        unknown = [a for a in argv if a not in (
            "--dry-run", "--status", "--notify", "--allow-empty", "--verbose")]
        if unknown or "-h" in argv or "--help" in argv:
            print(__doc__)
            sys.exit(0 if not unknown else 2)


def setup_logging(to_stdout):
    os.makedirs(LOG_DIR, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=3)
    h.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)
    if to_stdout:
        s = logging.StreamHandler(sys.stdout)
        s.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(s)
    log.setLevel(logging.INFO)


def main(argv):
    args = Args(argv)
    config = load_json(CONFIG, None)
    if not config or not config.get("pairs"):
        print("No drives set up yet: run install.command first.")
        return 2
    if args.status:
        state = load_json(STATE, {})
        for pair in config["pairs"]:
            label = "%s to %s" % (pair["source"], pair["dest"])
            s = state.get(label, {})
            when = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "never"
            print("%s (into \"%s\")\n  last run: %s, %s\n  last complete backup: %s"
                  % (label, pair["folder"], when(s.get("last_run")), s.get("last_result", "-"),
                     when(s.get("last_ok"))))
        return 0

    os.makedirs(SUPPORT, exist_ok=True)
    setup_logging(sys.stdout.isatty() and not args.dry_run)
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        if sys.stdout.isatty():
            print("A backup is already running.")
        return 0
    state = load_json(STATE, {})
    rc = 0
    try:
        for pair in config["pairs"]:
            try:
                rc = max(rc, back_up(pair, args, state))
            except Exception as e:   # one pair's trouble shouldn't stop the others
                log.exception("%s to %s failed: %s", pair.get("source"), pair.get("dest"), e)
                notify(args.notify, "The backup of %s to %s stopped with an error. Details are in "
                                    "the log (Library > Logs > Drive Backup)."
                       % (pair.get("source"), pair.get("dest")))
                rc = 1
    finally:
        if not args.dry_run:
            save_json(STATE, state)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
