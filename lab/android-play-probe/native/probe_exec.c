/* The Play probe's fixture program (docs/PRODUCT_PACKAGING.md section 8.8): it prints "pbaprobe <NAME> ran" and exits 0.
 * Freestanding on purpose: no libc, no dynamic linker, no relocations, about 2 KB. Built twice per module (x86_64 for the emulator,
 * arm64-v8a for a phone) by build.py with Zig as a static PIE, 16 KB page aligned, and shipped as lib<NAME>_exec.so in the module's
 * lib/<abi>/, the same form as the host's programs. It can run directly (execve from nativeLibraryDir) or through
 * /system/bin/linker64 <path>, the way the toolset's exec_compat shim starts programs from app storage. */
#if defined(__x86_64__)
static long sys3(long n, long a, long b, long c) {
    long r;
    __asm__ volatile("syscall" : "=a"(r) : "a"(n), "D"(a), "S"(b), "d"(c) : "rcx", "r11", "memory");
    return r;
}
#define SYS_WRITE 1
#define SYS_EXIT 60
__asm__(".globl _start\n_start:\n xor %rbp,%rbp\n and $-16,%rsp\n call probe_main\n");
#elif defined(__aarch64__)
static long sys3(long n, long a, long b, long c) {
    register long x8 __asm__("x8") = n;
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    __asm__ volatile("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2) : "memory");
    return x0;
}
#define SYS_WRITE 64
#define SYS_EXIT 93
__asm__(".globl _start\n_start:\n mov x29, #0\n bl probe_main\n");
#else
#error "x86_64 or aarch64 only"
#endif

#ifndef PROBE_NAME
#error "build.py passes -DPROBE_NAME"
#endif

static const char message[] = "pbaprobe " PROBE_NAME " ran\n";

__attribute__((noreturn, used)) void probe_main(void) {
    sys3(SYS_WRITE, 1, (long)message, sizeof message - 1);
    for (;;) sys3(SYS_EXIT, 0, 0, 0);
}
