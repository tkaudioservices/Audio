/*
 * Drive Backup: the app's launcher.  Created by tk Audio Services.
 *
 * macOS only lets a background job read an external drive if an app it can name asks for
 * access. A LaunchAgent that runs python3 directly is refused without a prompt. So the
 * LaunchAgent runs this small app instead, which starts drive_backup.py (in the folder that
 * holds the app) as its child: macOS then asks once whether "Drive Backup" may use removable
 * volumes, and remembers the answer for this app.
 *
 * Built and signed by install.command. It is rebuilt only when this file changes, because a
 * rebuilt app is a new app to macOS and would have to be allowed again.
 */
#include <errno.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;
static pid_t child = 0;

static void forward(int sig) {
    if (child > 0) kill(child, sig);
}

int main(int argc, char *argv[]) {
    char exe[PATH_MAX], real[PATH_MAX], script[PATH_MAX + 32];
    uint32_t size = sizeof exe;
    if (_NSGetExecutablePath(exe, &size) != 0 || realpath(exe, real) == NULL) {
        fprintf(stderr, "Drive Backup: can't find where the app is\n");
        return 2;
    }
    /* .../Drive Backup/Drive Backup.app/Contents/MacOS/drive-backup -> .../Drive Backup */
    for (int i = 0; i < 4; i++) {
        char *slash = strrchr(real, '/');
        if (slash == NULL) return 2;
        *slash = '\0';
    }
    snprintf(script, sizeof script, "%s/drive_backup.py", real);

    char **args = calloc((size_t)argc + 3, sizeof(char *));
    if (args == NULL) return 2;
    int n = 0;
    args[n++] = "/usr/bin/python3";
    args[n++] = script;
    for (int i = 1; i < argc; i++) args[n++] = argv[i];
    args[n] = NULL;

    signal(SIGTERM, forward);
    signal(SIGINT, forward);
    signal(SIGHUP, forward);
    int rc = posix_spawn(&child, args[0], NULL, NULL, args, environ);
    if (rc != 0) {
        fprintf(stderr, "Drive Backup: couldn't start python3: %s\n", strerror(rc));
        return 2;
    }
    int status = 0;
    while (waitpid(child, &status, 0) < 0) {
        if (errno != EINTR) return 2;
    }
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
