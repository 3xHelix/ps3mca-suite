/* compat_win.h - what ps3mca-cli needs from POSIX, on Windows (MinGW-w64). Included first, via -include,
 * only in the Windows build. Every file is opened in binary mode (see compat_win.c). */
#ifndef COMPAT_WIN_H
#define COMPAT_WIN_H
#ifdef _WIN32

#include <errno.h>
#include <fcntl.h>
#include <io.h>
#include <stdio.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>
#include <stdint.h>
#include <stdarg.h>
#include <pthread.h>           /* clock_gettime, nanosleep */

#ifndef O_CLOEXEC
#define O_CLOEXEC 0
#endif
#ifndef O_NOFOLLOW
#define O_NOFOLLOW 0
#endif
#ifndef O_NONBLOCK
#define O_NONBLOCK 0
#endif
#ifndef O_DIRECTORY
#define O_DIRECTORY 0x40000000     /* open() of a folder fails on Windows; callers treat that as "skip" */
#endif
#ifndef EWOULDBLOCK
#define EWOULDBLOCK EAGAIN
#endif
#ifndef ENOMEDIUM
#define ENOMEDIUM 123
#endif
#ifndef EMEDIUMTYPE
#define EMEDIUMTYPE 124
#endif
#ifndef EDQUOT
#define EDQUOT 122
#endif
#define LOCK_SH 1
#define LOCK_EX 2
#define LOCK_NB 4
#define LOCK_UN 8
#define POSIX_FADV_DONTNEED 4
#define S_ISLNK(m) 0

int     flock(int fd, int op);
ssize_t pread(int fd, void *buf, size_t n, off_t at);
ssize_t pwrite(int fd, const void *buf, size_t n, off_t at);
int     posix_fadvise(int fd, off_t a, off_t b, int advice);
FILE   *open_memstream(char **buf, size_t *len);
int     compat_fclose(FILE *f);
int     vasprintf(char **out, const char *fmt, va_list ap);
int     asprintf(char **out, const char *fmt, ...) __attribute__((format(gnu_printf, 2, 3)));
int     compat_unbuffered_reread(int fd, void (*fn)(const uint8_t *, size_t, void *), void *arg);
void    compat_on_cancel(void (*fn)(int));
int     compat_open(const char *path, int flags, ...);
#define fclose compat_fclose
#define open compat_open             /* always O_BINARY: text mode would turn CR LF into LF */
#define fsync _commit
#define lstat stat
#define timegm _mkgmtime
#define gmtime_r(t, tm) (gmtime_s((tm), (t)) == 0 ? (tm) : NULL)

#endif
#endif
