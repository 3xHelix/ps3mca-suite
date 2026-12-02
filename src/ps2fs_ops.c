/* ps2fs_ops.c - FUSE callbacks: thin glue over ps2fs_core. */
#define _GNU_SOURCE
#define FUSE_USE_VERSION 31
#include "ps2fs_ops.h"
#include "ps2fs_core.h"
#include <stdlib.h>
#include <stdint.h>
#include <signal.h>
#include <pthread.h>
#include <errno.h>
#include <fcntl.h>
#include <syslog.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <sys/stat.h>
#include <sys/statvfs.h>

int ps2fs_ready_fd = -1;

static void to_stat(const ps2fs_node_t *n, struct stat *st)
{
    memset(st, 0, sizeof(*st));
    st->st_mode = n->is_dir ? S_IFDIR | 0755 : S_IFREG | 0644;
    st->st_nlink = n->is_dir ? 2 : 1;
    st->st_size = n->is_dir ? 0 : n->de.length;
    st->st_blksize = 1024;
    st->st_blocks = (st->st_size + 1023) / 1024 * 2;
    st->st_mtime = st->st_atime = st->st_ctime = ps2fs_time(n->de.modified);
    st->st_uid = getuid();
    st->st_gid = getgid();
}

static int file(const char *path, ps2fs_node_t *n)
{
    int r = ps2fs_lookup(path, n);
    return r ? r : n->is_dir ? -EISDIR : 0;
}

#ifdef __GLIBC__
static ssize_t to_syslog(void *c, const char *buf, size_t n)
{
    (void)c;
    syslog(LOG_WARNING, "%.*s", (int)n, buf);
    return (ssize_t)n;
}

static int stderr_to_syslog(void)
{
    cookie_io_functions_t io = { .write = to_syslog };
    FILE *f = fopencookie(NULL, "w", io);

    if (f) {
        setvbuf(f, NULL, _IOLBF, 512);
        stderr = f;
    }
    return 0;
}
#else
/* Elsewhere (musl) stderr cannot be replaced: fd 2 becomes a pipe that a thread reads. */
static pthread_t log_thread;

static void *log_reader(void *arg)
{
    FILE *f = fdopen((int)(intptr_t)arg, "r");
    char line[512];

    while (f && fgets(line, sizeof(line), f))
        syslog(LOG_WARNING, "%s", line);
    if (f)
        fclose(f);
    return NULL;
}

static void log_end(void)
{
    fflush(stderr);
    close(2);                       /* the reader sees the end, after the last message */
    pthread_join(log_thread, NULL);
}

static int stderr_to_syslog(void)
{
    sigset_t all, old;
    int p[2], r;

    if (pipe2(p, O_CLOEXEC) != 0)
        return 0;
    sigfillset(&all);               /* signals are for the FUSE thread */
    pthread_sigmask(SIG_SETMASK, &all, &old);
    r = pthread_create(&log_thread, NULL, log_reader, (void *)(intptr_t)p[0]);
    pthread_sigmask(SIG_SETMASK, &old, NULL);
    if (r == 0) {
        setvbuf(stderr, NULL, _IOLBF, 0);
        dup2(p[1], 2);
        atexit(log_end);
    } else {
        close(p[0]);
    }
    close(p[1]);
    return r == 0;
}
#endif

/* Let go of the caller's terminal/pipes; later messages go to syslog. */
static void go_background(void)
{
    int fd, keep;

    openlog("ps3mca-fuse", LOG_PID, LOG_USER);
    fflush(NULL);
    keep = stderr_to_syslog();      /* fd 2 is in use by it */
    fd = open("/dev/null", O_RDWR);
    if (fd >= 0) {
        dup2(fd, 0);
        dup2(fd, 1);
        if (!keep)
            dup2(fd, 2);
        if (fd > 2)
            close(fd);
    }
    if (chdir("/") != 0)
        syslog(LOG_WARNING, "chdir: %m");
}

static void *op_init(struct fuse_conn_info *c, struct fuse_config *cfg)
{
    (void)c; (void)cfg;
    if (ps2fs_ready_fd >= 0) {
        if (write(ps2fs_ready_fd, "", 1) != 1)
            perror("notify");
        close(ps2fs_ready_fd);
        ps2fs_ready_fd = -1;
        go_background();
    }
    return NULL;
}

static void op_destroy(void *p)
{
    (void)p;
    if (ps2fs_sync())
        fprintf(stderr, "[ps2fs] WARNING: some changes were NOT saved\n");
}

static int op_getattr(const char *path, struct stat *st, struct fuse_file_info *fi)
{
    (void)fi;
    ps2fs_node_t n;
    int r = ps2fs_lookup(path, &n);
    if (r == 0)
        to_stat(&n, st);
    else if (strcmp(path, "/") == 0 && ps2fs_gone()) {
        /* Keep the mount point itself visible, so it does not look deleted.
         * Opening it still fails (op_opendir). */
        memset(&n, 0, sizeof(n));
        n.is_dir = 1;
        to_stat(&n, st);
        st->st_mtime = st->st_atime = st->st_ctime = time(NULL);
        r = 0;
    }
    return r;
}

struct fill { void *buf; fuse_fill_dir_t fn; };

static int fill_cb(const ps2fs_node_t *n, void *arg)
{
    struct fill *f = arg;
    struct stat st;
    char name[33] = {0};
    memcpy(name, n->de.name, 32);
    if (!*name || strchr(name, '/'))
        return 0;                       /* not representable on Linux */
    to_stat(n, &st);
    return f->fn(f->buf, name, &st, 0, 0);
}

static int op_readdir(const char *path, void *buf, fuse_fill_dir_t fn, off_t off,
                      struct fuse_file_info *fi, enum fuse_readdir_flags fl)
{
    (void)off; (void)fi; (void)fl;
    ps2fs_node_t n;
    struct fill f = { buf, fn };
    int r = ps2fs_lookup(path, &n);
    if (r)
        return r;
    if (!n.is_dir)
        return -ENOTDIR;
    fn(buf, ".", NULL, 0, 0);
    fn(buf, "..", NULL, 0, 0);
    return ps2fs_readdir(&n, fill_cb, &f);
}

static int op_opendir(const char *path, struct fuse_file_info *fi)
{
    (void)fi;
    ps2fs_node_t n;
    int r = ps2fs_lookup(path, &n);
    return r ? r : n.is_dir ? 0 : -ENOTDIR;
}

static int op_open(const char *path, struct fuse_file_info *fi)
{
    (void)fi;
    ps2fs_node_t n;
    return file(path, &n);
}

static int op_read(const char *path, char *buf, size_t size, off_t off,
                   struct fuse_file_info *fi)
{
    (void)fi;
    ps2fs_node_t n;
    int r = file(path, &n);
    return r ? r : ps2fs_read(&n, buf, size, off);
}

static int op_write(const char *path, const char *buf, size_t size, off_t off,
                    struct fuse_file_info *fi)
{
    (void)fi;
    ps2fs_node_t n;
    int r = file(path, &n);
    return r ? r : ps2fs_write(&n, buf, size, off);
}

static int op_truncate(const char *path, off_t size, struct fuse_file_info *fi)
{
    (void)fi;
    ps2fs_node_t n;
    int r = file(path, &n);
    return r ? r : ps2fs_truncate(&n, size);
}

static int op_create(const char *path, mode_t mode, struct fuse_file_info *fi)
{
    (void)mode; (void)fi;
    return ps2fs_create(path, 0);
}

static int op_mkdir(const char *path, mode_t mode)
{
    (void)mode;
    return ps2fs_create(path, 1);
}

static int op_unlink(const char *path) { return ps2fs_remove(path, 0); }
static int op_rmdir(const char *path)  { return ps2fs_remove(path, 1); }

static int op_rename(const char *from, const char *to, unsigned int flags)
{
    if (flags & ~1u)                    /* only RENAME_NOREPLACE */
        return -EINVAL;
    return ps2fs_rename(from, to, flags & 1);
}

static int op_flush(const char *path, struct fuse_file_info *fi)
{
    (void)path; (void)fi;
    /* so close() reports write errors */
    return ps2fs_sync();
}

static int op_fsync(const char *path, int ds, struct fuse_file_info *fi)
{
    (void)path; (void)ds; (void)fi;
    return ps2fs_sync();
}

static int op_utimens(const char *path, const struct timespec ts[2],
                      struct fuse_file_info *fi)
{
    (void)fi;
    ps2fs_node_t n;
    int r = ps2fs_lookup(path, &n);
    if (r || ts[1].tv_nsec == UTIME_OMIT)
        return r;
    r = ps2fs_set_mtime(&n, ts[1].tv_nsec == UTIME_NOW ? time(NULL) : ts[1].tv_sec);
    return r;                           /* saved by the next flush or unmount */
}

/* The card has no owners or Unix permissions; accept so cp -p works. */
static int op_chmod(const char *p, mode_t m, struct fuse_file_info *fi)
{
    (void)m;
    struct stat st;
    return op_getattr(p, &st, fi);
}

static int op_chown(const char *p, uid_t u, gid_t g, struct fuse_file_info *fi)
{
    (void)u; (void)g;
    struct stat st;
    return op_getattr(p, &st, fi);
}

static int op_statfs(const char *path, struct statvfs *st)
{
    (void)path;
    if (ps2fs_gone())
        return -ENODEV;
    uint32_t total, avail;
    ps2fs_usage(&total, &avail);
    memset(st, 0, sizeof(*st));
    st->f_bsize = st->f_frsize = 1024;
    st->f_blocks = total;
    st->f_bfree = st->f_bavail = avail;
    st->f_namemax = PS2FS_NAME_MAX;
    return 0;
}

static const struct fuse_operations ops = {
    .init = op_init, .destroy = op_destroy, .getattr = op_getattr,
    .opendir = op_opendir, .readdir = op_readdir, .open = op_open, .read = op_read, .write = op_write,
    .truncate = op_truncate, .create = op_create, .mkdir = op_mkdir,
    .unlink = op_unlink, .rmdir = op_rmdir, .rename = op_rename,
    .flush = op_flush, .fsync = op_fsync, .fsyncdir = op_fsync,
    .utimens = op_utimens, .chmod = op_chmod, .chown = op_chown,
    .statfs = op_statfs,
};

const struct fuse_operations *ps2fs_get_operations(void) { return &ops; }
