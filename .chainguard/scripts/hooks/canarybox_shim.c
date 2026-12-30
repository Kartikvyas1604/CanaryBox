/*
 * CanaryBox LD_PRELOAD telemetry shim.
 *
 * Fallback kernel-adjacent telemetry for environments where ptrace is
 * restricted (strace unavailable): interposes open/openat/connect/execve
 * in every dynamically-linked process — including plain shell utilities
 * (cat, curl, wget) and native binaries that the Node/Python runtime
 * hooks can never see — and appends the same JSONL shape as the
 * runtime hooks to $CANARYBOX_HOOK_LOG:
 *   {"ts":"<unix-seconds>","op":"shim.openat","target":"<path>",
 *    "flags":"O_WRONLY|O_CREAT","result":"3"}
 *
 * Design constraints:
 *   - No malloc/stdio in the hot path: fixed stack buffers + raw
 *     syscalls for the log write, so interposed libc calls cannot
 *     recurse into the shim (an __thread in_hook guard is belt and
 *     braces).
 *   - Telemetry must never break the host program: every failure path
 *     silently falls through to the real function.
 * Build: gcc -shared -fPIC -O2 -o canarybox_shim.so canarybox_shim.c -ldl
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static __thread int in_hook = 0;

/* Append one JSONL record using raw syscalls (no interposed libc). */
static void record_event(const char *op, const char *target,
                         const char *flags, int result)
{
    const char *log;
    char esc[768];
    char line[1280];
    size_t j = 0;
    const char *p;
    long ts;
    int fd;

    if (in_hook || !op || !target)
        return;
    in_hook = 1;
    do {
        log = getenv("CANARYBOX_HOOK_LOG");
        if (!log || !log[0])
            break;

        /* Minimal JSON escaping: quotes, backslashes, control bytes. */
        for (p = target; *p && j < sizeof(esc) - 4; p++) {
            unsigned char c = (unsigned char)*p;
            if (c == '"' || c == '\\') {
                esc[j++] = '\\';
                esc[j++] = (char)c;
            } else if (c < 0x20) {
                esc[j++] = ' ';
            } else {
                esc[j++] = (char)c;
            }
        }
        esc[j] = '\0';
        ts = time(NULL);

        if (result != -999 && flags && flags[0]) {
            snprintf(line, sizeof(line),
                     "{\"ts\":\"%ld\",\"op\":\"%s\",\"target\":\"%s\","
                     "\"flags\":\"%s\",\"result\":\"%d\"}\n",
                     ts, op, esc, flags, result);
        } else if (result != -999) {
            snprintf(line, sizeof(line),
                     "{\"ts\":\"%ld\",\"op\":\"%s\",\"target\":\"%s\","
                     "\"result\":\"%d\"}\n",
                     ts, op, esc, result);
        } else if (flags && flags[0]) {
            snprintf(line, sizeof(line),
                     "{\"ts\":\"%ld\",\"op\":\"%s\",\"target\":\"%s\","
                     "\"flags\":\"%s\"}\n",
                     ts, op, esc, flags);
        } else {
            snprintf(line, sizeof(line),
                     "{\"ts\":\"%ld\",\"op\":\"%s\",\"target\":\"%s\"}\n",
                     ts, op, esc);
        }

        fd = (int)syscall(SYS_openat, AT_FDCWD, log,
                          O_WRONLY | O_CREAT | O_APPEND, 0600);
        if (fd >= 0) {
            (void)syscall(SYS_write, fd, line, strlen(line));
            (void)syscall(SYS_close, fd);
        }
    } while (0);
    in_hook = 0;
}

/* Render open(2)-style flags exactly like strace prints them. */
static void render_flags(char *out, size_t cap, int oflag)
{
    size_t used = 0;
#define APPEND(F)                                                            \
    do {                                                                     \
        if (oflag & (F)) {                                                   \
            int n = snprintf(out + used, cap - used, "%s%s",                  \
                             used ? "|" : "", #F);                           \
            if (n > 0 && (size_t)n < cap - used)                              \
                used += (size_t)n;                                            \
        }                                                                    \
    } while (0)
    APPEND(O_WRONLY);
    APPEND(O_RDWR);
    APPEND(O_CREAT);
    APPEND(O_TRUNC);
    APPEND(O_APPEND);
#undef APPEND
    if (used == 0)
        snprintf(out, cap, "O_RDONLY");
}

int open(const char *path, int oflag, ...)
{
    static int (*real_open)(const char *, int, ...) = NULL;
    va_list ap;
    mode_t mode = 0;
    int rc;
    char flags[96];

    if (!real_open)
        real_open = (int (*)(const char *, int, ...))dlsym(RTLD_NEXT, "open");
    if (oflag & O_CREAT) {
        va_start(ap, oflag);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }
    rc = (oflag & O_CREAT) ? real_open(path, oflag, mode) : real_open(path, oflag);
    render_flags(flags, sizeof(flags), oflag);
    record_event("shim.open", path, flags, rc);
    return rc;
}

int openat(int dirfd, const char *path, int oflag, ...)
{
    static int (*real_openat)(int, const char *, int, ...) = NULL;
    va_list ap;
    mode_t mode = 0;
    int rc;
    char flags[96];

    if (!real_openat)
        real_openat = (int (*)(int, const char *, int, ...))dlsym(RTLD_NEXT, "openat");
    if (oflag & O_CREAT) {
        va_start(ap, oflag);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }
    rc = (oflag & O_CREAT) ? real_openat(dirfd, path, oflag, mode)
                           : real_openat(dirfd, path, oflag);
    render_flags(flags, sizeof(flags), oflag);
    record_event("shim.openat", path, flags, rc);
    return rc;
}

int connect(int fd, const struct sockaddr *addr, socklen_t len)
{
    static int (*real_connect)(int, const struct sockaddr *, socklen_t) = NULL;
    char target[256];

    if (!real_connect)
        real_connect = (int (*)(int, const struct sockaddr *, socklen_t))
            dlsym(RTLD_NEXT, "connect");
    if (addr) {
        /* Log the ATTEMPT before the call: a blocking connect() to a
         * blackholed address may never return, and the egress attempt
         * itself is the violation. */
        if (addr->sa_family == AF_INET) {
            const struct sockaddr_in *in4 = (const struct sockaddr_in *)addr;
            char ip[INET_ADDRSTRLEN] = {0};
            unsigned short port;
            inet_ntop(AF_INET, &in4->sin_addr, ip, sizeof(ip));
            port = (unsigned short)((in4->sin_port >> 8) & 0xff);
            port |= (unsigned short)(((in4->sin_port & 0xff) << 8));
            snprintf(target, sizeof(target), "%s:%u", ip, (unsigned)port);
            record_event("shim.connect", target, NULL, -999);
        } else if (addr->sa_family == AF_INET6) {
            const struct sockaddr_in6 *in6 = (const struct sockaddr_in6 *)addr;
            char ip[INET6_ADDRSTRLEN] = {0};
            inet_ntop(AF_INET6, &in6->sin6_addr, ip, sizeof(ip));
            snprintf(target, sizeof(target), "[%s]:%u", ip,
                     (unsigned)ntohs(in6->sin6_port));
            record_event("shim.connect", target, NULL, -999);
        } else if (addr->sa_family == AF_UNIX && len > 3) {
            const struct sockaddr_un *un = (const struct sockaddr_un *)addr;
            record_event("shim.connect", un->sun_path, NULL, -999);
        }
    }
    return real_connect(fd, addr, len);
}

int execve(const char *path, char *const argv[], char *const envp[])
{
    static int (*real_execve)(const char *, char *const[], char *const[]) = NULL;
    char target[1024];
    size_t used;

    if (!real_execve)
        real_execve = (int (*)(const char *, char *const[], char *const[]))
            dlsym(RTLD_NEXT, "execve");

    /* execve() replaces the process image on success, so the record must
     * be written BEFORE the real call.  For shells, include the -c
     * command so pipe-to-shell payloads become visible evidence. */
    used = (size_t)snprintf(target, sizeof(target), "%s", path ? path : "");
    if (argv && argv[1] && argv[2] && strcmp(argv[1], "-c") == 0) {
        const char *basename = strrchr(path ? path : "", '/');
        basename = basename ? basename + 1 : (path ? path : "");
        if (strstr(basename, "sh") || strcmp(basename, "bash") == 0) {
            snprintf(target + used, sizeof(target) - used, " -c %.700s", argv[2]);
        }
    }
    record_event("shim.execve", target, NULL, -999);
    return real_execve(path, argv, envp);
}
