// macOS-only test fixture for the private launcher child. Count successful
// filesystem effects, including temporary files and directory creation.
#include <fcntl.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>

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
    return code;
}

static ssize_t observe_write(int fd, const void *data, size_t n) {
    ssize_t count = write(fd, data, n);
    if (fd > 2 && count > 0) stop_at_effect();
    return count;
}

#define OBSERVE(api, observer) __attribute__((used, section("__DATA,__interpose"))) \
    static const struct {const void *new_fn; const void *old_fn;} watch_##api = {observer, api}
OBSERVE(openat, observe_open);
OBSERVE(mkdirat, observe_mkdir);
OBSERVE(renameat, observe_rename);
OBSERVE(write, observe_write);
OBSERVE(ftruncate, observe_truncate);
