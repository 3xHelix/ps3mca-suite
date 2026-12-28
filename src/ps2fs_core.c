/* ps2fs_core.c - PS2 memory card filesystem.
 *
 * Layout: superblock.ifc_list -> indirect FAT clusters -> FAT clusters.
 * A FAT entry with bit 31 set is allocated and its low 31 bits name the next
 * cluster; 0xffffffff ends a chain and bit 31 clear means free. Cluster
 * numbers in the FAT and directories are relative to alloc_offset. */
#include "ps2fs_core.h"
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <stdatomic.h>

#define CS        1024u          /* cluster size */
#define PPC       2u
#define CPB       (MC_PAGES_PER_BLOCK / PPC)
#define FAT_USED  0x80000000u
#define FAT_END   0xffffffffu
#define FAT_FREE  0x7fffffffu
#define NONE      0xffffffffu
#define MAX_FILE  0x7fffffff

/* Flush order on sync: file data, then FAT, then directory entries. */
enum { CLEAN, P_DATA, P_FAT, P_DIR };

static mc_backend_t      *B;
static ps2fs_superblock_t sb;
static uint32_t blocks, maxalloc;
static uint32_t kb = 1;          /* blocks of 16 pages per erase block of the superblock: 1 or 2 */
static uint8_t *cache, *base;    /* current contents / contents on the card */
static uint8_t *loaded;          /* per block: 0, 1 = read, BLANK = see blank() */
static uint8_t *part;            /* per cluster, read-only mounts: read on its own (its block not loaded) */
#define BLANK 2
static uint8_t *dirty;           /* per cluster: P_* */
static int free_on_card(uint32_t c);
static int      rw, poisoned, clean, zeros;
/* Kept by ps2fs_unmount_keep() for the next mount of the same card. */
static struct { mc_backend_t *b; uint32_t blocks; uint8_t *cache, *base, *loaded, *part; } warm;
static atomic_int unsaved;

/* ---- block cache ------------------------------------------------------ */

static int read_block(uint32_t bl, uint8_t *out)
{
    for (int i = 0; i < MC_PAGES_PER_BLOCK; i++) {
        int r = mc_read_page(B, bl * MC_PAGES_PER_BLOCK + i, out + i * MC_PAGE_SIZE);
        if (r)
            return r;
    }
    return 0;
}

/* Pointer to an absolute cluster in the cache, or NULL on I/O error. Read-only mounts read
 * just that cluster (2 pages, not 16: a look at a card reads a fifth as much); writable ones the
 * whole block, as writing compares and rewrites whole blocks. */
static uint8_t *get(uint32_t c)
{
    uint32_t bl = c / CPB;
    if (bl >= blocks)
        return NULL;
    if (!loaded[bl] && !rw && part) {
        if (!part[c]) {
            uint8_t *p = base + (size_t)c * CS;
            for (uint32_t i = 0; i < PPC; i++)
                if (mc_read_page(B, c * PPC + i, p + i * MC_PAGE_SIZE))
                    return NULL;
            memcpy(cache + (size_t)c * CS, p, CS);
            part[c] = 1;
        }
        return cache + (size_t)c * CS;
    }
    if (!loaded[bl]) {
        uint8_t *p = base + (size_t)bl * MC_BLOCK_SIZE;
        if (read_block(bl, p))
            return NULL;
        memcpy(cache + (size_t)bl * MC_BLOCK_SIZE, p, MC_BLOCK_SIZE);
        loaded[bl] = 1;
    }
    return cache + (size_t)c * CS;
}

static int unused_on_card(uint32_t bl);

/* A block nothing on the card uses need not be read before it is filled: whatever is in
 * it belongs to no one. It is taken to be blank (0xff), and stays so marked until it is
 * written; the check that the card still holds what was read does not apply to it. */
static int blank(uint32_t bl)
{
    if (loaded[bl] || !unused_on_card(bl))
        return loaded[bl] == BLANK;
    memset(base + (size_t)bl * MC_BLOCK_SIZE, 0xff, MC_BLOCK_SIZE);
    memset(cache + (size_t)bl * MC_BLOCK_SIZE, 0xff, MC_BLOCK_SIZE);
    loaded[bl] = BLANK;
    return 1;
}

static void mark(uint32_t c, int prio)
{
    atomic_store(&unsaved, 1);
    if (dirty[c] < prio)
        dirty[c] = (uint8_t)prio;
}

int ps2fs_unsaved(void) { return atomic_load(&unsaved); }

/* Once the card has been out, even cached data may be out of date. */
static int gone(void) { return B->gone && B->gone(B->ctx); }
int ps2fs_gone(void) { return gone(); }

static int can_write(void)
{
    if (gone())
        return -ENODEV;
    return !rw ? -EROFS : poisoned ? -EIO : 0;
}

int ps2fs_direct;

/* Nothing on the card itself refers to any cluster of this block. Judged by the table as
 * it is on the card, not by what is waiting to be written. */
static int free_on_card(uint32_t c)
{
    if (c < sb.alloc_offset || c - sb.alloc_offset >= sb.alloc_end)
        return 0;
    uint32_t n = c - sb.alloc_offset, i = n / 256, ind = i / 256 < 32 ? sb.ifc_list[i / 256] : 0, f, v;
    if (!ind || !get(ind))          /* loads the card's copy too */
        return 0;
    memcpy(&f, base + (size_t)ind * CS + i % 256 * 4, 4);
    if (!f || !get(f))
        return 0;
    memcpy(&v, base + (size_t)f * CS + n % 256 * 4, 4);
    return !(v & FAT_USED);
}

static int unused_on_card(uint32_t bl)
{
    for (uint32_t c = bl * CPB; c < (bl + 1) * CPB; c++)
        if (!free_on_card(c))
            return 0;
    return 1;
}

/* Whether cluster c is written in pass `prio`. A cluster the card's table still has as
 * free goes in the first pass, whatever it holds: nothing on the card can lead to it yet,
 * and this way it is there before anything does (a new folder before its entry). */
static int due(uint32_t c, int prio)
{
    return dirty[c] && (dirty[c] <= prio || free_on_card(c));
}

static uint32_t count_free(void);

int ps2fs_free_block(uint32_t *out)
{
    count_free();                   /* loads the whole table */
    for (uint32_t bl = blocks; bl-- > 1;) {
        uint32_t e = bl / kb;
        int bad = e == sb.backup_block1 || e == sb.backup_block2;
        for (int i = 0; !bad && i < 32; i++)
            bad = sb.bad_block_list[i] == e;
        if (!bad && unused_on_card(bl) && (kb == 1 || unused_on_card(bl ^ 1))) {
            *out = bl;
            return 0;
        }
    }
    return -ENOSPC;
}

/* Cards that erase 32 pages at a time: both halves of an erase block in one write, with
 * the same rules as below. */
static int sync_pairs(int prio, int *wrote)
{
    static uint8_t img[2 * MC_BLOCK_SIZE], now[MC_BLOCK_SIZE];
    int r;

    for (uint32_t e = 0; e < blocks / 2; e++) {
        int changed = 0;
        for (uint32_t h = 0; h < 2; h++) {
            uint32_t bl = 2 * e + h;
            if (!loaded[bl])
                continue;
            uint8_t *c = cache + (size_t)bl * MC_BLOCK_SIZE, *o = base + (size_t)bl * MC_BLOCK_SIZE;
            uint8_t *im = img + h * MC_BLOCK_SIZE;
            memcpy(im, o, MC_BLOCK_SIZE);
            for (uint32_t i = 0; i < CPB; i++)
                if (due(bl * CPB + i, prio))
                    memcpy(im + i * CS, c + i * CS, CS);
            changed |= memcmp(im, o, MC_BLOCK_SIZE) != 0;
        }
        if (!changed)
            continue;
        for (uint32_t h = 0; h < 2; h++) {     /* the half nobody looked at yet, as it is */
            uint32_t bl = 2 * e + h;
            if (loaded[bl])
                continue;
            uint8_t *o = base + (size_t)bl * MC_BLOCK_SIZE;
            if (!blank(bl)) {
                if ((r = read_block(bl, o)))
                    return r;
                memcpy(cache + (size_t)bl * MC_BLOCK_SIZE, o, MC_BLOCK_SIZE);
                loaded[bl] = 1;
            }
            memcpy(img + h * MC_BLOCK_SIZE, o, MC_BLOCK_SIZE);
        }
        int direct = ps2fs_direct && prio == P_DATA && unused_on_card(2 * e) && unused_on_card(2 * e + 1);
        for (uint32_t h = 0; !direct && h < 2; h++) {
            uint32_t bl = 2 * e + h;
            if (loaded[bl] == BLANK && unused_on_card(bl))
                continue;
            if ((r = read_block(bl, now)))
                return r;
            if (memcmp(now, base + (size_t)bl * MC_BLOCK_SIZE, MC_BLOCK_SIZE) != 0) {
                fprintf(stderr, "[ps2fs] card changed under us (block %u)\n", bl);
                return -EIO;
            }
        }
        r = direct ? B->write_eblock(B->ctx, e, img, 0, 0) :
                     B->write_eblock(B->ctx, e, img, sb.backup_block1, sb.backup_block2);
        if (r)
            return r;
        memcpy(base + (size_t)2 * e * MC_BLOCK_SIZE, img, sizeof(img));
        loaded[2 * e] = loaded[2 * e + 1] = 1;
        *wrote = 1;
    }
    return 0;
}

int ps2fs_sync(void)
{
    uint8_t now[MC_BLOCK_SIZE], img[MC_BLOCK_SIZE];
    int r = 0, wrote = 0;

    if (!rw)
        return 0;
    if (gone() && atomic_load(&unsaved))
        poisoned = 1;
    if (poisoned)
        return -EIO;
    for (int prio = P_DATA; prio <= P_DIR; prio++) {
        if (kb == 2 && B->write_eblock) {
            if (sync_pairs(prio, &wrote)) {
                fprintf(stderr, "[ps2fs] write error: refusing further writes\n");
                poisoned = 1;
                return -EIO;
            }
        }
        for (uint32_t bl = 0; !(kb == 2 && B->write_eblock) && bl < blocks; bl++) {
            if (!loaded[bl])
                continue;
            uint8_t *c = cache + (size_t)bl * MC_BLOCK_SIZE;
            uint8_t *o = base + (size_t)bl * MC_BLOCK_SIZE;
            /* Blocks can mix data, FAT and directories: in each pass write
             * only the clusters whose turn has come. */
            memcpy(img, o, MC_BLOCK_SIZE);
            for (uint32_t i = 0; i < CPB; i++)
                if (due(bl * CPB + i, prio))
                    memcpy(img + i * CS, c + i * CS, CS);
            if (memcmp(img, o, MC_BLOCK_SIZE) != 0) {
                /* Never overwrite anything we did not expect to find there:
                 * this catches a swapped or externally modified card. */
                int direct = ps2fs_direct && prio == P_DATA && unused_on_card(bl) &&
                             (kb == 1 || unused_on_card(bl ^ 1));
                int unread = loaded[bl] == BLANK && unused_on_card(bl);
                r = direct || unread ? 0 : read_block(bl, now);
                if (r == 0 && !direct && !unread && memcmp(now, o, MC_BLOCK_SIZE) != 0) {
                    fprintf(stderr, "[ps2fs] card changed under us (block %u)\n", bl);
                    r = -EIO;
                }
                if (r == 0)
                    r = direct ? B->write_block(B->ctx, bl, img, 0, 0) :
                        B->write_block(B->ctx, bl, img, sb.backup_block1, sb.backup_block2);
                if (r) {
                    fprintf(stderr, "[ps2fs] write error: refusing further writes\n");
                    poisoned = 1;
                    return -EIO;
                }
                memcpy(o, img, MC_BLOCK_SIZE);
                loaded[bl] = 1;
                wrote = 1;
            }
        }
        if (wrote && B->sync(B->ctx)) {
            poisoned = 1;
            return -EIO;
        }
        wrote = 0;
    }
    memset(dirty, CLEAN, (size_t)blocks * CPB);
    atomic_store(&unsaved, 0);
    return 0;
}

/* ---- FAT -------------------------------------------------------------- */

static uint32_t *fat_slot(uint32_t c, uint32_t *abs)
{
    uint32_t i = c / 256, j = i / 256;
    if (c >= sb.alloc_end || j >= 32 || !sb.ifc_list[j])
        return NULL;
    uint8_t *ind = get(sb.ifc_list[j]);
    if (!ind)
        return NULL;
    *abs = ((uint32_t *)(void *)ind)[i % 256];
    uint8_t *f = get(*abs);
    return f ? (uint32_t *)(void *)f + c % 256 : NULL;
}

static int fat_get(uint32_t c, uint32_t *v)
{
    uint32_t a, *p = fat_slot(c, &a);
    if (!p)
        return -EIO;
    *v = *p;
    return 0;
}

static int fat_set(uint32_t c, uint32_t v)
{
    uint32_t a, *p = fat_slot(c, &a);
    if (!p)
        return -EIO;
    *p = v;
    mark(a, P_FAT);
    return 0;
}

static uint8_t *data(uint32_t c)
{
    return c < sb.alloc_end ? get(sb.alloc_offset + c) : NULL;
}

/* Next cluster in a chain: 0 with *c updated (NONE at the end). */
static int next(uint32_t *c)
{
    uint32_t v;
    if (fat_get(*c, &v) || !(v & FAT_USED))
        return -EIO;
    if (v != FAT_END && (v & ~FAT_USED) >= sb.alloc_end)
        return -EIO;
    *c = v == FAT_END ? NONE : v & ~FAT_USED;
    return 0;
}

/* n-th cluster of a chain; NONE if the chain is shorter. */
static int nth(uint32_t c, uint32_t n, uint32_t *out)
{
    while (n-- && c != NONE)
        if (next(&c))
            return -EIO;
    *out = c;
    return 0;
}

static int chain_len(uint32_t c, uint32_t *n, uint32_t *last)
{
    *n = 0;
    *last = NONE;
    while (c != NONE) {
        if (++*n > sb.alloc_end)
            return -EIO;                         /* loop */
        *last = c;
        if (next(&c))
            return -EIO;
    }
    return 0;
}

/* At least n clusters free. Stops as soon as it knows: on a large card the table is
 * hundreds of KB, and reading all of it takes seconds. */
static int enough_free(uint32_t n)
{
    uint32_t v;
    for (uint32_t c = 0; n && c < maxalloc; c++)
        if (fat_get(c, &v) == 0 && !(v & FAT_USED))
            n--;
    return n == 0;
}

int ps2fs_has_free(uint32_t n) { return enough_free(n); }

static uint32_t count_free(void)
{
    uint32_t n = 0, v;
    for (uint32_t c = 0; c < maxalloc; c++)
        if (fat_get(c, &v) == 0 && !(v & FAT_USED))
            n++;
    return n;
}

static int alloc(uint32_t *out)
{
    uint32_t v;
    for (uint32_t c = 0; c < maxalloc; c++) {
        if (fat_get(c, &v))
            return -EIO;
        if (v & FAT_USED)
            continue;
        blank((sb.alloc_offset + c) / CPB);
        uint8_t *p = data(c);
        if (!p)
            return -EIO;
        if (fat_set(c, FAT_END))
            return -EIO;
        memset(p, 0, CS);
        mark(sb.alloc_offset + c, P_DATA);
        *out = c;
        return 0;
    }
    return -ENOSPC;
}

static int free_chain(uint32_t c)
{
    for (uint32_t i = 0; c != NONE && i < sb.alloc_end; i++) {
        uint32_t cur = c;
        if (next(&c))
            return -EIO;
        if (fat_set(cur, FAT_FREE))
            return -EIO;
    }
    return 0;
}

/* Append chain `c` to `last`. The new entries must be on the card before
 * anything there points at them; one FAT cluster is written atomically. */
static int append(uint32_t last, uint32_t c, uint32_t lo, uint32_t hi)
{
    if (last / 256 != lo / 256 || last / 256 != hi / 256) {
        int r = ps2fs_sync();
        if (r)
            return r;
    }
    return fat_set(last, FAT_USED | c);
}

/* ---- directory slots -------------------------------------------------- */

static ps2fs_dirent_t *slot(uint32_t dir, uint32_t i, uint32_t *abs)
{
    uint32_t c;
    if (nth(dir, i / PPC, &c) || c == NONE)
        return NULL;
    uint8_t *p = data(c);
    *abs = sb.alloc_offset + c;
    return p ? (ps2fs_dirent_t *)(void *)(p + (i % PPC) * MC_PAGE_SIZE) : NULL;
}

static int put(const ps2fs_node_t *n)
{
    uint32_t a;
    ps2fs_dirent_t *d = slot(n->dir, n->slot, &a);
    if (!d)
        return -EIO;
    *d = n->de;
    mark(a, P_DIR);
    return 0;
}

static int load(uint32_t dir, uint32_t i, ps2fs_node_t *n)
{
    uint32_t a;
    ps2fs_dirent_t *d = slot(dir, i, &a);
    if (!d)
        return -EIO;
    n->de = *d;
    n->dir = dir;
    n->slot = i;
    n->is_dir = !!(d->mode & DF_DIRECTORY);
    return 0;
}

/* load() for walking a directory in order. Damaged cards can hold circular
 * chains, so the walk gives up after as many clusters as the card has. */
typedef struct { uint32_t c, at, steps; } cursor_t;

static int load_next(cursor_t *k, uint32_t dir, uint32_t i, ps2fs_node_t *n)
{
    if (!k->steps) {
        k->c = dir;
        k->steps = 1;
    }
    for (; k->at < i / PPC; k->at++)
        if (k->c == NONE || ++k->steps > sb.alloc_end || next(&k->c))
            return -EIO;
    uint8_t *p = k->c == NONE ? NULL : data(k->c);
    if (!p)
        return -EIO;
    memcpy(&n->de, p + (i % PPC) * MC_PAGE_SIZE, sizeof(n->de));
    n->dir = dir;
    n->slot = i;
    n->is_dir = !!(n->de.mode & DF_DIRECTORY);
    return 0;
}

static int root(ps2fs_node_t *n)
{
    int r = load(sb.rootdir_cluster, 0, n);
    n->de.cluster = sb.rootdir_cluster;
    n->is_dir = 1;
    return r;
}

/* Find a name of length len in directory d. Slots 0 and 1 are "." and "..". */
static int find(const ps2fs_node_t *d, const char *name, size_t len, ps2fs_node_t *out)
{
    if (len > 32)
        return -ENAMETOOLONG;
    cursor_t k = {0};
    for (uint32_t i = 2; i < d->de.length; i++) {
        if (load_next(&k, d->de.cluster, i, out))
            return -EIO;
        if ((out->de.mode & DF_EXISTS) && strnlen(out->de.name, 32) == len &&
            memcmp(out->de.name, name, len) == 0)
            return 0;
    }
    return -ENOENT;
}

int ps2fs_lookup(const char *path, ps2fs_node_t *out)
{
    int r = gone() ? -ENODEV : root(out);
    while (r == 0) {
        while (*path == '/')
            path++;
        size_t len = strcspn(path, "/");
        if (!len)
            return 0;
        if (!out->is_dir)
            return -ENOTDIR;
        ps2fs_node_t d = *out;
        r = find(&d, path, len, out);
        path += len;
    }
    return r;
}

/* Resolve the directory containing path, and the final name. */
static int parent_of(const char *path, ps2fs_node_t *dir, const char **name)
{
    const char *s = strrchr(path, '/');
    char buf[1024];
    size_t n = s ? (size_t)(s - path) : 0;

    if (!s || n >= sizeof(buf))
        return -ENAMETOOLONG;
    memcpy(buf, path, n);
    buf[n] = 0;
    *name = s + 1;
    int r = ps2fs_lookup(buf, dir);
    return r ? r : dir->is_dir ? 0 : -ENOTDIR;
}

size_t ps2fs_name_limit = PS2FS_NAME_MAX;

static int valid_name(const char *s)
{
    if (strlen(s) > ps2fs_name_limit)
        return -ENAMETOOLONG;
    if (!*s)
        return -EINVAL;
    for (; *s; s++)
        if ((uint8_t)*s < 32 || (uint8_t)*s > 126 || *s == '?' || *s == '*')
            return -EINVAL;              /* the console rejects these */
    return 0;
}

/* ---- timestamps: stored in Japan time (UTC+9) ------------------------- */

time_t ps2fs_time(const uint8_t t[8])
{
    struct tm m = { .tm_sec = t[1], .tm_min = t[2], .tm_hour = t[3],
                    .tm_mday = t[4], .tm_mon = t[5] - 1,
                    .tm_year = (t[6] | t[7] << 8) - 1900 };
    return timegm(&m) - 9 * 3600;
}

static void stamp(uint8_t t[8], time_t when)
{
    struct tm m;
    when += 9 * 3600;
    gmtime_r(&when, &m);
    int y = m.tm_year + 1900;
    uint8_t v[8] = { 0, (uint8_t)m.tm_sec, (uint8_t)m.tm_min, (uint8_t)m.tm_hour,
                     (uint8_t)m.tm_mday, (uint8_t)(m.tm_mon + 1),
                     (uint8_t)y, (uint8_t)(y >> 8) };
    memcpy(t, v, 8);
}

time_t ps2fs_now(void)
{
    const char *e = getenv("PS3MCA_NOW");
    return e && *e ? (time_t)strtoll(e, NULL, 10) : time(NULL);
}

void ps2fs_stamp(uint8_t t[8], time_t when) { stamp(t, when); }

int ps2fs_set_mtime(ps2fs_node_t *n, time_t t)
{
    int r = can_write();
    if (r)
        return r;
    stamp(n->de.modified, t);
    return put(n);
}

/* ---- reading ---------------------------------------------------------- */

int ps2fs_readdir(const ps2fs_node_t *d, int (*cb)(const ps2fs_node_t *, void *), void *arg)
{
    ps2fs_node_t n;
    cursor_t k = {0};
    for (uint32_t i = 2; i < d->de.length; i++) {
        if (load_next(&k, d->de.cluster, i, &n))
            return -EIO;
        if ((n.de.mode & DF_EXISTS) && cb(&n, arg))
            break;
    }
    return 0;
}

int ps2fs_read(const ps2fs_node_t *n, char *buf, size_t size, off_t off)
{
    uint32_t c;
    size_t done = 0;

    if (off < 0)
        return -EINVAL;
    if (off >= n->de.length)
        return 0;
    if (size > n->de.length - (size_t)off)
        size = n->de.length - (size_t)off;
    if (nth(n->de.cluster, (uint32_t)off / CS, &c))
        return -EIO;
    while (done < size) {
        size_t o = ((size_t)off + done) % CS, k = CS - o;
        uint8_t *p = c == NONE ? NULL : data(c);
        if (!p)
            return -EIO;
        if (k > size - done)
            k = size - done;
        memcpy(buf + done, p + o, k);
        done += k;
        if (done < size && next(&c))
            return -EIO;
    }
    return (int)done;
}

/* ---- writing ---------------------------------------------------------- */

/* Extend the file to `size` bytes, zero-filled. All-or-nothing on ENOSPC. */
static int grow(ps2fs_node_t *n, uint32_t size)
{
    uint32_t have, last, want = (uint32_t)(((uint64_t)size + CS - 1) / CS), c;

    if (size <= n->de.length)
        return 0;
    if (chain_len(n->de.cluster, &have, &last))
        return -EIO;
    if (want > have && !enough_free(want - have))
        return -ENOSPC;

    /* Clear stale bytes past the old end, including spare clusters. */
    uint32_t i = n->de.length / CS, o = n->de.length % CS;
    if (nth(n->de.cluster, i, &c))
        return -EIO;
    while (c != NONE) {
        uint8_t *p = data(c);
        if (!p)
            return -EIO;
        memset(p + o, 0, CS - o);
        mark(sb.alloc_offset + c, P_DATA);
        o = 0;
        if (next(&c))
            return -EIO;
    }
    uint32_t first = NONE, tail = NONE, lo = NONE, hi = 0;
    for (; have < want; have++) {
        int r = alloc(&c);
        if (r)
            return r;
        if (first == NONE)
            first = c;
        else if (fat_set(tail, FAT_USED | c))
            return -EIO;
        tail = c;
        lo = c < lo ? c : lo;
        hi = c > hi ? c : hi;
    }
    if (first != NONE) {
        int r = 0;
        if (last == NONE)
            n->de.cluster = first;
        else
            r = append(last, first, lo, hi);
        if (r)
            return r;
    }
    n->de.length = size;
    return put(n);
}

int ps2fs_write(ps2fs_node_t *n, const char *buf, size_t size, off_t off)
{
    uint32_t c;
    size_t done = 0;
    int r = can_write();

    if (r)
        return r;
    if (off < 0 || size > MAX_FILE || off > (off_t)(MAX_FILE - size))
        return -EFBIG;
    if (!size)
        return 0;
    if ((r = grow(n, (uint32_t)((size_t)off + size))))
        return r;
    if (nth(n->de.cluster, (uint32_t)off / CS, &c))
        return -EIO;
    while (done < size) {
        size_t o = ((size_t)off + done) % CS, k = CS - o;
        uint8_t *p = c == NONE ? NULL : data(c);
        if (!p)
            return -EIO;
        if (k > size - done)
            k = size - done;
        memcpy(p + o, buf + done, k);
        mark(sb.alloc_offset + c, P_DATA);
        done += k;
        if (done < size && next(&c))
            return -EIO;
    }
    stamp(n->de.modified, ps2fs_now());
    r = put(n);
    return r ? r : (int)done;
}

int ps2fs_truncate(ps2fs_node_t *n, off_t size)
{
    uint32_t tail, c;
    int r = can_write();

    if (r)
        return r;
    if (size < 0 || size > MAX_FILE)
        return -EFBIG;
    stamp(n->de.modified, ps2fs_now());
    if (size > n->de.length)
        return grow(n, (uint32_t)size);

    uint32_t keep = (uint32_t)((size + CS - 1) / CS);
    uint32_t first = n->de.cluster;
    n->de.length = (uint32_t)size;
    if (!keep)
        n->de.cluster = NONE;
    /* Shorten the entry on the card before releasing its clusters. */
    if ((r = put(n)) || (r = ps2fs_sync()))
        return r;
    if (!keep)
        r = free_chain(first);
    else if ((r = nth(first, keep - 1, &c)) == 0 && c != NONE) {
        tail = c;
        if ((r = next(&tail)) == 0 && tail != NONE && (r = fat_set(c, FAT_END)) == 0 &&
            (r = ps2fs_sync()) == 0)
            r = free_chain(tail);
    }
    return r ? r : ps2fs_sync();
}

/* Reserve a slot in directory d (reusing deleted ones); grows d on disk. */
static int new_slot(ps2fs_node_t *d, uint32_t *out)
{
    ps2fs_node_t n;
    uint32_t have, last, c;
    cursor_t k = {0};

    for (uint32_t i = 2; i < d->de.length; i++) {
        if (load_next(&k, d->de.cluster, i, &n))
            return -EIO;
        if (!(n.de.mode & DF_EXISTS)) {
            *out = i;
            return 0;
        }
    }
    if (chain_len(d->de.cluster, &have, &last) || last == NONE)
        return -EIO;
    if (d->de.length / PPC >= have) {
        int r = alloc(&c);
        if (r)
            return r;
        /* The zeroed slots must be durable before the length covers them. */
        if ((r = append(last, c, c, c)) || (r = ps2fs_sync()))
            return r;
    }
    *out = d->de.length++;
    /* For the root this slot is its own "." entry, which holds its length. */
    return put(d);
}

static int touch_dir(ps2fs_node_t *d)
{
    stamp(d->de.modified, ps2fs_now());
    return put(d);
}

/* `room`: entries a new folder gets space for at once (besides . and ..), so that filling
 * it needs no further growth, each of which is written to the card on its own. */
static int create(const char *path, int is_dir, uint32_t room, int now)
{
    ps2fs_node_t d, n;
    const char *name;
    uint32_t i, c = NONE, more = is_dir ? (room + 1) / 2 : 0;    /* clusters past the first */
    int r = can_write();

    if (r || (r = parent_of(path, &d, &name)) || (r = valid_name(name)))
        return r;
    if ((r = find(&d, name, strlen(name), &n)) != -ENOENT)
        return r ? r : -EEXIST;
    if (!enough_free((is_dir ? 2u : 1u) + more))
        return -ENOSPC;                  /* worst case, so nothing is half done */
    if ((r = new_slot(&d, &i)))
        return r;

    memset(&n, 0, sizeof(n));
    n.de.mode = DF_EXISTS | DF_0400 | DF_READ | DF_WRITE | DF_EXECUTE |
                (is_dir ? DF_DIRECTORY : DF_FILE | 0x80);
    stamp(n.de.created, ps2fs_now());
    memcpy(n.de.modified, n.de.created, 8);

    if (is_dir) {
        uint32_t a;
        ps2fs_dirent_t dot = n.de;
        if ((r = alloc(&c)))
            return r;
        for (uint32_t k = 0, t = c, e; k < more; k++, t = e)   /* zeroed by alloc() */
            if ((r = alloc(&e)) || (r = fat_set(t, FAT_USED | e)))
                return r ? r : -EIO;
        dot.cluster = d.de.cluster;
        dot.dir_entry = i;
        dot.name[0] = '.';
        ps2fs_dirent_t *p = slot(c, 0, &a);
        if (!p)
            return -EIO;
        p[0] = dot;
        dot.cluster = dot.dir_entry = 0;
        dot.name[1] = '.';
        p[1] = dot;
        n.de.length = 2;
    }
    n.de.cluster = c;
    memcpy(n.de.name, name, strlen(name));
    n.dir = d.de.cluster;
    n.slot = i;
    if ((r = put(&n)) || (r = touch_dir(&d)))
        return r;
    return is_dir && now ? ps2fs_sync() : 0;
}

int ps2fs_create(const char *path, int is_dir) { return create(path, is_dir, 0, 1); }
/* Written with the next sync, which may be much later: see due(). */
int ps2fs_mkdir_room(const char *path, uint32_t entries) { return create(path, 1, entries, 0); }

static int is_empty(const ps2fs_node_t *d)
{
    ps2fs_node_t n;
    cursor_t k = {0};
    for (uint32_t i = 2; i < d->de.length; i++) {
        if (load_next(&k, d->de.cluster, i, &n))
            return -EIO;
        if (n.de.mode & DF_EXISTS)
            return 0;
    }
    return 1;
}

int ps2fs_remove(const char *path, int want_dir)
{
    ps2fs_node_t d, n;
    const char *name;
    int r = can_write();

    if (r || (r = parent_of(path, &d, &name)) ||
        (r = find(&d, name, strlen(name), &n)))
        return r;
    if (n.is_dir != want_dir)
        return want_dir ? -ENOTDIR : -EISDIR;
    if (n.is_dir && (r = is_empty(&n)) != 1)
        return r ? r : -ENOTEMPTY;
    n.de.mode &= (uint16_t)~DF_EXISTS;
    if ((r = put(&n)) || (r = touch_dir(&d)) || (r = ps2fs_sync()))
        return r;
    /* Entry is gone from the card; now its clusters may be released. */
    r = free_chain(n.de.cluster);
    return r ? r : ps2fs_sync();
}

int ps2fs_rename(const char *from, const char *to, int noreplace)
{
    ps2fs_node_t sd, dd, n, t;
    const char *sn, *dn;
    uint32_t a, freed = NONE;
    size_t fl = strlen(from);
    int r = can_write();

    if (r || (r = parent_of(from, &sd, &sn)) || (r = find(&sd, sn, strlen(sn), &n)) ||
        (r = parent_of(to, &dd, &dn)) || (r = valid_name(dn)))
        return r;
    if (strcmp(from, to) == 0)
        return noreplace ? -EEXIST : 0;
    if (n.is_dir && strncmp(from, to, fl) == 0 && to[fl] == '/')
        return -EINVAL;

    ps2fs_node_t old = n;
    r = find(&dd, dn, strlen(dn), &t);
    if (r && r != -ENOENT)
        return r;
    if (r == 0) {
        if (noreplace)
            return -EEXIST;
        if (t.is_dir != n.is_dir)
            return t.is_dir ? -EISDIR : -ENOTDIR;
        if (t.is_dir && (r = is_empty(&t)) != 1)
            return r ? r : -ENOTEMPTY;
        freed = t.de.cluster;
        n.slot = t.slot;                       /* take over the target's slot */
    } else if (sd.de.cluster != dd.de.cluster && (r = new_slot(&dd, &n.slot))) {
        return r;
    }
    n.dir = dd.de.cluster;
    memset(n.de.name, 0, sizeof(n.de.name));
    memcpy(n.de.name, dn, strlen(dn));
    if ((r = put(&n)))
        return r;
    if (n.is_dir && (n.dir != old.dir || n.slot != old.slot)) {
        ps2fs_dirent_t *p = slot(n.de.cluster, 0, &a);
        if (!p)
            return -EIO;
        p->cluster = n.dir;
        p->dir_entry = n.slot;
        mark(a, P_DIR);
    }
    if (n.dir != old.dir || n.slot != old.slot) {
        /* Atomic if both entries share a block; otherwise make the new name
         * durable before the old one disappears. */
        uint32_t a2;
        if (!slot(n.dir, n.slot, &a) || !slot(old.dir, old.slot, &a2))
            return -EIO;
        if (a / CPB != a2 / CPB && (r = ps2fs_sync()))
            return r;
        old.de.mode &= (uint16_t)~DF_EXISTS;
        if ((r = put(&old)))
            return r;
    }
    if ((r = ps2fs_sync()))
        return r;
    if (freed != NONE && (r = free_chain(freed)))
        return r;
    return ps2fs_sync();
}

/* First clusters of every chain in a tree, so it can be freed once nothing on
 * the card refers to it. */
typedef struct { uint32_t *v, n, max; } chains_t;

static int collect(const ps2fs_node_t *d, chains_t *l, int depth)
{
    ps2fs_node_t n;
    cursor_t k = {0};

    if (depth > 32 || l->n > sb.alloc_end)
        return -EIO;
    if (l->n == l->max) {
        l->max = l->max ? l->max * 2 : 64;
        uint32_t *v = realloc(l->v, l->max * sizeof(*v));
        if (!v)
            return -ENOMEM;
        l->v = v;
    }
    if (d->de.cluster != NONE)
        l->v[l->n++] = d->de.cluster;
    for (uint32_t i = 2; d->is_dir && i < d->de.length; i++) {
        if (load_next(&k, d->de.cluster, i, &n))
            return -EIO;
        int r = n.de.mode & DF_EXISTS ? collect(&n, l, depth + 1) : 0;
        if (r)
            return r;
    }
    return 0;
}

static int free_all(const chains_t *l)
{
    int r = 0;
    for (uint32_t i = 0; i < l->n && !r; i++)
        r = free_chain(l->v[i]);
    return r ? r : ps2fs_sync();
}

int ps2fs_remove_tree(const char *path)
{
    ps2fs_node_t d, n;
    chains_t l = {0};
    const char *name;
    int r = can_write();

    if (r || (r = parent_of(path, &d, &name)) ||
        (r = find(&d, name, strlen(name), &n)))
        return r;
    if ((r = collect(&n, &l, 0)) == 0) {
        n.de.mode &= (uint16_t)~DF_EXISTS;
        if ((r = put(&n)) == 0 && (r = touch_dir(&d)) == 0 && (r = ps2fs_sync()) == 0)
            r = free_all(&l);
    }
    free(l.v);
    return r;
}

int ps2fs_replace_dir(const char *from, const char *to)
{
    ps2fs_node_t d, d2, n, t, old;
    chains_t l = {0};
    const char *fn, *tn;
    uint32_t a;
    int r = can_write();

    if (r || (r = parent_of(from, &d, &fn)) || (r = find(&d, fn, strlen(fn), &n)) ||
        (r = parent_of(to, &d2, &tn)) || (r = find(&d2, tn, strlen(tn), &t)))
        return r;
    if (!n.is_dir || !t.is_dir)
        return -ENOTDIR;
    if (d.de.cluster != d2.de.cluster || n.slot == t.slot)
        return -EINVAL;
    if ((r = collect(&t, &l, 0)) || (r = ps2fs_sync()))
        goto out;
    /* Each step is on the card before the next. Losing power after the first
     * costs the new copy, never the old one, and no cluster has two owners. */
    old = n;
    old.de.mode &= (uint16_t)~DF_EXISTS;
    if ((r = put(&old)) || (r = ps2fs_sync()))
        goto out;
    ps2fs_dirent_t *p = slot(n.de.cluster, 0, &a);
    if (!p) {
        r = -EIO;
        goto out;
    }
    p->cluster = d.de.cluster;
    p->dir_entry = t.slot;
    mark(a, P_DIR);
    if ((r = ps2fs_sync()))
        goto out;
    n.slot = t.slot;
    memcpy(n.de.name, t.de.name, sizeof(n.de.name));
    if ((r = put(&n)) || (r = touch_dir(&d)) || (r = ps2fs_sync()))
        goto out;
    r = free_all(&l);
out:
    free(l.v);
    return r;
}

int ps2fs_set_meta(const char *path, const ps2fs_dirent_t *src)
{
    ps2fs_node_t n;
    const uint16_t type = DF_EXISTS | DF_FILE | DF_DIRECTORY;
    int r = can_write();

    if (r || (r = ps2fs_lookup(path, &n)))
        return r;
    if (n.slot < 2)
        return -EINVAL;
    n.de.mode = (uint16_t)((n.de.mode & type) | (src->mode & ~type));
    n.de.attr = src->attr;
    memcpy(n.de.created, src->created, 8);
    memcpy(n.de.modified, src->modified, 8);
    return put(&n);
}

void ps2fs_drop_cache(void)
{
    if (!atomic_load(&unsaved))
        memset(loaded, 0, blocks);
}

void ps2fs_usage(uint32_t *total, uint32_t *avail)
{
    *total = maxalloc;
    *avail = count_free();
}

/* ---- mount ------------------------------------------------------------ */

/* Finish a block write that lost power (see ps3mca_write_block). */
static int replay_journal(void)
{
    uint32_t j1 = sb.backup_block1, j2 = sb.backup_block2, v1, v2;
    uint32_t k = kb;
    uint8_t mk[MC_BLOCK_SIZE], *copy;

    /* The target is only touched once both marks are in place, and the journal is erased
     * only after it is finished. So marks that cannot be read (power lost while the journal
     * was being erased or marked) never stand for a write in progress: the copy is discarded
     * and the target is as it was, or already finished. Marks that read well but disagree
     * are not something this program leaves behind: refused. */
    int r1 = mc_read_page(B, j2 * sb.pages_per_block, mk);
    int r2 = r1 ? 0 : mc_read_page(B, j2 * sb.pages_per_block + 1, mk + MC_PAGE_SIZE);
    /* Only damage (ECC) is a torn mark. A read that failed otherwise - the card pulled while the
     * marks were read - says nothing about the journal; deciding on it would write. */
    if ((r1 && r1 != -EBADMSG) || (r2 && r2 != -EBADMSG) || gone())
        return -EIO;
    int torn = r1 || r2;
    memcpy(&v1, mk, 4);
    memcpy(&v2, mk + MC_PAGE_SIZE, 4);
    if (zeros) {                               /* card erases to zeroes */
        v1 = v1 ? v1 : NONE;
        v2 = v2 ? v2 : NONE;
    }
    if (!torn && v1 == NONE && v2 == NONE)
        return clean = 1, 0;
    if (torn || v2 == NONE) {                  /* copy incomplete: discard it */
        fprintf(stderr, "[ps2fs] discarding unfinished journal entry\n");
    } else {
        if (v1 != v2 || (v1 & ~FAT_USED) >= blocks / k || (v1 & ~FAT_USED) == j1 ||
            (v1 & ~FAT_USED) == j2) {
            fprintf(stderr, "[ps2fs] journal is inconsistent; mount with -o ro\n");
            return rw ? -EIO : 0;
        }
        v1 &= ~FAT_USED;
        fprintf(stderr, "[ps2fs] completing interrupted write of block %u\n", v1);
        copy = cache + (size_t)v1 * k * MC_BLOCK_SIZE;
        for (uint32_t i = 0; i < k; i++) {
            if (read_block(j1 * k + i, copy + (size_t)i * MC_BLOCK_SIZE))
                return -EIO;
            memcpy(base + (size_t)(v1 * k + i) * MC_BLOCK_SIZE, copy + (size_t)i * MC_BLOCK_SIZE, MC_BLOCK_SIZE);
            loaded[v1 * k + i] = 1;            /* read-only mounts see it too */
        }
        for (uint32_t i = 0; rw && i < k; i++)
            if (B->write_block(B->ctx, v1 * k + i, copy + (size_t)i * MC_BLOCK_SIZE, 0, 0))
                return -EIO;
    }
    if (!rw)
        return 0;
    memset(mk, 0xff, sizeof(mk));
    int r = B->recover(B->ctx, j1, j2);
    int rd = r == 0 && sb.card_flags != 0 ? mc_read_page(B, j2 * sb.pages_per_block, mk) : 1;
    if (rd == 0 || rd == -EBADMSG) {
        memcpy(&v1, mk, 4);
        if (rd || (v1 != NONE && v1 != 0)) {           /* image file: clear explicitly (the marks are in */
            memset(mk, zeros ? 0 : 0xff, sizeof(mk));   /* its first 16 pages) */
            r = B->write_block(B->ctx, j2 * k, mk, 0, 0);
        }
    }
    return r;
}

/* Walk everything; any cluster used twice, or chain that is broken or too
 * short, makes the card unsafe to write. */
static int check_tree(const ps2fs_node_t *d, uint8_t *seen, int depth)
{
    uint32_t c = d->de.cluster, n = 0;
    ps2fs_node_t e;
    uint32_t need = d->is_dir ? (d->de.length + 1) / 2
                              : (uint32_t)(((uint64_t)d->de.length + CS - 1) / CS);
    while (c != NONE) {
        if (c >= sb.alloc_end || seen[c])
            return -EIO;
        seen[c] = 1;
        n++;
        if (next(&c))
            return -EIO;
    }
    if (n < need || depth > 32)
        return -EIO;
    cursor_t k = {0};
    for (uint32_t i = 2; d->is_dir && i < d->de.length; i++) {
        if (load_next(&k, d->de.cluster, i, &e))
            return -EIO;
        if ((e.de.mode & DF_EXISTS) && check_tree(&e, seen, depth + 1)) {
            if (depth >= 0)
                fprintf(stderr, "[ps2fs] damaged entry: %.32s\n", e.de.name);
            return -EIO;
        }
    }
    return 0;
}

static int rd_backend(void *ctx, uint32_t page, uint8_t *buf)
{
    return mc_read_page(ctx, page, buf);
}

int ps2fs_sb_from_journal(uint32_t total, uint32_t erase_pages,
                          int (*rd)(void *ctx, uint32_t page, uint8_t *buf), void *ctx,
                          ps2fs_superblock_t *out)
{
    uint8_t p[MC_PAGE_SIZE];

    for (uint32_t ppb = 2 * MC_PAGES_PER_BLOCK; ppb >= MC_PAGES_PER_BLOCK; ppb /= 2) {
        uint32_t ebl = total / ppb, j1 = ebl - 1, j2 = ebl - 2, v1, v2;
        if ((erase_pages && ppb != erase_pages) || ebl < 8)
            continue;
        if (rd(ctx, j2 * ppb, p))
            continue;
        memcpy(&v1, p, 4);
        if (rd(ctx, j2 * ppb + 1, p))
            continue;
        memcpy(&v2, p, 4);
        if (v1 != FAT_USED || v2 != FAT_USED)  /* a finished copy of block 0 */
            continue;
        if (rd(ctx, j1 * ppb, p) || superblock_parse(p, out, NULL) ||
            out->pages_per_block != ppb || out->backup_block1 != j1 || out->backup_block2 != j2)
            continue;
        fprintf(stderr, "[ps2fs] superblock taken from the journal: a write of block 0 was interrupted\n");
        return 0;
    }
    return -1;
}

int ps2fs_sb_unformatted(const ps2fs_superblock_t *s)
{
    return s->version[0] == '1' && s->version[2] == '0';
}

void ps2fs_sb_adjust(ps2fs_superblock_t *s)
{
    uint32_t cpb = s->pages_per_block / PPC;
    if (s->version[0] == '1' && s->version[2] == '1' && cpb * s->backup_block2 == s->alloc_end &&
        s->alloc_end > s->alloc_offset)
        s->alloc_end -= s->alloc_offset;
    if (s->alloc_end > s->clusters_per_card - s->alloc_offset)
        s->alloc_end = s->clusters_per_card - s->alloc_offset;
}

int ps2fs_root_names_ok(const char n0[32], const char n1[32])
{
    return n0[0] == '.' && n0[1] == 0 && n1[0] == '.' && n1[1] == '.' && n1[2] == 0;
}

int ps2fs_erases_to_zero(mc_backend_t *b, const ps2fs_superblock_t *s)
{
    if (b && b->describe) {
        mc_desc_t d;
        memset(&d, 0, sizeof(d));
        d.erased = 0xff;
        b->describe(b->ctx, &d);
        if (d.hw)
            return d.erased == 0;
    }
    return (s->card_flags & 0x10) != 0;
}

int ps2fs_mount(mc_backend_t *b, int writable)
{
    uint8_t p[MC_PAGE_SIZE];
    uint32_t total = mc_page_count(b), v;
    ps2fs_node_t r;

    B = b;
    rw = writable;
    poisoned = 0;
    atomic_store(&unsaved, 0);
    if ((mc_read_page(b, 0, p) || superblock_parse(p, &sb, NULL)) &&
        ps2fs_sb_from_journal(total, b->erase_pages, rd_backend, b, &sb)) {
        fprintf(stderr, "[ps2fs] no PS2 filesystem found\n");
        return -EINVAL;
    }
    if (sb.page_len != MC_PAGE_SIZE || sb.pages_per_cluster != PPC ||
        (sb.pages_per_block != MC_PAGES_PER_BLOCK && sb.pages_per_block != 2 * MC_PAGES_PER_BLOCK) ||
        (rw && !ps2fs_layout_writable(sb.pages_per_block, B->erase_pages)) ||
        sb.clusters_per_card < 64 ||
        sb.clusters_per_card > total / PPC || sb.alloc_offset >= sb.clusters_per_card ||
        sb.backup_block1 >= total / sb.pages_per_block || !sb.backup_block1 ||
        sb.backup_block2 >= total / sb.pages_per_block || !sb.backup_block2 ||
        sb.backup_block1 == sb.backup_block2) {
        fprintf(stderr, "[ps2fs] unsupported or damaged superblock\n");
        return -EINVAL;
    }
    ps2fs_sb_adjust(&sb);
    zeros = ps2fs_erases_to_zero(b, &sb);
    /* The console only allocates this many, keeping spares for bad blocks. */
    maxalloc = sb.clusters_per_card / 1000 * 1000 + 1;
    if (maxalloc > sb.alloc_end)
        maxalloc = sb.alloc_end;

    kb     = sb.pages_per_block / MC_PAGES_PER_BLOCK;
    blocks = total / MC_PAGES_PER_BLOCK;
    clean  = 0;
    part = NULL;
    if (warm.b == b && warm.blocks == blocks) {     /* what was read a moment ago */
        cache = warm.cache, base = warm.base, loaded = warm.loaded;
        if (!rw)                                    /* clusters read on their own too */
            part = warm.part, warm.part = NULL;
        warm.cache = warm.base = warm.loaded = NULL;
    } else {
        cache  = malloc((size_t)blocks * MC_BLOCK_SIZE);
        base   = malloc((size_t)blocks * MC_BLOCK_SIZE);
        loaded = calloc(blocks, 1);
    }
    warm.b = NULL;
    free(warm.cache); free(warm.base); free(warm.loaded); free(warm.part);
    warm.cache = warm.base = warm.loaded = warm.part = NULL;
    dirty  = calloc(blocks, CPB);
    if (!rw && !part)
        part = calloc(blocks, CPB);
    if (!cache || !base || !loaded || !dirty || (!rw && !part) || replay_journal() ||
        root(&r) || r.de.name[0] != '.' || !(r.de.mode & DF_DIRECTORY) ||
        fat_get(sb.rootdir_cluster, &v) || !(v & FAT_USED)) {
        fprintf(stderr, "[ps2fs] cannot mount: filesystem damaged or unreadable\n");
        ps2fs_unmount();
        return -EIO;
    }
    ps2fs_node_t up;
    if (rw && (ps2fs_sb_unformatted(&sb) || load(sb.rootdir_cluster, 1, &up) ||
               !ps2fs_root_names_ok(r.de.name, up.de.name))) {
        fprintf(stderr, "[ps2fs] a PS2 would take this card for unformatted; mount with -o ro "
                        "to rescue files\n");
        ps2fs_unmount();
        return -EIO;
    }
    if (rw) {
        uint8_t *seen = calloc(sb.alloc_end, 1);
        int bad = !seen || check_tree(&r, seen, 0);
        free(seen);
        if (bad) {
            fprintf(stderr, "[ps2fs] filesystem is inconsistent; mount with -o ro "
                            "to rescue files\n");
            ps2fs_unmount();
            return -EIO;
        }
    }
    return 0;
}

void ps2fs_unmount(void)
{
    free(cache); free(base); free(loaded); free(dirty); free(part);
    free(warm.cache); free(warm.base); free(warm.loaded); free(warm.part);
    memset(&warm, 0, sizeof(warm));
    cache = base = loaded = dirty = part = NULL;
    blocks = 0;
}

/* Like ps2fs_unmount(), but what was read is kept for the next ps2fs_mount() of the same
 * card (ps2fs_unmount() forgets it): looking first and then writing reads it all only once.
 * Only from a clean, unchanged mount: a journal still to be finished is read afresh. */
void ps2fs_unmount_keep(void)
{
    if (!clean || atomic_load(&unsaved) || !cache) {
        ps2fs_unmount();
        return;
    }
    mc_backend_t *b = B;
    uint32_t n = blocks;
    uint8_t *c = cache, *o = base, *l = loaded, *pt = part;
    cache = base = loaded = part = NULL;
    ps2fs_unmount();
    warm.b = b, warm.blocks = n, warm.cache = c, warm.base = o, warm.loaded = l, warm.part = pt;
}

/* ---- format ----------------------------------------------------------- */

int ps2fs_layout_writable(uint32_t ppb, uint32_t erase_pages)
{
    return (ppb == MC_PAGES_PER_BLOCK || ppb == 2 * MC_PAGES_PER_BLOCK) &&
           (erase_pages == 0 || erase_pages == ppb);
}

/* ppb: pages per erase block, 16 or 32. The journal blocks are the last two erase blocks. */
int ps2fs_layout(uint32_t pages, uint32_t ppb, uint8_t **out)
{
    uint32_t total = pages / PPC, nf = (total + 255) / 256, ni = (nf + 255) / 256;
    uint32_t bl = total / CPB, i, cpe = ppb / PPC, ebl = total / (cpe ? cpe : 1);
    ps2fs_superblock_t s = {0};

    if (total < 1024 || total % CPB || ni > 32 ||
        (ppb != MC_PAGES_PER_BLOCK && ppb != 2 * MC_PAGES_PER_BLOCK) || total % cpe)
        return -EINVAL;
    uint8_t *m = malloc((size_t)bl * MC_BLOCK_SIZE);
    if (!m)
        return -ENOMEM;
    memset(m, 0xff, (size_t)bl * MC_BLOCK_SIZE);

    memcpy(s.magic, PS2FS_MAGIC, PS2FS_MAGIC_LEN);
    memcpy(s.version, "1.2.0.0", 7);
    s.page_len = MC_PAGE_SIZE;
    s.pages_per_cluster = PPC;
    s.pages_per_block = (uint16_t)ppb;
    s.unused1 = 0xff00;
    s.clusters_per_card = total;
    s.alloc_offset = CPB + ni + nf;
    s.backup_block1 = ebl - 1;
    s.backup_block2 = ebl - 2;
    s.alloc_end = (ebl - 2) * cpe - s.alloc_offset;
    for (i = 0; i < ni; i++)
        s.ifc_list[i] = CPB + i;
    memset(s.bad_block_list, 0xff, sizeof(s.bad_block_list));
    s.card_type = 2;
    s.card_flags = 0x2b;
    memset(m, 0, CS);
    memcpy(m, &s, sizeof(s));

    uint32_t *ind = (uint32_t *)(void *)(m + CPB * CS);
    for (i = 0; i < nf; i++)
        ind[i] = CPB + ni + i;
    uint32_t *fat = ind + ni * 256;
    for (i = 0; i < nf * 256; i++)
        fat[i] = i < s.alloc_end ? FAT_FREE : FAT_END;
    fat[0] = FAT_END;

    ps2fs_dirent_t *d = (ps2fs_dirent_t *)(void *)(m + (size_t)s.alloc_offset * CS);
    memset(d, 0, CS);
    d[0].mode = DF_EXISTS | DF_0400 | DF_DIRECTORY | DF_READ | DF_WRITE | DF_EXECUTE;
    d[0].length = 2;
    stamp(d[0].created, ps2fs_now());
    memcpy(d[0].modified, d[0].created, 8);
    d[1] = d[0];
    d[0].name[0] = d[1].name[0] = d[1].name[1] = '.';
    d[1].mode = 0xa426;
    d[1].length = 0;

    *out = m;
    return 0;
}

int ps2fs_format(mc_backend_t *b)
{
    uint32_t pages = mc_page_count(b), bl = pages / MC_PAGES_PER_BLOCK, i;
    uint8_t *m;
    int r = ps2fs_layout(pages, b->erase_pages ? b->erase_pages : MC_PAGES_PER_BLOCK, &m);

    if (r)
        return r;
    for (i = 0; i < bl && !r; i++)
        r = b->write_block(b->ctx, i, m + (size_t)i * MC_BLOCK_SIZE, 0, 0);
    free(m);
    return r ? r : b->sync(b->ctx);
}
