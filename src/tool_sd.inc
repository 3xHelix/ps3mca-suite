/* ---- SD cards: a microSD in a memory card slot adapter (MC2SIO, MX4SIO), or a disk image ----------------
 * Read only. FAT12/16/32 and exFAT, on the whole card or in the first such partition (MBR or GPT).
 * Every sector through the adaptor costs about 0.12 s, so only what is needed is read: directories up to
 * their end mark, files sector by sector, FAT sectors through a small cache. Included from tool.c. */

#include <ctype.h>

#define SD_SEC 512
#define SD_CACHE 256                /* sectors, direct-mapped */

typedef struct {
    sdhw_t  *hw;                    /* or */
    int      fd;                    /* a disk image */
    uint64_t total;                 /* sectors of the device */
    uint64_t base;                  /* the volume's first sector */
    int      type;                  /* 12, 16, 32, or 64 for exFAT */
    uint32_t spc;                   /* sectors per cluster */
    uint64_t fat, heap;             /* first FAT sector, sector of cluster 2 */
    uint64_t root_sec;              /* FAT12/16: the fixed root directory */
    uint32_t root_secs, root_clus, clusters;
    int64_t  free_bytes;            /* -1: not known without reading the whole FAT */
    char     label[100];
    uint64_t tag[SD_CACHE];         /* lba + 1, 0 empty */
    uint8_t  cache[SD_CACHE][SD_SEC];
    uint64_t reads;
    uint32_t nfats, fatsz;          /* for writing: FAT copies and their length in sectors */
    uint64_t fsinfo;                /* FAT32: its FSInfo sector, 0 if none */
    uint64_t writes;
    uint8_t *seen;                  /* clusters passed by the walk under way: a chain that loops is refused */
    uint32_t *seen_list;
    size_t   seen_n, seen_cap;
} sdvol_t;

static sdvol_t *sd_now;
static uint16_t *sd_up;             /* exFAT, writing: the up-case table, 65536 entries */
static int sd_writing;              /* set by the commands that write, before sd_open */

static void sd_close_all(void)
{
    if (sd_now) {
        if (sd_now->hw)
            sdhw_close(sd_now->hw);
        if (sd_now->fd >= 0)
            close(sd_now->fd);
        free(sd_now->seen);
        free(sd_now->seen_list);
        free(sd_up);
        sd_up = NULL;
        free(sd_now);
        sd_now = NULL;
    }
}

static const uint8_t *sd_sec(sdvol_t *v, uint64_t lba)
{
    unsigned i = (unsigned)(lba % SD_CACHE);
    if (v->tag[i] == lba + 1)
        return v->cache[i];
    if (lba >= v->total)
        die("badfs", "the SD card's file system points past its end");
    cancel_point();
    v->tag[i] = 0;
    if (v->hw) {
        int r = sdhw_read(v->hw, lba, 1, v->cache[i]);
        if (r == -ECANCELED)
            die("cancelled", "cancelled");
        if (r == -ENODEV)
            die("removed", "the adaptor was unplugged");
        if (r)
            die("io", "the SD card did not answer correctly (sector %llu)", (unsigned long long)lba);
    } else if (pread(v->fd, v->cache[i], SD_SEC, (off_t)(lba * SD_SEC)) != SD_SEC) {
        die("io", "the image could not be read (sector %llu)", (unsigned long long)lba);
    }
    v->reads++;
    v->tag[i] = lba + 1;
    return v->cache[i];
}

static void sd_w16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void sd_w32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; i++) p[i] = (uint8_t)(v >> (8 * i)); }
static uint16_t sd_u16(const uint8_t *p) { return (uint16_t)(p[0] | p[1] << 8); }
static uint32_t sd_u32(const uint8_t *p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }
static uint64_t sd_u64(const uint8_t *p) { return sd_u32(p) | (uint64_t)sd_u32(p + 4) << 32; }

/* UTF-16LE (n units) to UTF-8, NUL-terminated; unpaired surrogates become U+FFFD. */
static void sd_utf8(const uint16_t *u, int n, char *out, size_t max)
{
    size_t o = 0;
    for (int i = 0; i < n && u[i]; i++) {
        uint32_t c = u[i];
        if (c >= 0xd800 && c < 0xdc00 && i + 1 < n && u[i + 1] >= 0xdc00 && u[i + 1] < 0xe000)
            c = 0x10000 + ((c - 0xd800) << 10) + (u[++i] - 0xdc00);
        else if (c >= 0xd800 && c < 0xe000)
            c = 0xfffd;
        char b[4];
        int k = c < 0x80 ? (b[0] = (char)c, 1) : c < 0x800 ? (b[0] = (char)(0xc0 | c >> 6), b[1] = (char)(0x80 | (c & 0x3f)), 2) :
                c < 0x10000 ? (b[0] = (char)(0xe0 | c >> 12), b[1] = (char)(0x80 | (c >> 6 & 0x3f)), b[2] = (char)(0x80 | (c & 0x3f)), 3) :
                (b[0] = (char)(0xf0 | c >> 18), b[1] = (char)(0x80 | (c >> 12 & 0x3f)), b[2] = (char)(0x80 | (c >> 6 & 0x3f)),
                 b[3] = (char)(0x80 | (c & 0x3f)), 4);
        if (o + (size_t)k >= max)
            break;
        memcpy(out + o, b, (size_t)k);
        o += (size_t)k;
    }
    out[o] = 0;
}

static int sd_is_exfat(const uint8_t *b) { return memcmp(b + 3, "EXFAT   ", 8) == 0; }

static int sd_is_fat(const uint8_t *b)
{
    uint8_t spc = b[13];
    return (b[0] == 0xeb || b[0] == 0xe9) && sd_u16(b + 510) == 0xaa55 && sd_u16(b + 11) == SD_SEC &&
           spc && !(spc & (spc - 1)) && sd_u16(b + 14) && (b[16] == 1 || b[16] == 2) &&
           (sd_u16(b + 22) || sd_u32(b + 36)) && (sd_u16(b + 19) || sd_u32(b + 32));
}

static int sd_mount_at(sdvol_t *v, uint64_t base)
{
    const uint8_t *b = sd_sec(v, base);
    v->base = base;
    if (sd_is_exfat(b)) {
        if (b[108] != 9)
            die("unsupported", "this exFAT volume uses %u-byte sectors; only 512 is supported", 1u << b[108]);
        if (b[109] > 16)
            die("badfs", "the exFAT volume is damaged");
        v->type = 64;
        v->spc = 1u << b[109];
        v->fat = base + sd_u32(b + 80);
        v->heap = base + sd_u32(b + 88);
        v->clusters = sd_u32(b + 92);
        v->root_clus = sd_u32(b + 96);
        v->nfats = b[110];
        v->fatsz = sd_u32(b + 84);
        v->free_bytes = b[112] <= 100 ? (int64_t)((uint64_t)v->clusters * v->spc * SD_SEC * (100 - b[112]) / 100) : -1;
        return 1;
    }
    if (!sd_is_fat(b))
        return 0;
    uint32_t spc = b[13], rsvd = sd_u16(b + 14), nfats = b[16], rootents = sd_u16(b + 17);
    uint32_t fatsz = sd_u16(b + 22) ? sd_u16(b + 22) : sd_u32(b + 36);
    uint64_t tot = sd_u16(b + 19) ? sd_u16(b + 19) : sd_u32(b + 32);
    uint32_t rootsecs = (rootents * 32 + SD_SEC - 1) / SD_SEC;
    uint64_t meta = rsvd + (uint64_t)nfats * fatsz + rootsecs;
    if (tot <= meta)
        die("badfs", "the FAT volume is damaged");
    v->spc = spc;
    v->clusters = (uint32_t)((tot - meta) / spc);
    v->type = v->clusters < 4085 ? 12 : v->clusters < 65525 ? 16 : 32;
    v->fat = base + rsvd;
    v->root_sec = v->fat + (uint64_t)nfats * fatsz;
    v->root_secs = rootsecs;
    v->heap = v->root_sec + rootsecs;
    v->free_bytes = -1;
    v->nfats = nfats;
    v->fatsz = fatsz;
    const uint8_t *lab = b + (v->type == 32 ? 71 : 43);
    int n = 11;
    while (n && (lab[n - 1] == ' ' || !lab[n - 1]))
        n--;
    if (n && memcmp(lab, "NO NAME    ", 11) != 0) {
        memcpy(v->label, lab, (size_t)n);
        v->label[n] = 0;
    }
    if (v->type == 32) {
        uint32_t info = sd_u16(b + 48);
        v->root_clus = sd_u32(b + 44);
        if (info && info < rsvd)
            v->fsinfo = base + info;
        if (info && info < rsvd) {
            const uint8_t *f = sd_sec(v, base + info);
            uint32_t fr = sd_u32(f + 488);
            if (sd_u32(f) == 0x41615252 && sd_u32(f + 484) == 0x61417272 && fr <= v->clusters)
                v->free_bytes = (int64_t)fr * spc * SD_SEC;
        }
    }
    return 1;
}

/* The volume: the whole card, else the first FAT or exFAT partition. */
static void sd_mount(sdvol_t *v)
{
    if (sd_mount_at(v, 0))
        return;
    const uint8_t *m = sd_sec(v, 0);
    if (sd_u16(m + 510) != 0xaa55)
        die("badfs", "the SD card has no partition table or file system this program knows");
    for (int k = 0; k < 4; k++)
        if (m[446 + 16 * k + 4] == 0xee) {                      /* GPT */
            uint8_t h[SD_SEC];
            memcpy(h, sd_sec(v, 1), SD_SEC);
            if (memcmp(h, "EFI PART", 8) != 0)
                die("badfs", "the SD card's partition table (GPT) is damaged");
            uint64_t at = sd_u64(h + 72);
            uint32_t count = sd_u32(h + 80), size = sd_u32(h + 84);
            if (size < 128 || size > SD_SEC || SD_SEC % size)
                die("badfs", "the SD card's partition table (GPT) is damaged");
            for (uint32_t i = 0; i < count && i < 128; i++) {
                uint8_t e[SD_SEC];
                memcpy(e, sd_sec(v, at + (uint64_t)i * size / SD_SEC) + (uint64_t)i * size % SD_SEC, size);
                static const uint8_t zero[16];
                if (memcmp(e, zero, 16) != 0 && sd_u64(e + 32) && sd_mount_at(v, sd_u64(e + 32)))
                    return;
            }
            die("unsupported", "the SD card has no FAT or exFAT partition");
        }
    uint8_t mbr[SD_SEC];
    memcpy(mbr, m, SD_SEC);
    for (int k = 0; k < 4; k++) {
        const uint8_t *e = mbr + 446 + 16 * k;
        if (e[4] && e[4] != 0x05 && e[4] != 0x0f && sd_u32(e + 8) && sd_mount_at(v, sd_u32(e + 8)))
            return;
    }
    die("unsupported", "the SD card has no FAT or exFAT partition");
}

/* The cluster after c, or 0 at the chain's end. */
static uint32_t sd_next(sdvol_t *v, uint32_t c)
{
    uint32_t n;
    if (v->type == 12) {
        uint64_t off = c + c / 2;
        uint8_t lo = sd_sec(v, v->fat + off / SD_SEC)[off % SD_SEC];
        uint8_t hi = sd_sec(v, v->fat + (off + 1) / SD_SEC)[(off + 1) % SD_SEC];
        n = (uint32_t)(lo | hi << 8);
        n = c & 1 ? n >> 4 : n & 0xfff;
        if (n >= 0xff8) return 0;
    } else if (v->type == 16) {
        uint64_t off = (uint64_t)c * 2;
        n = sd_u16(sd_sec(v, v->fat + off / SD_SEC) + off % SD_SEC);
        if (n >= 0xfff8) return 0;
    } else {
        uint64_t off = (uint64_t)c * 4;
        n = sd_u32(sd_sec(v, v->fat + off / SD_SEC) + off % SD_SEC);
        if (v->type == 32)
            n &= 0x0fffffff;
        if (n >= (v->type == 32 ? 0x0ffffff8u : 0xfffffff8u)) return 0;
    }
    if (n < 2 || n >= v->clusters + 2)
        die("badfs", "the SD card's file allocation table is damaged (cluster %u)", c);
    return n;
}

typedef struct {
    uint32_t first;                 /* 0: empty (or the FAT12/16 root when root is set) */
    uint64_t size;                  /* bytes; directories on FAT: not known (UINT64_MAX) */
    int      dir, contig, root;
    uint32_t mtime;                 /* seconds since 1970, as written (local time) */
    char     name[1024];
    int      ents;                  /* where its directory entries are (for writing) */
    uint64_t at_lba[21];
    uint16_t at_off[21];
} sdnode_t;

static void sd_at(sdnode_t *e, uint64_t lba, int off)
{
    if (e->ents < 21) {
        e->at_lba[e->ents] = lba;
        e->at_off[e->ents] = (uint16_t)off;
    }
    e->ents++;
}

typedef struct { sdvol_t *v; const sdnode_t *n; uint32_t clus, k, steps; uint64_t idx; } sdwalk_t;

static void sd_seen(sdvol_t *v, uint32_t c)
{
    if (!v->seen)
        v->seen = need(calloc((size_t)v->clusters / 8 + 2, 1));
    uint32_t i = c - 2;
    if (v->seen[i / 8] & (1u << (i % 8)))
        die("badfs", "the SD card's file allocation table loops (cluster %u)", c);
    v->seen[i / 8] |= (uint8_t)(1u << (i % 8));
    if (v->seen_n == v->seen_cap) {
        v->seen_cap = v->seen_cap ? v->seen_cap * 2 : 1024;
        v->seen_list = need(realloc(v->seen_list, v->seen_cap * sizeof(*v->seen_list)));
    }
    v->seen_list[v->seen_n++] = i;
}

/* Walks never overlap: each one starts by forgetting the clusters of the one before. */
static void sd_walk(sdwalk_t *w, sdvol_t *v, const sdnode_t *n)
{
    for (size_t k = 0; k < v->seen_n; k++)
        v->seen[v->seen_list[k] / 8] = 0;
    v->seen_n = 0;
    memset(w, 0, sizeof(*w));
    w->v = v;
    w->n = n;
    w->clus = n->first;
}

/* The next sector of a file or directory: 1 and *lba, or 0 at its end. */
static int sd_step(sdwalk_t *w, uint64_t *lba)
{
    sdvol_t *v = w->v;
    if (w->n->size != UINT64_MAX && w->idx * SD_SEC >= w->n->size)
        return 0;
    if (w->n->root && v->type <= 16) {
        if (w->idx >= v->root_secs)
            return 0;
        *lba = v->root_sec + w->idx++;
        return 1;
    }
    if (w->clus < 2)
        return 0;
    if (w->clus >= v->clusters + 2)
        die("badfs", "the SD card's file system points past its end");
    if (w->k == 0)
        sd_seen(v, w->clus);
    *lba = v->heap + (uint64_t)(w->clus - 2) * v->spc + w->k;
    w->idx++;
    if (++w->k == v->spc) {
        w->k = 0;
        if (++w->steps > v->clusters)
            die("badfs", "the SD card's file allocation table loops");
        w->clus = w->n->contig ? w->clus + 1 : sd_next(v, w->clus);
    }
    return 1;
}

static uint32_t sd_dostime(uint16_t date, uint16_t time)
{
    struct tm t = { .tm_year = 80 + (date >> 9), .tm_mon = ((date >> 5) & 15) - 1, .tm_mday = date & 31,
                    .tm_hour = time >> 11, .tm_min = (time >> 5) & 63, .tm_sec = (time & 31) * 2 };
    if (!date || t.tm_mon < 0 || t.tm_mon > 11 || !t.tm_mday)
        return 0;
    int64_t days = 0;                   /* days since 1970 (no time zone: as written) */
    int y = 1900 + t.tm_year;
    for (int k = 1970; k < y; k++)
        days += (k % 4 == 0 && (k % 100 || k % 400 == 0)) ? 366 : 365;
    static const int md[] = { 0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334 };
    days += md[t.tm_mon] + t.tm_mday - 1 + (t.tm_mon > 1 && (y % 4 == 0 && (y % 100 || y % 400 == 0)));
    return (uint32_t)(days * 86400 + t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec);
}

/* A name as one name, never a path: no separators or control characters. */
static void sd_clean(char *name)
{
    if (!strcmp(name, ".") || !strcmp(name, ".."))
        name[0] = '_';
    for (char *p = name; *p; p++)
        if (*p == '/' || *p == '\\' || *p == ':' || (unsigned char)*p < 0x20)
            *p = '_';
}

/* Every entry of a directory, to cb (non-zero: stop). */
static void sd_list(sdvol_t *v, const sdnode_t *d, int (*cb)(const sdnode_t *, void *), void *arg)
{
    sdwalk_t w;
    uint64_t lba;
    uint16_t lfn[260];
    int lfn_n = 0, lfn_sum = -1, left = 0, namelen = 0;
    sdnode_t e;
    uint64_t lpos[21];                  /* FAT: where the long name's entries are */
    uint16_t loff[21];
    int ln = 0;

    sd_walk(&w, v, d);
    memset(lfn, 0, sizeof(lfn));
    while (sd_step(&w, &lba)) {
        uint8_t s[SD_SEC];
        memcpy(s, sd_sec(v, lba), SD_SEC);
        for (int off = 0; off < SD_SEC; off += 32) {
            const uint8_t *x = s + off;
            if (v->type == 64) {
                if (x[0] == 0)
                    return;
                if (x[0] == 0x85) {
                    memset(&e, 0, sizeof(e));
                    sd_at(&e, lba, off);
                    left = x[1];
                    e.dir = (sd_u16(x + 4) & 0x10) != 0;
                    e.mtime = sd_dostime(sd_u16(x + 14), sd_u16(x + 12));
                    lfn_n = 0;
                    namelen = 0;
                } else if (x[0] == 0xc0 && left > 0) {
                    sd_at(&e, lba, off);
                    e.contig = (x[1] & 2) != 0;
                    namelen = x[3];
                    e.first = sd_u32(x + 20);
                    e.size = sd_u64(x + 24);
                    left--;
                } else if (x[0] == 0xc1 && left > 0) {
                    sd_at(&e, lba, off);
                    for (int i = 0; i < 15 && lfn_n < 255; i++)
                        lfn[lfn_n++] = sd_u16(x + 2 + 2 * i);
                    if (--left == 0 && namelen) {
                        sd_utf8(lfn, namelen < lfn_n ? namelen : lfn_n, e.name, sizeof(e.name));
                        sd_clean(e.name);
                        if (e.dir && e.size == 0)
                            e.size = UINT64_MAX;
                        if (e.name[0] && cb(&e, arg))
                            return;
                    }
                } else if (x[0] & 0x80) {
                    left = 0;                           /* bitmap, up-case table, label, others */
                }
                continue;
            }
            if (x[0] == 0)
                return;
            if (x[0] == 0xe5) {
                lfn_sum = -1;
                continue;
            }
            if (x[11] == 0x0f) {                        /* a part of a long name */
                int seq = x[0] & 0x1f;
                if (x[0] & 0x40) {
                    memset(lfn, 0, sizeof(lfn));
                    lfn_sum = x[13];
                    lfn_n = seq * 13;
                    ln = 0;
                }
                if (seq < 1 || seq > 20 || x[13] != lfn_sum || ln >= 20) {
                    lfn_sum = -1;
                    continue;
                }
                lpos[ln] = lba;
                loff[ln++] = (uint16_t)off;
                static const int at[13] = { 1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30 };
                for (int i = 0; i < 13; i++)
                    lfn[(seq - 1) * 13 + i] = sd_u16(x + at[i]);
                continue;
            }
            if (x[11] & 0x08) {                          /* volume label */
                lfn_sum = -1;
                continue;
            }
            memset(&e, 0, sizeof(e));
            uint8_t sum = 0;
            for (int i = 0; i < 11; i++)
                sum = (uint8_t)(((sum & 1) << 7) + (sum >> 1) + x[i]);
            if (lfn_sum == sum) {
                sd_utf8(lfn, lfn_n, e.name, sizeof(e.name));
                for (int i = 0; i < ln; i++)
                    sd_at(&e, lpos[i], loff[i]);
            } else {                                     /* 8.3, with the lower-case flags Windows sets */
                int n = 0;
                for (int i = 0; i < 8 && x[i] != ' '; i++)
                    e.name[n++] = (char)((x[12] & 0x08) ? tolower(i == 0 && x[0] == 0x05 ? 0xe5 : x[i]) : x[i]);
                if (x[8] != ' ') {
                    e.name[n++] = '.';
                    for (int i = 8; i < 11 && x[i] != ' '; i++)
                        e.name[n++] = (char)((x[12] & 0x10) ? tolower(x[i]) : x[i]);
                }
                e.name[n] = 0;
            }
            lfn_sum = -1;
            if (!strcmp(e.name, ".") || !strcmp(e.name, ".."))
                continue;
            sd_clean(e.name);
            e.dir = (x[11] & 0x10) != 0;
            e.first = (v->type == 32 ? (uint32_t)sd_u16(x + 20) << 16 : 0) | sd_u16(x + 26);
            e.size = e.dir ? UINT64_MAX : sd_u32(x + 28);
            e.mtime = sd_dostime(sd_u16(x + 24), sd_u16(x + 22));
            sd_at(&e, lba, off);                         /* the short entry last */
            if (cb(&e, arg))
                return;
        }
    }
}

static void sd_root(sdvol_t *v, sdnode_t *n)
{
    memset(n, 0, sizeof(*n));
    n->dir = n->root = 1;
    n->size = UINT64_MAX;
    n->first = v->type <= 16 ? 0 : v->root_clus;
}

typedef struct { const char *want; sdnode_t *out; int found; } sdfind_t;

static int sd_find_cb(const sdnode_t *e, void *arg)
{
    sdfind_t *f = arg;
    if (strcasecmp(e->name, f->want) != 0)
        return 0;
    *f->out = *e;
    f->found = 1;
    return 1;
}

/* path: "/" or "" for the top, folders split by "/". */
static void sd_lookup(sdvol_t *v, const char *path, sdnode_t *out)
{
    char part[1024];
    sd_root(v, out);
    while (*path) {
        while (*path == '/')
            path++;
        size_t n = strcspn(path, "/");
        if (!n)
            break;
        if (n >= sizeof(part) || !out->dir)
            die("notfound", "%s: not found on the SD card", path);
        memcpy(part, path, n);
        part[n] = 0;
        if (!strcmp(part, ".") || !strcmp(part, ".."))
            die("usage", "paths on the SD card are written in full, without . or ..");
        sdnode_t d = *out;
        sdfind_t f = { part, out, 0 };
        sd_list(v, &d, sd_find_cb, &f);
        if (!f.found)
            die("notfound", "%s: not found on the SD card", part);
        path += n;
    }
}

static sdvol_t *sd_open(const char *src)
{
    sdvol_t *v = need(calloc(1, sizeof(*v)));
    v->fd = -1;
    sd_now = v;
    cancel_point();
    if (use_hw(src)) {
        if (!(v->hw = sdhw_open())) {
            cancel_point();
            switch (ps3mca_open_error) {
            case ENODEV:      die("no_card", "the adaptor was not found, or access to it was denied");
            case EBUSY:       die("busy", "the adaptor is in use by another program");
            case EMEDIUMTYPE: die("unsupported", "a memory card is in the adaptor, not an SD card adapter");
            case ENOMEDIUM:   die("no_card", "no SD card answered (an MC2SIO or MX4SIO with a microSD in it)");
            case ECANCELED:   die("cancelled", "cancelled");
            default:          die("io", "the SD card did not answer correctly");
            }
        }
        sdhw_info_t in;
        sdhw_info(v->hw, &in);
        v->total = in.sectors;
    } else {
        struct stat st;
        v->fd = open(src, (sd_writing ? O_RDWR : O_RDONLY) | O_CLOEXEC);
        if (v->fd < 0 || fstat(v->fd, &st) != 0)
            die(errno == ENOENT ? "notfound" : "io", "%s: %s", src, strerror(errno));
        if (!S_ISREG(st.st_mode))
            die("unsupported", "%s is not a regular file", src);
        v->total = (uint64_t)st.st_size / SD_SEC;
    }
    sd_mount(v);
    if (v->type == 64 || v->type == 32 || !v->label[0]) {   /* the label in the top folder wins */
        sdnode_t r;
        sd_root(v, &r);
        sdwalk_t w;
        uint64_t lba;
        sd_walk(&w, v, &r);
        for (int k = 0; k < 4 && sd_step(&w, &lba); k++) {
            const uint8_t *s = sd_sec(v, lba);
            for (int off = 0; off < SD_SEC; off += 32) {
                const uint8_t *x = s + off;
                if (x[0] == 0)
                    goto done;
                if (v->type == 64 && x[0] == 0x83 && x[1] <= 11) {
                    uint16_t u[11];
                    for (int i = 0; i < x[1]; i++)
                        u[i] = sd_u16(x + 2 + 2 * i);
                    sd_utf8(u, x[1], v->label, sizeof(v->label));
                    goto done;
                }
                if (v->type != 64 && x[0] != 0xe5 && x[11] != 0x0f && (x[11] & 0x18) == 0x08) {
                    int n = 11;
                    while (n && x[n - 1] == ' ')
                        n--;
                    memcpy(v->label, x, (size_t)n);
                    v->label[n] = 0;
                    goto done;
                }
            }
        }
    done:;
    }
    return v;
}

/* Which card: a hash of its CID (maker, product, serial) and size, never the serial itself. */
static void sd_card_id(sdvol_t *v, char out[17])
{
    uint8_t h[32];
    if (v->hw) {
        sdhw_info_t in;
        sdhw_info(v->hw, &in);
        char b[64];
        int n = snprintf(b, sizeof(b), "sd:%u:%.2s:%.5s:%u:%llu", in.maker, in.oem, in.product, in.serial,
                         (unsigned long long)in.sectors);
        sha256(b, (size_t)n, h);
    } else {
        const uint8_t *s = sd_sec(v, v->base);                 /* an image: its volume's serial number */
        char b[64];
        uint32_t serial = sd_u32(s + (v->type == 64 ? 100 : v->type == 32 ? 67 : 39));
        int n = snprintf(b, sizeof(b), "img:%d:%u:%llu:%llu", v->type, serial, (unsigned long long)v->base,
                         (unsigned long long)v->total);
        sha256(b, (size_t)n, h);
    }
    for (int i = 0; i < 8; i++)
        sprintf(out + 2 * i, "%02x", h[i]);
}

static const char *sd_fs_name(const sdvol_t *v)
{
    return v->type == 12 ? "FAT12" : v->type == 16 ? "FAT16" : v->type == 32 ? "FAT32" : "exFAT";
}

static void cmd_sd_info(char **a)
{
    sdvol_t *v = sd_open(a[0]);
    fprintf(J, ",\"kind\":\"%s\",\"bytes\":%llu,\"fs\":\"%s\",\"label\":", v->hw ? "hw" : "image",
            (unsigned long long)v->total * SD_SEC, sd_fs_name(v));
    js(J, v->label);
    fprintf(J, ",\"cluster_bytes\":%u,\"volume_bytes\":%llu,\"partition_start\":%llu", v->spc * SD_SEC,
            (unsigned long long)v->clusters * v->spc * SD_SEC, (unsigned long long)v->base);
    if (v->free_bytes >= 0)
        fprintf(J, ",\"free_bytes\":%lld", (long long)v->free_bytes);
    if (v->hw) {
        sdhw_info_t in;
        sdhw_info(v->hw, &in);
        fprintf(J, ",\"maker\":%u,\"product\":", in.maker);
        js(J, in.product);
        fprintf(J, ",\"sdhc\":%s", in.high_capacity ? "true" : "false");
    }
    char id[17];
    sd_card_id(v, id);
    fprintf(J, ",\"card_id\":\"%s\",\"sectors_read\":%llu", id, (unsigned long long)v->reads);
    sd_close_all();
}

typedef struct { int n; } sdls_t;

static int sd_ls_cb(const sdnode_t *e, void *arg)
{
    sdls_t *k = arg;
    fputs(k->n++ ? ",{\"name\":" : "{\"name\":", J);
    js(J, e->name);
    if (e->dir)
        fputs(",\"dir\":true", J);
    else
        fprintf(J, ",\"dir\":false,\"size\":%llu", (unsigned long long)e->size);
    fprintf(J, ",\"mtime\":%u}", e->mtime);
    return 0;
}

static void cmd_sd_ls(char **a)
{
    sdvol_t *v = sd_open(a[0]);
    sdnode_t d;
    sd_lookup(v, a[1], &d);
    if (!d.dir)
        die("unsupported", "%s is a file, not a folder", a[1]);
    fputs(",\"path\":", J);
    js(J, a[1]);
    fputs(",\"entries\":[", J);
    sdls_t k = { 0 };
    sd_list(v, &d, sd_ls_cb, &k);
    fprintf(J, "],\"sectors_read\":%llu", (unsigned long long)v->reads);
    sd_close_all();
}

/* ---- copying out ---- */

typedef struct { uint64_t files, bytes, done; int depth; } sdget_t;

static void sd_copy_file(sdvol_t *v, const sdnode_t *f, const char *out_path, sdget_t *g)
{
    sdwalk_t w;
    uint64_t lba, left = f->size;
    sdnode_t n = *f;
    if (n.size > (uint64_t)v->clusters * v->spc * SD_SEC)
        die("badfs", "%s is larger than the SD card", f->name);
    out_open(out_path);
    sd_walk(&w, v, &n);
    while (left && sd_step(&w, &lba)) {
        size_t k = left < SD_SEC ? (size_t)left : SD_SEC;
        out_write(sd_sec(v, lba), k);
        left -= k;
        g->done += k;
        progress("read", g->done, g->bytes);
    }
    if (left)
        die("badfs", "%s is shorter on the SD card than its size says", f->name);
    out_commit();
    g->files++;
}

static void sd_mkdir(const char *p)
{
#ifdef _WIN32
    int r = mkdir(p);
#else
    int r = mkdir(p, 0755);
#endif
    if (r != 0)
        die(errno == EEXIST ? "exists" : errno == ENOSPC ? "space" : "io", "%s: %s", p, strerror(errno));
}

typedef struct { sdnode_t *v; int n, cap; } sdkids_t;

static int sd_kids_cb(const sdnode_t *e, void *arg)
{
    sdkids_t *k = arg;
    if (k->n == k->cap) {
        k->cap = k->cap ? k->cap * 2 : 32;
        k->v = need(realloc(k->v, (size_t)k->cap * sizeof(*k->v)));
    }
    k->v[k->n++] = *e;
    return 0;
}

/* Sizes first (for the progress), then the copies. */
static void sd_tree(sdvol_t *v, const sdnode_t *d, const char *out_dir, sdget_t *g, int copy)
{
    sdkids_t k = { 0 };
    if (++g->depth > 32)
        die("badfs", "the folders on the SD card nest too deep");
    sd_list(v, d, sd_kids_cb, &k);
    if (copy)
        sd_mkdir(out_dir);
    for (int i = 0; i < k.n; i++) {
        char p[4096];
        if (snprintf(p, sizeof(p), "%s/%s", out_dir, k.v[i].name) >= (int)sizeof(p))
            die("unsupported", "a name on the SD card makes too long a path here");
        if (k.v[i].dir)
            sd_tree(v, &k.v[i], p, g, copy);
        else if (copy)
            sd_copy_file(v, &k.v[i], p, g);
        else
            g->bytes += k.v[i].size;
    }
    g->depth--;
    free(k.v);
}

static void cmd_sd_get(char **a)
{
    sdvol_t *v = sd_open(a[0]);
    sdnode_t n;
    sdget_t g = { 0 };
    struct stat st;

    sd_lookup(v, a[1], &n);
    if (stat(a[2], &st) == 0)
        die("exists", "%s already exists", a[2]);
    if (n.dir) {
        sd_tree(v, &n, a[2], &g, 0);
        sd_tree(v, &n, a[2], &g, 1);
    } else {
        g.bytes = n.size;
        sd_copy_file(v, &n, a[2], &g);
    }
    progress("read", g.bytes, g.bytes);
    fputs(",\"path\":", J);
    js(J, a[2]);
    fprintf(J, ",\"files\":%llu,\"bytes\":%llu,\"sectors_read\":%llu", (unsigned long long)g.files,
            (unsigned long long)g.done, (unsigned long long)v->reads);
    sd_close_all();
}

/* ---- writing: sd-put, sd-rm, sd-mkdir ------------------------------------------------------------------
 * The order makes a stop at any point safe for what was there: new clusters are marked used and filled first,
 * the directory entry (one sector, or two for a long name) is switched last, and only then are the old ones
 * freed. A stop leaves at worst clusters marked used that nothing points to, which fsck reclaims. FAT32's
 * free count is marked unknown until the end. Every sector written to the SD card is read back. */

typedef struct { uint32_t first; uint64_t size; int contig, ok; } sdbitmap_t;
static sdbitmap_t sd_bm;            /* exFAT: the allocation bitmap */

static void sd_wsec(sdvol_t *v, uint64_t lba, const uint8_t *d)
{
    if (lba >= v->total || lba < v->base)
        die("badfs", "a write would fall outside the SD card's volume");
    if (v->hw) {
        int r = sdhw_write(v->hw, lba, d);
        if (r == -EROFS)
            die("readonly", "the SD card is write-protected (or locked)");
        if (r == -ENODEV)
            die("removed", "the adaptor was unplugged while writing");
        if (r == -EILSEQ)
            die("io", "a sector read back differently from what was written: the SD card may be failing");
        if (r)
            die("io", "the SD card did not take a write (sector %llu)", (unsigned long long)lba);
    } else if (pwrite(v->fd, d, SD_SEC, (off_t)(lba * SD_SEC)) != SD_SEC) {
        die(errno == ENOSPC ? "space" : "io", "the image could not be written: %s", strerror(errno));
    }
    unsigned i = (unsigned)(lba % SD_CACHE);
    memcpy(v->cache[i], d, SD_SEC);
    v->tag[i] = lba + 1;
    v->writes++;
}

/* n bytes at byte offset off from sector base, read-modify-write, a sector at a time. */
static void sd_poke(sdvol_t *v, uint64_t base, uint64_t off, const void *data, size_t n)
{
    const uint8_t *p = data;
    while (n) {
        uint64_t lba = base + off / SD_SEC;
        size_t at = (size_t)(off % SD_SEC), k = SD_SEC - at < n ? SD_SEC - at : n;
        uint8_t s[SD_SEC];
        memcpy(s, sd_sec(v, lba), SD_SEC);
        if (memcmp(s + at, p, k) != 0) {
            memcpy(s + at, p, k);
            sd_wsec(v, lba, s);
        }
        p += k;
        off += k;
        n -= k;
    }
}

static uint32_t sd_eoc(sdvol_t *v) { return v->type == 12 ? 0xfff : v->type == 16 ? 0xffff : v->type == 32 ? 0x0fffffff : 0xffffffff; }

/* A FAT entry, in every copy. */
static void sd_fat_set(sdvol_t *v, uint32_t c, uint32_t val)
{
    for (uint32_t f = 0; f < v->nfats; f++) {
        uint64_t base = v->fat + (uint64_t)f * v->fatsz;
        if (v->type == 12) {
            uint64_t off = c + c / 2;
            uint8_t b[2] = { sd_sec(v, base + off / SD_SEC)[off % SD_SEC], sd_sec(v, base + (off + 1) / SD_SEC)[(off + 1) % SD_SEC] };
            uint16_t w = (uint16_t)(b[0] | b[1] << 8);
            w = c & 1 ? (uint16_t)((w & 0x000f) | (val & 0xfff) << 4) : (uint16_t)((w & 0xf000) | (val & 0xfff));
            uint8_t o[2] = { (uint8_t)w, (uint8_t)(w >> 8) };
            sd_poke(v, base, off, o, 2);
        } else if (v->type == 16) {
            uint8_t o[2] = { (uint8_t)val, (uint8_t)(val >> 8) };
            sd_poke(v, base, (uint64_t)c * 2, o, 2);
        } else {
            uint64_t off = (uint64_t)c * 4;
            if (v->type == 32)
                val = (val & 0x0fffffff) | (sd_u32(sd_sec(v, base + off / SD_SEC) + off % SD_SEC) & 0xf0000000);
            uint8_t o[4] = { (uint8_t)val, (uint8_t)(val >> 8), (uint8_t)(val >> 16), (uint8_t)(val >> 24) };
            sd_poke(v, base, off, o, 4);
        }
    }
}

static uint32_t sd_fat_get(sdvol_t *v, uint32_t c)
{
    if (v->type == 12) {
        uint64_t off = c + c / 2;
        uint16_t w = (uint16_t)(sd_sec(v, v->fat + off / SD_SEC)[off % SD_SEC] | sd_sec(v, v->fat + (off + 1) / SD_SEC)[(off + 1) % SD_SEC] << 8);
        return c & 1 ? w >> 4 : w & 0xfff;
    }
    if (v->type == 16)
        return sd_u16(sd_sec(v, v->fat + (uint64_t)c * 2 / SD_SEC) + (uint64_t)c * 2 % SD_SEC);
    uint32_t x = sd_u32(sd_sec(v, v->fat + (uint64_t)c * 4 / SD_SEC) + (uint64_t)c * 4 % SD_SEC);
    return v->type == 32 ? x & 0x0fffffff : x;
}

/* exFAT: the sector of the allocation bitmap that holds cluster c's bit, and the bit's place. */
static uint64_t sd_bm_sector(sdvol_t *v, uint32_t c, unsigned *byte, unsigned *bit)
{
    uint64_t idx = (uint64_t)(c - 2) / 8;
    *byte = (unsigned)(idx % SD_SEC);
    *bit = (c - 2) % 8;
    uint64_t want = idx / SD_SEC, n = 0, lba = 0;
    sdnode_t b = { .first = sd_bm.first, .size = sd_bm.size, .contig = sd_bm.contig };
    sdwalk_t w;
    if (sd_bm.contig)                       /* no walk needed */
        return v->heap + (uint64_t)(sd_bm.first - 2) * v->spc + want;
    sd_walk(&w, v, &b);
    while (sd_step(&w, &lba))
        if (n++ == want)
            return lba;
    die("badfs", "the SD card's allocation bitmap is shorter than the volume");
}

static int sd_used(sdvol_t *v, uint32_t c)
{
    if (v->type != 64)
        return sd_fat_get(v, c) != 0;
    unsigned by, bi;
    uint64_t lba = sd_bm_sector(v, c, &by, &bi);
    return (sd_sec(v, lba)[by] >> bi) & 1;
}

static void sd_mark(sdvol_t *v, uint32_t c, int used)
{
    if (v->type != 64)
        return;                             /* FAT: the entry itself says it */
    unsigned by, bi;
    uint64_t lba = sd_bm_sector(v, c, &by, &bi);
    uint8_t s[SD_SEC];
    memcpy(s, sd_sec(v, lba), SD_SEC);
    uint8_t was = s[by];
    s[by] = (uint8_t)(used ? s[by] | 1u << bi : s[by] & ~(1u << bi));
    if (s[by] != was)
        sd_wsec(v, lba, s);
}

static uint32_t sd_hint;                    /* where the last free cluster was found */

/* n free clusters into out, marked used and chained (the last one ends the chain). Searched from FAT32's hint,
 * else from the end of the volume backwards, where a card filled in order still has room. */
static void sd_alloc(sdvol_t *v, uint32_t n, uint32_t *out)
{
    uint32_t got = 0, first = 2, last = v->clusters + 1, scanned = 0;
    int down = 1;
    uint32_t c = last;
    if (v->type == 32 && v->fsinfo) {
        uint32_t h = sd_u32(sd_sec(v, v->fsinfo) + 492);
        if (h >= first && h <= last) {
            c = h;
            down = 0;
        }
    }
    if (sd_hint >= first && sd_hint <= last) {
        c = sd_hint;
        down = 0;
    }
    while (got < n) {
        if (scanned++ > v->clusters)
            die("space", "the SD card is full");
        if (!sd_used(v, c)) {
            int dup = 0;
            for (uint32_t i = 0; i < got; i++)
                dup |= out[i] == c;
            if (!dup)
                out[got++] = c;
        }
        if (got % 4096 == 0)
            cancel_point();
        if (down)
            c = c > first ? c - 1 : last;
        else
            c = c < last ? c + 1 : first;
    }
    sd_hint = c;
    for (uint32_t i = got; i-- > 0; ) {     /* marked from the end: a stop leaves a chain that ends */
        sd_mark(v, out[i], 1);
        sd_fat_set(v, out[i], i + 1 < got ? out[i + 1] : sd_eoc(v));
    }
}

/* The clusters of a file or folder, freed. */
static void sd_free(sdvol_t *v, uint32_t first, uint64_t size, int contig)
{
    if (first < 2)
        return;
    uint64_t cb = (uint64_t)v->spc * SD_SEC;
    uint32_t c = first, steps = 0;
    while (c >= 2 && c < v->clusters + 2) {
        if (++steps > v->clusters)
            die("badfs", "the SD card's file allocation table loops");
        uint32_t next;
        if (contig)
            next = (uint64_t)steps * cb >= size ? 0 : c + 1;
        else {
            next = sd_fat_get(v, c);
            if (next >= (v->type == 12 ? 0xff8u : v->type == 16 ? 0xfff8u : v->type == 32 ? 0x0ffffff8u : 0xfffffff8u))
                next = 0;
            sd_fat_set(v, c, 0);
        }
        sd_mark(v, c, 0);
        c = next;
    }
}

static int64_t sd_free_count = -2;          /* FAT32 FSInfo's count at the start: -1 unknown */
static int64_t sd_delta;                    /* clusters taken (+) or given back (-) */

static void sd_fsinfo_begin(sdvol_t *v)
{
    if (v->type != 32 || !v->fsinfo)
        return;
    const uint8_t *f = sd_sec(v, v->fsinfo);
    if (sd_u32(f) != 0x41615252 || sd_u32(f + 484) != 0x61417272)
        return;
    uint32_t fr = sd_u32(f + 488);
    sd_free_count = fr <= v->clusters ? (int64_t)fr : -1;
    if (fr != 0xffffffff) {
        uint8_t u[4] = { 0xff, 0xff, 0xff, 0xff };
        sd_poke(v, v->fsinfo, 488, u, 4);
    }
}

static void sd_fsinfo_end(sdvol_t *v)
{
    if (sd_free_count < 0)
        return;
    int64_t fr = sd_free_count - sd_delta;
    if (fr < 0 || fr > v->clusters)
        return;
    uint8_t u[8];
    sd_w32(u, (uint32_t)fr);
    sd_w32(u + 4, sd_hint >= 2 && sd_hint <= v->clusters + 1 ? sd_hint : 0xffffffff);
    sd_poke(v, v->fsinfo, 488, u, 8);
}

/* Data into fresh clusters: their first one, 0 for nothing. */
static uint32_t sd_store(sdvol_t *v, const uint8_t *data, uint64_t n, int zero_whole)
{
    uint64_t cb = (uint64_t)v->spc * SD_SEC;
    uint32_t k = (uint32_t)((n + cb - 1) / cb);
    if (!k)
        return 0;
    uint32_t *cl = need(malloc(k * sizeof(*cl)));
    sd_alloc(v, k, cl);
    sd_delta += k;
    uint64_t done = 0;
    for (uint32_t i = 0; i < k; i++)
        for (uint32_t s = 0; s < v->spc; s++) {
            uint64_t at = (uint64_t)i * cb + (uint64_t)s * SD_SEC;
            if (at >= n && !zero_whole)
                break;
            uint8_t sec[SD_SEC] = { 0 };
            if (at < n)
                memcpy(sec, data + at, n - at < SD_SEC ? n - at : SD_SEC);
            sd_wsec(v, v->heap + (uint64_t)(cl[i] - 2) * v->spc + s, sec);
            done = at + SD_SEC < n ? at + SD_SEC : n;
            progress("write", done, n);
        }
    uint32_t first = cl[0];
    free(cl);
    return first;
}

/* Local time now, as FAT's date and time, and exFAT's offset from UTC (in 15-minute steps, with its valid bit). */
static void sd_now_dos(uint16_t *date, uint16_t *time_, uint8_t *utc)
{
    time_t t = time(NULL);
    struct tm tm;
#ifdef _WIN32
    localtime_s(&tm, &t);
    long off = 0;
    *utc = 0;
#else
    localtime_r(&t, &tm);
    long off = tm.tm_gmtoff / 900;
    *utc = (uint8_t)(0x80 | (off & 0x7f));
#endif
    (void)off;
    if (tm.tm_year < 80)
        tm.tm_year = 80;
    *date = (uint16_t)((tm.tm_year - 80) << 9 | (tm.tm_mon + 1) << 5 | tm.tm_mday);
    *time_ = (uint16_t)(tm.tm_hour << 11 | tm.tm_min << 5 | tm.tm_sec / 2);
}

/* UTF-8 to UTF-16; -1 if not valid UTF-8. */
static int sd_utf16(const char *s, uint16_t *out, int max)
{
    int n = 0;
    const unsigned char *p = (const unsigned char *)s;
    while (*p) {
        uint32_t c;
        int k = *p < 0x80 ? 0 : (*p & 0xe0) == 0xc0 ? 1 : (*p & 0xf0) == 0xe0 ? 2 : (*p & 0xf8) == 0xf0 ? 3 : -1;
        if (k < 0)
            return -1;
        c = k ? *p & (0x3f >> k) : *p;
        for (int i = 1; i <= k; i++) {
            if ((p[i] & 0xc0) != 0x80)
                return -1;
            c = c << 6 | (p[i] & 0x3f);
        }
        if ((k == 1 && c < 0x80) || (k == 2 && c < 0x800) || (k == 3 && c < 0x10000) || c > 0x10ffff || (c >= 0xd800 && c < 0xe000))
            return -1;
        p += k + 1;
        if (c >= 0x10000) {
            if (n + 2 > max)
                return -1;
            c -= 0x10000;
            out[n++] = (uint16_t)(0xd800 + (c >> 10));
            out[n++] = (uint16_t)(0xdc00 + (c & 0x3ff));
        } else {
            if (n + 1 > max)
                return -1;
            out[n++] = (uint16_t)c;
        }
    }
    return n;
}

/* A name the file system (and Windows) can hold, as UTF-16; its length. */
static int sd_new_name(const char *name, uint16_t *u)
{
    int n = sd_utf16(name, u, 255);
    if (n <= 0 || !strcmp(name, ".") || !strcmp(name, ".."))
        die("unsupported", "%s: not a name the SD card can hold", name);
    for (int i = 0; i < n; i++)
        if (u[i] < 0x20 || strchr("/\\:*?\"<>|", u[i] < 0x80 ? (int)u[i] : 'a') != NULL)
            die("unsupported", "%s: names cannot hold / \\ : * ? \" < > | or control characters", name);
    if (u[n - 1] == ' ' || u[n - 1] == '.')
        die("unsupported", "%s: a name cannot end with a space or a dot", name);
    return n;
}

static uint16_t sd_upcase(uint16_t c) { return sd_up ? sd_up[c] : (c >= 'a' && c <= 'z' ? (uint16_t)(c - 32) : c); }

/* exFAT: the allocation bitmap and the up-case table, from the top folder's entries. */
static void sd_exfat_tables(sdvol_t *v)
{
    if (v->nfats != 1)
        die("unsupported", "this exFAT volume has two FATs (TexFAT); it can only be read");
    sdnode_t r;
    sd_root(v, &r);
    sdwalk_t w;
    uint64_t lba, up_size = 0;
    uint32_t up_first = 0;
    sd_walk(&w, v, &r);
    for (int k = 0; k < 64 && sd_step(&w, &lba) && !(sd_bm.ok && up_first); k++) {
        const uint8_t *s = sd_sec(v, lba);
        for (int off = 0; off < SD_SEC; off += 32) {
            if (s[off] == 0x81 && !sd_bm.ok) {
                sd_bm.first = sd_u32(s + off + 20);
                sd_bm.size = sd_u64(s + off + 24);
                sd_bm.ok = 1;
            } else if (s[off] == 0x82) {
                up_first = sd_u32(s + off + 20);
                up_size = sd_u64(s + off + 24);
            }
        }
    }
    if (!sd_bm.ok || sd_bm.size < ((uint64_t)v->clusters + 7) / 8)
        die("badfs", "the SD card's allocation bitmap was not found");
    /* Contiguous in practice; walked by its FAT chain unless that is empty. */
    sd_bm.contig = sd_fat_get(v, sd_bm.first) == 0;
    if (!up_first || up_size < 2 || up_size > 256 * 1024)
        die("badfs", "the SD card's up-case table was not found");
    uint8_t *raw = need(malloc(up_size));
    sdnode_t u = { .first = up_first, .size = up_size };
    u.contig = sd_fat_get(v, up_first) == 0;
    uint64_t got = 0;
    sd_walk(&w, v, &u);
    while (got < up_size && sd_step(&w, &lba)) {
        size_t k = up_size - got < SD_SEC ? (size_t)(up_size - got) : SD_SEC;
        memcpy(raw + got, sd_sec(v, lba), k);
        got += k;
    }
    sd_up = need(malloc(65536 * sizeof(*sd_up)));
    for (uint32_t i = 0; i < 65536; i++)
        sd_up[i] = (uint16_t)i;
    uint32_t c = 0;
    for (uint64_t i = 0; i + 1 < got && c < 65536; i += 2) {
        uint16_t x = sd_u16(raw + i);
        if (x == 0xffff && i + 3 < got) {       /* a run of characters that map to themselves */
            c += sd_u16(raw + i + 2);
            i += 2;
        } else {
            sd_up[c++] = x;
        }
    }
    free(raw);
}

/* The entries of a directory as written: their place, and the short names in use (FAT). */
typedef struct { uint64_t lba[64]; uint16_t off[64]; int n; } sdslots_t;

/* need consecutive free entries in d; 0 and the slots, or -1 if there is no such run. */
static int sd_find_slots(sdvol_t *v, const sdnode_t *d, int need_, sdslots_t *sl, uint8_t (*shorts)[11], int *nshort, int max_short,
                         uint32_t *last_clus)
{
    sdwalk_t w;
    uint64_t lba;
    int run = 0, found = -1, ended = 0;
    sl->n = 0;
    *nshort = 0;
    *last_clus = 0;
    sd_walk(&w, v, d);
    while (sd_step(&w, &lba)) {
        if (!(d->root && v->type <= 16))
            *last_clus = (uint32_t)((lba - v->heap) / v->spc + 2);
        const uint8_t *s = sd_sec(v, lba);
        for (int off = 0; off < SD_SEC; off += 32) {
            const uint8_t *x = s + off;
            int free_ = ended || (v->type == 64 ? !(x[0] & 0x80) : (x[0] == 0 || x[0] == 0xe5));
            if (x[0] == 0)
                ended = 1;
            if (v->type != 64 && !free_ && x[11] != 0x0f && *nshort < max_short)
                memcpy(shorts[(*nshort)++], x, 11);
            if (found < 0) {
                if (free_) {
                    sl->lba[run] = lba;
                    sl->off[run] = (uint16_t)off;
                    if (++run == need_)
                        found = 0;
                } else {
                    run = 0;
                }
            }
        }
    }
    sl->n = found == 0 ? need_ : 0;
    return found;
}

/* d has no room: one more cluster, zeroed, joined to its chain. FAT12/16's top folder cannot grow. */
static void sd_grow_dir(sdvol_t *v, sdnode_t *d, uint32_t last)
{
    if (d->root && v->type <= 16)
        die("space", "the SD card's top folder is full");
    if (last < 2)
        die("badfs", "the folder has no clusters");
    uint64_t cb = (uint64_t)v->spc * SD_SEC;
    uint8_t *z = need(calloc(1, cb));
    if (v->type == 64 && d->contig) {           /* its clusters have no FAT chain yet: give them one */
        uint32_t n = (uint32_t)((d->size + cb - 1) / cb);
        for (uint32_t i = 0; i < n; i++)
            sd_fat_set(v, d->first + i, i + 1 < n ? d->first + i + 1 : sd_eoc(v));
    }
    uint32_t c = sd_store(v, z, cb, 1);
    free(z);
    sd_fat_set(v, last, c);
    if (v->type == 64 && !d->root) {            /* its size, in its stream entry, with the set's checksum */
        d->size += cb;
        d->contig = 0;
        uint8_t set[21 * 32];
        int n = d->ents < 21 ? d->ents : 21;
        for (int i = 0; i < n; i++)
            memcpy(set + i * 32, sd_sec(v, d->at_lba[i]) + d->at_off[i], 32);
        set[32 + 1] &= (uint8_t)~2;
        for (int i = 0; i < 8; i++) {
            set[32 + 8 + i] = (uint8_t)(d->size >> (8 * i));
            set[32 + 24 + i] = (uint8_t)(d->size >> (8 * i));
        }
        uint16_t sum = 0;
        for (int i = 0; i < n * 32; i++)
            if (i != 2 && i != 3)
                sum = (uint16_t)(((sum & 1) ? 0x8000 : 0) + (sum >> 1) + set[i]);
        set[2] = (uint8_t)sum;
        set[3] = (uint8_t)(sum >> 8);
        for (int i = 0; i < n; i++)
            sd_poke(v, d->at_lba[i], d->at_off[i], set + i * 32, 32);
    } else if (v->type == 64) {
        d->size = UINT64_MAX;
    }
}

/* A short (8.3) name for name, unique in the folder; flags gets the lower-case bits when the name itself fits. */
static int sd_short(const uint16_t *u, int n, uint8_t out[11], uint8_t *flags, uint8_t (*shorts)[11], int nshort)
{
    static const char bad[] = "\"*+,./:;<=>?[\\]|";
    int dot = -1, fits = n <= 12, lower_b = 0, upper_b = 0, lower_e = 0, upper_e = 0;
    for (int i = 0; i < n; i++)
        if (u[i] == '.')
            dot = i;
    memset(out, ' ', 11);
    *flags = 0;
    int bl = dot < 0 ? n : dot, el = dot < 0 ? 0 : n - dot - 1;
    if (bl == 0 || bl > 8 || el > 3)
        fits = 0;
    for (int i = 0; i < n && fits; i++) {
        uint16_t c = u[i];
        if (i == dot)
            continue;
        if (c >= 0x80 || c == ' ' || strchr(bad, c) || (c == '.' && i != dot))
            fits = 0;
        int in_ext = dot >= 0 && i > dot;
        if (c >= 'a' && c <= 'z')
            *(in_ext ? &lower_e : &lower_b) = 1;
        if (c >= 'A' && c <= 'Z')
            *(in_ext ? &upper_e : &upper_b) = 1;
    }
    if (fits && !(lower_b && upper_b) && !(lower_e && upper_e)) {
        for (int i = 0; i < bl; i++)
            out[i] = (uint8_t)toupper(u[i]);
        for (int i = 0; i < el; i++)
            out[8 + i] = (uint8_t)toupper(u[dot + 1 + i]);
        *flags = (uint8_t)((lower_b ? 0x08 : 0) | (lower_e ? 0x10 : 0));
        int clash = 0;
        for (int k = 0; k < nshort; k++)
            clash |= memcmp(shorts[k], out, 11) == 0;
        if (!clash)
            return 1;                               /* no long name needed */
        memset(out, ' ', 11);
        *flags = 0;
    }
    char basis[9] = { 0 }, ext[4] = { 0 };
    int b = 0, e = 0;
    for (int i = 0; i < (dot < 0 ? n : dot) && b < 6; i++) {
        uint16_t c = u[i];
        if (c == ' ' || c == '.')
            continue;
        basis[b++] = (char)(c >= 0x80 || strchr(bad, c) ? '_' : toupper(c));
    }
    if (!b)
        basis[b++] = '_';
    for (int i = dot + 1; dot >= 0 && i < n && e < 3; i++) {
        uint16_t c = u[i];
        if (c == ' ')
            continue;
        ext[e++] = (char)(c >= 0x80 || strchr(bad, c) ? '_' : toupper(c));
    }
    for (int k = 1; k < 1000000; k++) {
        char tail[8];
        int tl = snprintf(tail, sizeof(tail), "~%d", k), keep = b + tl > 8 ? 8 - tl : b;
        memset(out, ' ', 11);
        memcpy(out, basis, (size_t)keep);
        memcpy(out + keep, tail, (size_t)tl);
        memcpy(out + 8, ext, (size_t)e);
        int clash = 0;
        for (int j = 0; j < nshort; j++)
            clash |= memcmp(shorts[j], out, 11) == 0;
        if (!clash)
            return 0;
    }
    die("space", "too many similar names in this folder");
}

/* A new entry (set) for name in d: a file (first, size) or a folder. Written last, in order, so a stop
 * leaves at most a long name with no short entry, which is ignored. */
static void sd_add_entry(sdvol_t *v, sdnode_t *d, const char *name, int dir, uint32_t first, uint64_t size)
{
    uint16_t u[256];
    int n = sd_new_name(name, u);
    uint16_t date, tm_;
    uint8_t utc;
    sd_now_dos(&date, &tm_, &utc);
    uint8_t set[64 * 32];
    int k;
    static uint8_t shorts[4096][11];
    int nshort = 0;
    uint32_t last = 0;
    sdslots_t sl;
    memset(set, 0, sizeof(set));
    if (v->type == 64) {
        int names = (n + 14) / 15;
        k = 2 + names;
        set[0] = 0x85;
        set[1] = (uint8_t)(k - 1);
        set[4] = dir ? 0x10 : 0x20;
        uint32_t ts = (uint32_t)date << 16 | tm_;
        for (int i = 0; i < 3; i++)                 /* created, modified, accessed */
            sd_w32(set + 8 + 4 * i, ts);
        set[22] = set[23] = set[24] = utc;
        set[32] = 0xc0;
        set[33] = 0x01;                             /* allocation possible; chained in the FAT */
        set[35] = (uint8_t)n;
        uint16_t h = 0;
        for (int i = 0; i < n; i++) {
            uint16_t c = sd_upcase(u[i]);
            h = (uint16_t)(((h & 1) ? 0x8000 : 0) + (h >> 1) + (c & 0xff));
            h = (uint16_t)(((h & 1) ? 0x8000 : 0) + (h >> 1) + (c >> 8));
        }
        set[36] = (uint8_t)h;
        set[37] = (uint8_t)(h >> 8);
        for (int i = 0; i < 8; i++)
            set[40 + i] = set[56 + i] = (uint8_t)(size >> (8 * i));
        sd_w32(set + 52, first);
        for (int i = 0; i < n; i++) {
            uint8_t *x = set + 64 + (i / 15) * 32;
            x[0] = 0xc1;
            x[2 + (i % 15) * 2] = (uint8_t)u[i];
            x[3 + (i % 15) * 2] = (uint8_t)(u[i] >> 8);
        }
        for (int i = 0; i < names; i++)
            set[64 + i * 32] = 0xc1;
        uint16_t sum = 0;
        for (int i = 0; i < k * 32; i++)
            if (i != 2 && i != 3)
                sum = (uint16_t)(((sum & 1) ? 0x8000 : 0) + (sum >> 1) + set[i]);
        set[2] = (uint8_t)sum;
        set[3] = (uint8_t)(sum >> 8);
        if (sd_find_slots(v, d, k, &sl, shorts, &nshort, 0, &last) < 0) {
            sd_grow_dir(v, d, last);
            if (sd_find_slots(v, d, k, &sl, shorts, &nshort, 0, &last) < 0)
                die("space", "no room in the folder");
        }
    } else {
        uint8_t sn[11], flags;
        int lfn;
        if (sd_find_slots(v, d, 1, &sl, shorts, &nshort, 4096, &last) < 0)
            sl.n = 0;
        lfn = !sd_short(u, n, sn, &flags, shorts, nshort);
        int parts = lfn ? (n + 12) / 13 : 0;
        k = parts + 1;
        uint8_t sum = 0;
        for (int i = 0; i < 11; i++)
            sum = (uint8_t)(((sum & 1) << 7) + (sum >> 1) + sn[i]);
        static const int at[13] = { 1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30 };
        for (int p = 0; p < parts; p++) {           /* the last part first, as FAT stores them */
            int seq = parts - p;
            uint8_t *x = set + p * 32;
            x[0] = (uint8_t)(seq | (p == 0 ? 0x40 : 0));
            x[11] = 0x0f;
            x[13] = sum;
            for (int i = 0; i < 13; i++) {
                int ci = (seq - 1) * 13 + i;
                uint16_t c = ci < n ? u[ci] : ci == n ? 0 : 0xffff;
                x[at[i]] = (uint8_t)c;
                x[at[i] + 1] = (uint8_t)(c >> 8);
            }
        }
        uint8_t *x = set + parts * 32;
        memcpy(x, sn, 11);
        x[11] = dir ? 0x10 : 0x20;
        x[12] = flags;
        sd_w16(x + 14, tm_);
        sd_w16(x + 16, date);
        sd_w16(x + 18, date);
        sd_w16(x + 20, (uint16_t)(first >> 16));
        sd_w16(x + 22, tm_);
        sd_w16(x + 24, date);
        sd_w16(x + 26, (uint16_t)first);
        sd_w32(x + 28, dir ? 0 : (uint32_t)size);
        if (sd_find_slots(v, d, k, &sl, shorts, &nshort, 4096, &last) < 0) {
            sd_grow_dir(v, d, last);
            if (sd_find_slots(v, d, k, &sl, shorts, &nshort, 4096, &last) < 0)
                die("space", "no room in the folder");
        }
    }
    for (int i = 0; i < k; i++)
        sd_poke(v, sl.lba[i], sl.off[i], set + i * 32, 32);
}

/* An existing file's entry pointed at new contents. */
static void sd_point(sdvol_t *v, const sdnode_t *f, uint32_t first, uint64_t size)
{
    uint16_t date, tm_;
    uint8_t utc;
    sd_now_dos(&date, &tm_, &utc);
    if (f->ents < 1 || f->ents > 21)
        die("badfs", "the file's entry could not be found again");
    if (v->type == 64) {
        uint8_t set[21 * 32];
        for (int i = 0; i < f->ents; i++)
            memcpy(set + i * 32, sd_sec(v, f->at_lba[i]) + f->at_off[i], 32);
        if (set[0] != 0x85 || set[32] != 0xc0)
            die("badfs", "the file's entry is not as it was read");
        uint32_t ts = (uint32_t)date << 16 | tm_;
        sd_w32(set + 12, ts);                          /* modified */
        sd_w32(set + 16, ts);                          /* accessed */
        set[21] = 0;
        set[23] = set[24] = utc;
        set[33] = (uint8_t)((set[33] & ~2) | 1);     /* chained in the FAT */
        for (int i = 0; i < 8; i++)
            set[40 + i] = set[56 + i] = (uint8_t)(size >> (8 * i));
        sd_w32(set + 52, first);
        uint16_t sum = 0;
        for (int i = 0; i < f->ents * 32; i++)
            if (i != 2 && i != 3)
                sum = (uint16_t)(((sum & 1) ? 0x8000 : 0) + (sum >> 1) + set[i]);
        set[2] = (uint8_t)sum;
        set[3] = (uint8_t)(sum >> 8);
        /* The stream entry (where the data is) is the one that matters: written last. */
        for (int i = f->ents; i-- > 0; )
            if (i != 1)
                sd_poke(v, f->at_lba[i], f->at_off[i], set + i * 32, 32);
        sd_poke(v, f->at_lba[1], f->at_off[1], set + 32, 32);
    } else {
        int i = f->ents - 1;
        uint8_t x[32];
        memcpy(x, sd_sec(v, f->at_lba[i]) + f->at_off[i], 32);
        sd_w16(x + 18, date);
        sd_w16(x + 20, (uint16_t)(first >> 16));
        sd_w16(x + 22, tm_);
        sd_w16(x + 24, date);
        sd_w16(x + 26, (uint16_t)first);
        sd_w32(x + 28, (uint32_t)size);
        x[11] |= 0x20;
        sd_poke(v, f->at_lba[i], f->at_off[i], x, 32);
    }
}

/* Its entries marked deleted, the short entry (FAT) or the file entry (exFAT) first. */
static void sd_unlink(sdvol_t *v, const sdnode_t *f)
{
    if (f->ents < 1 || f->ents > 21)
        die("badfs", "the entry could not be found again");
    if (v->type == 64) {
        for (int i = 0; i < f->ents; i++) {
            uint8_t t = sd_sec(v, f->at_lba[i])[f->at_off[i]] & 0x7f;
            sd_poke(v, f->at_lba[i], f->at_off[i], &t, 1);
        }
    } else {
        uint8_t del = 0xe5;
        for (int i = f->ents; i-- > 0; )
            sd_poke(v, f->at_lba[i], f->at_off[i], &del, 1);
    }
}

static int sd_any_cb(const sdnode_t *e, void *arg) { (void)e; *(int *)arg = 1; return 1; }

/* The folder and the name a path ends in. */
static void sd_parent(sdvol_t *v, const char *path, sdnode_t *dir, char *name, size_t max)
{
    char p[4096];
    if (strlen(path) >= sizeof(p))
        die("unsupported", "the path is too long");
    strcpy(p, path);
    size_t n = strlen(p);
    while (n > 1 && p[n - 1] == '/')
        p[--n] = 0;
    char *s = strrchr(p, '/');
    const char *leaf = s ? s + 1 : p;
    if (!*leaf || strlen(leaf) >= max)
        die("usage", "%s: give the full path of a file or folder on the SD card", path);
    snprintf(name, max, "%s", leaf);
    if (s)
        *s = 0;
    sd_lookup(v, s ? p : "", dir);
    if (!dir->dir)
        die("notfound", "%s: not a folder", s ? p : "/");
}

typedef struct { const char *want; sdnode_t *out; int found; } sdchild_t;

static int sd_child_cb(const sdnode_t *e, void *arg)
{
    sdchild_t *c = arg;
    uint16_t a[256], b[256];
    int na = sd_utf16(e->name, a, 255), nb = sd_utf16(c->want, b, 255);
    if (na != nb || na < 0)
        return 0;
    for (int i = 0; i < na; i++)
        if (sd_upcase(a[i]) != sd_upcase(b[i]))
            return 0;
    *c->out = *e;
    c->found = 1;
    return 1;
}

/* Open for writing, the card confirmed. */
static sdvol_t *sd_open_rw(const char *src)
{
    sd_writing = 1;
    sdvol_t *v = sd_open(src);
    char id[17];
    sd_card_id(v, id);
    if (!opt.confirm || strcmp(opt.confirm, id) != 0)
        die("confirm", "the SD card is not the confirmed one (sd-info gives its card_id)");
    if (v->type == 64)
        sd_exfat_tables(v);
    if (v->hw)
        sdhw_writable(v->hw);
    return v;
}

static void sd_end_write(sdvol_t *v, const char *path)
{
    sd_fsinfo_end(v);
    if (v->fd >= 0 && fsync(v->fd) != 0)
        die("io", "the image could not be written: %s", strerror(errno));
    char id[17];
    sd_card_id(v, id);
    fputs(",\"path\":", J);
    js(J, path);
    fprintf(J, ",\"card_id\":\"%s\",\"sectors_written\":%llu", id, (unsigned long long)v->writes);
}

static void cmd_sd_put(char **a)
{
    int fd = open(a[2], O_RDONLY | O_CLOEXEC);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) != 0)
        die(errno == ENOENT ? "notfound" : "io", "%s: %s", a[2], strerror(errno));
    if (!S_ISREG(st.st_mode))
        die("unsupported", "%s is not a regular file", a[2]);
    if (st.st_size > 0xffffffffLL)
        die("unsupported", "%s is larger than FAT can hold (4 GB)", a[2]);
    uint64_t n = (uint64_t)st.st_size;
    uint8_t *data = need(malloc(n + 1));
    for (uint64_t got = 0; got < n; ) {
        ssize_t r = read(fd, data + got, n - got);
        if (r <= 0)
            die("io", "%s: %s", a[2], r < 0 ? strerror(errno) : "shorter than its size");
        got += (uint64_t)r;
    }
    close(fd);
    sdvol_t *v = sd_open_rw(a[0]);
    sdnode_t dir, old;
    char name[1024];
    sd_parent(v, a[1], &dir, name, sizeof(name));
    uint16_t u[256];
    sd_new_name(name, u);
    sdchild_t c = { name, &old, 0 };
    sd_list(v, &dir, sd_child_cb, &c);
    if (c.found && old.dir)
        die("exists", "%s is a folder", a[1]);
    if (c.found && !opt.overwrite)
        die("exists", "%s is already on the SD card (--overwrite replaces it)", a[1]);
    if (n > (uint64_t)v->clusters * v->spc * SD_SEC)
        die("space", "the file is larger than the SD card");
    cancel_point();
    cancellable = 0;                            /* from here on it is finished, not stopped part way */
    sd_fsinfo_begin(v);
    uint32_t first = sd_store(v, data, n, 0);
    if (c.found) {
        sd_point(v, &old, first, n);
        uint64_t cb = (uint64_t)v->spc * SD_SEC;
        sd_delta -= (int64_t)((old.size + cb - 1) / cb);
        sd_free(v, old.first, old.size, old.contig);
    } else {
        sd_add_entry(v, &dir, name, 0, first, n);
    }
    free(data);
    progress("write", n, n);
    fprintf(J, ",\"bytes\":%llu,\"replaced\":%s", (unsigned long long)n, c.found ? "true" : "false");
    sd_end_write(v, a[1]);
    sd_close_all();
}

static void cmd_sd_mkdir(char **a)
{
    sdvol_t *v = sd_open_rw(a[0]);
    sdnode_t dir, old;
    char name[1024];
    sd_parent(v, a[1], &dir, name, sizeof(name));
    uint16_t u[256];
    sd_new_name(name, u);
    sdchild_t c = { name, &old, 0 };
    sd_list(v, &dir, sd_child_cb, &c);
    if (c.found)
        die("exists", "%s is already on the SD card", a[1]);
    cancel_point();
    cancellable = 0;
    sd_fsinfo_begin(v);
    uint64_t cb = (uint64_t)v->spc * SD_SEC;
    uint8_t *z = need(calloc(1, cb));
    uint32_t first;
    if (v->type != 64) {                        /* "." and "..", in the first sector */
        uint32_t up = dir.root ? 0 : dir.first;
        uint16_t date, tm_;
        uint8_t utc;
        sd_now_dos(&date, &tm_, &utc);
        for (int i = 0; i < 2; i++) {
            uint8_t *x = z + i * 32;
            memset(x, ' ', 11);
            x[0] = '.';
            if (i)
                x[1] = '.';
            x[11] = 0x10;
            sd_w16(x + 14, tm_);
            sd_w16(x + 16, date);
            sd_w16(x + 18, date);
            sd_w16(x + 22, tm_);
            sd_w16(x + 24, date);
        }
        /* "." points at the folder itself: known once it has a cluster, so that sector is written twice. */
        sd_w16(z + 32 + 20, (uint16_t)(up >> 16));
        sd_w16(z + 32 + 26, (uint16_t)up);
        first = sd_store(v, z, cb, 1);
        sd_w16(z + 20, (uint16_t)(first >> 16));
        sd_w16(z + 26, (uint16_t)first);
        sd_wsec(v, v->heap + (uint64_t)(first - 2) * v->spc, z);
    } else {
        first = sd_store(v, z, cb, 1);
    }
    free(z);
    sd_add_entry(v, &dir, name, 1, first, v->type == 64 ? cb : 0);
    sd_end_write(v, a[1]);
    sd_close_all();
}

static void cmd_sd_rm(char **a)
{
    sdvol_t *v = sd_open_rw(a[0]);
    sdnode_t dir, f;
    char name[1024];
    sd_parent(v, a[1], &dir, name, sizeof(name));
    sdchild_t c = { name, &f, 0 };
    sd_list(v, &dir, sd_child_cb, &c);
    if (!c.found)
        die("notfound", "%s: not found on the SD card", a[1]);
    if (f.dir) {
        int any = 0;
        sd_list(v, &f, sd_any_cb, &any);
        if (any)
            die("notempty", "%s is a folder with something in it", a[1]);
    }
    cancel_point();
    cancellable = 0;
    sd_fsinfo_begin(v);
    sd_unlink(v, &f);
    uint64_t cb = (uint64_t)v->spc * SD_SEC, sz = f.size;
    if (f.dir && v->type != 64) {               /* a FAT folder's size is its chain's length */
        sdwalk_t w;
        uint64_t lba, k = 0;
        sd_walk(&w, v, &f);
        while (sd_step(&w, &lba))
            k++;
        sz = k * SD_SEC;
    }
    if (f.first >= 2)
        sd_delta -= (int64_t)((sz + cb - 1) / cb);
    sd_free(v, f.first, sz, f.contig);
    sd_end_write(v, a[1]);
    sd_close_all();
}
