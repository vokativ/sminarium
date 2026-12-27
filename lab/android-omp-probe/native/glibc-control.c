#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <gnu/libc-version.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/auxv.h>
#include <sys/utsname.h>
#include <unistd.h>

static void *thread_main(void *unused) { (void)unused; return NULL; }
int main(void) {
    struct utsname system;
    if (uname(&system)) return 2;
    printf("glibc=%s kernel=%s machine=%s uid=%lu sysconf_pagesize=%ld auxv_pagesize=%lu\n",
           gnu_get_libc_version(), system.release, system.machine, (unsigned long)getuid(),
           sysconf(_SC_PAGESIZE), getauxval(AT_PAGESZ));
    fflush(stdout);
    const size_t sizes[] = {8, 1024, 4096, 16384, 65536};
    for (size_t i = 0; i < sizeof(sizes)/sizeof(sizes[0]); ++i) {
        unsigned char *data = malloc(sizes[i]);
        if (!data) return 3;
        data[0] = 7; data[sizes[i]-1] = 9;
        if (data[sizes[i]-1] != 9) return 4;
        free(data);
    }
    pthread_t thread;
    int error = pthread_create(&thread, NULL, thread_main, NULL);
    printf("pthread_create=%d\n", error);
    if (error) return 5;
    if (pthread_join(thread, NULL)) return 6;
    void *handle = dlopen("libm.so.6", RTLD_NOW);
    if (!handle || !dlsym(handle, "cos")) { fprintf(stderr, "dlopen_error=%s\n", dlerror()); return 7; }
    dlclose(handle);
    char executable[4096]; ssize_t count = readlink("/proc/self/exe", executable, sizeof(executable)-1);
    if (count >= 0) { executable[count] = 0; printf("proc_self_exe=%s\n", executable); }
    else printf("proc_self_exe_errno=%d\n", errno);
    puts("GLIBC_CONTROL_OK allocation threading dlopen");
    return 0;
}
