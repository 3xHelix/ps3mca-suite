/* ps1_fuse.c - read-only mount of a PS1 card. The card is read once, into memory;
 * NAME/save.mcs and NAME/icon.ps1 for each save, and card.mcr for the whole card. */
#define FUSE_USE_VERSION 35
#include "ps1_fuse.h"
#include "ps1fs.h"
#include "mc_backend.h"
#include <errno.h>
#include <fuse.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static uint8_t raw[PS1_SIZE], logical[PS1_SIZE];
static ps1_save_t v[PS1_BLOCKS];
static int nsaves;
static ps1hw_t *hw;
static int ready_fd = -1;

static int usable(int i)
{
    const char *n = v[i].name;
    if (!v[i].ok || !*n || strchr(n, '/') || !strcmp(n, ".") || !strcmp(n, "..") || !strcmp(n, "card.mcr"))
        return 0;
    for (int j = 0; j < i; j++)
        if (!strcmp(n, v[j].name))
            return 0;
    return 1;
}

/* 0 root, 1 card.mcr, 2 folder, 3 save.mcs, 4 icon.ps1, -1 nothing */
static int find(const char *path, int *i)
{
    const char *p = path + 1, *s = strchr(p, '/');
    size_t k = s ? (size_t)(s - p) : strlen(p);

    if (!*p)
        return 0;
    if (!strcmp(p, "card.mcr"))
        return 1;
    for (*i = 0; *i < nsaves; ++*i)
        if (usable(*i) && strlen(v[*i].name) == k && !memcmp(v[*i].name, p, k))
            return !s ? 2 : !strcmp(s, "/save.mcs") ? 3 : !strcmp(s, "/icon.ps1") ? 4 : -1;
    return -1;
}

static int gone(void) { return hw && ps1hw_gone(hw); }

static int p_getattr(const char *path, struct stat *st, struct fuse_file_info *fi)
{
    int i, k = find(path, &i);
    (void)fi;
    if (k < 0)
        return -ENOENT;
    memset(st, 0, sizeof(*st));
    st->st_uid = getuid();
    st->st_gid = getgid();
    st->st_mode = k == 0 || k == 2 ? S_IFDIR | 0555 : S_IFREG | 0444;
    st->st_nlink = k == 0 || k == 2 ? 2 : 1;
    st->st_size = k == 1 ? PS1_SIZE : k == 3 ? (off_t)(PS1_SEC + v[i].n * PS1_BLOCK) : k == 4 ? (off_t)PS1_ICON : 0;
    return 0;
}

static int p_readdir(const char *path, void *buf, fuse_fill_dir_t fill, off_t o, struct fuse_file_info *fi,
                     enum fuse_readdir_flags fl)
{
    int i, k = find(path, &i);
    (void)o; (void)fi; (void)fl;
    if (k != 0 && k != 2)
        return k < 0 ? -ENOENT : -ENOTDIR;
    if (gone())
        return -EIO;
    fill(buf, ".", NULL, 0, 0);
    fill(buf, "..", NULL, 0, 0);
    if (k == 2) {
        fill(buf, "save.mcs", NULL, 0, 0);
        fill(buf, "icon.ps1", NULL, 0, 0);
        return 0;
    }
    fill(buf, "card.mcr", NULL, 0, 0);
    for (i = 0; i < nsaves; i++)
        if (usable(i))
            fill(buf, v[i].name, NULL, 0, 0);
    return 0;
}

static int p_open(const char *path, struct fuse_file_info *fi)
{
    int i;
    if (find(path, &i) < 0)
        return -ENOENT;
    return (fi->flags & O_ACCMODE) != O_RDONLY ? -EROFS : gone() ? -EIO : 0;
}

static int p_read(const char *path, char *out, size_t n, off_t off, struct fuse_file_info *fi)
{
    static uint8_t m[PS1_SEC + PS1_BLOCKS * PS1_BLOCK];
    int i, k = find(path, &i);
    const uint8_t *src = raw;
    size_t size = PS1_SIZE;
    (void)fi;

    if (k != 1 && k != 3 && k != 4)
        return -EISDIR;
    if (gone())
        return -EIO;
    if (k != 1) {
        ps1_mcs_header(&v[i], m);
        ps1_read(logical, &v[i], m + PS1_SEC);
        src = k == 3 ? m : m + PS1_SEC;
        size = k == 3 ? PS1_SEC + (size_t)v[i].n * PS1_BLOCK : PS1_ICON;
    }
    if (off < 0 || (size_t)off >= size)
        return 0;
    if (n > size - (size_t)off)
        n = size - (size_t)off;
    memcpy(out, src + off, n);
    return (int)n;
}

static int p_statfs(const char *path, struct statvfs *s)
{
    (void)path;
    memset(s, 0, sizeof(*s));
    s->f_bsize = s->f_frsize = PS1_BLOCK;
    s->f_blocks = PS1_BLOCKS;
    s->f_bfree = s->f_bavail = (fsblkcnt_t)ps1_free_blocks(raw);
    s->f_namemax = PS1_NAME;
    s->f_flag = ST_RDONLY;
    return 0;
}

static void *p_init(struct fuse_conn_info *c, struct fuse_config *cfg)
{
    (void)c; (void)cfg;
    if (ready_fd >= 0) {
        if (write(ready_fd, "", 1) != 1)
            perror("ready");
        close(ready_fd);
        ready_fd = -1;
    }
    return NULL;
}

static const struct fuse_operations ops = { .getattr = p_getattr, .readdir = p_readdir, .open = p_open,
                                            .read = p_read, .statfs = p_statfs, .init = p_init };

int ps1_load(const uint8_t *image, ps1hw_t *h)
{
    hw = h;
    if (h)
        for (uint32_t s = 0; s < PS1_SECS; s++) {
            int r = ps1hw_read(h, s, raw + s * PS1_SEC);
            if (r)
                return r;
        }
    else
        memcpy(raw, image, PS1_SIZE);
    if (!ps1_formatted(raw)) {
        fprintf(stderr, "No PS1 filesystem found.\n");
        return -EINVAL;
    }
    ps1_logical(raw, logical);
    nsaves = ps1_list(raw, v, 0);
    return 0;
}

int ps1_mount(char *argv0, const char *mnt, int fd)
{
    char *fa[] = { argv0, (char *)mnt, "-f", "-s", "-o", "ro,fsname=ps3mca" };
    ready_fd = fd;
    return fuse_main(6, fa, &ops, NULL);
}
