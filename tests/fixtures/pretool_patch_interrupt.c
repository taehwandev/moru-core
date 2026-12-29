// macOS-only test fixture for the private launcher child. Count successful
// filesystem effects, including temporary files and directory creation.
#include <fcntl.h>
#include <errno.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

// A completed pre-edit effect can be followed by a peer transition, a
// process death, or an error reported back to the writer. Only the private
// launcher receives this library. Never inject into its Python retry.
static int after_opening(const char *name) {
    const char *step = getenv("OPEN_AFTER");
    if (!step || strcmp(step, name)) return 0;
    const char *replacement = getenv("OPEN_REGISTRY");
    if (replacement && rename(replacement, ".moru/run-registry.json")) _exit(74);
    const char *policy = getenv("OPEN_POLICY");
    if (policy && rename(policy, ".agents/shared/worktree-policy.json")) _exit(74);
    if (getenv("OPEN_KILL")) kill(getpid(), SIGKILL);
    if (!getenv("OPEN_ERROR")) return 0;
    errno = EIO;
    return -1;
}

static int after_append(int fd) {
    char path[1024];
    if (!getenv("OPEN_AFTER") || fcntl(fd, F_GETPATH, path) < 0) return 0;
    const char *base = strrchr(path, '/');
    return base ? after_opening(base + 1) : 0;
}

static void stop_at_effect(void) {
    static int count;
    const char *step = getenv("PATCH_CRASH_STEP");
    if (step && ++count == atoi(step)) kill(getpid(), SIGKILL);
}

static int observe_open(int dir, const char *name, int flags, ...) {
    int mode = 0;
    if (flags & O_CREAT) {
        va_list ap;
        va_start(ap, flags);
        mode = va_arg(ap, int);
        va_end(ap);
    }
    int fd = openat(dir, name, flags, mode);
    if (fd >= 0 && (flags & O_CREAT)) stop_at_effect();
    return fd;
}

static int observe_rename(int a, const char *x, int b, const char *y) {
    int code = renameat(a, x, b, y);
    if (!code) stop_at_effect();
    if (!code && after_opening(y)) return -1;
    return code;
}

static int observe_mkdir(int dir, const char *name, mode_t mode) {
    int code = mkdirat(dir, name, mode);
    if (!code) stop_at_effect();
    return code;
}

static int observe_truncate(int fd, off_t size) {
    int code = ftruncate(fd, size);
    if (!code) stop_at_effect();
    if (!code && after_append(fd)) return -1;
    return code;
}

static ssize_t observe_write(int fd, const void *data, size_t n) {
    ssize_t count = write(fd, data, n);
    struct stat info;
    // A close feeds NUL-separated ignore queries to Git on pipes.
    if (fd > 2 && count > 0 && (!getenv("POST_CRASH") ||
        (fstat(fd, &info) == 0 && S_ISREG(info.st_mode)))) stop_at_effect();
    if (fd > 2 && count > 0 && after_append(fd)) return -1;
    return count;
}

static int observe_chmod(int dir, const char *name, mode_t mode, int flags) {
    int code = fchmodat(dir, name, mode, flags);
    if (!code && getenv("POST_CRASH")) stop_at_effect();
    return code;
}

static int observe_sync(int fd) {
    int code = fsync(fd);
    if (!code && getenv("POST_CRASH")) stop_at_effect();
    return code;
}

static int observe_directory_mode(int fd, mode_t mode) {
    int code = fchmod(fd, mode);
    if (!code && getenv("OPEN_CRASH")) stop_at_effect();
    return code;
}

static int observe_unlink(int dir, const char *name, int flags) {
    int code = unlinkat(dir, name, flags);
    if (!code && getenv("POST_CRASH")) stop_at_effect();
    return code;
}

// Simulate a writer ignoring the registry lock during a quiet transcript read.
// Only the synthetic transcript carries this exact line.
static ssize_t observe_read(int fd, void *data, size_t n) {
    ssize_t size = read(fd, data, n);
    static const char line[] = "{\"fixture\":1}\n";
    if (size == sizeof(line) - 1 && !memcmp(data, line, sizeof(line) - 1)) {
        const char *source = getenv("PATCH_REPLACEMENT");
        const char *target = getenv("PATCH_REGISTRY");
        if (source && target && rename(source, target)) _exit(74);
    }
    return size;
}

#define OBSERVE(api, observer) __attribute__((used, section("__DATA,__interpose"))) \
    static const struct {const void *new_fn; const void *old_fn;} watch_##api = {observer, api}
OBSERVE(openat, observe_open);
OBSERVE(mkdirat, observe_mkdir);
OBSERVE(renameat, observe_rename);
OBSERVE(write, observe_write);
OBSERVE(ftruncate, observe_truncate);
OBSERVE(fchmodat, observe_chmod);
OBSERVE(fsync, observe_sync);
OBSERVE(fchmod, observe_directory_mode);
OBSERVE(unlinkat, observe_unlink);
OBSERVE(read, observe_read);
