// LD_PRELOAD shim that makes program execution behave like a normal Linux box inside an Android app.
//
// Android (targetSdk >= 29) refuses execve() of any file in app storage, which breaks three things agents
// do all the time: running a script they wrote (./run.sh), running a binary they downloaded or built, and
// running tools whose paths were compiled for Termux (/data/data/com.termux/files/usr/bin/sh). When an
// execve() fails with EACCES or ENOENT, this shim retries it the way Termux's termux-exec does:
//   1. paths under the Termux prefix, /usr/bin, /usr/local/bin and /bin are mapped onto $EXEC_COMPAT_PREFIX;
//   2. an ELF file is started through /system/bin/linker64 (mapping app files for execution is allowed);
//   3. a "#!" script is run by its interpreter, which is resolved the same way.
// Successful execve() calls are untouched. Built without libc (raw syscalls), so it loads into Bionic and musl
// processes alike; errno is set through whichever accessor the process's libc provides.
typedef unsigned long size_t;
extern char **environ;
extern int *__errno(void) __attribute__((weak));           // Bionic
extern int *__errno_location(void) __attribute__((weak));  // musl

#define SYS_openat 56
#define SYS_close 57
#define SYS_read 63
#define SYS_execve 221
#define SYS_getcwd 17
#define AT_FDCWD (-100)
#define EACCES 13
#define ENOENT 2
#define ENOEXEC 8
#define E2BIG 7
#define ENAMETOOLONG 36
#define PATH_MAX 4096
#define MAX_ARGS 8192

static long sys3(long n, long a, long b, long c) {
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    register long x8 __asm__("x8") = n;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x1), "r"(x2), "r"(x8) : "memory");
    return x0;
}

static long sys4(long n, long a, long b, long c, long d) {
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    register long x3 __asm__("x3") = d;
    register long x8 __asm__("x8") = n;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x1), "r"(x2), "r"(x3), "r"(x8) : "memory");
    return x0;
}

static int fail(long error) {
    int *slot = __errno ? __errno() : __errno_location ? __errno_location() : 0;
    if (slot) *slot = (int)-error;
    return -1;
}

static size_t length(const char *s) { size_t n = 0; while (s[n]) n++; return n; }

static int starts_with(const char *s, const char *prefix) {
    while (*prefix) if (*s++ != *prefix++) return 0;
    return 1;
}

static const char *env_value(char *const *env, const char *name) {
    size_t n = length(name);
    for (char *const *e = env ? env : environ; e && *e; e++) {
        const char *p = *e;
        size_t i = 0;
        while (i < n && p[i] == name[i]) i++;
        if (i == n && p[n] == '=') return p + n + 1;
    }
    return 0;
}

/** Copy `path` into out, mapping foreign absolute prefixes onto $EXEC_COMPAT_PREFIX. Returns 0 if too long. */
static int map_path(const char *path, char *const *env, char *out) {
    static const char *const foreign[] = {"/data/data/com.termux/files/usr/", "/usr/local/bin/", "/usr/bin/", "/bin/"};
    static const char *const replacement[] = {"", "bin/", "bin/", "bin/"};
    const char *prefix = env_value(env, "EXEC_COMPAT_PREFIX");
    size_t o = 0;
    for (int i = 0; prefix && i < 4; i++) {
        if (!starts_with(path, foreign[i])) continue;
        // /bin/sh and friends exist on Android (/bin -> /system/bin); only map what our prefix provides.
        if (i == 3 && (starts_with(path, "/bin/sh") && path[7] == 0)) break;
        // Every append is bounds-checked: prefix, separator and replacement together must leave room for the rest.
        for (const char *p = prefix; *p; p++) { if (o >= PATH_MAX - 1) return 0; out[o++] = *p; }
        if (o && out[o - 1] != '/') { if (o >= PATH_MAX - 1) return 0; out[o++] = '/'; }
        for (const char *p = replacement[i]; *p; p++) { if (o >= PATH_MAX - 1) return 0; out[o++] = *p; }
        path += length(foreign[i]);
        break;
    }
    for (; *path; path++) { if (o >= PATH_MAX - 1) return 0; out[o++] = *path; }
    out[o] = 0;
    return 1;
}

static long read_head(const char *path, char *buf, size_t size) {
    long fd = sys4(SYS_openat, AT_FDCWD, (long)path, 0 /* O_RDONLY */, 0);
    if (fd < 0) return fd;
    long n = sys3(SYS_read, fd, (long)buf, (long)size);
    sys3(SYS_close, fd, 0, 0);
    return n;
}

static int retryable(long error) { return error == -EACCES || error == -ENOENT || error == -ENOEXEC; }

static long run(const char *path, char *const argv[], char *const envp[], int depth) {
    char mapped[PATH_MAX], head[256];
    // The original path first: anything that already works is left alone.
    long error = sys3(SYS_execve, (long)path, (long)argv, (long)envp);
    if (!retryable(error) || depth > 4) return error;
    if (!map_path(path, envp, mapped)) return -ENAMETOOLONG;
    if (!starts_with(mapped, path) || length(mapped) != length(path)) {
        long second = sys3(SYS_execve, (long)mapped, (long)argv, (long)envp);
        if (!retryable(second)) return second;
        if (read_head(mapped, head, 1) < 0) {  // mapped file does not exist: fall back to the original
            size_t i = 0;
            for (; path[i] && i < PATH_MAX - 1; i++) mapped[i] = path[i];
            mapped[i] = 0;
        } else {
            error = second;
        }
    }
    long n = read_head(mapped, head, sizeof head - 1);
    if (n < 4) return error;
    head[n] = 0;
    size_t argc = 0;
    while (argv && argv[argc]) argc++;
    if (argc > MAX_ARGS) return -E2BIG;
    const char *args[argc + 4];
    size_t k = 0;
    if (head[0] == 0x7f && head[1] == 'E' && head[2] == 'L' && head[3] == 'F') {
        // The system linker only accepts an absolute path to the program it should load.
        char absolute[PATH_MAX];
        const char *program = mapped;
        if (mapped[0] != '/') {
            long n = sys3(SYS_getcwd, (long)absolute, PATH_MAX, 0);
            if (n <= 0) return error;
            size_t o = length(absolute), i = 0;
            if (mapped[0] == '.' && mapped[1] == '/') i = 2;
            if (o + 1 + length(mapped + i) >= PATH_MAX) return -ENAMETOOLONG;
            absolute[o++] = '/';
            for (; mapped[i]; i++) absolute[o++] = mapped[i];
            absolute[o] = 0;
            program = absolute;
        }
        args[k++] = "/system/bin/linker64";
        args[k++] = program;
        for (size_t i = 1; i < argc; i++) args[k++] = argv[i];
        args[k] = 0;
        return sys3(SYS_execve, (long)"/system/bin/linker64", (long)args, (long)envp);
    }
    if (head[0] != '#' || head[1] != '!') return error;
    // "#!interpreter [one-argument]" as the kernel parses it: split at the first space, keep the rest whole.
    char *p = head + 2;
    while (*p == ' ' || *p == '\t') p++;
    char *name = p;
    while (*p && *p != ' ' && *p != '\t' && *p != '\n') p++;
    char *argument = 0;
    if (*p == ' ' || *p == '\t') {
        *p++ = 0;
        while (*p == ' ' || *p == '\t') p++;
        if (*p && *p != '\n') {
            argument = p;
            while (*p && *p != '\n') p++;
            while (p > argument && (p[-1] == ' ' || p[-1] == '\t' || p[-1] == '\r')) p--;
        }
    }
    *p = 0;
    if (!*name) return error;
    size_t m = length(name);
    if (m && name[m - 1] == '\r') name[m - 1] = 0;
    args[k++] = name;
    if (argument) args[k++] = argument;
    args[k++] = mapped;
    for (size_t i = 1; i < argc; i++) args[k++] = argv[i];
    args[k] = 0;
    return run(name, (char *const *)args, envp, depth + 1);
}

int execve(const char *path, char *const argv[], char *const envp[]) {
    return fail(run(path, argv, envp, 0));
}

// Bionic's exec family does not reach execve() through an interposable call, so each entry point is
// provided here and routed through run().
int execv(const char *path, char *const argv[]) { return fail(run(path, argv, environ, 0)); }

int execvpe(const char *file, char *const argv[], char *const envp[]) {
    for (const char *c = file; *c; c++) if (*c == '/') return fail(run(file, argv, envp, 0));
    if (!*file) return fail(-ENOENT);
    const char *path = env_value(environ, "PATH");
    if (!path) path = "/system/bin:/bin";
    long last = -ENOENT;
    char candidate[PATH_MAX];
    size_t n = length(file);
    // POSIX: components are separated by ':'; an empty component (leading, trailing or "::", or PATH="") is ".".
    for (;;) {
        const char *end = path;
        while (*end && *end != ':') end++;
        size_t dir = (size_t)(end - path), o = 0;
        if (dir == 0) candidate[o++] = '.';
        if (dir + n + 2 >= PATH_MAX) {
            last = -ENAMETOOLONG;        // skip the whole over-long component, never a truncated one
        } else {
            for (const char *p = path; p < end; p++) candidate[o++] = *p;
            candidate[o++] = '/';
            for (size_t i = 0; i <= n; i++) candidate[o + i] = file[i];
            long error = run(candidate, argv, envp, 0);
            if (error == -EACCES) last = error;
            else if (error != -ENOENT && error != -20 /* ENOTDIR */) return fail(error);
        }
        if (!*end) break;
        path = end + 1;
    }
    return fail(last);
}

int execvp(const char *file, char *const argv[]) { return execvpe(file, argv, environ); }

// Collects the variadic argument list. If MAX_ARGS is reached, the next argument must be the terminating NULL;
// otherwise the call fails with E2BIG (and execle's environment pointer is never misread).
#define COLLECT(first, args, count, extra)                                     \
    __builtin_va_list ap;                                                      \
    __builtin_va_start(ap, first);                                             \
    const char *args[MAX_ARGS + 1];                                            \
    size_t count = 0;                                                          \
    args[count++] = first;                                                     \
    while (count < MAX_ARGS && (args[count] = __builtin_va_arg(ap, const char *))) count++; \
    if (count == MAX_ARGS && __builtin_va_arg(ap, const char *)) { __builtin_va_end(ap); return fail(-E2BIG); } \
    args[count] = 0;                                                           \
    extra                                                                      \
    __builtin_va_end(ap);

int execl(const char *path, const char *arg0, ...) {
    COLLECT(arg0, args, count, )
    return fail(run(path, (char *const *)args, environ, 0));
}

int execlp(const char *file, const char *arg0, ...) {
    COLLECT(arg0, args, count, )
    return execvpe(file, (char *const *)args, environ);
}

int execle(const char *path, const char *arg0, ...) {
    COLLECT(arg0, args, count, char *const *envp = __builtin_va_arg(ap, char *const *);)
    return fail(run(path, (char *const *)args, envp, 0));
}
