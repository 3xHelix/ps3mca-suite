/* compat_win.c - Windows versions of the few POSIX calls ps3mca-cli uses. */
#ifdef _WIN32
#include <windows.h>
#include <fcntl.h>
#include <io.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <stdarg.h>
#include <sys/types.h>

#undef fclose
#undef open

/* Binary mode for every open(), fopen() and the standard streams: text mode would change card data. */
int _CRT_fmode = _O_BINARY;

int compat_open(const char *path, int flags, ...)
{
    int mode = 0;
    if (flags & _O_CREAT) {
        va_list ap;
        va_start(ap, flags);
        mode = va_arg(ap, int);
        va_end(ap);
    }
    return _open(path, (flags & ~0x40000000) | _O_BINARY | _O_NOINHERIT, mode & 0600 ? _S_IREAD | _S_IWRITE : _S_IREAD);
}

static void __attribute__((constructor)) binary_std(void)
{
    _set_fmode(_O_BINARY);
    _setmode(0, _O_BINARY);
    _setmode(1, _O_BINARY);
    _setmode(2, _O_BINARY);
}

int flock(int fd, int op)
{
    HANDLE h = (HANDLE)_get_osfhandle(fd);
    OVERLAPPED o = {0};
    if (h == INVALID_HANDLE_VALUE) {
        errno = EBADF;
        return -1;
    }
    if (op & 8)
        return UnlockFileEx(h, 0, MAXDWORD, MAXDWORD, &o) ? 0 : (errno = EINVAL, -1);
    DWORD f = ((op & 2) ? LOCKFILE_EXCLUSIVE_LOCK : 0) | ((op & 4) ? LOCKFILE_FAIL_IMMEDIATELY : 0);
    if (LockFileEx(h, f, 0, MAXDWORD, MAXDWORD, &o))
        return 0;
    errno = GetLastError() == ERROR_LOCK_VIOLATION ? EAGAIN : EINVAL;
    return -1;
}

static ssize_t rw_at(int fd, void *buf, size_t n, off_t at, int write)
{
    HANDLE h = (HANDLE)_get_osfhandle(fd);
    OVERLAPPED o = {0};
    DWORD done = 0;
    o.Offset = (DWORD)((uint64_t)at & 0xffffffffu);
    o.OffsetHigh = (DWORD)((uint64_t)at >> 32);
    if (h == INVALID_HANDLE_VALUE || n > 0x7fffffff) {
        errno = EBADF;
        return -1;
    }
    BOOL ok = write ? WriteFile(h, buf, (DWORD)n, &done, &o) : ReadFile(h, buf, (DWORD)n, &done, &o);
    if (!ok && GetLastError() != ERROR_HANDLE_EOF) {
        errno = GetLastError() == ERROR_DISK_FULL ? ENOSPC : EIO;
        return -1;
    }
    return (ssize_t)done;
}

ssize_t pread(int fd, void *buf, size_t n, off_t at) { return rw_at(fd, buf, n, at, 0); }
ssize_t pwrite(int fd, const void *buf, size_t n, off_t at) { return rw_at(fd, (void *)buf, n, at, 1); }
int posix_fadvise(int fd, off_t a, off_t b, int advice) { (void)fd; (void)a; (void)b; (void)advice; return 0; }

int vasprintf(char **out, const char *fmt, va_list ap)
{
    va_list c;
    va_copy(c, ap);
    int n = vsnprintf(NULL, 0, fmt, c);
    va_end(c);
    if (n < 0 || !(*out = malloc((size_t)n + 1)))
        return -1;
    return vsnprintf(*out, (size_t)n + 1, fmt, ap);
}

int asprintf(char **out, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    int r = vasprintf(out, fmt, ap);
    va_end(ap);
    return r;
}

/* A temporary file in the user's %TEMP%, removed when closed. (Older runtimes' tmpfile() writes to the root of
 * the drive, which needs administrator rights.) */
static FILE *temp_stream(void)
{
    wchar_t dir[MAX_PATH + 1], name[MAX_PATH + 1];
    if (!GetTempPathW(MAX_PATH, dir) || !GetTempFileNameW(dir, L"ps3", 0, name))
        return NULL;
    HANDLE h = CreateFileW(name, GENERIC_READ | GENERIC_WRITE, 0, NULL, CREATE_ALWAYS,
                           FILE_ATTRIBUTE_TEMPORARY | FILE_FLAG_DELETE_ON_CLOSE, NULL);
    if (h == INVALID_HANDLE_VALUE)
        return NULL;
    int fd = _open_osfhandle((intptr_t)h, _O_RDWR | _O_BINARY);
    if (fd < 0) {
        CloseHandle(h);
        return NULL;
    }
    FILE *f = _fdopen(fd, "w+b");
    if (!f)
        _close(fd);
    return f;
}

/* open_memstream: a temporary file whose contents are handed over on fclose. */
static struct { FILE *f; char **buf; size_t *len; } ms[8];

FILE *open_memstream(char **buf, size_t *len)
{
    for (int i = 0; i < 8; i++)
        if (!ms[i].f) {
            FILE *f = temp_stream();
            if (!f)
                return NULL;
            ms[i].f = f, ms[i].buf = buf, ms[i].len = len;
            *buf = NULL;
            *len = 0;
            return f;
        }
    errno = EMFILE;
    return NULL;
}

int compat_fclose(FILE *f)
{
    for (int i = 0; i < 8; i++)
        if (ms[i].f == f) {
            long n;
            int r = 0;
            if (fflush(f) || fseek(f, 0, SEEK_END) || (n = ftell(f)) < 0 || fseek(f, 0, SEEK_SET))
                r = EOF;
            char *b = r ? NULL : malloc((size_t)n + 1);
            if (b && fread(b, 1, (size_t)n, f) == (size_t)n) {
                b[n] = 0;
                *ms[i].buf = b;
                *ms[i].len = (size_t)n;
            } else {
                free(b);
                r = EOF;
            }
            ms[i].f = NULL;
            fclose(f);
            return r;
        }
    return fclose(f);
}

/* Read a file back from the disk itself, past the cache (the counterpart of POSIX_FADV_DONTNEED). */
int compat_unbuffered_reread(int fd, void (*fn)(const uint8_t *, size_t, void *), void *arg)
{
    wchar_t name[32768];
    HANDLE h0 = (HANDLE)_get_osfhandle(fd);
    if (h0 == INVALID_HANDLE_VALUE || !GetFinalPathNameByHandleW(h0, name, 32768, 0))
        return -1;
    HANDLE h = CreateFileW(name, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL,
                           OPEN_EXISTING, FILE_FLAG_NO_BUFFERING | FILE_FLAG_SEQUENTIAL_SCAN, NULL);
    if (h == INVALID_HANDLE_VALUE)
        return -1;
    LARGE_INTEGER size;
    GetFileSizeEx(h, &size);
    const DWORD chunk = 1 << 20;            /* a multiple of every sector size */
    uint8_t *buf = VirtualAlloc(NULL, chunk, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    int64_t left = size.QuadPart;
    int r = buf ? 0 : -1;
    while (!r && left > 0) {
        DWORD got = 0;
        if (!ReadFile(h, buf, chunk, &got, NULL) || got == 0)
            r = -1;
        else {
            size_t use = (size_t)(got < left ? got : left);
            fn(buf, use, arg);
            left -= use;
        }
    }
    if (buf)
        VirtualFree(buf, 0, MEM_RELEASE);
    CloseHandle(h);
    return r;
}

/* Cancelling: Ctrl+C or Ctrl+Break in a console, or a line on stdin (how Studio asks on Windows, since
 * there are no signals to send). The handler only sets a flag; writes check it at safe points only. */
static void (*cancel_fn)(int);

static BOOL WINAPI on_ctrl(DWORD t)
{
    if (cancel_fn && (t == CTRL_C_EVENT || t == CTRL_BREAK_EVENT || t == CTRL_CLOSE_EVENT)) {
        cancel_fn(2);
        return TRUE;
    }
    return FALSE;
}

static DWORD WINAPI stdin_watch(LPVOID p)
{
    char c;
    DWORD n;
    HANDLE in = GetStdHandle(STD_INPUT_HANDLE);
    (void)p;
    if (GetFileType(in) != FILE_TYPE_PIPE)
        return 0;                           /* the null device or a console: nothing to watch */
    while (ReadFile(in, &c, 1, &n, NULL) && n == 1)
        if (c == 'q' || c == '\n') {
            cancel_fn(15);
            return 0;
        }
    return 0;                               /* the pipe closing on its own is not a request */
}

void compat_on_cancel(void (*fn)(int))
{
    cancel_fn = fn;
    SetConsoleCtrlHandler(on_ctrl, TRUE);
    HANDLE t = CreateThread(NULL, 0, stdin_watch, NULL, 0, NULL);
    if (t)
        CloseHandle(t);
}
#endif
