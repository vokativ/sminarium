// musl --preload compatibility shim for OMP inside an Android app:
//  1. Bun picks the module loader from the *resolved* file extension, so a pi_natives.linux-arm64.node
//     symlink to the packaged lib*.so is parsed as JavaScript. When path resolution yields
//     $AUTHLAB_NODE_REAL, report $AUTHLAB_NODE_ALIAS (the .node symlink); the kernel still maps the
//     real, executable file.
//  2. Android forbids apps from enumerating interfaces over netlink, so getifaddrs() fails and OMP's
//     OAuth callback server (which checks for IPv6 loopback first) reports "port in use". If the real
//     call fails, return the loopback interface only.
//  3. musl resolves names through /etc/resolv.conf, which Android does not have and an app cannot
//     create. For non-numeric hosts other than localhost, getaddrinfo() queries the servers in
//     $AUTHLAB_DNS (comma-separated, from Android's LinkProperties) directly over UDP.
// Built without libc; environ, __errno_location, malloc/free, dlsym and the socket/resolver helpers
// come from musl at load time.
typedef long ssize_t;
typedef unsigned long size_t;
extern char **environ;
extern int *__errno_location(void);
extern void *malloc(size_t);
extern void free(void *);
extern void *dlsym(void *, const char *);
#define RTLD_NEXT ((void *)-1)

#define SYS_openat 56
#define SYS_close 57
#define SYS_readlinkat 78
#define AT_FDCWD (-100)
#define O_PATH 010000000
#define O_CLOEXEC 02000000

static long sys4(long n, long a, long b, long c, long d) {
    register long x0 __asm__("x0") = a; register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c; register long x3 __asm__("x3") = d;
    register long x8 __asm__("x8") = n;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x1), "r"(x2), "r"(x3), "r"(x8) : "memory");
    return x0;
}

static const char *env(const char *name) {
    for (char **e = environ; e && *e; e++) {
        const char *p = *e, *q = name;
        while (*q && *p == *q) { p++; q++; }
        if (!*q && *p == '=') return p + 1;
    }
    return 0;
}

static int same(const char *a, long n, const char *b) {
    long i = 0;
    for (; i < n && b[i]; i++) if (a[i] != b[i]) return 0;
    return i == n && !b[i];
}

static long alias(char *buf, long n, size_t size) {
    const char *real = env("AUTHLAB_NODE_REAL"), *fake = env("AUTHLAB_NODE_ALIAS");
    if (n > 0 && real && fake && same(buf, n, real)) {
        long m = 0;
        while (fake[m] && (size_t)m < size) { buf[m] = fake[m]; m++; }
        return m;
    }
    return n;
}

ssize_t readlinkat(int dirfd, const char *path, char *buf, size_t size) {
    long n = sys4(SYS_readlinkat, dirfd, (long)path, (long)buf, (long)size);
    if (n < 0) { *__errno_location() = (int)-n; return -1; }
    return alias(buf, n, size);
}

ssize_t readlink(const char *path, char *buf, size_t size) { return readlinkat(AT_FDCWD, path, buf, size); }

// musl's realpath resolves via /proc/self/fd internally (not through readlink's PLT), so replace it.
char *realpath(const char *path, char *resolved) {
    // realpath(path, NULL) must return malloc'd memory: callers free() it.
    char *out = resolved ? resolved : (char *)malloc(4096);
    if (!out) { *__errno_location() = 12; return 0; }
    long fd = sys4(SYS_openat, AT_FDCWD, (long)path, O_PATH | O_CLOEXEC, 0);
    if (fd < 0) { if (!resolved) free(out); *__errno_location() = (int)-fd; return 0; }
    char proc[32] = "/proc/self/fd/";
    long i = 14, v = fd; char digits[20]; int d = 0;
    do { digits[d++] = '0' + v % 10; v /= 10; } while (v);
    while (d) proc[i++] = digits[--d];
    proc[i] = 0;
    long n = sys4(SYS_readlinkat, AT_FDCWD, (long)proc, (long)out, 4095);
    sys4(SYS_close, fd, 0, 0, 0);
    if (n < 0) { if (!resolved) free(out); *__errno_location() = (int)-n; return 0; }
    n = alias(out, n, 4095);
    out[n] = 0;
    return out;
}

struct ifaddrs {
    struct ifaddrs *ifa_next; char *ifa_name; unsigned ifa_flags;
    void *ifa_addr, *ifa_netmask, *ifa_ifu, *ifa_data;
};
struct in4 { unsigned short family, port; unsigned addr; unsigned char zero[8]; };
struct in6 { unsigned short family, port; unsigned flowinfo; unsigned char addr[16]; unsigned scope; };
struct loopback { struct ifaddrs v4, v6; struct in4 a4, m4; struct in6 a6, m6; };
static char lo_name[] = "lo";

int getifaddrs(struct ifaddrs **out) {
    int (*real)(struct ifaddrs **) = (int (*)(struct ifaddrs **))dlsym(RTLD_NEXT, "getifaddrs");
    if (real && real(out) == 0) return 0;
    struct loopback *l = (struct loopback *)malloc(sizeof *l);
    if (!l) { *__errno_location() = 12; return -1; }
    char *p = (char *)l;
    for (unsigned long i = 0; i < sizeof *l; i++) p[i] = 0;
    l->a4.family = l->m4.family = 2; l->a4.addr = 0x0100007f; l->m4.addr = 0x000000ff;   // 127.0.0.1/8
    l->a6.family = l->m6.family = 10; l->a6.addr[15] = 1;                                 // ::1/128
    for (int i = 0; i < 16; i++) l->m6.addr[i] = 0xff;
    unsigned flags = 0x1 | 0x8 | 0x40;                                                    // UP|LOOPBACK|RUNNING
    l->v4 = (struct ifaddrs){ &l->v6, lo_name, flags, &l->a4, &l->m4, 0, 0 };
    l->v6 = (struct ifaddrs){ 0, lo_name, flags, &l->a6, &l->m6, 0, 0 };
    *out = &l->v4;
    return 0;
}

void freeifaddrs(struct ifaddrs *list) {
    if (list && list->ifa_name == lo_name) { free(list); return; }
    void (*real)(struct ifaddrs *) = (void (*)(struct ifaddrs *))dlsym(RTLD_NEXT, "freeifaddrs");
    if (real) real(list);
}

// ---- 3. getaddrinfo via $AUTHLAB_DNS -------------------------------------------------------------
struct addrinfo {
    int ai_flags, ai_family, ai_socktype, ai_protocol;
    unsigned ai_addrlen; void *ai_addr; char *ai_canonname; struct addrinfo *ai_next;
};
struct pollfd { int fd; short events, revents; };
extern int socket(int, int, int);
extern long sendto(int, const void *, unsigned long, int, const void *, unsigned);
extern long recv(int, void *, unsigned long, int);
extern int poll(struct pollfd *, unsigned long, int);
extern int close(int);
extern int inet_pton(int, const char *, void *);
extern int res_mkquery(int, const char *, int, int, const unsigned char *, int, const unsigned char *, unsigned char *, int);

#define AF_INET 2
#define AF_INET6 10
#define AI_NUMERICHOST 0x04
#define EAI_NONAME (-2)
#define EAI_AGAIN (-3)
#define EAI_MEMORY (-10)
static char dns_marker[] = "authlab-dns";
struct node { struct addrinfo ai; union { struct in4 v4; struct in6 v6; } sa; };

static int is_numeric(const char *h) {
    unsigned char tmp[16];
    return inet_pton(AF_INET, h, tmp) == 1 || inet_pton(AF_INET6, h, tmp) == 1;
}

static int is_localhost(const char *h) {
    const char *l = "localhost"; int i = 0;
    for (; l[i]; i++) { char c = h[i]; if (c >= 'A' && c <= 'Z') c += 32; if (c != l[i]) return 0; }
    return h[i] == 0 || (h[i] == '.' && h[i + 1] == 0);
}

static int parse_port(const char *service, unsigned short *port) {
    unsigned v = 0;
    if (!service) { *port = 0; return 1; }
    if (!*service) return 0;
    for (const char *p = service; *p; p++) { if (*p < '0' || *p > '9' || v > 65535) return 0; v = v * 10 + (*p - '0'); }
    if (v > 65535) return 0;
    *port = (unsigned short)((v >> 8) | ((v & 0xff) << 8));
    return 1;
}

static long skip_name(const unsigned char *m, long n, long i) {
    while (i < n) {
        unsigned char c = m[i];
        if (c == 0) return i + 1;
        if ((c & 0xc0) == 0xc0) return i + 2;
        i += c + 1;
    }
    return -1;
}

// One query (A=1, AAAA=28) against each configured server until one answers; appends nodes.
static int query(const char *name, int type, const struct addrinfo *hints, unsigned short port,
                 struct addrinfo **head, struct addrinfo **tail) {
    unsigned char q[512], a[1500];
    int qlen = res_mkquery(0, name, 1, type, 0, 0, 0, q, sizeof q);
    if (qlen <= 0) return 0;
    const char *list = env("AUTHLAB_DNS");
    if (!list) return 0;
    char server[64];
    while (*list) {
        int k = 0;
        while (*list && *list != ',' && k < 63) server[k++] = *list++;
        server[k] = 0;
        if (*list == ',') list++;
        struct in4 s4 = { AF_INET, 0x3500, 0, {0} };          // port 53, network order
        struct in6 s6 = { AF_INET6, 0x3500, 0, {0}, 0 };
        int family = inet_pton(AF_INET, server, &s4.addr) == 1 ? AF_INET
                   : inet_pton(AF_INET6, server, s6.addr) == 1 ? AF_INET6 : 0;
        if (!family) continue;
        int fd = socket(family, 2 | 02000000, 0);              // SOCK_DGRAM | SOCK_CLOEXEC
        if (fd < 0) continue;
        long n = -1;
        if (sendto(fd, q, qlen, 0, family == AF_INET ? (void *)&s4 : (void *)&s6, family == AF_INET ? 16 : 28) == qlen) {
            for (int tries = 0; tries < 4; tries++) {
                struct pollfd p = { fd, 1, 0 };
                if (poll(&p, 1, 1500) <= 0) break;
                n = recv(fd, a, sizeof a, 0);
                if (n >= 12 && a[0] == q[0] && a[1] == q[1]) break;
                n = -1;
            }
        }
        close(fd);
        if (n < 12) continue;
        int answers = (a[6] << 8) | a[7];
        long i = skip_name(a, n, 12);
        if (i < 0) return 0;
        i += 4;
        for (int r = 0; r < answers && i > 0 && i + 10 <= n; r++) {
            i = skip_name(a, n, i);
            if (i < 0 || i + 10 > n) break;
            int rtype = (a[i] << 8) | a[i + 1], rlen = (a[i + 8] << 8) | a[i + 9];
            i += 10;
            if (i + rlen > n) break;
            if ((rtype == 1 && rlen == 4) || (rtype == 28 && rlen == 16)) {
                struct node *nd = (struct node *)malloc(sizeof *nd);
                if (!nd) return EAI_MEMORY;
                char *z = (char *)nd;
                for (unsigned long b = 0; b < sizeof *nd; b++) z[b] = 0;
                nd->ai.ai_family = rtype == 1 ? AF_INET : AF_INET6;
                nd->ai.ai_socktype = hints ? hints->ai_socktype : 0;
                nd->ai.ai_protocol = hints ? hints->ai_protocol : 0;
                nd->ai.ai_canonname = dns_marker;
                nd->ai.ai_addr = &nd->sa;
                if (rtype == 1) { nd->sa.v4.family = AF_INET; nd->sa.v4.port = port; char *d = (char *)&nd->sa.v4.addr; for (int b = 0; b < 4; b++) d[b] = a[i + b]; nd->ai.ai_addrlen = 16; }
                else { nd->sa.v6.family = AF_INET6; nd->sa.v6.port = port; for (int b = 0; b < 16; b++) nd->sa.v6.addr[b] = a[i + b]; nd->ai.ai_addrlen = 28; }
                if (*tail) (*tail)->ai_next = &nd->ai; else *head = &nd->ai;
                *tail = &nd->ai;
            }
            i += rlen;
        }
        return 0;                                               // an answering server is authoritative
    }
    return 0;
}

int getaddrinfo(const char *host, const char *service, const struct addrinfo *hints, struct addrinfo **res) {
    int (*real)(const char *, const char *, const struct addrinfo *, struct addrinfo **) =
        (int (*)(const char *, const char *, const struct addrinfo *, struct addrinfo **))dlsym(RTLD_NEXT, "getaddrinfo");
    unsigned short port;
    if (!host || !env("AUTHLAB_DNS") || is_numeric(host) || is_localhost(host)
        || (hints && (hints->ai_flags & AI_NUMERICHOST)) || !parse_port(service, &port))
        return real ? real(host, service, hints, res) : EAI_AGAIN;
    struct addrinfo *head = 0, *tail = 0;
    int family = hints ? hints->ai_family : 0;
    int rc = 0;
    if (family == 0 || family == AF_INET) rc = query(host, 1, hints, port, &head, &tail);
    if (!rc && (family == 0 || family == AF_INET6)) rc = query(host, 28, hints, port, &head, &tail);
    if (rc) return rc;
    if (!head) return EAI_NONAME;
    *res = head;
    return 0;
}

void freeaddrinfo(struct addrinfo *list) {
    if (list && list->ai_canonname == dns_marker) {
        while (list) { struct addrinfo *next = list->ai_next; free(list); list = next; }
        return;
    }
    void (*real)(struct addrinfo *) = (void (*)(struct addrinfo *))dlsym(RTLD_NEXT, "freeaddrinfo");
    if (real) real(list);
}
