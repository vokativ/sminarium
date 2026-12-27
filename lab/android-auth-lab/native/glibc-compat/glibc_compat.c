// glibc --preload compatibility shim for Mistral Vibe inside an Android app (Termux's glibc, run through its own loader):
//  1. Android forbids apps from enumerating interfaces over netlink, so getifaddrs() fails. If the real call fails, return the
//     loopback interface only (as omp_compat.c does for musl).
//  2. This glibc reads /etc/resolv.conf and /etc/hosts at hard-coded Termux paths (/data/data/com.termux/...), which do not
//     exist for this app: every lookup fails, "localhost" included. localhost resolves here to 127.0.0.1 and ::1; other
//     non-numeric hosts are looked up directly over UDP at the servers in $AUTHLAB_DNS (comma-separated, from Android's
//     LinkProperties). Numeric hosts and NULL hosts go to glibc's own getaddrinfo.
// Built without libc, like omp_compat.c; environ, __errno_location, malloc/free, dlsym and the socket and resolver helpers
// come from glibc at load time. The struct layouts used here are the same on 64-bit musl and glibc.
typedef long ssize_t;
typedef unsigned long size_t;
extern char **environ;
extern int *__errno_location(void);
extern void *malloc(size_t);
extern void free(void *);
extern void *dlsym(void *, const char *);
#define RTLD_NEXT ((void *)-1)

static const char *env(const char *name) {
    for (char **e = environ; e && *e; e++) {
        const char *p = *e, *q = name;
        while (*q && *p == *q) { p++; q++; }
        if (!*q && *p == '=') return p + 1;
    }
    return 0;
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

// ---- getaddrinfo: localhost, and $AUTHLAB_DNS -------------------------------------------------------------
struct addrinfo {
    int ai_flags, ai_family, ai_socktype, ai_protocol;
    unsigned ai_addrlen; void *ai_addr; char *ai_canonname; struct addrinfo *ai_next;
};
struct pollfd { int fd; short events, revents; };
extern int socket(int, int, int);
extern int connect(int, const void *, unsigned);
extern long send(int, const void *, unsigned long, int);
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

// The DNS port, in host order; a test build points it at a local socket (-DDNS_PORT=<n>), the shipped build keeps 53.
#ifndef DNS_PORT
#define DNS_PORT 53
#endif
#define DNS_PORT_NBO ((unsigned short)(((DNS_PORT) >> 8) | (((DNS_PORT) & 0xff) << 8)))
#define MAX_ANSWERS 32

struct answer { int type; unsigned char addr[16]; };
struct answers { int count; struct answer item[MAX_ANSWERS]; };

// The name at m[i] (labels and compression pointers), lower-cased and dot-joined, into out; *next is the position after it in
// the message. Returns its length, or -1 for a name that runs off the message, loops, has a bad label or does not fit.
static int expand(const unsigned char *m, long n, long i, char *out, int cap, long *next) {
    int len = 0, jumps = 0;
    long after = -1;
    for (;;) {
        if (i < 0 || i >= n) return -1;
        unsigned char c = m[i];
        if (c == 0) { if (after < 0) after = i + 1; break; }
        if ((c & 0xc0) == 0xc0) {
            if (i + 1 >= n || ++jumps > 16) return -1;
            if (after < 0) after = i + 2;
            i = ((c & 0x3f) << 8) | m[i + 1];
            continue;
        }
        if (c & 0xc0) return -1;
        if (i + 1 + c > n || len + c + 2 > cap) return -1;
        for (int k = 0; k < c; k++) { unsigned char ch = m[i + 1 + k]; out[len++] = ch >= 'A' && ch <= 'Z' ? ch + 32 : ch; }
        out[len++] = '.';
        i += c + 1;
    }
    out[len] = 0;
    *next = after;
    return len;
}

static int same(const char *a, const char *b) {
    while (*a && *a == *b) { a++; b++; }
    return *a == *b;
}

// What one datagram is to the query q: 0 = not an answer to it (another id, not a response, another question: ignored and waited
// past), 1 = an answer to use (`out` holds its addresses of the asked type; none is a real "no such name" or "no data"),
// 2 = this server cannot be believed or did not answer (SERVFAIL, REFUSED and the like, truncated, or damaged): try the next one.
static int judge(const unsigned char *q, long qlen, const unsigned char *a, long n, int type, struct answers *out) {
    out->count = 0;
    if (n < 12 || a[0] != q[0] || a[1] != q[1]) return 0;
    if (!(a[2] & 0x80) || ((a[2] >> 3) & 0xf) != 0) return 0;          // QR must be set, opcode must be a standard query's
    if (((a[4] << 8) | a[5]) != 1) return 0;
    char want[300], got[300];
    long qnext, anext;
    if (expand(q, qlen, 12, want, sizeof want, &qnext) < 0 || expand(a, n, 12, got, sizeof got, &anext) < 0) return 0;
    if (!same(want, got) || anext + 4 > n || qnext + 4 > qlen) return 0;
    for (int k = 0; k < 4; k++) if (a[anext + k] != q[qnext + k]) return 0;     // the question's type and class
    if (a[2] & 0x02) return 2;                                          // TC: the answer is cut short
    int rcode = a[3] & 0xf;
    if (rcode == 3) return 1;                                           // NXDOMAIN: the name does not exist
    if (rcode != 0) return 2;
    int records = (a[6] << 8) | a[7];
    char owner[300], current[300], target[300];
    int k;
    for (k = 0; want[k]; k++) current[k] = want[k];
    current[k] = 0;
    long i = anext + 4;
    for (int r = 0; r < records; r++) {
        long next;
        if (expand(a, n, i, owner, sizeof owner, &next) < 0 || next + 10 > n) return 2;
        int rtype = (a[next] << 8) | a[next + 1], rclass = (a[next + 2] << 8) | a[next + 3], rlen = (a[next + 8] << 8) | a[next + 9];
        i = next + 10;
        if (i + rlen > n) return 2;
        if (rclass == 1 && same(owner, current)) {                       // only records the name asked about, along its CNAME chain
            if (rtype == 5) {
                long ignored;
                if (expand(a, n, i, target, sizeof target, &ignored) < 0) return 2;
                for (k = 0; target[k]; k++) current[k] = target[k];
                current[k] = 0;
            } else if (rtype == type && rlen == (type == 1 ? 4 : 16) && out->count < MAX_ANSWERS) {
                out->item[out->count].type = type;
                for (int b = 0; b < rlen; b++) out->item[out->count].addr[b] = a[i + b];
                out->count++;
            }
        }
        i += rlen;
    }
    return 1;
}

// One query (A=1, AAAA=28): the configured servers in order until one gives an answer that can be used. A server that answers
// SERVFAIL, REFUSED, truncated or damaged, or not at all, is skipped; only a server's real answer (addresses, or NXDOMAIN/no data)
// is final. Each socket is connected to its server, so the kernel drops datagrams from anyone else. Appends nodes.
static int query(const char *name, int type, const struct addrinfo *hints, unsigned short port,
                 struct addrinfo **head, struct addrinfo **tail) {
    unsigned char q[512], a[1500];
    int qlen = res_mkquery(0, name, 1, type, 0, 0, 0, q, sizeof q);
    if (qlen <= 0) return 0;
    const char *list = env("AUTHLAB_DNS");
    if (!list) return 0;
    char server[64];
    struct answers found;
    while (*list) {
        int k = 0;
        while (*list && *list != ',' && k < 63) server[k++] = *list++;
        server[k] = 0;
        if (*list == ',') list++;
        struct in4 s4 = { AF_INET, DNS_PORT_NBO, 0, {0} };    // network order
        struct in6 s6 = { AF_INET6, DNS_PORT_NBO, 0, {0}, 0 };
        int family = inet_pton(AF_INET, server, &s4.addr) == 1 ? AF_INET
                   : inet_pton(AF_INET6, server, s6.addr) == 1 ? AF_INET6 : 0;
        if (!family) continue;
        int fd = socket(family, 2 | 02000000, 0);              // SOCK_DGRAM | SOCK_CLOEXEC
        if (fd < 0) continue;
        int verdict = 2;
        if (connect(fd, family == AF_INET ? (void *)&s4 : (void *)&s6, family == AF_INET ? 16 : 28) == 0 && send(fd, q, qlen, 0) == qlen) {
            for (int tries = 0; tries < 4; tries++) {
                struct pollfd p = { fd, 1, 0 };
                if (poll(&p, 1, 1500) <= 0) break;
                long n = recv(fd, a, sizeof a, 0);
                if (n < 0) break;
                int v = judge(q, qlen, a, n, type, &found);
                if (v) { verdict = v; break; }
            }
        }
        close(fd);
        if (verdict != 1) continue;
        for (int r = 0; r < found.count; r++) {
            struct node *nd = (struct node *)malloc(sizeof *nd);
            if (!nd) return EAI_MEMORY;
            char *z = (char *)nd;
            for (unsigned long b = 0; b < sizeof *nd; b++) z[b] = 0;
            nd->ai.ai_family = found.item[r].type == 1 ? AF_INET : AF_INET6;
            nd->ai.ai_socktype = hints ? hints->ai_socktype : 0;
            nd->ai.ai_protocol = hints ? hints->ai_protocol : 0;
            nd->ai.ai_canonname = dns_marker;
            nd->ai.ai_addr = &nd->sa;
            if (found.item[r].type == 1) { nd->sa.v4.family = AF_INET; nd->sa.v4.port = port; char *d = (char *)&nd->sa.v4.addr; for (int b = 0; b < 4; b++) d[b] = found.item[r].addr[b]; nd->ai.ai_addrlen = 16; }
            else { nd->sa.v6.family = AF_INET6; nd->sa.v6.port = port; for (int b = 0; b < 16; b++) nd->sa.v6.addr[b] = found.item[r].addr[b]; nd->ai.ai_addrlen = 28; }
            if (*tail) (*tail)->ai_next = &nd->ai; else *head = &nd->ai;
            *tail = &nd->ai;
        }
        return 0;                                               // an answering server is final
    }
    return EAI_AGAIN;                                           // no server gave a usable answer: a temporary failure, not "no such name"
}

// One node for 127.0.0.1 or ::1, allocated like the resolver's, so freeaddrinfo() below can free it.
static int loopback_node(int family, const struct addrinfo *hints, unsigned short port,
                         struct addrinfo **head, struct addrinfo **tail) {
    struct node *nd = (struct node *)malloc(sizeof *nd);
    if (!nd) return EAI_MEMORY;
    char *z = (char *)nd;
    for (unsigned long b = 0; b < sizeof *nd; b++) z[b] = 0;
    nd->ai.ai_family = family;
    nd->ai.ai_socktype = hints ? hints->ai_socktype : 0;
    nd->ai.ai_protocol = hints ? hints->ai_protocol : 0;
    nd->ai.ai_canonname = dns_marker;
    nd->ai.ai_addr = &nd->sa;
    if (family == AF_INET) { nd->sa.v4.family = AF_INET; nd->sa.v4.port = port; nd->sa.v4.addr = 0x0100007f; nd->ai.ai_addrlen = 16; }
    else { nd->sa.v6.family = AF_INET6; nd->sa.v6.port = port; nd->sa.v6.addr[15] = 1; nd->ai.ai_addrlen = 28; }
    if (*tail) (*tail)->ai_next = &nd->ai; else *head = &nd->ai;
    *tail = &nd->ai;
    return 0;
}

int getaddrinfo(const char *host, const char *service, const struct addrinfo *hints, struct addrinfo **res) {
    int (*real)(const char *, const char *, const struct addrinfo *, struct addrinfo **) =
        (int (*)(const char *, const char *, const struct addrinfo *, struct addrinfo **))dlsym(RTLD_NEXT, "getaddrinfo");
    unsigned short port;
    if (!host || is_numeric(host) || (hints && (hints->ai_flags & AI_NUMERICHOST)) || !parse_port(service, &port))
        return real ? real(host, service, hints, res) : EAI_AGAIN;
    struct addrinfo *head = 0, *tail = 0;
    int family = hints ? hints->ai_family : 0;
    int rc = 0;
    if (is_localhost(host)) {
        if (family == 0 || family == AF_INET) rc = loopback_node(AF_INET, hints, port, &head, &tail);
        if (!rc && (family == 0 || family == AF_INET6)) rc = loopback_node(AF_INET6, hints, port, &head, &tail);
        if (rc) return rc;
        if (!head) return EAI_NONAME;
        *res = head;
        return 0;
    }
    if (!env("AUTHLAB_DNS")) return real ? real(host, service, hints, res) : EAI_AGAIN;
    if (family == 0 || family == AF_INET) rc = query(host, 1, hints, port, &head, &tail);
    if (!rc && (family == 0 || family == AF_INET6)) rc = query(host, 28, hints, port, &head, &tail);
    if (rc == EAI_AGAIN && head) rc = 0;                         // one address family answered; the other's failure is not the lookup's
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
