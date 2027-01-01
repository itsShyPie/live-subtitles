// Starts the bundled Python as a child, so macOS asks for (and remembers)
// permissions under the name "Live Subtitles" rather than "python".
#include <limits.h>
#include <mach-o/dyld.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>

extern char **environ;

int main(int argc, char **argv) {
    char raw[PATH_MAX], exe[PATH_MAX], python[PATH_MAX + 64], script[PATH_MAX + 64];
    uint32_t size = sizeof raw;
    if (_NSGetExecutablePath(raw, &size) || !realpath(raw, exe)) return 1;
    for (int i = 0; i < 2; i++) *strrchr(exe, '/') = 0;   // .../Contents
    snprintf(python, sizeof python, "%s/Resources/runtime/bin/python3.12", exe);
    snprintf(script, sizeof script, "%s/Resources/app/live_subtitles.py", exe);
    char **args = calloc(argc + 4, sizeof *args);
    int n = 0;
    args[n++] = python;
    args[n++] = "-B";   // never write into the signed app
    args[n++] = script;
    for (int i = 1; i < argc; i++) args[n++] = argv[i];
    pid_t pid;
    int status;
    if (posix_spawn(&pid, python, NULL, NULL, args, environ)) return 1;
    if (waitpid(pid, &status, 0) < 0) return 1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
