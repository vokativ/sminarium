// LD_PRELOAD shim: when a process reads /proc/self/exe and the real target is Codex packaged as
// lib*_exec.so in nativeLibraryDir, return $AUTHLAB_SELF_EXE instead. Codex locates
// codex-code-mode-host next to its own executable, and Android only extracts lib*.so files, so
// the app provides a directory of correctly named symlinks and points AUTHLAB_SELF_EXE at it.
// Built without libc (raw syscalls); `environ` and `__errno` are resolved from Bionic at load time.
typedef long ssize_t;
typedef unsigned long size_t;
extern char **environ;
extern int *__errno(void); // Bionic's errno accessor

#define SYS_readlinkat 78
#define AT_FDCWD (-100)

static long raw_readlinkat(int dirfd, const char *path, char *buf, size_t size) {
    register long x0 __asm__("x0") = dirfd;
    register long x1 __asm__("x1") = (long)path;
    register long x2 __asm__("x2") = (long)buf;
    register long x3 __asm__("x3") = (long)size;
    register long x8 __asm__("x8") = SYS_readlinkat;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x1), "r"(x2), "r"(x3), "r"(x8) : "memory");
    return x0;
}

static int equals(const char *a, const char *b) {
    while (*a && *a == *b) { a++; b++; }
    return *a == *b;
}

static int ends_with(const char *s, long n, const char *suffix) {
    long m = 0;
    while (suffix[m]) m++;
    if (n < m) return 0;
    for (long i = 0; i < m; i++) if (s[n - m + i] != suffix[i]) return 0;
    return 1;
}

static const char *override_path(void) {
    const char *name = "AUTHLAB_SELF_EXE=";
    for (char **e = environ; e && *e; e++) {
        const char *p = *e, *q = name;
        while (*q && *p == *q) { p++; q++; }
        if (!*q) return p;
    }
    return 0;
}

static ssize_t resolve(int dirfd, const char *path, char *buf, size_t size) {
    long n = raw_readlinkat(dirfd, path, buf, size);
    if (n > 0 && equals(path, "/proc/self/exe") && ends_with(buf, n, "/libcodex_exec.so")) {
        const char *replacement = override_path();
        if (replacement) {
            long m = 0;
            while (replacement[m] && (size_t)m < size) { buf[m] = replacement[m]; m++; }
            return m;
        }
    }
    if (n < 0) { *__errno() = (int)-n; return -1; }
    return n;
}

ssize_t readlink(const char *path, char *buf, size_t size) { return resolve(AT_FDCWD, path, buf, size); }
ssize_t readlinkat(int dirfd, const char *path, char *buf, size_t size) { return resolve(dirfd, path, buf, size); }
