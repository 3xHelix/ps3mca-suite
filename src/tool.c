/* tool.c - ps3mca-cli: one-shot card operations with JSON output, for the GUI.
 * The interface is specified in docs/GUI_CONTRACT.md.
 *
 * Every backend is opened through a guard that refuses all writes until arm()
 * is called; for a physical card arm() itself checks --confirm-id, so no code
 * path can reach the flash without it. */
#define _GNU_SOURCE
#include "mc_backend.h"
#include "superblock.h"
#include "ps2fs_core.h"
#include "ecc.h"
#include "sha256.h"
#include "ps1fs.h"
#include <errno.h>
#include <fcntl.h>
#ifndef _WIN32
#include <poll.h>
#endif
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#ifndef _WIN32
#include <sys/file.h>
#endif
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define VERSION    "1.0"
#ifndef HW_SRC                      /* the tests build with another name */
#define HW_SRC     "hw"
#endif
#define CS         1024u
#define CPB        8u
#define NONE       0xffffffffu
#define MAX_IMAGE  (256l << 20)
#define MAX_NODES  70000u
#define MAX_FILES  4096u            /* in one save */
#define MAX_DEPTH  32
#define MAX_PATH   1000             /* the core's limit for a parent path */
#define TMP_NAME   "/~ps3mca-tmp"

/* ---- output ----------------------------------------------------------- */

static FILE *J;                     /* the result line under construction */
static char *jbuf;
static size_t jlen;

/* Names from a card are bytes; each byte becomes one code point. */
static void js_card(FILE *f, const char *s, size_t n)
{
    putc('"', f);
    for (size_t i = 0; i < n && s[i]; i++) {
        uint8_t c = (uint8_t)s[i];
        if (c == '"' || c == '\\')
            fprintf(f, "\\%c", c);
        else if (c < 32 || c > 126)
            fprintf(f, "\\u%04x", c);
        else
            putc(c, f);
    }
    putc('"', f);
}

/* Length of the valid UTF-8 sequence at p (n bytes left), or 0. */
static size_t utf8(const uint8_t *p, size_t n)
{
    size_t k = p[0] < 0x80 ? 1 : p[0] >= 0xc2 && p[0] < 0xe0 ? 2 :
               (p[0] & 0xf0) == 0xe0 ? 3 : p[0] >= 0xf0 && p[0] < 0xf5 ? 4 : 0;
    if (!k || k > n)
        return 0;
    for (size_t i = 1; i < k; i++)
        if ((p[i] & 0xc0) != 0x80)
            return 0;
    if ((k == 3 && ((p[0] == 0xe0 && p[1] < 0xa0) || (p[0] == 0xed && p[1] > 0x9f))) ||
        (k == 4 && ((p[0] == 0xf0 && p[1] < 0x90) || (p[0] == 0xf4 && p[1] > 0x8f))))
        return 0;
    return k;
}

/* Text from this computer, normally UTF-8 already. */
static void js(FILE *f, const char *s)
{
    size_t n = strlen(s), k;

    putc('"', f);
    for (; n; s += k, n -= k) {
        uint8_t c = (uint8_t)*s;
        if ((k = utf8((const uint8_t *)s, n)) == 0) {
            fputs("\\ufffd", f);
            k = 1;
        } else if (c == '"' || c == '\\') {
            fprintf(f, "\\%c", c);
        } else if (c < 32 || c == 127) {
            fprintf(f, "\\u%04x", c);
        } else {
            fwrite(s, 1, k, f);
        }
    }
    putc('"', f);
}

static void finish(const char *line, size_t n)
{
    fwrite(line, 1, n, stdout);
    fputs("}\n", stdout);
    fflush(stdout);
}

static void jhex(FILE *f, const uint8_t h[32])
{
    putc('"', f);
    for (int i = 0; i < 32; i++)
        fprintf(f, "%02x", h[i]);
    putc('"', f);
}

/* ---- cancellation and progress ---------------------------------------- */

static volatile sig_atomic_t sig_seen;
static int cancellable = 1;         /* cleared for good before the first write */

static void on_signal(int s) { (void)s; sig_seen = 1; }
static int  want_stop(void) { return sig_seen; }
static int  cancelled(void) { return sig_seen && cancellable; }

static struct { const char *phase; uint64_t done, total; struct timespec at; } prog;

static void progress(const char *phase, uint64_t done, uint64_t total)
{
    struct timespec t;

    clock_gettime(CLOCK_MONOTONIC, &t);
    long ms = (t.tv_sec - prog.at.tv_sec) * 1000 + (t.tv_nsec - prog.at.tv_nsec) / 1000000;
    int same = prog.phase && strcmp(prog.phase, phase) == 0;
    if (same && ms < 100 && !(done >= total && prog.done < prog.total))
        return;
    prog.phase = phase;
    prog.done = done;
    prog.total = total;
    prog.at = t;
    printf("{\"ev\":\"progress\",\"phase\":\"%s\",\"done\":%llu,\"total\":%llu,"
           "\"cancellable\":%s}\n", phase, (unsigned long long)done,
           (unsigned long long)total, cancellable ? "true" : "false");
    fflush(stdout);
}

/* ---- failure ---------------------------------------------------------- */

static mc_backend_t *opened[2];
static struct { int fd; const char *path; } out = { -1, NULL };   /* partial file */

static void p1_close_all(void);
static void sd_close_all(void);

static void close_backends(void)
{
    p1_close_all();
    sd_close_all();
    ps2fs_unmount();
    for (int i = 0; i < 2; i++)
        if (opened[i]) {
            mc_close(opened[i]);
            opened[i] = NULL;
        }
}

static void drop_output(void)
{
    struct stat a, b;

    if (out.fd < 0)
        return;
#ifdef _WIN32
    /* An open file cannot be deleted on Windows. It was created here with O_EXCL, so the name is ours. */
    (void)a; (void)b;
    close(out.fd);
    out.fd = -1;
    unlink(out.path);
    return;
#endif
    if (fstat(out.fd, &a) == 0 && lstat(out.path, &b) == 0 && a.st_ino == b.st_ino &&
        a.st_dev == b.st_dev)
        unlink(out.path);
    close(out.fd);
    out.fd = -1;
}

static _Noreturn __attribute__((format(gnu_printf, 2, 3)))
void die(const char *code, const char *fmt, ...)
{
    char msg[1024];
    va_list ap;

    va_start(ap, fmt);
    vsnprintf(msg, sizeof(msg), fmt, ap);
    va_end(ap);
    close_backends();
    drop_output();
    fprintf(stderr, "%s: %s\n", code, msg);
    printf("{\"ev\":\"error\",\"code\":\"%s\",\"msg\":", code);
    js(stdout, msg);
    finish("", 0);
    exit(1);
}

static void cancel_point(void)
{
    if (cancelled())
        die("cancelled", "cancelled; nothing was written to the card");
}

static void *need(void *p)
{
    if (!p)
        die("io", "out of memory");
    return p;
}

/* ---- options ---------------------------------------------------------- */

static struct {
    const char *keys, *as, *format, *size, *confirm, *pre_backup;
    int overwrite, no_verify, rebuild, no_pre;
    int fast;                       /* import: see ps2fs_direct; verified once, at the end */
    int write;                      /* speed: also time a write into free space */
    int no_readback;                /* hw writes unchecked: no read-back, no final pass */
    int verify_card;                /* backups: verify by reading the card again, not the file */
    const char *expect;             /* put: sha256 of the file it replaces, or "none" */
    int whole;                      /* restore: replace the whole card, also when its layout differs */
    int formatting;                 /* the command is `format` */
    const char *skip;               /* watch: ports to leave alone */
    const char *only;               /* icons: file listing the folders wanted, one per line */
    int info;                       /* ls: the card's info too, under "info" */
} opt;

/* "hw" is the first adaptor in USB port order, "hw@PORT" the one on that port (see `adaptors`). */
static int is_hw(const char *s)
{
    size_t n = strlen(HW_SRC);
    return strncmp(s, HW_SRC, n) == 0 && (s[n] == '\0' || s[n] == '@');
}

/* The port part of "hw@PORT", or NULL for "hw". */
static const char *hw_port(const char *s)
{
    const char *p = strchr(s, '@');
    if (!p)
        return NULL;
    p++;
    if (!*p || strlen(p) >= PS3MCA_PORT_LEN || strspn(p, "0123456789-.") != strlen(p))
        die("usage", "%s: an adaptor is hw or hw@PORT, with PORT as `adaptors` lists it", s);
    return p;
}

/* Point the backend at the adaptor named. Returns is_hw(s). */
static int use_hw(const char *s)
{
    if (!is_hw(s))
        return 0;
    ps3mca_port = hw_port(s);
    return 1;
}

/* Whether two names are certainly different adaptors: only if both name their port. */
static int other_adaptor(const char *a, const char *b)
{
    const char *x = hw_port(a), *y = hw_port(b);
    return x && y && strcmp(x, y) != 0;
}

static const char *key_file(void)
{
    static char path[4096];
    /* The current place first, then the one used before the rename to ps3mca (ps2mc-fuse), then the home folder. */
#ifdef _WIN32
    const char *rel[] = { "ps3mca\\ps3mca.ini", "ps2mc-fuse\\ps3mca.ini", "ps3mca.ini" };
    const char *roots[] = { getenv("APPDATA"), getenv("APPDATA"), getenv("USERPROFILE") };
#else
    const char *rel[] = { ".config/ps3mca/ps3mca.ini", ".config/ps2mc-fuse/ps3mca.ini", "ps3mca.ini" };
    const char *roots[] = { getenv("HOME"), getenv("HOME"), getenv("HOME") };
#endif
    const char *home = roots[0];

    if (opt.keys)
        return opt.keys;
    for (int i = 0; i < 3; i++) {
        if (!(home = roots[i]))
            continue;
        snprintf(path, sizeof(path), "%s/%s", home, rel[i]);
        if (access(path, R_OK) == 0)
            return path;
    }
    return NULL;
}

/* A name as printed by js_card, as bytes on the card again. */
static char *card_arg(const char *s)
{
    char *o = need(malloc(strlen(s) + 1)), *p = o;
    for (; *s; s++) {
        uint8_t a = (uint8_t)s[0], b = (uint8_t)s[1];
        if ((a == 0xc2 || a == 0xc3) && (b & 0xc0) == 0x80) {
            *p++ = (char)((a & 3) << 6 | (b & 0x3f));
            s++;
        } else {
            *p++ = (char)a;
        }
    }
    *p = 0;
    return o;
}

/* One plain path component. */
static int plain(const char *s)
{
    return *s && !strchr(s, '/') && strcmp(s, ".") && strcmp(s, "..");
}

static const char *folder_arg(const char *s)
{
    const char *n = card_arg(s);
    if (*n == '/')
        n++;
    if (!plain(n))
        die("usage", "not the name of a folder in the root of a card");
    return n;
}

/* Names made up here must fit in 31 characters; existing ones may have 32. */
static void valid_new_name(const char *n, const char *what, size_t max)
{
    int ok = plain(n) && strlen(n) <= max;
    for (const char *p = n; *p; p++)
        ok &= (uint8_t)*p >= 32 && (uint8_t)*p <= 126 && *p != '?' && *p != '*';
    if (!ok)
        die("unsupported", "%s is not allowed on a card (up to %zu plain ASCII characters)",
            what, max);
}

/* ---- guard backend ---------------------------------------------------- */

typedef struct {
    mc_backend_t *in;
    mc_desc_t     d;
    int           armed, err;       /* err: first read or write error, as errno */
    int           counting;         /* report writes as progress */
    uint64_t      writes, expect;
} guard_t;

static guard_t *G(mc_backend_t *b) { return b->ctx; }
static void g_describe(void *ctx, mc_desc_t *d) { *d = ((guard_t *)ctx)->d; }
#define CHECKED (opt.no_readback ? "false" : "true")    /* written and read back */

static int note(guard_t *g, int r)
{
    if (r && !g->err)
        g->err = -r;
    return r;
}

static int g_read_page(void *c, uint32_t p, uint8_t *buf)
{
    guard_t *g = c;
    return cancelled() ? -EINTR : note(g, g->in->read_page(g->in->ctx, p, buf));
}

static int g_read_raw(void *c, uint32_t p, uint8_t *d, uint8_t *s)
{
    guard_t *g = c;
    return cancelled() ? -EINTR : note(g, g->in->read_raw(g->in->ctx, p, d, s));
}

static int g_write_block(void *c, uint32_t bl, const uint8_t *d, uint32_t j1, uint32_t j2)
{
    guard_t *g = c;
    if (!g->armed)
        return -EROFS;
    int r = note(g, g->in->write_block(g->in->ctx, bl, d, j1, j2));
    g->writes++;
    if (g->counting && !r) {
        if (g->writes > g->expect)
            g->expect = g->writes;
        progress("write", g->writes, g->expect);
    }
    return r;
}

static int g_write_eblock(void *c, uint32_t e, const uint8_t *d, uint32_t j1, uint32_t j2)
{
    guard_t *g = c;
    if (!g->armed)
        return -EROFS;
    int r = note(g, g->in->write_eblock(g->in->ctx, e, d, j1, j2));
    g->writes += g->in->erase_pages / MC_PAGES_PER_BLOCK;  /* counted in blocks of 16 pages */
    if (g->counting && !r) {
        if (g->writes > g->expect)
            g->expect = g->writes;
        progress("write", g->writes, g->expect);
    }
    return r;
}

static int g_recover(void *c, uint32_t j1, uint32_t j2)
{
    guard_t *g = c;
    return g->armed ? note(g, g->in->recover(g->in->ctx, j1, j2)) : -EROFS;
}

static int g_gone(void *c)
{
    guard_t *g = c;
    return g->in->gone && g->in->gone(g->in->ctx);
}

static int g_sync(void *c)
{
    guard_t *g = c;
    return note(g, g->in->sync(g->in->ctx));
}

static uint32_t g_pages(void *c) { return mc_page_count(((guard_t *)c)->in); }

static void g_close(void *c)
{
    mc_close(((guard_t *)c)->in);
    free(c);
}

static mc_backend_t *guard(mc_backend_t *in)
{
    guard_t *g = need(calloc(1, sizeof(*g)));
    mc_backend_t *b = need(calloc(1, sizeof(*b)));

    g->in = in;
    g->d.erased = 0xff;
    if (in->describe)
        in->describe(in->ctx, &g->d);
    *b = (mc_backend_t){ .read_page = g_read_page, .write_block = g_write_block,
                         .recover = g_recover, .read_raw = g_read_raw, .gone = g_gone,
                         .sync = g_sync, .get_page_count = g_pages, .close = g_close,
                         .describe = g_describe, .ctx = g, .erase_pages = in->erase_pages,
                         .write_eblock = in->write_eblock ? g_write_eblock : NULL };
    return b;
}

static _Noreturn void die_open_hw(void)
{
    cancel_point();
    switch (ps3mca_open_error) {
    case EAGAIN:      die("not_ready", "the adaptor has no card ready (on a MemCard PRO2 in "
                          "adaptor mode, select a PS2 card on it first)");
    case ETIMEDOUT:   die("not_ready", "the adaptor stopped answering; unplug it and plug it in again");
    case ENODEV:      if (ps3mca_port)
                          die("no_card", "no adaptor was found on USB port %s, or access to it was denied", ps3mca_port);
                      die("no_card", "the adaptor was not found, or access to it was denied");
    case ENOMEDIUM:   die("no_card", "no card is inserted");
    case EMEDIUMTYPE: die("unsupported", "this is a PS1 card");
    case EBUSY:       die("busy", "the adaptor is in use by another program");
    case EACCES:      die("auth", "MagicGate login failed; check the key file");
    default:          die("io", "the card could not be opened");
    }
}

static void refuse_readonly(mc_backend_t *b);
static void volatile_id(mc_backend_t *b);
struct dump_s;
struct card_s;
static void dump(mc_backend_t *b, const char *path, int ecc, int verify, int strict,
                 struct card_s *keep, const char *ph1, const char *ph2, struct dump_s *o);

static mc_backend_t *open_card(const char *path, int writable)
{
    mc_backend_t *in;

    cancel_point();
    if (use_hw(path)) {
        const char *k = key_file();
        if (opt.keys && access(opt.keys, R_OK) != 0)
            die("auth", "the key file cannot be read");
        if (!(in = ps3mca_backend_open(writable, k)))
            die_open_hw();
    } else {
        struct stat st;
        if (stat(path, &st) != 0)
            die(errno == ENOENT || errno == ENOTDIR ? "notfound" : "io", "%s: %s", path,
                strerror(errno));
        if (!S_ISREG(st.st_mode))       /* opening a FIFO would hang */
            die("unsupported", "%s is not a regular file", path);
        /* The size as the open file sees it: on Windows the name's entry is only brought up to date when a file
         * is closed, so a file just made by create (still open) would look empty. */
        int sfd = open(path, O_RDONLY | O_CLOEXEC);
        if (sfd >= 0) {
            struct stat fs;
            if (fstat(sfd, &fs) == 0)
                st.st_size = fs.st_size;
            close(sfd);
        }
        if (st.st_size > MAX_IMAGE)
            die("unsupported", "%s is too large for a card image", path);
        if (!st.st_size || (st.st_size % (MC_RAW_PAGE_SIZE * MC_PAGES_PER_BLOCK) &&
                            st.st_size % MC_BLOCK_SIZE))
            die("badfs", "%s does not have the size of a card image", path);
        if (!(in = file_backend_open(path, writable, -1))) {
            int e = errno;
            die(e == EWOULDBLOCK ? "busy" :
                writable && (e == EACCES || e == EPERM || e == EROFS) ? "readonly" : "io",
                "%s: %s", path, e == EWOULDBLOCK ? "in use by another program" : strerror(e));
        }
    }
    mc_backend_t *b = guard(in);
    opened[opened[0] != NULL] = b;
    cancel_point();
    if (writable && G(b)->d.readonly)       /* before any long backup */
        refuse_readonly(b);
    if (writable && G(b)->d.is_volatile && G(b)->d.hw && !opt.pre_backup && !opt.no_pre)
        die("usage", "writing to this kind of card needs --pre-backup");
    /* An emulated card's ID takes about 100 page reads (0.35 s on a MemCard PRO2): worked out only
     * where it is used (info_into, confirm, close_card after a write). Never the device's own. */
    if (G(b)->d.is_volatile && G(b)->d.hw)
        G(b)->d.card_id[0] = 0;
    return b;
}

static char last_id[17];             /* of an emulated card, after writing to it */

static void close_card(mc_backend_t *b)
{
    ps2fs_unmount();
    if (G(b)->armed && G(b)->d.is_volatile && G(b)->d.hw) {
        volatile_id(b);
        memcpy(last_id, G(b)->d.card_id, sizeof(last_id));
    }
    for (int i = 0; i < 2; i++)
        if (opened[i] == b)
            opened[i] = NULL;
    mc_close(b);
}

static _Noreturn void die_io(mc_backend_t *b, int r, const char *what)
{
    int e = G(b)->err;

    cancel_point();
    if (r == -ENODEV || e == ENODEV || g_gone(b->ctx))
        die("removed", "%s: the card was removed", what);
    if (r == -EBADMSG || (r == -EIO && e == EBADMSG))
        die("ecc", "%s: data on the card is damaged (uncorrectable ECC error)", what);
    if (r == -EROFS || e == EROFS)
        die("readonly", "%s: not writable", what);
    if (r == -ENOSPC || e == ENOSPC)
        die("space", "%s: not enough free space", what);
    if (r == -EEXIST)
        die("exists", "%s: already exists", what);
    if (r == -ENOENT || r == -ENOTDIR)
        die("notfound", "%s: not found", what);
    if (r == -EINVAL || r == -ENAMETOOLONG || r == -EISDIR || r == -EFBIG)
        die("unsupported", "%s: %s", what, strerror(-r));
    if (r == -ENOMEM)
        die("io", "out of memory");
    if (e)
        die("io", "%s: read or write error", what);
    die("badfs", "%s: the filesystem is damaged", what);
}

/* An emulator's ID belongs to the device, so the card it presents right now is added:
 * its superblock, allocation table and root directory, read from it every time. */
static void volatile_id(mc_backend_t *b)
{
    /* Part of every emulator card ID: never change it, or all IDs change. */
    static const char label[] = "ps2mc emulated card 1";
    mc_desc_t *d = &G(b)->d;
    mc_desc_t base;
    uint8_t p[MC_PAGE_SIZE], sp[MC_SPARE_SIZE], h[32];
    ps2fs_superblock_t s;
    sha256_t c;

    if (!d->is_volatile || !d->hw)
        return;
    G(b)->in->describe(G(b)->in->ctx, &base);
    d->card_id[0] = 0;
    if (!base.card_id[0] || b->read_raw(b->ctx, 0, p, sp))
        return;
    uint32_t pages = mc_page_count(b), n = 256;
    int ok = superblock_parse(p, &s, NULL) == 0 && s.pages_per_block == MC_PAGES_PER_BLOCK &&
             s.alloc_offset > 8 && s.alloc_offset <= 1024 && s.alloc_offset * 2 < pages;
    if (ok)
        n = s.alloc_offset * 2;
    uint8_t *sys = need(malloc((size_t)n * MC_PAGE_SIZE));
    sha256_init(&c);
    sha256_update(&c, label, sizeof(label));
    sha256_update(&c, base.card_id, 16);
    for (uint32_t i = 0; i < n && i < pages; i++) {
        if (b->read_raw(b->ctx, i, sys + (size_t)i * MC_PAGE_SIZE, sp)) {
            free(sys);
            return;
        }
    }
    sha256_update(&c, sys, (size_t)n * MC_PAGE_SIZE);
    /* The root directory: follow its chain through the table just read. */
    for (uint32_t cl = s.rootdir_cluster, k = 0; ok && k < 64; k++) {
        uint32_t ind = s.ifc_list[0], fc, e;
        uint32_t pg = (s.alloc_offset + cl) * 2;
        if (cl >= 65536 || pg + 1 >= pages || ind >= s.alloc_offset)
            break;
        for (int i = 0; i < 2; i++) {
            if (b->read_raw(b->ctx, pg + i, p, sp)) {
                free(sys);
                return;
            }
            sha256_update(&c, p, sizeof(p));
        }
        memcpy(&fc, sys + (size_t)ind * CS + cl / 256 * 4, 4);
        if (fc >= s.alloc_offset)
            break;
        memcpy(&e, sys + (size_t)fc * CS + cl % 256 * 4, 4);
        if (e == NONE || !(e >> 31))
            break;
        cl = e & 0x7fffffffu;
    }
    free(sys);
    G(b)->err = 0;
    sha256_final(&c, h);
    for (int i = 0; i < 8; i++)
        snprintf(d->card_id + i * 2, 3, "%02x", h[i]);
}

/* The id the user agreed to must be that of the card actually present. */
static void confirm(mc_backend_t *b)
{
    const mc_desc_t *d = &G(b)->d;

    if (!d->hw)
        return;
    volatile_id(b);
    if (d->is_volatile && g_gone(b->ctx))
        die("removed", "the card was removed or switched");
    if (!opt.confirm || strlen(d->card_id) != 16 || strcmp(opt.confirm, d->card_id) != 0)
        die("confirm", "the card present is not the one that was confirmed");
}

/* Last step before writing: from here on signals are only remembered. */
static void refuse_readonly(mc_backend_t *b)
{
    uint8_t p[MC_PAGE_SIZE];
    ps2fs_superblock_t s;

    if (G(b)->d.readonly)
        die("readonly", "this kind of card is never written: it can only be read");
    if (b->read_page(b->ctx, 0, p) == 0 && superblock_parse(p, &s, NULL) == 0 &&
        s.pages_per_block != 0 && !ps2fs_layout_writable(s.pages_per_block, b->erase_pages))
        die("readonly", "its filesystem is laid out in blocks of %u pages, but the card erases %u at a "
            "time; it can only be read", s.pages_per_block, b->erase_pages);
    G(b)->err = 0;
}

static int pre_done;                /* load_dst() has written --pre-backup */

static void arm(mc_backend_t *b)
{
    confirm(b);
    refuse_readonly(b);
    if (G(b)->d.is_volatile && G(b)->d.hw && !pre_done && !opt.no_pre) {
        dump(b, opt.pre_backup, 1, 1, 0, NULL, "pre-backup", "pre-backup-verify", NULL);
        pre_done = 1;
        confirm(b);                 /* that took minutes */
    }
    cancel_point();
    if (g_gone(b->ctx))
        die("removed", "the card was removed");
    cancellable = 0;
    G(b)->err = 0;
    G(b)->armed = 1;
}

/* Checked before anything is opened; confirm() does the real comparison. */
static void hw_write_options(const char *dst, int destructive)
{
    if (is_hw(dst) && !opt.confirm)
        die("confirm", "writing to the card needs --confirm-id");
    if (is_hw(dst) && destructive && !opt.pre_backup && !opt.no_pre)
        die("usage", "this needs --pre-backup");
    struct stat st;
    if (opt.pre_backup && lstat(opt.pre_backup, &st) == 0)
        die("exists", "%s already exists", opt.pre_backup);
}

/* ---- output files ----------------------------------------------------- */

static void out_open(const char *path)
{
    out.fd = open(path, O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
    if (out.fd < 0)
        die(errno == EEXIST ? "exists" : errno == ENOSPC ? "space" : "io",
            "%s: %s", path, strerror(errno));
    out.path = path;
}

static void out_write(const void *data, size_t n)
{
    const char *p = data;
    while (n) {
        ssize_t k = write(out.fd, p, n);
        if (k < 0 && errno == EINTR)
            continue;
        if (k <= 0)
            die(errno == ENOSPC || errno == EDQUOT ? "space" : "io", "%s: %s", out.path,
                strerror(errno));
        p += k;
        n -= (size_t)k;
    }
}

static void out_flush(void)
{
    if (fsync(out.fd) != 0)
        die(errno == ENOSPC ? "space" : "io", "%s: %s", out.path, strerror(errno));
}

/* From here on the file is complete and is kept whatever happens. */
static void out_commit(void)
{
    char dir[4096];
    const char *s = strrchr(out.path, '/');

    out_flush();
    snprintf(dir, sizeof(dir), "%.*s", s ? (int)(s - out.path + 1) : 1, s ? out.path : ".");
    int fd = open(dir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd >= 0) {
        fsync(fd);
        close(fd);
    }
    int r = close(out.fd);
    out.fd = -1;
    if (r != 0) {
        unlink(out.path);
        die("io", "%s: %s", out.path, strerror(errno));
    }
}

#ifdef _WIN32
static void out_check_chunk(const uint8_t *d, size_t n, void *arg)
{
    struct { sha256_t *h; off_t *at, size; const char *phase; } *c = arg;
    sha256_update(c->h, d, n);
    *c->at += (off_t)n;
    progress(c->phase, (uint64_t)*c->at, (uint64_t)c->size);
}
#endif

/* The file as it is on the disk (not in memory) has the hash of what was read from the card. */
static void out_check(const uint8_t want[32], const char *phase)
{
    uint8_t buf[1 << 16], got[32];
    sha256_t h;
    off_t at = 0, size = lseek(out.fd, 0, SEEK_END);
    ssize_t n;

    out_flush();
    posix_fadvise(out.fd, 0, 0, POSIX_FADV_DONTNEED);
    sha256_init(&h);
#ifdef _WIN32
    struct { sha256_t *h; off_t *at, size; const char *phase; } ctx = { &h, &at, size, phase };
    if (compat_unbuffered_reread(out.fd, out_check_chunk, &ctx) == 0) {
        sha256_final(&h, got);
        if (at != size || memcmp(got, want, 32))
            die("mismatch", "%s does not hold what was read from the card", out.path);
        return;
    }
    sha256_init(&h);                /* past the cache was not possible: read it as POSIX does */
    at = 0;
#endif
    while ((n = pread(out.fd, buf, sizeof(buf), at)) > 0) {
        sha256_update(&h, buf, (size_t)n);
        at += n;
        progress(phase, (uint64_t)at, (uint64_t)size);
    }
    sha256_final(&h, got);
    if (n < 0 || at != size || memcmp(got, want, 32))
        die("mismatch", "%s does not hold what was read from the card", out.path);
}

/* ---- a whole card in memory ------------------------------------------- */

enum { PG_OK, PG_FIXED, PG_PLAIN, PG_BAD };   /* PLAIN: data without ECC */

typedef struct card_s {
    uint32_t pages, blocks, fixed, bad;
    uint8_t *d, *st;
    int      has_sb;                /* a superblock was recognised */
    int      sb_journal;            /* ... only in the journal: page 0 is lost */
    int      zeros, zeros_hw;       /* erased journal marks read as zeroes; known from the card */
    ps2fs_superblock_t sb;
} card_t;

static void card_init(card_t *c, uint32_t pages)
{
    memset(c, 0, sizeof(*c));
    c->pages = pages;
    c->blocks = pages / MC_PAGES_PER_BLOCK;
    if (!c->blocks || pages % MC_PAGES_PER_BLOCK || pages > MAX_IMAGE / MC_PAGE_SIZE)
        die("unsupported", "unsupported card size");
    c->d = need(malloc((size_t)pages * MC_PAGE_SIZE));
    c->st = need(calloc(pages, 1));
}

static void card_free(card_t *c)
{
    free(c->d);
    free(c->st);
    memset(c, 0, sizeof(*c));
}

/* Apply ECC exactly as the backends' read_page does. */
static int correct(const mc_desc_t *d, uint8_t *data, const uint8_t *spare)
{
    uint8_t t[MC_PAGE_SIZE];

    if (!d->ecc)
        return PG_OK;
    memcpy(t, data, MC_PAGE_SIZE);
    int r = ecc_check(t, spare);
    if (spare[MC_SPARE_SIZE - 1] == d->erased) {
        if (r == 0)
            return PG_OK;
        for (int i = 0; i < MC_PAGE_SIZE; i++)
            if (data[i] != d->erased)
                return PG_PLAIN;
        return PG_OK;
    }
    if (r > 0)
        memcpy(data, t, MC_PAGE_SIZE);
    return r < 0 ? PG_BAD : r ? PG_FIXED : PG_OK;
}

/* One page: raw as stored (spare made up if there is none) and corrected. */
static int read_page(mc_backend_t *b, uint32_t p, uint8_t raw[MC_RAW_PAGE_SIZE], uint8_t *data)
{
    const mc_desc_t *d = &G(b)->d;
    int st = PG_OK;

    for (int t = 0; t < 3; t++) {
        int r = b->read_raw(b->ctx, p, raw, raw + MC_PAGE_SIZE);
        if (r)
            die_io(b, r, "reading the card");
        memcpy(data, raw, MC_PAGE_SIZE);
        if ((st = correct(d, data, raw + MC_PAGE_SIZE)) != PG_BAD)
            break;
    }
    if (!d->ecc) {
        int blank = 1;
        for (int i = 0; i < MC_PAGE_SIZE && blank; i++)
            blank = raw[i] == 0xff;
        if (blank)
            memset(raw + MC_PAGE_SIZE, 0xff, MC_SPARE_SIZE);
        else
            ecc_compute(raw, raw + MC_PAGE_SIZE);
    }
    return st;
}

static void card_page(card_t *c, uint32_t p, int st, const uint8_t *data)
{
    memcpy(c->d + (size_t)p * MC_PAGE_SIZE, data, MC_PAGE_SIZE);
    c->st[p] = (uint8_t)st;
    c->fixed += st == PG_FIXED;
    c->bad += st == PG_BAD;
}

static int sb_valid(const ps2fs_superblock_t *s, uint32_t pages)
{
    uint32_t ppb = s->pages_per_block, blocks = ppb ? pages / ppb : 0;
    return s->page_len == MC_PAGE_SIZE && s->pages_per_cluster == 2 &&
           (ppb == MC_PAGES_PER_BLOCK || ppb == 2 * MC_PAGES_PER_BLOCK) && s->clusters_per_card >= 64 &&
           s->clusters_per_card <= pages / 2 && s->alloc_offset < s->clusters_per_card &&
           s->backup_block1 && s->backup_block1 < blocks &&
           s->backup_block2 && s->backup_block2 < blocks &&
           s->backup_block1 != s->backup_block2;
}

static int rd_backend(void *ctx, uint32_t p, uint8_t *buf)
{
    return mc_read_page(ctx, p, buf);
}

static int rd_card(void *ctx, uint32_t p, uint8_t *buf)
{
    const card_t *c = ctx;
    if (p >= c->pages || c->st[p] == PG_BAD)
        return -EBADMSG;
    memcpy(buf, c->d + (size_t)p * MC_PAGE_SIZE, MC_PAGE_SIZE);
    return 0;
}

/* A superblock lost in the middle of a write is taken from the journal's copy; card_replay()
 * then puts that copy in place. */
static void card_parse(card_t *c)
{
    c->has_sb = c->st[0] != PG_BAD && superblock_parse(c->d, &c->sb, NULL) == 0 &&
                sb_valid(&c->sb, c->pages);
    c->sb_journal = 0;
    if (!c->has_sb)
        c->sb_journal = c->has_sb =
            ps2fs_sb_from_journal(c->pages, 0, rd_card, c, &c->sb) == 0 && sb_valid(&c->sb, c->pages);
    if (c->has_sb) {
        ps2fs_sb_adjust(&c->sb);
        if (!c->zeros_hw)           /* an image: the superblock says */
            c->zeros = (c->sb.card_flags & 0x10) != 0;
    }
}

/* On hardware the console takes "erases to zeroes" from the card, never from the superblock. */
static void card_from(mc_backend_t *b, card_t *c)
{
    const mc_desc_t *d = &G(b)->d;
    c->zeros_hw = d->hw;
    c->zeros = d->hw && d->erased == 0;
}

static void card_load(mc_backend_t *b, card_t *c, const char *phase)
{
    uint8_t raw[MC_RAW_PAGE_SIZE], data[MC_PAGE_SIZE];

    card_init(c, mc_page_count(b));
    for (uint32_t p = 0; p < c->pages; p++) {
        cancel_point();
        int st = read_page(b, p, raw, data);
        card_page(c, p, st, data);
        progress(phase, p + 1, c->pages);
    }
    card_from(b, c);
    card_parse(c);
}

static uint8_t *cl(const card_t *c, uint32_t n)
{
    return n < c->pages / 2 ? c->d + (size_t)n * CS : NULL;
}

static uint8_t *blk(const card_t *c, uint32_t bl) { return c->d + (size_t)bl * MC_BLOCK_SIZE; }

static int blk_state(const card_t *c, uint32_t bl)
{
    int st = PG_OK;
    for (uint32_t i = 0; i < MC_PAGES_PER_BLOCK; i++)
        if (c->st[bl * MC_PAGES_PER_BLOCK + i] > st)
            st = c->st[bl * MC_PAGES_PER_BLOCK + i];
    return st;
}

/* Blocks of 16 pages per erase block of the superblock: 1, or 2 on larger cards. */
static uint32_t KB(const ps2fs_superblock_t *s) { return s->pages_per_block / MC_PAGES_PER_BLOCK; }

static int is_backup_block(const card_t *c, uint32_t bl)
{
    if (!c->has_sb)
        return 0;
    bl /= KB(&c->sb);
    return bl == c->sb.backup_block1 || bl == c->sb.backup_block2;
}

static int has_bad_blocks(const ps2fs_superblock_t *s)
{
    for (int i = 0; i < 32; i++) {
        uint32_t v;
        memcpy(&v, (const uint8_t *)s + offsetof(ps2fs_superblock_t, bad_block_list) + i * 4, 4);
        if (v != NONE && v != 0)
            return 1;
    }
    return 0;
}

/* ---- journal (see ps3mca_write_block) --------------------------------- */

enum { J_CLEAN, J_PARTIAL, J_READY, J_BROKEN };

static int marks(uint32_t v1, uint32_t v2, const ps2fs_superblock_t *s, int zeros, uint32_t blocks,
                 uint32_t *target)
{
    if (zeros) {
        v1 = v1 ? v1 : NONE;
        v2 = v2 ? v2 : NONE;
    }
    *target = v1 & 0x7fffffffu;
    if (v1 == NONE && v2 == NONE)
        return J_CLEAN;
    if (v2 == NONE)
        return J_PARTIAL;
    return v1 != v2 || *target >= blocks || *target == s->backup_block1 ||
           *target == s->backup_block2 ? J_BROKEN : J_READY;
}

static int card_journal(const card_t *c, uint32_t *target)
{
    uint32_t v1, v2, k = KB(&c->sb), b2 = c->sb.backup_block2 * k;

    memcpy(&v1, blk(c, b2), 4);
    memcpy(&v2, blk(c, b2) + MC_PAGE_SIZE, 4);
    int j = marks(v1, v2, &c->sb, c->zeros, c->blocks / k, target);
    if (c->st[b2 * MC_PAGES_PER_BLOCK] == PG_BAD || c->st[b2 * MC_PAGES_PER_BLOCK + 1] == PG_BAD)
        j = J_PARTIAL;              /* unreadable marks never stand for a finished copy */
    for (uint32_t i = 0; j == J_READY && i < k; i++)
        if (blk_state(c, c->sb.backup_block1 * k + i) == PG_BAD)
            j = J_BROKEN;
    return j;
}

/* Make the copy in memory look as it will once the journal is completed. */
static int card_replay(card_t *c, uint32_t *target)
{
    int j = card_journal(c, target);
    if (j == J_READY) {
        uint32_t k = KB(&c->sb);
        memcpy(blk(c, *target * k), blk(c, c->sb.backup_block1 * k), (size_t)k * MC_BLOCK_SIZE);
        memset(c->st + *target * k * MC_PAGES_PER_BLOCK, PG_OK, (size_t)k * MC_PAGES_PER_BLOCK);
        c->bad = 0;
        for (uint32_t p = 0; p < c->pages; p++)
            c->bad += c->st[p] == PG_BAD;
        if (*target == 0)
            card_parse(c);
    }
    return j;
}

/* ---- consistency check, independent of the core ----------------------- */

typedef struct {
    const card_t *c;
    uint8_t *own;                   /* per cluster: 1 file, 2 directory */
    char   **err;
    uint32_t n, total, nodes, files, lost;
} check_t;

#define MAX_ERRORS 200u

static __attribute__((format(gnu_printf, 2, 3)))
void ck_err(check_t *k, const char *fmt, ...)
{
    va_list ap;

    k->total++;
    if (k->n == MAX_ERRORS)
        return;
    va_start(ap, fmt);
    if (vasprintf(&k->err[k->n], fmt, ap) < 0)
        k->err[k->n] = need(NULL);
    va_end(ap);
    k->n++;
}

/* Location of a FAT entry, or NULL; *fc is its absolute cluster. */
static uint8_t *ck_fat(const card_t *c, uint32_t n, uint32_t *fc)
{
    uint32_t i = n / 256, j = i / 256, v;

    if (n >= c->sb.alloc_end || j >= 32)
        return NULL;
    memcpy(&v, c->d + offsetof(ps2fs_superblock_t, ifc_list) + j * 4, 4);
    uint8_t *p = v ? cl(c, v) : NULL;
    if (!p)
        return NULL;
    memcpy(&v, p + i % 256 * 4, 4);
    if (!v || !(p = cl(c, v)))
        return NULL;
    *fc = v;
    return p + n % 256 * 4;
}

/* Claim a chain; returns its clusters (caller frees) and their number. */
static uint32_t *ck_chain(check_t *k, uint32_t c, const char *path, uint8_t kind, uint32_t *n)
{
    uint32_t max = 0, *v = NULL, fc, e;

    *n = 0;
    while (c != NONE) {
        uint8_t *f = ck_fat(k->c, c, &fc);
        if (!f || !cl(k->c, k->c->sb.alloc_offset + c)) {
            ck_err(k, "%s: cluster %u is outside the card", path, c);
            break;
        }
        memcpy(&e, f, 4);
        if (!(e & 0x80000000u)) {
            ck_err(k, "%s: uses cluster %u, which is marked free", path, c);
            break;
        }
        if (k->own[c]) {
            ck_err(k, "%s: cluster %u is used twice", path, c);
            break;
        }
        k->own[c] = kind;
        if (*n == max) {
            max = max ? max * 2 : 64;
            v = need(realloc(v, max * sizeof(*v)));
        }
        v[(*n)++] = c;
        c = e == NONE ? NONE : e & 0x7fffffffu;
    }
    return v;
}

static void ck_dir(check_t *k, uint32_t first, uint32_t entries, const char *path,
                   uint32_t parent, uint32_t idx, int depth)
{
    uint32_t n, *v = ck_chain(k, first, *path ? path : "/", 2, &n);
    ps2fs_dirent_t e;

    if (depth > MAX_DEPTH)
        ck_err(k, "%s: nested too deeply", path);
    if ((entries + 1ull) / 2 > n) {
        ck_err(k, "%s: directory is shorter than its %u entries", *path ? path : "/", entries);
        entries = n * 2;
    }
    for (uint32_t i = 0; i < entries && depth <= MAX_DEPTH; i++) {
        memcpy(&e, cl(k->c, k->c->sb.alloc_offset + v[i / 2]) + i % 2 * MC_PAGE_SIZE, sizeof(e));
        if (i < 2) {
            if (i == 0 && depth && (e.cluster != parent || e.dir_entry != idx))
                ck_err(k, "%s: wrong back reference", path);
            continue;
        }
        if (!(e.mode & DF_EXISTS) || ++k->nodes > MAX_NODES)
            continue;
        char *sub;
        if (asprintf(&sub, "%s%s%.32s", path, *path ? "/" : "", e.name) < 0)
            sub = need(NULL);
        if (e.mode & DF_DIRECTORY) {
            ck_dir(k, e.cluster, e.length, sub, first, i, depth + 1);
        } else {
            uint32_t m;
            free(ck_chain(k, e.cluster, sub, 1, &m));
            if ((e.length + (uint64_t)CS - 1) / CS > m)
                ck_err(k, "%s: file is shorter than its %u bytes", sub, e.length);
            k->files++;
        }
        free(sub);
    }
    free(v);
}

static void ck_run(check_t *k, const card_t *c)
{
    uint32_t fc, e;
    ps2fs_dirent_t r;

    memset(k, 0, sizeof(*k));
    k->c = c;
    k->own = need(calloc(c->sb.alloc_end + 1, 1));
    k->err = need(calloc(MAX_ERRORS, sizeof(*k->err)));
    uint8_t *p = c->sb.rootdir_cluster < c->sb.alloc_end
                 ? cl(c, c->sb.alloc_offset + c->sb.rootdir_cluster) : NULL;
    if (p)
        memcpy(&r, p, sizeof(r));
    if (!p || !(r.mode & DF_DIRECTORY) || r.name[0] != '.')
        ck_err(k, "the root directory is missing");
    else {
        ps2fs_dirent_t up;
        memcpy(&up, p + MC_PAGE_SIZE, sizeof(up));
        if (!ps2fs_root_names_ok(r.name, up.name))
            ck_err(k, "the root directory does not start with \".\" and \"..\": a PS2 would take the card for unformatted");
        ck_dir(k, c->sb.rootdir_cluster, r.length, "", 0, 0, 0);
    }
    if (ps2fs_sb_unformatted(&c->sb))
        ck_err(k, "format version 1.0: a PS2 would take the card for unformatted");
    if (k->nodes > MAX_NODES)
        ck_err(k, "too many directory entries");
    for (uint32_t n = 0; n < c->sb.alloc_end; n++) {
        uint8_t *f = ck_fat(c, n, &fc);
        if (!f) {
            ck_err(k, "the allocation table is damaged at cluster %u", n);
            break;
        }
        memcpy(&e, f, 4);
        k->lost += (e & 0x80000000u) && !k->own[n];
    }
}

static void ck_free(check_t *k)
{
    for (uint32_t i = 0; i < k->n; i++)
        free(k->err[i]);
    free(k->err);
    free(k->own);
}

/* ---- dump ------------------------------------------------------------- */

typedef struct dump_s { uint8_t sha[32]; uint64_t bytes; uint32_t fixed, bad; } dump_t;

/* Copy a card to a new file. 528-byte pages are copied as they are, so nothing
 * is lost even on damaged cards; 512-byte pages need every page readable.
 * keep: also receives the card's contents. strict: refuse damaged pages. */
static void dump(mc_backend_t *b, const char *path, int ecc, int verify, int strict,
                 card_t *keep, const char *ph1, const char *ph2, dump_t *o)
{
    uint32_t n = mc_page_count(b), target = NONE;
    size_t ps = ecc ? MC_RAW_PAGE_SIZE : MC_PAGE_SIZE;
    uint8_t raw[MC_RAW_PAGE_SIZE], data[MC_PAGE_SIZE], back[MC_RAW_PAGE_SIZE];
    card_t own;
    sha256_t h;

    if (!keep)
        keep = &own;
    card_init(keep, n);
    sha256_init(&h);
    out_open(path);
    for (uint32_t p = 0; p < n; p++) {
        cancel_point();
        int st = read_page(b, p, raw, data);
        if (st == PG_BAD && !ecc)
            die("ecc", "page %u is damaged (uncorrectable ECC error)", p);
        card_page(keep, p, st, data);
        out_write(ecc ? raw : data, ps);
        sha256_update(&h, ecc ? raw : data, ps);
        progress(ph1, p + 1, n);
    }
    out_flush();
    card_from(b, keep);
    card_parse(keep);
    if (strict && keep->has_sb && card_journal(keep, &target) != J_READY)
        target = NONE;
    for (uint32_t p = 0; strict && p < n; p++)
        if (keep->st[p] == PG_BAD && !is_backup_block(keep, p / MC_PAGES_PER_BLOCK) &&
            p / MC_PAGES_PER_BLOCK != target)
            die("ecc", "page %u of the card is damaged (uncorrectable ECC error)", p);
    uint8_t sum[32];
    sha256_final(&h, sum);
    if (verify && !opt.verify_card)
        out_check(sum, ph2);
    posix_fadvise(out.fd, 0, 0, POSIX_FADV_DONTNEED);
    for (uint32_t p = 0; verify && opt.verify_card && p < n; p++) {
        cancel_point();
        int st = read_page(b, p, raw, data);
        const uint8_t *was = keep->d + (size_t)p * MC_PAGE_SIZE;
        if (pread(out.fd, back, ps, (off_t)(p * (uint64_t)ps)) != (ssize_t)ps)
            die("io", "%s could not be read back", path);
        /* A bit that flips from one reading to the next, and that ECC repairs,
         * is not a difference. */
        int same = memcmp(back, ecc ? raw : data, ps) == 0;
        if (!same && ecc && st != PG_BAD && memcmp(data, was, MC_PAGE_SIZE) == 0)
            same = correct(&(mc_desc_t){ .ecc = 1, .erased = G(b)->d.erased }, back,
                           back + MC_PAGE_SIZE) != PG_BAD &&
                   memcmp(back, was, MC_PAGE_SIZE) == 0;
        if (!same)
            die("mismatch", "page %u read differently the second time", p);
        progress(ph2, p + 1, n);
    }
    if (o) {
        memcpy(o->sha, sum, 32);
        o->bytes = (uint64_t)n * ps;
        o->fixed = keep->fixed;
        o->bad = keep->bad;
    }
    cancel_point();
    out_commit();
    if (keep == &own)
        card_free(&own);
}

/* ---- saves in memory -------------------------------------------------- */

typedef struct { char *path; ps2fs_dirent_t de; uint8_t *data; } item_t;
typedef struct {
    char     name[33];
    ps2fs_dirent_t de;
    item_t  *v;
    uint32_t n, max;
    uint64_t bytes;
} save_t;

static item_t *save_add(save_t *s, const char *path, const ps2fs_dirent_t *de)
{
    if (s->n >= MAX_FILES)
        die("unsupported", "too many files for one save");
    if (s->n == s->max) {
        s->max = s->max ? s->max * 2 : 32;
        s->v = need(realloc(s->v, s->max * sizeof(*s->v)));
    }
    item_t *i = &s->v[s->n++];
    *i = (item_t){ .path = need(strdup(path)), .de = *de };
    return i;
}

static void save_free(save_t *s)
{
    for (uint32_t i = 0; i < s->n; i++) {
        free(s->v[i].path);
        free(s->v[i].data);
    }
    free(s->v);
    memset(s, 0, sizeof(*s));
}

typedef struct { ps2fs_node_t *v; uint32_t n, max; int full; } list_t;

static int list_cb(const ps2fs_node_t *n, void *arg)
{
    list_t *l = arg;
    if (l->n == MAX_NODES) {
        l->full = 1;
        return 1;
    }
    if (l->n == l->max) {
        l->max = l->max ? l->max * 2 : 16;
        l->v = need(realloc(l->v, l->max * sizeof(*l->v)));
    }
    l->v[l->n++] = *n;
    return 0;
}

/* 0, or the error of a directory that is damaged; l holds what was readable. */
static int list_dir(mc_backend_t *b, const ps2fs_node_t *d, list_t *l)
{
    memset(l, 0, sizeof(*l));
    int r = ps2fs_readdir(d, list_cb, l);
    if (r && (G(b)->err || cancelled() || g_gone(b->ctx)))
        die_io(b, r, "reading a directory");
    return l->full ? -EIO : r;
}

static void collect_dir(mc_backend_t *b, save_t *s, const ps2fs_node_t *d, const char *rel,
                        int depth, uint32_t **first)
{
    list_t l;

    if (depth > 16 || strlen(rel) > MAX_PATH - 100)
        die("unsupported", "folders are nested too deeply");
    if (list_dir(b, d, &l))
        die("badfs", "the folder is damaged");
    if (l.n > MAX_FILES)
        die("unsupported", "too many files for one save");
    for (uint32_t i = 0; i < l.n; i++) {
        char name[33] = {0}, path[MAX_PATH];
        memcpy(name, l.v[i].de.name, 32);
        if (!plain(name))
            die("unsupported", "the folder contains an invalid file name");
        snprintf(path, sizeof(path), "%s%s%s", rel, *rel ? "/" : "", name);
        for (uint32_t j = 0; j < i; j++)
            if (strncmp(l.v[i].de.name, l.v[j].de.name, 32) == 0)
                die("badfs", "two files have the same name");
        save_add(s, path, &l.v[i].de);
        *first = need(realloc(*first, s->n * sizeof(**first)));
        (*first)[s->n - 1] = l.v[i].slot;
        if (l.v[i].is_dir) {
            collect_dir(b, s, &l.v[i], path, depth + 1, first);
        } else {
            s->bytes += l.v[i].de.length;
            if (s->bytes > (uint64_t)mc_page_count(b) * MC_PAGE_SIZE)
                die("badfs", "the files are larger than the card");
        }
    }
    free(l.v);
}

static void read_file(mc_backend_t *b, const ps2fs_dirent_t *de, uint8_t *buf,
                      uint64_t *done, uint64_t total, const char *phase)
{
    ps2fs_node_t n = { .de = *de };

    for (uint32_t o = 0; o < de->length;) {
        cancel_point();
        uint32_t k = de->length - o > 65536 ? 65536 : de->length - o;
        int r = ps2fs_read(&n, (char *)buf + o, k, o);
        if (r != (int)k)
            die_io(b, r < 0 ? r : -EIO, "reading a file");
        o += k;
        *done += k;
        progress(phase, *done, total);
    }
}

/* Read a folder into memory. The filesystem must be mounted. */
static void load_save(mc_backend_t *b, const char *name, save_t *s, const char *phase)
{
    ps2fs_node_t n;
    uint32_t *slots = NULL;
    uint64_t done = 0;

    memset(s, 0, sizeof(*s));
    int r = ps2fs_lookup(name, &n);
    if (r)
        die_io(b, r, name);
    if (!n.is_dir)
        die("unsupported", "this is a single file, not a save folder");
    s->de = n.de;
    memcpy(s->name, n.de.name, 32);
    collect_dir(b, s, &n, "", 0, &slots);
    free(slots);
    for (uint32_t i = 0; i < s->n; i++) {
        item_t *it = &s->v[i];
        if (it->de.mode & DF_DIRECTORY)
            continue;
        it->data = need(malloc(it->de.length + 1ul));
        read_file(b, &it->de, it->data, &done, s->bytes, phase);
    }
}

static void mount_ro(mc_backend_t *b)
{
    int r = ps2fs_mount(b, 0);
    if (r == -EINVAL && !G(b)->err && !cancelled())
        die("badfs", "there is no PS2 filesystem here");
    if (r)
        die_io(b, -EIO, "opening the filesystem");
    G(b)->err = 0;
}

/* Before arm() and mount_rw(): what was read stays in memory, so the write mount does not
 * read it all again. Not for emulated cards, whose contents can change in between. */
static void unmount_keep(mc_backend_t *b)
{
    if (G(b)->d.is_volatile)
        ps2fs_unmount();
    else
        ps2fs_unmount_keep();
}

/* Completes an interrupted write, so the card must already be armed. */
static void mount_rw(mc_backend_t *b)
{
    int r = ps2fs_mount(b, 1);
    if (r == -EINVAL && !G(b)->err)
        die("badfs", "there is no PS2 filesystem here");
    if (r)
        die_io(b, -EIO, "opening the filesystem for writing");
    G(b)->err = 0;
}

/* ---- PSU -------------------------------------------------------------- */

static void parse_psu(const char *path, save_t *s)
{
    struct stat st;
    ps2fs_dirent_t d, e;
    char name[33] = {0};

    memset(s, 0, sizeof(*s));
    int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0 || fstat(fd, &st) != 0)
        die(errno == ENOENT || errno == ENOTDIR ? "notfound" : "io", "%s: %s", path,
            strerror(errno));
    if (!S_ISREG(st.st_mode) || st.st_size > MAX_IMAGE || st.st_size < 512)
        die("unsupported", "%s is not a PSU file", path);
    size_t n = (size_t)st.st_size, got = 0;
    uint8_t *f = need(malloc(n));
    while (got < n) {
        ssize_t k = read(fd, f + got, n - got);
        if (k < 0 && errno == EINTR)
            continue;
        if (k <= 0)
            die("io", "%s could not be read", path);
        got += (size_t)k;
    }
    close(fd);

    memcpy(&d, f, 512);
    if ((d.mode & (DF_EXISTS | DF_DIRECTORY | DF_FILE)) != (DF_EXISTS | DF_DIRECTORY) ||
        d.length < 2 || d.length > MAX_FILES + 2)
        die("unsupported", "%s is not a PSU file", path);
    s->de = d;
    memcpy(s->name, d.name, 32);
    size_t o = 512;
    for (uint32_t i = 0; i < d.length; i++) {
        if (n - o < 512)
            die("unsupported", "the PSU file is cut short");
        memcpy(&e, f + o, 512);
        o += 512;
        if (!(e.mode & DF_EXISTS))
            die("unsupported", "the PSU file contains an invalid entry");
        if (i < 2 && (e.mode & DF_DIRECTORY) && strncmp(e.name, i ? ".." : ".", 32) == 0)
            continue;
        if (i < 2 || (e.mode & (DF_FILE | DF_DIRECTORY)) != DF_FILE)
            die("unsupported", "the PSU file contains an invalid entry");
        memcpy(name, e.name, 32);
        valid_new_name(name, "a file name in the PSU file", 32);
        if (e.length > n - o)
            die("unsupported", "the PSU file is cut short");
        for (uint32_t j = 0; j < s->n; j++)
            if (strcmp(s->v[j].path, name) == 0)
                die("unsupported", "the PSU file contains the same name twice");
        item_t *it = save_add(s, name, &e);
        it->data = need(malloc(e.length + 1ul));
        memcpy(it->data, f + o, e.length);
        s->bytes += e.length;
        size_t pad = (1024 - e.length % 1024) % 1024;
        o += e.length;
        o += pad < n - o ? pad : n - o;      /* some writers omit the last padding */
        cancel_point();
    }
    free(f);
}

static void psu_entry(const ps2fs_dirent_t *src, const char *name, uint16_t mode, uint32_t len)
{
    ps2fs_dirent_t e = {0};
    e.mode = mode;
    e.length = len;
    e.attr = src->attr;
    memcpy(e.created, src->created, 8);
    memcpy(e.modified, src->modified, 8);
    memcpy(e.name, name, strnlen(name, 32));
    out_write(&e, sizeof(e));
}

static void write_psu(const save_t *s, const char *path)
{
    static const uint8_t zero[1024];
    uint64_t done = 0;

    for (uint32_t i = 0; i < s->n; i++) {
        if (s->v[i].de.mode & DF_DIRECTORY)
            die("unsupported", "a PSU file cannot hold folders inside a save");
    }
    out_open(path);
    psu_entry(&s->de, s->name, s->de.mode, s->n + 2);
    psu_entry(&s->de, ".", 0x8427, 0);
    psu_entry(&s->de, "..", 0x8427, 0);
    for (uint32_t i = 0; i < s->n; i++) {
        const item_t *it = &s->v[i];
        cancel_point();
        psu_entry(&it->de, it->path, it->de.mode, it->de.length);
        out_write(it->data, it->de.length);
        out_write(zero, (1024 - it->de.length % 1024) % 1024);
        done += it->de.length;
        progress("export", done, s->bytes);
    }
    cancel_point();
    out_commit();
}

/* ---- writing a save to a card ----------------------------------------- */

static uint32_t count_below(const save_t *s, const char *dir)
{
    size_t l = strlen(dir);
    uint32_t n = 0;
    for (uint32_t i = 0; i < s->n; i++) {
        const char *p = s->v[i].path;
        if (l && (strncmp(p, dir, l) || p[l] != '/'))
            continue;
        n += !strchr(p + (l ? l + 1 : 0), '/');
    }
    return n;
}

/* Clusters a save needs; + 1 in case the root directory has to grow. */
static uint64_t clusters_needed(const save_t *s)
{
    uint64_t n = 1 + (count_below(s, "") + 2ull + 1) / 2;
    for (uint32_t i = 0; i < s->n; i++)
        n += s->v[i].de.mode & DF_DIRECTORY ? (count_below(s, s->v[i].path) + 2ull + 1) / 2
                                            : (s->v[i].de.length + (uint64_t)CS - 1) / CS;
    return n;
}

/* Write to a folder `tmp` and leave everything on the card. */
static int put_save(const save_t *s, const char *tmp)
{
    char path[MAX_PATH + 64];
    ps2fs_node_t n;
    /* Folders are made big enough for what goes in them, so that adding files does not
     * grow them one write at a time. */
    int r = ps2fs_mkdir_room(tmp, count_below(s, ""));

    for (uint32_t i = 0; i < s->n && !r; i++) {
        const item_t *it = &s->v[i];
        int dir = !!(it->de.mode & DF_DIRECTORY);
        snprintf(path, sizeof(path), "%s/%s", tmp, it->path);
        if ((r = dir ? ps2fs_mkdir_room(path, count_below(s, it->path)) : ps2fs_create(path, 0)) || dir)
            continue;
        if (it->de.length) {
            if ((r = ps2fs_lookup(path, &n)))
                break;
            int w = ps2fs_write(&n, (const char *)it->data, it->de.length, 0);
            r = w == (int)it->de.length ? 0 : w < 0 ? w : -EIO;
        }
        if (!r)
            r = ps2fs_set_meta(path, &it->de);
    }
    /* Creating files touches their folder, so folders come last. */
    for (uint32_t i = s->n; i-- && !r;)
        if (s->v[i].de.mode & DF_DIRECTORY) {
            snprintf(path, sizeof(path), "%s/%s", tmp, s->v[i].path);
            r = ps2fs_set_meta(path, &s->v[i].de);
        }
    if (!r)
        r = ps2fs_set_meta(tmp, &s->de);
    return r ? r : ps2fs_sync();
}

static int same_meta(const ps2fs_dirent_t *a, const ps2fs_dirent_t *b)
{
    return a->mode == b->mode && a->attr == b->attr &&
           memcmp(a->created, b->created, 8) == 0 && memcmp(a->modified, b->modified, 8) == 0;
}

/* Compare with what is really on the card. Must not die(): the caller cleans up. On the
 * adaptor, with read-back on, every block written was already read back and compared, so
 * what is in memory is what is on the card: it is compared from there, unless asked to
 * read the card again (--verify-card). */
static int verify_save(mc_backend_t *b, const save_t *s, const char *tmp)
{
    char path[MAX_PATH + 64];
    ps2fs_node_t n;
    int r = 0;

    if (!G(b)->d.hw || opt.no_readback || opt.verify_card)
        ps2fs_drop_cache();
    if ((r = ps2fs_lookup(tmp, &n)))
        return r;
    if (!same_meta(&n.de, &s->de))
        return -EILSEQ;
    for (uint32_t i = 0; i < s->n && !r; i++) {
        const item_t *it = &s->v[i];
        snprintf(path, sizeof(path), "%s/%s", tmp, it->path);
        if ((r = ps2fs_lookup(path, &n)))
            break;
        if (!same_meta(&n.de, &it->de) ||
            (!n.is_dir && n.de.length != it->de.length))
            return -EILSEQ;
        if (n.is_dir || !it->de.length)
            continue;
        uint8_t *b = need(malloc(it->de.length));
        int got = ps2fs_read(&n, (char *)b, it->de.length, 0);
        r = got < 0 ? got : got != (int)it->de.length || memcmp(b, it->data, (size_t)got)
            ? -EILSEQ : 0;
        free(b);
        progress("verify", i + 1, s->n);
    }
    return r;
}

/* The whole of import and copy from the point where the save is in memory.
 * It is written under a temporary name, compared, and only then given its real
 * name; a save being replaced is complete on the card until that moment. */
static void store_save(mc_backend_t *b, save_t *s, const char *name, int overwrite,
                       int *replaced)
{
    char tmp[40], path[40];
    ps2fs_node_t n;
    uint32_t total, avail;
    uint64_t want = clusters_needed(s);
    int i, r;

    valid_new_name(name, "the folder name", 32);
    ps2fs_name_limit = 32;
    snprintf(path, sizeof(path), "/%.32s", name);
    for (uint32_t k = 0; k < s->n; k++) {
        char *base = strrchr(s->v[k].path, '/');
        valid_new_name(base ? base + 1 : s->v[k].path, "a file name", 32);
    }
    /* As the core will store them, so that they compare equal afterwards. */
    s->de.mode = (uint16_t)((s->de.mode | DF_EXISTS | DF_DIRECTORY) & ~DF_FILE);
    for (uint32_t k = 0; k < s->n; k++) {
        uint16_t m = s->v[k].de.mode;
        s->v[k].de.mode = (uint16_t)(m & DF_DIRECTORY ? (m | DF_EXISTS) & ~DF_FILE
                                                      : m | DF_EXISTS | DF_FILE);
    }
    /* All of these checks come before the first write. */
    confirm(b);
    mount_ro(b);
    r = ps2fs_lookup(name, &n);
    if (r && r != -ENOENT)
        die_io(b, r, "reading the card");
    *replaced = r == 0;
    if (*replaced && (!overwrite || !n.is_dir))
        die("exists", "%s is already on the card", name);
    int room = want <= UINT32_MAX && ps2fs_has_free((uint32_t)want);
    if (!room)
        ps2fs_usage(&total, &avail);        /* the whole table, only to say how much is free */
    if (G(b)->err)
        die_io(b, -EIO, "reading the card");
    if (!room)
        die("space", "not enough free space: %llu KB needed, %u KB free%s",
            (unsigned long long)want, avail,
            *replaced ? " (the old save is kept until the new one is complete)" : "");
    for (i = 0; i < 10; i++) {              /* leftovers of earlier power cuts */
        snprintf(tmp, sizeof(tmp), TMP_NAME "%d", i);
        if ((r = ps2fs_lookup(tmp, &n)) == -ENOENT)
            break;
        if (r)
            die_io(b, r, "reading the card");
    }
    if (i == 10)
        die("exists", "delete the old ~ps3mca-tmp folders first");
    unmount_keep(b);

    arm(b);
    mount_rw(b);
    ps2fs_direct = opt.fast;
    G(b)->counting = 1;
    /* The data's blocks, and a few for the table and folders; counted in 16-page blocks. */
    G(b)->expect = want / CPB + 6ull * (G(b)->d.erase_pages > MC_PAGES_PER_BLOCK ? 2 : 1);
    progress("write", 0, G(b)->expect);
    r = put_save(s, tmp);
    G(b)->counting = 0;
    if (r == 0)                             /* the estimate is only that: end at 100% */
        progress("write", G(b)->writes, G(b)->writes);
    ps2fs_direct = 0;
    if (r == 0 && !opt.fast && !(opt.no_readback && G(b)->d.hw))
        r = verify_save(b, s, tmp);
    if (r == 0 && *replaced) {
        if ((r = ps2fs_replace_dir(tmp, path)))
            die_io(b, r, "replacing the old save");
    } else if (r == 0) {
        r = ps2fs_rename(tmp, path, 1);
    }
    if (r) {
        int e = G(b)->err;
        ps2fs_remove_tree(tmp);             /* refused by the core after a write error */
        G(b)->err = e;
        if (r == -EILSEQ)
            die("mismatch", "the save read back differently; it was removed again");
        die_io(b, r, "writing the save");
    }
    /* And once more under its real name, after the swap. */
    if (opt.no_readback && G(b)->d.hw)
        return;
    if ((r = verify_save(b, s, path)) == -EILSEQ)
        die("mismatch", "the save read back differently after it was put in place");
    if (r)
        die_io(b, r, "verifying the save");
}

/* ---- restore and format ----------------------------------------------- */

static void write_checked(mc_backend_t *b, card_t *dst, uint32_t bl, const uint8_t *data)
{
    uint8_t now[MC_PAGE_SIZE];
    uint32_t p0 = bl * MC_PAGES_PER_BLOCK;

    /* Same rule as the core: only overwrite what was last read. */
    for (uint32_t i = 0; i < MC_PAGES_PER_BLOCK; i++) {
        if (dst->st[p0 + i] == PG_BAD)
            continue;
        int r = b->read_page(b->ctx, p0 + i, now);
        if (r)
            die_io(b, r, "reading the card");
        if (memcmp(now, blk(dst, bl) + i * MC_PAGE_SIZE, MC_PAGE_SIZE) != 0)
            die("mismatch", "the card changed while it was in use");
    }
    /* --whole replaces the layout itself, so the old journal blocks are just blocks to overwrite. */
    int r = opt.whole ? b->write_block(b->ctx, bl, data, 0, 0)
                      : b->write_block(b->ctx, bl, data, dst->sb.backup_block1, dst->sb.backup_block2);
    if (r)
        die_io(b, r, "writing the card");
    memcpy(blk(dst, bl), data, MC_BLOCK_SIZE);
    memset(dst->st + p0, PG_OK, MC_PAGES_PER_BLOCK);
}

static void sync_card(mc_backend_t *b)
{
    int r = b->sync(b->ctx);
    if (r)
        die_io(b, r, "writing the card");
}

/* Complete a pending journal entry, or drop one that cannot be completed, so
 * that it cannot be replayed over what is written next. Same as the core's. */
static int settle_journal(mc_backend_t *b, card_t *c)
{
    uint32_t t;
    int j = card_replay(c, &t), r;
    uint8_t m[MC_BLOCK_SIZE];

    if (j == J_CLEAN)
        return 0;
    uint32_t k = KB(&c->sb);
    for (uint32_t i = 0; j == J_READY && i < k; i++)
        if ((r = b->write_block(b->ctx, t * k + i, blk(c, t * k + i), 0, 0)))
            die_io(b, r, "completing an interrupted write");
    sync_card(b);
    if ((r = b->recover(b->ctx, c->sb.backup_block1, c->sb.backup_block2)))
        die_io(b, r, "clearing the journal");
    if (!G(b)->d.hw) {              /* images: recover() leaves this to us */
        memset(m, c->zeros ? 0 : 0xff, sizeof(m));
        if ((r = b->write_block(b->ctx, c->sb.backup_block2 * k, m, 0, 0)))   /* the marks' half */
            die_io(b, r, "clearing the journal");
    }
    sync_card(b);
    return 1;
}

static void load_block(mc_backend_t *b, card_t *c, uint32_t bl)
{
    uint8_t raw[MC_RAW_PAGE_SIZE], data[MC_PAGE_SIZE];

    for (uint32_t p = bl * MC_PAGES_PER_BLOCK; p < (bl + 1) * MC_PAGES_PER_BLOCK; p++) {
        cancel_point();
        int st = read_page(b, p, raw, data);
        card_page(c, p, st, data);
    }
}

/* Only what a quick format looks at and changes: up to the root directory, the journal,
 * and the block a pending write is for. Anything it is unsure of, it refuses later. */
static void load_system(mc_backend_t *b, card_t *c)
{
    uint32_t t, last;

    card_init(c, mc_page_count(b));
    memset(c->d, 0xff, (size_t)c->pages * MC_PAGE_SIZE);
    load_block(b, c, 0);
    card_from(b, c);
    card_parse(c);
    if (!c->has_sb)
        return;
    uint32_t k = KB(&c->sb);
    last = (c->sb.alloc_offset + (uint64_t)c->sb.rootdir_cluster) / CPB < c->blocks ?
           (c->sb.alloc_offset + c->sb.rootdir_cluster) / CPB : 0;
    if (last < c->sb.alloc_offset / CPB)
        last = c->sb.alloc_offset / CPB;
    for (uint32_t i = 1; i <= last && i < c->blocks; i++) {
        if (i <= c->sb.alloc_offset / CPB || i == last)
            load_block(b, c, i);
        progress("read", i, last);
    }
    for (uint32_t i = 0; i < k; i++) {
        load_block(b, c, c->sb.backup_block1 * k + i);
        load_block(b, c, c->sb.backup_block2 * k + i);
    }
    if (card_journal(c, &t) == J_READY)
        for (uint32_t i = 0; i < k; i++)
            load_block(b, c, t * k + i);
}

/* Read the destination, saving it to --pre-backup if given. No writes to it. */
static void load_dst(mc_backend_t *b, card_t *c)
{
    confirm(b);
    if (opt.pre_backup)
    {
        dump(b, opt.pre_backup, 1, !(opt.formatting && opt.no_verify), !opt.rebuild, c, "pre-backup", "pre-backup-verify", NULL);
        pre_done = 1;
    }
    else if (opt.no_pre && !opt.rebuild)
        load_system(b, c);
    else
        card_load(b, c, "read");
}

static void verify_blocks(mc_backend_t *b, const card_t *c, const uint8_t *only)
{
    uint8_t p[MC_PAGE_SIZE];

    if (opt.no_readback && G(b)->d.hw)
        return;
    for (uint32_t i = 0; i < c->pages; i++) {
        uint32_t bl = i / MC_PAGES_PER_BLOCK;
        progress("verify", i + 1, c->pages);
        if (is_backup_block(c, bl) || (only && !only[bl]))
            continue;
        int r = b->read_page(b->ctx, i, p);
        if (r)
            die_io(b, r, "verifying the card");
        if (memcmp(p, c->d + (size_t)i * MC_PAGE_SIZE, MC_PAGE_SIZE) != 0)
            die("mismatch", "block %u does not hold what was written to it", bl);
    }
}

static int same_geometry(const card_t *a, const card_t *b)
{
    const ps2fs_superblock_t *x = &a->sb, *y = &b->sb;
    return a->pages == b->pages && x->pages_per_block == y->pages_per_block && x->clusters_per_card == y->clusters_per_card &&
           x->alloc_offset == y->alloc_offset && x->alloc_end == y->alloc_end &&
           x->rootdir_cluster == y->rootdir_cluster && x->backup_block1 == y->backup_block1 &&
           x->backup_block2 == y->backup_block2 && x->card_type == y->card_type &&
           (x->card_flags & 0x10) == (y->card_flags & 0x10) &&
           memcmp((const uint8_t *)x + offsetof(ps2fs_superblock_t, ifc_list),
                  (const uint8_t *)y + offsetof(ps2fs_superblock_t, ifc_list), 128) == 0;
}

/* 1 if a block belongs to the superblock, FAT or a directory. */
static void mark_system(const card_t *c, uint8_t *late)
{
    check_t k;

    ck_run(&k, c);
    for (uint32_t i = 0; i <= (c->sb.alloc_offset - 1) / CPB && i < c->blocks; i++)
        late[i] = 1;
    for (uint32_t i = 0; i < c->sb.alloc_end; i++)
        if (k.own[i] == 2 && (c->sb.alloc_offset + i) / CPB < c->blocks)
            late[(c->sb.alloc_offset + i) / CPB] = 1;
    ck_free(&k);
}

/* img: a fully readable image with its own journal already applied. */
static void restore(const card_t *img, mc_backend_t *b, uint32_t *written, int *settled)
{
    card_t c;

    confirm(b);
    if (mc_page_count(b) != img->pages)
        die("mismatch", "the image and the card have different sizes");
    if (has_bad_blocks(&img->sb))
        die("mismatch", "the image comes from a card with bad blocks");
    uint8_t p0[MC_PAGE_SIZE];
    ps2fs_superblock_t sb;
    /* Everything that can be refused is refused before the long backup. */
    int r = b->read_page(b->ctx, 0, p0);
    if (r && r != -EBADMSG)
        die_io(b, r, "reading the card");
    if (r == 0 && superblock_parse(p0, &sb, NULL) == 0 && has_bad_blocks(&sb))
        die("mismatch", "the card has bad blocks");
    G(b)->err = 0;

    load_dst(b, &c);
    uint32_t t;
    card_t after = c;               /* geometry once a pending write is complete */
    if (c.has_sb && card_journal(&c, &t) == J_READY && t == 0) {
        after.d = blk(&c, c.sb.backup_block1);
        superblock_parse(after.d, &after.sb, NULL);
        after.has_sb = sb_valid(&after.sb, c.pages);
    }
    if (c.has_sb && (has_bad_blocks(&c.sb) || (after.has_sb && has_bad_blocks(&after.sb))))
        die("mismatch", "the card has bad blocks");
    if (!opt.whole && (!c.has_sb || !after.has_sb || !same_geometry(img, &c) || !same_geometry(img, &after)))
        die("mismatch", "the image and the card have different layouts");
    uint8_t *late = need(calloc(c.blocks, 1));

    arm(b);
    *settled = opt.whole ? 0 : settle_journal(b, &c);
    mark_system(img, late);
    if (c.has_sb)
        mark_system(&c, late);

    uint32_t total = 0;
    uint8_t *todo = need(calloc(c.blocks, 1));
    for (uint32_t i = 0; i < c.blocks; i++)
        if ((opt.whole || !is_backup_block(&c, i)) && (blk_state(&c, i) >= PG_PLAIN ||
                                                       memcmp(blk(&c, i), blk(img, i), MC_BLOCK_SIZE)))
            total += todo[i] = 1;
    *written = 0;
    progress("write", 0, total);
    for (int pass = 0; pass < 2; pass++) {  /* block 0, the superblock, is the very last */
        for (uint32_t i = c.blocks; i--;)
            if (todo[i] && late[i] == pass) {
                write_checked(b, &c, i, blk(img, i));
                progress("write", ++*written, total);
            }
        sync_card(b);
    }
    verify_blocks(b, &c, NULL);
    free(late);
    free(todo);
    card_free(&c);
}

/* Empty root first, then the FAT cluster that holds its entry, then the rest:
 * at every step the card is consistent, at worst with space still marked used. */
static void quick_format(mc_backend_t *b, int *settled)
{
    card_t c;
    uint32_t t, fc;

    load_dst(b, &c);
    if (!c.has_sb)
        die("badfs", "there is no PS2 filesystem to format");
    if (has_bad_blocks(&c.sb))
        die("unsupported", "the card has bad blocks; format it in a console");
    if (ps2fs_sb_unformatted(&c.sb))     /* a quick format keeps the superblock */
        die("badfs", "format version 1.0, which a PS2 does not accept: rebuild the card instead (format --rebuild)");
    /* Check the system area as it will be once a pending write is complete. */
    card_t v = c;
    v.d = need(malloc((size_t)c.pages * MC_PAGE_SIZE));
    v.st = need(malloc(c.pages));
    memcpy(v.d, c.d, (size_t)c.pages * MC_PAGE_SIZE);
    memcpy(v.st, c.st, c.pages);
    card_replay(&v, &t);
    uint8_t *isfat = need(calloc(c.pages / 2 + 1, 1));
    if (!v.has_sb || !same_geometry(&c, &v) || has_bad_blocks(&v.sb) ||
        c.sb.rootdir_cluster >= c.sb.alloc_end)
        die("badfs", "the superblock is damaged");
    uint32_t nroot = c.sb.alloc_offset + c.sb.rootdir_cluster, bl;
    for (uint32_t n = 0; n < c.sb.alloc_end; n += 256) {
        uint32_t ifc;
        memcpy(&ifc, v.d + offsetof(ps2fs_superblock_t, ifc_list) + n / 65536 * 4, 4);
        if (!ck_fat(&v, n, &fc) || fc < CPB || fc >= c.sb.alloc_offset || isfat[fc] ||
            ifc < CPB || ifc >= c.sb.alloc_offset || isfat[ifc] == 1 ||
            is_backup_block(&c, fc / CPB) || is_backup_block(&c, ifc / CPB))
            die("badfs", "the allocation table is damaged");
        isfat[fc] = 1;
        isfat[ifc] = 2;
    }
    if (nroot >= c.pages / 2 || is_backup_block(&c, nroot / CPB))
        die("badfs", "the superblock is damaged");
    for (uint32_t n = 0; n < c.pages / 2; n++)
        if (isfat[n] && blk_state(&v, n / CPB) == PG_BAD)
            die("ecc", "the allocation table is damaged (uncorrectable ECC error)");
    if (blk_state(&v, nroot / CPB) == PG_BAD)
        die("ecc", "the root directory is damaged (uncorrectable ECC error)");
    ck_fat(&v, c.sb.rootdir_cluster, &fc);

    arm(b);
    *settled = settle_journal(b, &c);
    uint8_t img[MC_BLOCK_SIZE];
    uint8_t *changed = need(calloc(c.blocks, 1));
    uint32_t done = 0, total = 2;
    for (bl = 0; bl < c.blocks; bl++)
        for (uint32_t i = 0; i < CPB; i++)
            if (isfat[bl * CPB + i] == 1) {
                total++;
                break;
            }
    progress("write", 0, total);

    ps2fs_dirent_t d[2];
    memset(d, 0, sizeof(d));
    d[0].mode = DF_EXISTS | DF_0400 | DF_DIRECTORY | DF_READ | DF_WRITE | DF_EXECUTE;
    d[0].length = 2;
    ps2fs_stamp(d[0].created, ps2fs_now());
    memcpy(d[0].modified, d[0].created, 8);
    d[1] = d[0];
    d[0].name[0] = d[1].name[0] = d[1].name[1] = '.';
    d[1].mode = 0xa426;
    d[1].length = 0;
    bl = nroot / CPB;
    memcpy(img, blk(&c, bl), MC_BLOCK_SIZE);
    memcpy(img + nroot % CPB * CS, d, CS);
    changed[bl] = 1;
    write_checked(b, &c, bl, img);
    sync_card(b);
    progress("write", ++done, total);

    for (int pass = 0; pass < 2; pass++) {
        for (bl = 0; bl < c.blocks; bl++) {
            memcpy(img, blk(&c, bl), MC_BLOCK_SIZE);
            int any = 0;
            for (uint32_t k = 0; k < c.sb.alloc_end; k += 256) {
                uint32_t f;         /* one FAT cluster at a time */
                if (!ck_fat(&c, k, &f))
                    die("badfs", "the allocation table is damaged");
                if (f / CPB != bl || (pass == 0 && f != fc))
                    continue;
                for (uint32_t n = k; n < k + 256 && n < c.sb.alloc_end; n++) {
                    uint32_t e = n == c.sb.rootdir_cluster ? NONE : 0x7fffffffu;
                    memcpy(img + f % CPB * CS + n % 256 * 4, &e, 4);
                }
                any = 1;
            }
            if (!any || memcmp(img, blk(&c, bl), MC_BLOCK_SIZE) == 0)
                continue;
            changed[bl] = 1;
            write_checked(b, &c, bl, img);
            done++;
            progress("write", done, total > done ? total : done);
        }
        sync_card(b);
    }
    verify_blocks(b, &c, changed);
    free(isfat);
    free(changed);
    card_free(&v);
    card_free(&c);
}

/* Worst case, for cards whose filesystem is too damaged for quick_format: write
 * the layout of an empty card, whatever was there. Block 0 is blanked first and
 * written last, so an interrupted run leaves a card that can be rebuilt again. */
static void rebuild(mc_backend_t *b)
{
    const mc_desc_t *d = &G(b)->d;
    card_t c;
    check_t k;
    uint8_t *m, blank[MC_BLOCK_SIZE];

    confirm(b);
    if (d->hw && (mc_page_count(b) != 16384 || !d->ecc || d->erased != 0xff || d->card_type != 2))
        die("unsupported", "only standard 8 MB cards can be rebuilt; format it in a console");
    load_dst(b, &c);
    if (c.has_sb && has_bad_blocks(&c.sb))
        die("unsupported", "the card has bad blocks; format it in a console");
    uint32_t plain = 0;             /* torn writes, as counted by `check` */
    for (uint32_t p = 0; c.has_sb && p < c.pages; p++)
        plain += c.st[p] == PG_PLAIN && !is_backup_block(&c, p / MC_PAGES_PER_BLOCK);
    if (c.has_sb && !c.bad && !plain) {
        ck_run(&k, &c);
        if (!k.total)
            die("unsupported", "the filesystem is not damaged; use a normal format");
        ck_free(&k);
    }
    /* The medium's erase size, or for an image the layout it had. */
    uint32_t ppb = b->erase_pages ? b->erase_pages :
                   c.has_sb && ps2fs_layout_writable(c.sb.pages_per_block, 0) ? c.sb.pages_per_block : MC_PAGES_PER_BLOCK;
    if (ps2fs_layout(c.pages, ppb, &m))
        die("unsupported", "unsupported card size");
    const ps2fs_superblock_t *s = (const void *)m;
    uint32_t last = s->alloc_offset / CPB, total = 0, done = 0, jb = 2 * KB(s);
    uint8_t *todo = need(calloc(c.blocks, 1));
    for (uint32_t i = 0; i < c.blocks; i++)
        if (i <= last || i + jb >= c.blocks || blk_state(&c, i) >= PG_PLAIN)
            total += todo[i] = 1;
    memset(blank, 0xff, sizeof(blank));
    c.has_sb = 0;                   /* no journal: its blocks are rewritten too */
    memset(&c.sb, 0, sizeof(c.sb));

    arm(b);
    progress("write", 0, total + 1);
    write_checked(b, &c, 0, blank);
    sync_card(b);
    progress("write", ++done, total + 1);
    for (uint32_t i = c.blocks; i--;)
        if (todo[i] && i) {
            write_checked(b, &c, i, m + (size_t)i * MC_BLOCK_SIZE);
            progress("write", ++done, total + 1);
        }
    sync_card(b);
    write_checked(b, &c, 0, m);
    sync_card(b);
    progress("write", ++done, total + 1);
    verify_blocks(b, &c, todo);
    free(todo);
    free(m);
    card_free(&c);
}

/* ---- commands --------------------------------------------------------- */

static void cmd_version(char **a)
{
    (void)a;
    fputs(",\"name\":\"ps3mca-cli\",\"version\":\"" VERSION "\",\"contract\":1", J);
}

/* A folder's entries, as far as readable; never dies (info reports damage from G(b)->err). */
static int list_soft(const ps2fs_node_t *d, list_t *l)
{
    memset(l, 0, sizeof(*l));
    int r = ps2fs_readdir(d, list_cb, l);
    return l->full ? -EIO : r;
}

static int has_fmcb(mc_backend_t *b)
{
    ps2fs_node_t r;
    list_t l, f;
    int found = 0;

    (void)b;
    if (ps2fs_lookup("/", &r) || list_soft(&r, &l)) {
        free(l.v);
        return 0;
    }
    for (uint32_t i = 0; i < l.n && !found; i++) {
        char n[33] = {0};
        memcpy(n, l.v[i].de.name, 32);
        if (!l.v[i].is_dir || n[0] != 'B' || !n[1] || strcmp(n + 2, "EXEC-SYSTEM") != 0)
            continue;
        if (list_soft(&l.v[i], &f) == 0)
            for (uint32_t j = 0; j < f.n; j++) {
                char m[33] = {0};
                memcpy(m, f.v[j].de.name, 32);
                size_t k = strlen(m);
                found |= !f.v[j].is_dir && strncasecmp(m, "osd", 3) == 0 && k > 4 &&
                         strcasecmp(m + k - 4, ".elf") == 0;
            }
        free(f.v);
    }
    free(l.v);
    return found;
}

/* ---- one file --------------------------------------------------------- */

#define PUT_MAX (1u << 20)

static void sha_hex(const uint8_t *d, size_t n, char out[65])
{
    uint8_t h[32];
    sha256(d, n, h);
    for (int i = 0; i < 32; i++)
        snprintf(out + i * 2, 3, "%02x", h[i]);
}

/* Replace or create one file in an existing folder: written under a temporary name in the same
 * folder, compared, and only then renamed over the old one, which keeps its attributes. With
 * --expect-sha it is only replaced if it still holds what the caller last read. */
static void cmd_put(char **a)
{
    char dir[40], tmp[80], path[80], have[65] = "none";
    const char *p = card_arg(a[1]), *slash;
    ps2fs_node_t n, d;
    ps2fs_dirent_t meta;
    uint32_t total, avail;
    int r, exists, i;
    struct stat st;

    while (*p == '/')
        p++;
    slash = strchr(p, '/');
    if (!slash || slash == p || strchr(slash + 1, '/') || (size_t)(slash - p) > 31)
        die("usage", "give the file as FOLDER/NAME");
    snprintf(dir, sizeof(dir), "/%.*s", (int)(slash - p), p);
    valid_new_name(slash + 1, "a file name", 31);
    snprintf(path, sizeof(path), "%s/%s", dir, slash + 1);
    if (opt.expect && strcmp(opt.expect, "none") && strlen(opt.expect) != 64)
        die("usage", "--expect-sha needs 64 hex digits or none");

    int fd = open(a[2], O_RDONLY | O_CLOEXEC);
    if (fd < 0 || fstat(fd, &st) != 0 || !S_ISREG(st.st_mode))
        die(errno == ENOENT ? "notfound" : "io", "%s cannot be read", a[2]);
    if (st.st_size > PUT_MAX)
        die("unsupported", "%s is larger than 1 MB", a[2]);
    uint8_t *data = need(malloc((size_t)st.st_size + 1));
    if (read(fd, data, (size_t)st.st_size) != st.st_size)
        die("io", "%s could not be read", a[2]);
    close(fd);

    hw_write_options(a[0], 0);
    mc_backend_t *b = open_card(a[0], 1);
    confirm(b);
    mount_ro(b);
    if ((r = ps2fs_lookup(dir, &d)))
        die_io(b, r, "the folder");
    if (!d.is_dir)
        die("unsupported", "%s is not a folder", dir + 1);
    r = ps2fs_lookup(path, &n);
    if (r && r != -ENOENT)
        die_io(b, r, "reading the card");
    exists = r == 0;
    if (exists && n.is_dir)
        die("unsupported", "%s is a folder", path + 1);
    if (exists && !opt.overwrite)
        die("exists", "%s is already on the card", path + 1);
    if (exists) {
        uint64_t done = 0;
        uint8_t *old = need(malloc(n.de.length + 1ul));
        if (n.de.length > (uint64_t)mc_page_count(b) * MC_PAGE_SIZE)
            die("badfs", "the file is larger than the card");
        read_file(b, &n.de, old, &done, n.de.length, "read");
        sha_hex(old, n.de.length, have);
        free(old);
        meta = n.de;
    } else {
        memset(&meta, 0, sizeof(meta));
        meta.mode = 0x8497;             /* as the PS2 leaves a file it wrote (ps2sdk mcman: 0x8417 + closed + PS2 file) */
        ps2fs_stamp(meta.created, ps2fs_now());
    }
    if (opt.expect && strcmp(opt.expect, have) != 0)
        die("mismatch", "%s changed since it was read", path + 1);
    ps2fs_usage(&total, &avail);
    if (G(b)->err)
        die_io(b, -EIO, "reading the card");
    if ((uint64_t)st.st_size / 1024 + 2 > avail)
        die("space", "not enough free space");
    for (i = 0; i < 10; i++) {              /* leftovers of earlier power cuts */
        snprintf(tmp, sizeof(tmp), "%s/~put%d", dir, i);
        if ((r = ps2fs_lookup(tmp, &d)) == -ENOENT)
            break;
        if (r)
            die_io(b, r, "reading the card");
    }
    if (i == 10)
        die("exists", "delete the old ~put files in %s first", dir + 1);
    ps2fs_unmount();

    arm(b);
    mount_rw(b);
    ps2fs_stamp(meta.modified, ps2fs_now());
    r = ps2fs_create(tmp, 0);
    if (!r && st.st_size) {
        if (!(r = ps2fs_lookup(tmp, &d))) {
            int w = ps2fs_write(&d, (const char *)data, (size_t)st.st_size, 0);
            r = w == st.st_size ? 0 : w < 0 ? w : -EIO;
        }
    }
    if (!r)
        r = ps2fs_set_meta(tmp, &meta);
    if (!r)
        r = ps2fs_sync();
    if (!r && !(opt.no_readback && G(b)->d.hw)) {
        ps2fs_drop_cache();
        uint8_t *back = need(malloc((size_t)st.st_size + 1));
        int got = (r = ps2fs_lookup(tmp, &d)) ? r : ps2fs_read(&d, (char *)back, (size_t)st.st_size, 0);
        if (!r)
            r = got != st.st_size || memcmp(back, data, (size_t)st.st_size) ? -EILSEQ : 0;
        free(back);
    }
    if (!r)
        r = ps2fs_rename(tmp, path, 0);
    if (r) {
        int e = G(b)->err;
        ps2fs_remove(tmp, 0);
        G(b)->err = e;
        if (r == -EILSEQ)
            die("mismatch", "the file read back differently; the old one is unchanged");
        die_io(b, r, "writing the file");
    }
    ps2fs_unmount();
    close_card(b);
    sha_hex(data, (size_t)st.st_size, have);
    free(data);
    fputs(",\"path\":", J);
    js(J, path + 1);
    fprintf(J, ",\"bytes\":%lld,\"replaced\":%s,\"verified\":%s,\"sha256\":\"%s\"", (long long)st.st_size,
            exists ? "true" : "false", CHECKED, have);
}

/* ---- speed test ------------------------------------------------------- */

static const struct { uint8_t c; const char *name; } stat_names[] = {
    { 0x23, "read_start" }, { 0x43, "read_data" }, { 0x81, "finish" }, { 0x22, "write_start" },
    { 0x42, "write_data" }, { 0x21, "erase" }, { 0x82, "erase_confirm" }, { 0x12, "erase_wait" },
};

static double secs(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

static void stats_out(const char *key)
{
    fprintf(J, ",\"%s\":[", key);
    int first = 1;
    for (size_t i = 0; i < sizeof(stat_names) / sizeof(stat_names[0]); i++) {
        const ps3mca_stat_t *s = &ps3mca_stats[stat_names[i].c];
        if (!s->n)
            continue;
        fprintf(J, "%s{\"cmd\":\"%s\",\"n\":%u,\"avg_us\":%.0f,\"min_us\":%.0f,\"max_us\":%.0f}",
                first ? "" : ",", stat_names[i].name, s->n, s->ns / 1e3 / s->n, s->min / 1e3, s->max / 1e3);
        first = 0;
    }
    fputc(']', J);
    memset(ps3mca_stats, 0, sizeof(ps3mca_stats));
}

/* Reading 256 pages spread over the card; with --write one write into a block that nothing on
 * the card uses, which is then put back exactly as it was. Files are never touched. */
static void cmd_speed(char **a)
{
    enum { RUNS = 16 };
    uint8_t d[MC_PAGE_SIZE], s[MC_SPARE_SIZE];
    int mbps, hubs;

    if (!is_hw(a[0]))
        die("unsupported", "the speed test is for the card in the adaptor");
    if (opt.write)
        hw_write_options(a[0], 0);
    mc_backend_t *b = open_card(a[0], opt.write);
    const mc_desc_t *dd = &G(b)->d;
    if (dd->card_type != 2)
        die("unsupported", "only PS2 cards");
    if (opt.write && dd->is_volatile)
        die("unsupported", "a memory card emulator is not write-tested: every write starts its cloud sync");
    uint32_t pages = mc_page_count(b), n = 0, bl = 0;
    ps3mca_usb_info(G(b)->in, &mbps, &hubs);

    memset(ps3mca_stats, 0, sizeof(ps3mca_stats));
    ps3mca_timing = 1;
    double t0 = secs();
    for (uint32_t r = 0; r < RUNS; r++) {
        uint32_t start = pages / RUNS * r / MC_PAGES_PER_BLOCK * MC_PAGES_PER_BLOCK;
        for (uint32_t i = 0; i < MC_PAGES_PER_BLOCK; i++, n++) {
            cancel_point();
            int e = b->read_raw(b->ctx, start + i, d, s);
            if (e)
                die_io(b, e, "reading");
            progress("read", n + 1, RUNS * MC_PAGES_PER_BLOCK);
        }
    }
    double rd = secs() - t0;
    ps3mca_timing = 0;
    fprintf(J, ",\"readback\":%s", opt.no_readback ? "false" : "true");
    fprintf(J, ",\"usb_mbps\":%d,\"hubs\":%d,\"pages\":%u,\"read\":{\"pages\":%u,\"seconds\":%.3f,"
               "\"ms_per_page\":%.3f,\"kb_s\":%.1f,\"full_card_s\":%.0f",
            mbps, hubs, pages, n, rd, rd * 1e3 / n, n * MC_PAGE_SIZE / 1024.0 / rd, rd / n * pages);
    stats_out("cmds");
    fputc('}', J);
    if (!opt.write)
        return;

    uint8_t pat[MC_BLOCK_SIZE], od[MC_BLOCK_SIZE], os[MC_PAGES_PER_BLOCK * MC_SPARE_SIZE];
    if (b->erase_pages != MC_PAGES_PER_BLOCK)       /* it puts the block back exactly, page by page */
        die("unsupported", "the write test needs a card that erases 16 pages at a time");
    if (ps2fs_mount(b, 0) != 0 || G(b)->err)
        die_io(b, -EIO, "reading the filesystem");
    int r = ps2fs_free_block(&bl);
    ps2fs_unmount();
    if (r)
        die("space", "the card has no block that is entirely free");
    for (uint32_t i = 0; i < MC_PAGES_PER_BLOCK; i++)
        if ((r = b->read_raw(b->ctx, bl * MC_PAGES_PER_BLOCK + i, od + i * MC_PAGE_SIZE, os + i * MC_SPARE_SIZE)))
            die_io(b, r, "reading the test block");
    for (size_t i = 0; i < sizeof(pat); i++)
        pat[i] = (uint8_t)(i * 7 + (i >> 9) * 13 + 0x5a);
    arm(b);
    ps3mca_timing = 1;
    t0 = secs();
    r = b->write_block(b->ctx, bl, pat, 0, 0);
    double wr = secs() - t0;
    ps3mca_timing = 0;
    int put = ps3mca_put_raw_block(G(b)->in, bl, od, os);
    if (r || put)
        die("io", "the test write into free block %u failed%s; no file uses that block", bl,
            put ? " and it could not be put back as it was" : "");
    fprintf(J, ",\"write\":{\"block\":%u,\"seconds\":%.3f,\"kb_s\":%.1f,\"full_card_s\":%.0f,\"restored\":true",
            bl, wr, MC_BLOCK_SIZE / 1024.0 / wr, wr * pages / MC_PAGES_PER_BLOCK);
    stats_out("cmds");
    fputc('}', J);
}

/* The card's description, into the result. 1 if its filesystem could be read; what was read is
 * kept for a mount that follows (ls --info). */
static int info_into(mc_backend_t *b, const char *path)
{
    const mc_desc_t *d = &G(b)->d;
    volatile_id(b);
    uint32_t pages = mc_page_count(b), total = 0, avail = 0, v1 = NONE, v2 = NONE, t;
    uint8_t p[MC_PAGE_SIZE], m[MC_PAGE_SIZE];
    ps2fs_superblock_t s;
    const char *key = key_file();

    int r = mc_read_page(b, 0, p);
    const char *fault = "";
    if (r == -EBADMSG) {            /* report it: the card can still be identified */
        memset(p, 0, sizeof(p));
        fault = "superblock";
        G(b)->err = 0;
    } else if (r) {
        die_io(b, r, "reading the superblock");
    }
    int fmt = superblock_parse(p, &s, NULL) == 0 && sb_valid(&s, pages), fs = 0, fmcb = 0;
    if (!fmt && ps2fs_sb_from_journal(pages, b->erase_pages, rd_backend, b, &s) == 0 && sb_valid(&s, pages)) {
        fmt = 1;                    /* the journal finishes it; see card_parse */
        fault = "";
    }
    if (fmt)
        ps2fs_sb_adjust(&s);        /* alloc_end as the console (and the core) take it */
    G(b)->err = 0;
    int j = J_CLEAN;
    if (fmt) {
        r = mc_read_page(b, s.backup_block2 * s.pages_per_block, m);
        memcpy(&v1, m, 4);
        if (r == 0) {
            r = mc_read_page(b, s.backup_block2 * s.pages_per_block + 1, m);
            memcpy(&v2, m, 4);
        }
        if (r == -EBADMSG)
            j = J_PARTIAL;
        else if (r)
            die_io(b, r, "reading the journal");
        else
            j = marks(v1, v2, &s, ps2fs_erases_to_zero(b, &s), pages / s.pages_per_block, &t);
        G(b)->err = 0;
        if (ps2fs_mount(b, 0) == 0) {
            G(b)->err = 0;
            ps2fs_usage(&total, &avail);
            fmcb = has_fmcb(b);
            fs = 1;
        }
        if (G(b)->err == EBADMSG && !cancelled() && !g_gone(b->ctx))
            fs = fmcb = 0;
        else if (G(b)->err || cancelled() || g_gone(b->ctx))
            die_io(b, -EIO, "reading the filesystem");
        if (fs)
            ps2fs_unmount_keep();
        else
            ps2fs_unmount();
        if (!fs)
            fault = "filesystem";
    } else if (!*fault) {
        fault = "unformatted";
    }
    fprintf(J, ",\"kind\":\"%s\",\"path\":", d->hw ? "hw" : "image");
    js(J, path);
    fprintf(J, ",\"format\":\"%s\",\"total_bytes\":%llu,\"pages\":%u,\"formatted\":%s",
            d->ecc ? "ps2" : "raw",
            (unsigned long long)pages * MC_PAGE_SIZE, pages, fmt ? "true" : "false");
    if (fmt) {
        uint32_t alloc = s.clusters_per_card - s.alloc_offset;
        uint32_t end = s.alloc_end < alloc ? s.alloc_end : alloc;
        uint32_t lim = s.clusters_per_card / 1000 * 1000 + 1;
        fprintf(J, ",\"page_size\":%u,\"pages_per_cluster\":%u,\"cluster_size\":%u,"
                "\"pages_per_block\":%u,\"clusters\":%u,\"alloc_offset\":%u,\"alloc_end\":%u,"
                "\"max_alloc\":%u,\"rootdir\":%u", s.page_len, s.pages_per_cluster,
                s.page_len * s.pages_per_cluster, s.pages_per_block, s.clusters_per_card,
                s.alloc_offset, s.alloc_end, lim < end ? lim : end, s.rootdir_cluster);
        for (int k = 0; k < 2; k++) {
            const char *sep = "";
            fprintf(J, ",\"%s\":[", k ? "bad_blocks" : "ifc");
            for (int i = 0; i < 32; i++) {
                uint32_t v = k ? s.bad_block_list[i] : s.ifc_list[i];
                if (v && v != NONE) {
                    fprintf(J, "%s%u", sep, v);
                    sep = ",";
                }
            }
            putc(']', J);
        }
        fprintf(J, ",\"backup_blocks\":[%u,%u],\"version\":", s.backup_block1, s.backup_block2);
        js_card(J, s.version, sizeof(s.version));
        fprintf(J, ",\"flags\":%u,\"ecc\":%s,\"card_type\":%u", s.card_flags,
                s.card_flags & 1 ? "true" : "false", s.card_type);
    } else {
        fprintf(J, ",\"page_size\":512,\"pages_per_cluster\":null,\"cluster_size\":null,"
                "\"pages_per_block\":16,\"clusters\":null,\"alloc_offset\":null,"
                "\"alloc_end\":null,\"max_alloc\":null,\"rootdir\":null,\"ifc\":[],"
                "\"bad_blocks\":[],\"backup_blocks\":[],\"version\":null,\"flags\":null,"
                "\"ecc\":%s,\"card_type\":%d", d->ecc ? "true" : "false", d->card_type);
    }
    if (fs)
        fprintf(J, ",\"free_kb\":%u,\"used_kb\":%u,\"total_kb\":%u", avail,
                total - avail, total);
    else
        fputs(",\"free_kb\":null,\"used_kb\":null,\"total_kb\":null", J);
    fprintf(J, ",\"system\":\"ps2\",\"maker\":\"%s\",\"login\":\"%s\",\"mmce\":\"%s\",\"volatile\":%s,\"readonly\":%s", d->maker,
            d->login, d->mmce, d->is_volatile ? "true" : "false", d->readonly || (fmt && !ps2fs_layout_writable(s.pages_per_block, d->erase_pages)) ? "true" : "false");
    fputs(",\"card_id\":", J);
    if (d->hw && *d->card_id)
        js(J, d->card_id);
    else
        fputs("null", J);
    fprintf(J, ",\"auth\":\"%s\",\"journal\":\"%s\",\"fmcb\":%s,\"damaged\":%s",
            *d->card_id ? "magicgate" : "none", j == J_CLEAN ? "clean" : "pending",
            fmcb ? "true" : "false", *fault && strcmp(fault, "unformatted") ? "true" : "false");
    fprintf(J, ",\"fault\":\"%s\"", fault);
    fputs(",\"keyfile\":", J);
    if (key)
        js(J, key);
    else
        fputs("null", J);
    return fs;
}

static void cmd_info(char **a)
{
    mc_backend_t *b = open_card(a[0], 0);
    info_into(b, a[0]);
    close_card(b);
}

typedef struct { mc_backend_t *b; FILE *f, *bad; uint8_t *seen; uint32_t n, nbad, depth; } ls_t;

static void ls_dir(ls_t *k, const ps2fs_node_t *d, const char *path)
{
    list_t l;
    uint32_t c = d->de.cluster;
    /* A folder already visited, reached again: the tree is circular. */
    int bad = k->depth > MAX_DEPTH || c >= mc_page_count(k->b) / 2 || k->seen[c];

    if (!bad) {
        k->seen[c] = 1;
        bad = list_dir(k->b, d, &l) != 0;
        for (uint32_t i = 0; i < l.n && k->n < MAX_NODES; i++) {
            const ps2fs_dirent_t *e = &l.v[i].de;
            char name[33] = {0}, *p;
            memcpy(name, e->name, 32);
            for (char *q = name; *q; q++)
                if (*q == '/')
                    *q = '?';               /* '?' is never valid, so it cannot clash */
            if (asprintf(&p, "%s%s%s", path, *path ? "/" : "", name) < 0)
                p = need(NULL);
            fputs(k->n++ ? "," : "", k->f);
            fputs("{\"path\":", k->f);
            js_card(k->f, p, strlen(p));
            fprintf(k->f, ",\"dir\":%s,\"size\":%u,\"mode\":%u,\"created\":%lld,"
                    "\"modified\":%lld,\"protected\":%s}", l.v[i].is_dir ? "true" : "false",
                    l.v[i].is_dir ? 0 : e->length, e->mode, (long long)ps2fs_time(e->created),
                    (long long)ps2fs_time(e->modified), e->mode & 8 ? "true" : "false");
            if (l.v[i].is_dir) {
                k->depth++;
                ls_dir(k, &l.v[i], p);
                k->depth--;
            }
            free(p);
        }
        free(l.v);
    }
    if ((bad || k->n >= MAX_NODES) && k->nbad < MAX_ERRORS) {
        fputs(k->nbad++ ? "," : "", k->bad);
        js_card(k->bad, path, strlen(path));
    }
}

static void cmd_ls(char **a)
{
    mc_backend_t *b = open_card(a[0], 0);
    ps2fs_node_t r;
    char *s = NULL;
    size_t n = 0;

    if (opt.info) {                 /* one login and one look for what a window shows of a card */
        fputs(",\"info\":{\"ev\":\"info\"", J);
        int fs = info_into(b, a[0]);
        fputc('}', J);
        if (!fs) {                  /* a plain `ls` says why */
            fputs(",\"entries\":null,\"damaged\":null", J);
            close_card(b);
            return;
        }
    }
    FILE *bad = need(open_memstream(&s, &n));
    mount_ro(b);
    int e = ps2fs_lookup("/", &r);
    if (e)
        die_io(b, e, "reading the root directory");
    ls_t k = { b, J, bad, need(calloc(mc_page_count(b) / 2 + 1, 1)), 0, 0, 0 };
    fputs(",\"entries\":[", J);
    ls_dir(&k, &r, "");
    fclose(bad);
    fprintf(J, "],\"damaged\":[%s]", s);
    free(s);
    free(k.seen);
    close_card(b);
}

/* ---- icons: what a save list shows, in one go ------------------------- */

#define ICON_SYS_MAX  65536u
#define ICON_MAX      (4u << 20)

/* The entry of a folder named so, any case; NULL if none. */
static const ps2fs_node_t *find_in(const list_t *l, const char *name)
{
    for (uint32_t i = 0; i < l->n; i++) {
        char n[33] = {0};
        memcpy(n, l->v[i].de.name, 32);
        if (!l->v[i].is_dir && strcasecmp(n, name) == 0)
            return &l->v[i];
    }
    return NULL;
}

static void icon_out(const char *dir, uint32_t i, const char *ext, const uint8_t *d, size_t n, char *path, size_t pn)
{
    snprintf(path, pn, "%s/%u.%s", dir, i, ext);
    FILE *f = fopen(path, "wb");
    if (!f || fwrite(d, 1, n, f) != n || fclose(f) != 0)
        die("io", "%s: %s", path, strerror(errno));
}

/* One file of a folder, if it is there and not too large; NULL otherwise. */
static uint8_t *icon_read(mc_backend_t *b, const ps2fs_node_t *n, uint32_t max, uint64_t *done, uint64_t *total)
{
    if (!n || n->de.length == 0 || n->de.length > max)
        return NULL;
    uint8_t *buf = need(malloc(n->de.length));
    *total += n->de.length;         /* known only as it goes */
    read_file(b, &n->de, buf, done, *total, "read");
    return buf;
}

/* icon.sys and the icon it names (the one a list shows) of every save folder, or of those
 * listed in --only, written to OUTDIR as N.sys and N.ico: one login and one mount for what
 * would otherwise be two `cat`s per save. A folder without them is listed without files. */
static void cmd_icons(char **a)
{
    const char *dir = a[1];
    struct stat st;
    char *want = NULL;
    size_t wn = 0;

    if (stat(dir, &st) != 0 || !S_ISDIR(st.st_mode))
        die("notfound", "%s is not a folder", dir);
    if (opt.only) {
        FILE *f = fopen(opt.only, "rb");
        if (!f)
            die("notfound", "%s: %s", opt.only, strerror(errno));
        want = need(malloc(1u << 20));
        wn = fread(want, 1, (1u << 20) - 1, f);
        fclose(f);
        want[wn] = 0;
    }
    mc_backend_t *b = open_card(a[0], 0);
    ps2fs_node_t r;
    list_t root, l;
    uint64_t done = 0, total = 0;

    mount_ro(b);
    int e = ps2fs_lookup("/", &r);
    if (e)
        die_io(b, e, "reading the root directory");
    if (list_dir(b, &r, &root))
        die("badfs", "the root folder is damaged");
    fputs(",\"icons\":[", J);
    for (uint32_t i = 0, k = 0; i < root.n; i++) {
        char name[33] = {0};
        memcpy(name, root.v[i].de.name, 32);
        if (!root.v[i].is_dir || !plain(name))
            continue;
        if (want) {                 /* a whole line equal to the name */
            int hit = 0;
            for (char *p = want; p && *p && !hit; p = strchr(p, '\n') ? strchr(p, '\n') + 1 : NULL) {
                size_t n = strcspn(p, "\r\n");
                hit = n == strlen(name) && strncmp(p, name, n) == 0;
            }
            if (!hit)
                continue;
        }
        cancel_point();
        if (list_dir(b, &root.v[i], &l)) {
            free(l.v);
            continue;               /* damaged: `ls` reports it */
        }
        const ps2fs_node_t *sys = find_in(&l, "icon.sys"), *ico = NULL;
        uint8_t *sd = icon_read(b, sys, ICON_SYS_MAX, &done, &total), *id = NULL;
        char icon[65] = {0}, out1[4200] = "", out2[4200] = "";
        if (sd && sys->de.length >= 324) {
            memcpy(icon, sd + 260, 64);
            if (*icon && !strchr(icon, '/') && plain(icon))
                ico = find_in(&l, icon);
            id = icon_read(b, ico, ICON_MAX, &done, &total);
        }
        fputs(k++ ? ",{\"folder\":" : "{\"folder\":", J);
        js_card(J, name, strlen(name));
        if (sd) {
            char n2[33] = {0}, cp[80];
            memcpy(n2, sys->de.name, 32);
            icon_out(dir, i, "sys", sd, sys->de.length, out1, sizeof(out1));
            snprintf(cp, sizeof(cp), "%s/%s", name, n2);
            fputs(",\"sys_path\":", J);
            js_card(J, cp, strlen(cp));
            fputs(",\"sys_file\":", J);
            js(J, out1);
        }
        if (id) {
            char n2[33] = {0}, cp[80];
            memcpy(n2, ico->de.name, 32);
            icon_out(dir, i, "ico", id, ico->de.length, out2, sizeof(out2));
            snprintf(cp, sizeof(cp), "%s/%s", name, n2);
            fputs(",\"icon_path\":", J);
            js_card(J, cp, strlen(cp));
            fputs(",\"icon_file\":", J);
            js(J, out2);
        }
        fputc('}', J);
        free(sd);
        free(id);
        free(l.v);
    }
    fputc(']', J);
    free(root.v);
    free(want);
    close_card(b);
}

static void cmd_cat(char **a)
{
    const char *path = card_arg(a[1]);
    ps2fs_node_t n;
    uint64_t done = 0;
    mc_backend_t *b = open_card(a[0], 0);

    mount_ro(b);
    int r = ps2fs_lookup(path, &n);
    if (r)
        die_io(b, r, a[1]);
    if (n.is_dir)
        die("unsupported", "%s is a folder", a[1]);
    if (n.de.length > (uint64_t)mc_page_count(b) * MC_PAGE_SIZE)
        die("badfs", "the file is larger than the card");
    uint8_t *buf = need(malloc(n.de.length + 1ul));
    read_file(b, &n.de, buf, &done, n.de.length, "read");
    close_card(b);
    out_open(a[2]);
    out_write(buf, n.de.length);
    cancel_point();
    out_commit();
    free(buf);
    fputs(",\"path\":", J);
    js(J, a[2]);
    fprintf(J, ",\"bytes\":%u", n.de.length);
}

static void cmd_export(char **a)
{
    const char *dir = folder_arg(a[1]);
    save_t s;
    mc_backend_t *b = open_card(a[0], 0);

    mount_ro(b);
    load_save(b, dir, &s, "read");
    close_card(b);
    write_psu(&s, a[2]);
    fputs(",\"path\":", J);
    js(J, a[2]);
    fprintf(J, ",\"files\":%u,\"bytes\":%llu", s.n, (unsigned long long)s.bytes);
    save_free(&s);
}

static void stored(const save_t *s, const char *name, int replaced)
{
    fputs(",\"name\":", J);
    js_card(J, name, 32);
    fprintf(J, ",\"files\":%u,\"bytes\":%llu,\"replaced\":%s,\"verified\":%s", s->n,
            (unsigned long long)s->bytes, replaced ? "true" : "false", CHECKED);
}

static void cmd_import(char **a)
{
    save_t s;
    int replaced;

    hw_write_options(a[0], 0);
    parse_psu(a[1], &s);
    const char *name = opt.as ? card_arg(opt.as) : s.name;
    valid_new_name(name, "the folder name", opt.as ? PS2FS_NAME_MAX : 32);
    mc_backend_t *b = open_card(a[0], 1);
    store_save(b, &s, name, opt.overwrite, &replaced);
    close_card(b);
    stored(&s, name, replaced);
    save_free(&s);
}

static void cmd_copy(char **a)
{
    save_t s;
    int replaced;
    const char *dir = folder_arg(a[1]), *name = opt.as ? card_arg(opt.as) : dir;

    if (is_hw(a[0]) && is_hw(a[2]) && !other_adaptor(a[0], a[2]))
        die("unsupported", "the same adaptor cannot be both; copy through an image, or name two adaptors as hw@PORT");
    hw_write_options(a[2], 0);
    valid_new_name(name, "the folder name", opt.as ? PS2FS_NAME_MAX : 32);
    mc_backend_t *b = open_card(a[0], 0);
    mount_ro(b);
    load_save(b, dir, &s, "read");
    close_card(b);                          /* the core holds one card at a time */
    b = open_card(a[2], 1);
    store_save(b, &s, name, opt.overwrite, &replaced);
    close_card(b);
    stored(&s, name, replaced);
    save_free(&s);
}

static void cmd_rm(char **a)
{
    const char *dir = folder_arg(a[1]);
    ps2fs_node_t n;
    char path[40];

    if (strlen(dir) > 32)
        die("notfound", "%s: not found", a[1]);
    snprintf(path, sizeof(path), "/%s", dir);
    hw_write_options(a[0], 0);
    mc_backend_t *b = open_card(a[0], 1);
    confirm(b);
    mount_ro(b);
    int r = ps2fs_lookup(path, &n);
    if (r)
        die_io(b, r, a[1]);
    unmount_keep(b);
    arm(b);
    mount_rw(b);
    progress("write", 0, 1);
    if ((r = ps2fs_remove_tree(path)))
        die_io(b, r, "deleting");
    progress("write", 1, 1);
    close_card(b);
    fputs(",\"name\":", J);
    js_card(J, dir, strlen(dir));
}

static int want_ecc(int dflt)
{
    if (!opt.format)
        return dflt;
    if (strcmp(opt.format, "ps2") && strcmp(opt.format, "raw"))
        die("usage", "--format must be ps2 or raw");
    return opt.format[0] == 'p';
}

static void dump_result(const char *path, const dump_t *d, int ecc, int verified)
{
    fputs(",\"path\":", J);
    js(J, path);
    fprintf(J, ",\"format\":\"%s\",\"bytes\":%llu,\"ecc_corrected\":%u,\"ecc_bad\":%u,"
            "\"verified\":%s,\"verified_by\":\"%s\",\"sha256\":", ecc ? "ps2" : "raw", (unsigned long long)d->bytes,
            d->fixed, d->bad, verified ? "true" : "false", !verified ? "" : opt.verify_card ? "card" : "file");
    jhex(J, d->sha);
}

static void cmd_backup(char **a)
{
    dump_t d;
    int ecc = want_ecc(1);
    mc_backend_t *b = open_card(a[0], 0);

    dump(b, a[1], ecc, !opt.no_verify, 0, NULL, "backup", "verify", &d);
    close_card(b);
    dump_result(a[1], &d, ecc, !opt.no_verify);
}

static void cmd_convert(char **a)
{
    dump_t d;

    if (is_hw(a[0]))
        die("usage", "convert works on images; use backup for a card");
    if (!opt.format)
        die("usage", "convert needs --format");
    int ecc = want_ecc(1);
    mc_backend_t *b = open_card(a[0], 0);
    dump(b, a[1], ecc, 1, 0, NULL, "convert", "verify", &d);
    close_card(b);
    dump_result(a[1], &d, ecc, 1);
}

static void cmd_restore(char **a)
{
    card_t img;
    uint32_t written, t;
    int settled;

    if (is_hw(a[0]))
        die("usage", "restore takes an image as its source");
    hw_write_options(a[1], 1);
    mc_backend_t *b = open_card(a[0], 0);
    card_load(b, &img, "read");
    close_card(b);
    if (img.st[0] == PG_BAD)
        die("ecc", "the image is damaged (uncorrectable ECC error in page 0)");
    if (!img.has_sb)
        die("badfs", "the image holds no PS2 filesystem");
    if (card_replay(&img, &t) == J_BROKEN || !img.has_sb)
        die("badfs", "the image has an unusable journal");
    for (uint32_t p = 0; p < img.pages; p++)
        if (img.st[p] == PG_BAD && !is_backup_block(&img, p / MC_PAGES_PER_BLOCK))
            die("ecc", "the image is damaged (uncorrectable ECC error in page %u)", p);
    b = open_card(a[1], 1);
    restore(&img, b, &written, &settled);
    close_card(b);
    fprintf(J, ",\"blocks_written\":%u,\"verified\":%s,\"journal_completed\":%s,"
            "\"pre_backup\":", written, CHECKED, settled ? "true" : "false");
    if (opt.pre_backup)
        js(J, opt.pre_backup);
    else
        fputs("null", J);
    card_free(&img);
}

static void cmd_format(char **a)
{
    int settled;

    hw_write_options(a[0], 1);
    mc_backend_t *b = open_card(a[0], 1);
    if (opt.rebuild) {
        rebuild(b);
        settled = 0;
    } else {
        quick_format(b, &settled);
    }
    close_card(b);
    fprintf(J, ",\"verified\":%s,\"journal_completed\":%s,\"pre_backup\":",
            CHECKED, settled ? "true" : "false");
    if (opt.pre_backup)
        js(J, opt.pre_backup);
    else
        fputs("null", J);
}

/* Both sides as a console would see them: interrupted writes completed, and
 * without the two journal blocks, whose leftovers mean nothing. */
static void cmd_verify(char **a)
{
    card_t c[2];
    uint8_t h[2][32];
    uint32_t t;
    int n = 0;

    if (is_hw(a[0]) && is_hw(a[1]) && !other_adaptor(a[0], a[1]))
        die("unsupported", "the same adaptor cannot be both; compare with an image, or name two adaptors as hw@PORT");
    for (int i = 0; i < 2; i++) {
        mc_backend_t *b = open_card(a[i], 0);
        card_load(b, &c[i], i ? "read-b" : "read-a");
        close_card(b);
        if (c[i].has_sb && card_replay(&c[i], &t) == J_BROKEN)
            die("badfs", "%s has an unusable journal", a[i]);
        for (uint32_t p = 0; p < c[i].pages; p++)
            if (c[i].st[p] == PG_BAD && !is_backup_block(&c[i], p / MC_PAGES_PER_BLOCK))
                die("ecc", "page %u of %s is damaged (uncorrectable ECC error)", p, a[i]);
    }
    if (c[0].pages != c[1].pages)
        die("mismatch", "the cards have different sizes");
    for (int i = 0; i < 2; i++) {
        sha256_t s;
        sha256_init(&s);
        for (uint32_t bl = 0; bl < c[i].blocks; bl++)
            if (!is_backup_block(&c[i], bl))
                sha256_update(&s, blk(&c[i], bl), MC_BLOCK_SIZE);
        sha256_final(&s, h[i]);
    }
    char *s = NULL;
    size_t k = 0;
    FILE *f = need(open_memstream(&s, &k));
    for (uint32_t bl = 0; bl < c[0].blocks; bl++) {
        int x = is_backup_block(&c[0], bl), y = is_backup_block(&c[1], bl);
        if (x != y || (!x && memcmp(blk(&c[0], bl), blk(&c[1], bl), MC_BLOCK_SIZE)))
            fprintf(f, "%s%u", n++ ? "," : "", bl);
    }
    fclose(f);
    fprintf(J, ",\"equal\":%s,\"blocks_differ\":[%s],\"sha256_a\":", n ? "false" : "true", s);
    jhex(J, h[0]);
    fputs(",\"sha256_b\":", J);
    jhex(J, h[1]);
    free(s);
    card_free(&c[0]);
    card_free(&c[1]);
}

/* Without a superblock the filesystem cannot be checked, but the damage can be located. */
static void check_damaged(card_t *c)
{
    uint32_t n = 1, ranges = 0, shown = 0, sys = 0;

    fputs(",\"errors\":[\"the superblock is damaged: the filesystem cannot be opened\"", J);
    for (uint32_t p = 0, q; p < c->pages; p = q + 1) {
        for (q = p; q < c->pages && c->st[q] == PG_BAD; q++)
            sys += q < 82;          /* up to the end of the FAT on an 8 MB card */
        if (q == p)
            continue;
        ranges++;
        if (shown++ < 20)
            fprintf(J, ",\"pages %u to %u: uncorrectable ECC errors\"", p, q - 1);
    }
    n += ranges;
    if (sys == c->bad)
        fputs(",\"only the system area is affected: files may be recoverable, so do not format yet\"", J);
    fprintf(J, "],\"error_count\":%u,\"ecc_corrected\":%u,\"ecc_bad\":%u,\"lost_clusters\":0,"
            "\"files\":0,\"journal\":\"broken\"", n, c->fixed, c->bad);
    card_free(c);
}

static void cmd_check(char **a)
{
    static const char *const js_name[] = { "clean", "pending", "pending", "broken" };
    card_t c;
    check_t k;
    uint32_t t;
    mc_backend_t *b = open_card(a[0], 0);
    mc_desc_t d = G(b)->d;

    card_load(b, &c, "scan");
    close_card(b);
    if (!c.has_sb && c.bad) {
        check_damaged(&c);
        return;
    }
    if (!c.has_sb)
        die("badfs", "there is no PS2 filesystem here");
    uint32_t fixed = c.fixed, bad = c.bad;
    /* Where a PS2 would see the card differently, though nothing is damaged by our reading. */
    const char *warn[3];
    int nw = 0;
    if (c.sb_journal)
        warn[nw++] = "page 0 was lost while block 0 was being written; it is taken from the journal, "
                     "but a PS2 would take the card for unformatted until the write is finished here";
    if (c.sb.clusters_per_card * 2 != c.pages)
        warn[nw++] = "the superblock gives a different size than the card; a PS2 uses the superblock's";
    if (d.hw && d.erase_pages && c.sb.pages_per_block != d.erase_pages)
        warn[nw++] = "the superblock gives a different erase block size than the card; a PS2 mixes the two";
    int j = card_replay(&c, &t);
    if (!c.has_sb)
        die("badfs", "the superblock is damaged");
    ck_run(&k, &c);
    if (j == J_BROKEN)
        ck_err(&k, "the journal is inconsistent");
    for (uint32_t p = 0; p < c.pages; p++) {
        /* Damage in the journal blocks is what an interrupted write leaves there: nothing
         * refers to it, and the next write erases it. A finished copy that is damaged is
         * reported as an inconsistent journal. */
        if (c.st[p] == PG_BAD && is_backup_block(&c, p / MC_PAGES_PER_BLOCK))
            continue;
        if (c.st[p] == PG_BAD)
            ck_err(&k, "page %u: uncorrectable ECC error", p);
        else if (c.st[p] == PG_PLAIN && !is_backup_block(&c, p / MC_PAGES_PER_BLOCK))
            ck_err(&k, "page %u: data without ECC", p);
    }
    fputs(",\"errors\":[", J);
    for (uint32_t i = 0; i < k.n; i++) {
        fputs(i ? "," : "", J);
        js_card(J, k.err[i], strlen(k.err[i]));
    }
    fputs("],\"warnings\":[", J);
    for (int i = 0; i < nw; i++) {
        fputs(i ? "," : "", J);
        js_card(J, warn[i], strlen(warn[i]));
    }
    fprintf(J, "],\"error_count\":%u,\"ecc_corrected\":%u,\"ecc_bad\":%u,\"lost_clusters\":%u,"
            "\"files\":%u,\"journal\":\"%s\"", k.total, fixed, bad, k.lost, k.files, js_name[j]);
    ck_free(&k);
    card_free(&c);
}

static void cmd_create(char **a)
{
    static const int sizes[] = { 8, 16, 32, 64, 128 };
    int mb = 0;

    if (!opt.size || !opt.format)
        die("usage", "create needs --size and --format");
    for (int i = 0; i < 5; i++) {
        char s[8];
        snprintf(s, sizeof(s), "%d", sizes[i]);
        if (strcmp(opt.size, s) == 0)
            mb = sizes[i];
    }
    if (!mb)
        die("usage", "--size must be 8, 16, 32, 64 or 128");
    int ecc = want_ecc(1);
    out_open(a[0]);
    if (ftruncate(out.fd, (off_t)mb * 2048 * (ecc ? MC_RAW_PAGE_SIZE : MC_PAGE_SIZE)) != 0)
        die(errno == ENOSPC || errno == EFBIG ? "space" : "io", "%s: %s", a[0], strerror(errno));
    mc_backend_t *b = open_card(a[0], 1);
    arm(b);
    int r = ps2fs_format(b);
    if (r)
        die_io(b, r, "writing the image");
    close_card(b);
    out_commit();
    fputs(",\"path\":", J);
    js(J, a[0]);
    fprintf(J, ",\"size_mb\":%d,\"format\":\"%s\"", mb, ecc ? "ps2" : "raw");
}

/* A file with its content key wrapped for this card. The card is not written. */
static void cmd_sign(char **a)
{
    struct stat st;
    uint8_t key[32];
    uint32_t off = 0;

    if (!is_hw(a[0]))
        die("unsupported", "only a physical card can sign");
    if (!opt.confirm)
        die("confirm", "this needs --confirm-id");
    int fd = open(a[1], O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0 || fstat(fd, &st))
        die(errno == ENOENT ? "notfound" : "io", "%s: %s", a[1], strerror(errno));
    if (!S_ISREG(st.st_mode) || st.st_size < 128 || st.st_size > 4 << 20)
        die("unsupported", "%s is not a signed program", a[1]);
    uint8_t *f = need(malloc((size_t)st.st_size));
    if (read(fd, f, (size_t)st.st_size) != st.st_size)
        die("io", "%s could not be read", a[1]);
    close(fd);
    mc_backend_t *b = open_card(a[0], 0);
    confirm(b);
    if (G(b)->d.readonly)
        refuse_readonly(b);
    if (strcmp(G(b)->d.maker, "third-party") == 0)  /* FreeMcBoot is only installed on Sony cards */
        die("readonly", "only a card that answers like a Sony card can sign");
    if (strcmp(G(b)->d.mmce, "bridge") == 0)
        die("unsupported", "signing through an emulator plugged in as the adaptor has not been tried; "
                           "put it in a Sony adaptor to sign");
    int r = ps3mca_bind(G(b)->in, f, &off, key);
    if (r == -EINVAL)
        die("unsupported", "%s is not a signed program", a[1]);
    if (r == -ENODEV)
        die("removed", "the card was removed or stopped answering");
    if (r == -EACCES)
        die("auth", "the card does not accept the retail keys needed for signing");
    if (r == -EILSEQ)
        die("mismatch", "the card's signature did not verify");
    if (r)
        die("io", "the card did not answer correctly");
    confirm(b);
    close_card(b);
    memcpy(f + off, key, 32);
    out_open(a[2]);
    out_write(f, (size_t)st.st_size);
    cancel_point();
    out_commit();
    fputs(",\"path\":", J);
    js(J, a[2]);
    fprintf(J, ",\"bytes\":%lld,\"verified\":true", (long long)st.st_size);
    free(f);
}

/* Events name the adaptor by its port; one without a port means there is no adaptor at all. */
static void w_port(const char *port)
{
    if (port)
        printf(",\"port\":\"%s\"", port);       /* digits, '-' and '.' only */
}

static void w_adaptor(const char *port, int on)
{
    printf("{\"ev\":\"adaptor\",\"present\":%s", on ? "true" : "false");
    if (on == PS3MCA_ADAPTOR_BUSY)
        fputs(",\"busy\":true", stdout);
    w_port(port);
    puts("}");
    fflush(stdout);
}

/* The whole list: an adaptor missing from it is gone, also one unplugged while nothing watched. */
static const char *const kind_names[] = { "unknown", "sony", "emulator" };

static void w_plugged(char (*ports)[PS3MCA_PORT_LEN], const int *kinds, int n)
{
    fputs("{\"ev\":\"adaptors\",\"ports\":[", stdout);
    for (int i = 0; i < n; i++)
        printf("%s\"%s\"", i ? "," : "", ports[i]);
    fputs("],\"kinds\":[", stdout);
    for (int i = 0; i < n; i++)
        printf("%s\"%s\"", i ? "," : "", kind_names[kinds[i] >= 0 && kinds[i] <= 2 ? kinds[i] : 0]);
    puts("]}");
    fflush(stdout);
}

static void w_card(const char *port, int on, int type)
{
    printf("{\"ev\":\"card\",\"present\":%s,\"type\":%d", on ? "true" : "false", type);
    w_port(port);
    puts("}");
    fflush(stdout);
}

/* Never outlive whoever asked: an orphan would hold the adaptor for good. */
#ifndef _WIN32
static pid_t watch_parent;
#endif

static int watch_stop(void)
{
#ifdef _WIN32
    return want_stop() || fflush(stdout) != 0;      /* Studio asks over stdin; a closed pipe fails writes */
#else
    struct pollfd p = { .fd = STDOUT_FILENO };
    return want_stop() || getppid() != watch_parent ||
           (poll(&p, 1, 0) > 0 && (p.revents & (POLLERR | POLLNVAL)));
#endif
}

static void cmd_watch(char **a)
{
    (void)a;
    cancellable = 0;                /* a signal is the normal way to end */
#ifndef _WIN32
    watch_parent = getppid();
#endif
    if (opt.skip && strspn(opt.skip, "0123456789-.,") != strlen(opt.skip))
        die("usage", "--skip takes ports as `adaptors` lists them, separated by commas");
    ps3mca_watch_skip = opt.skip;
    int r = ps3mca_watch(watch_stop, w_adaptor, w_card, w_plugged);
    if (r == -EBUSY)
        die("busy", "the adaptor is in use by another program");
    if (r)
        die("io", "the adaptor could not be watched");
}

/* The adaptors plugged in, by port. Opens none of them. */
static void cmd_adaptors(char **a)
{
    char ports[PS3MCA_MAX_ADAPTORS][PS3MCA_PORT_LEN];
    int kinds[PS3MCA_MAX_ADAPTORS];
    int n = ps3mca_list(ports, kinds, PS3MCA_MAX_ADAPTORS);

    (void)a;
    if (n < 0)
        die("io", "the USB devices could not be listed");
    fputs(",\"adaptors\":[", J);
    for (int i = 0; i < n; i++)
        fprintf(J, "%s{\"port\":\"%s\",\"name\":\"" HW_SRC "@%s\",\"kind\":\"%s\"}", i ? "," : "", ports[i], ports[i],
                kind_names[kinds[i] >= 0 && kinds[i] <= 2 ? kinds[i] : 0]);
    fputc(']', J);
}

#include "tool_ps1.inc"
#include "tool_sd.inc"

static const struct { const char *name; int args; void (*fn)(char **); const char *help; } cmds[] = {
    { "version", 0, cmd_version, "" },
    { "info",    1, cmd_info,    "SRC" },
    { "ls",      1, cmd_ls,      "SRC [--info]" },
    { "cat",     3, cmd_cat,     "SRC PATH OUT" },
    { "export",  3, cmd_export,  "SRC DIR OUT.psu" },
    { "import",  2, cmd_import,  "DST IN.psu [--as NAME] [--overwrite] [--fast]" },
    { "copy",    3, cmd_copy,    "SRC DIR DST [--as NAME] [--overwrite]" },
    { "rm",      2, cmd_rm,      "DST DIR" },
    { "backup",  2, cmd_backup,  "SRC OUT [--format ps2|raw] [--no-verify]" },
    { "restore", 2, cmd_restore, "IMG DST [--pre-backup FILE] [--whole]" },
    { "verify",  2, cmd_verify,  "A B" },
    { "check",   1, cmd_check,   "SRC" },
    { "convert", 2, cmd_convert, "IN OUT --format ps2|raw" },
    { "create",  1, cmd_create,  "OUT --size MB --format ps2|raw" },
    { "format",  1, cmd_format,  "DST [--pre-backup FILE | --no-pre-backup] [--rebuild]" },
    { "undelete", 2, cmd_undelete, "DST NAME [--pre-backup FILE]" },
    { "sign",    3, cmd_sign,    "hw IN OUT --confirm-id ID" },
    { "put",     3, cmd_put,     "DST DIR/NAME IN [--overwrite] [--expect-sha SHA|none]" },
    { "speed",   1, cmd_speed,   "hw [--write --confirm-id ID]" },
    { "watch",   0, cmd_watch,   "[--skip PORT,...]" },
    { "adaptors", 0, cmd_adaptors, "" },
    { "icons",   2, cmd_icons,   "SRC OUTDIR [--only FILE]" },
    { "sd-info", 1, cmd_sd_info, "SRC (hw: a microSD adapter in the adaptor, or a disk image)" },
    { "sd-ls",   2, cmd_sd_ls,   "SRC PATH" },
    { "sd-get",  3, cmd_sd_get,  "SRC PATH OUT" },
    { "sd-put",  3, cmd_sd_put,  "SRC PATH IN --confirm-id ID [--overwrite]" },
    { "sd-mkdir", 2, cmd_sd_mkdir, "SRC PATH --confirm-id ID" },
    { "sd-rm",   2, cmd_sd_rm,   "SRC PATH --confirm-id ID (a file, or an empty folder)" },
};
#define NCMDS (sizeof(cmds) / sizeof(cmds[0]))

int main(int argc, char **argv)
{
    static const struct { const char *name; const char **val; int *flag; } opts[] = {
        { "--keys", &opt.keys, NULL },           { "--as", &opt.as, NULL },
        { "--format", &opt.format, NULL },       { "--size", &opt.size, NULL },
        { "--confirm-id", &opt.confirm, NULL },  { "--pre-backup", &opt.pre_backup, NULL },
        { "--overwrite", NULL, &opt.overwrite }, { "--no-verify", NULL, &opt.no_verify },
        { "--rebuild", NULL, &opt.rebuild },
        { "--no-pre-backup", NULL, &opt.no_pre },
        { "--fast", NULL, &opt.fast },          { "--write", NULL, &opt.write },
        { "--no-readback", NULL, &opt.no_readback }, { "--expect-sha", &opt.expect, NULL }, { "--whole", NULL, &opt.whole }, { "--verify-card", NULL, &opt.verify_card },
        { "--skip", &opt.skip, NULL },          { "--only", &opt.only, NULL },
        { "--info", NULL, &opt.info },
    };
    char *args[8];
    int n = 0, plain_only = 0;
    size_t c;

#ifdef _WIN32
    compat_on_cancel(on_signal);    /* Ctrl+C, or "q" on stdin from Studio; no signals on Windows */
#else
    struct sigaction sa = { .sa_handler = on_signal, .sa_flags = SA_RESTART };
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);       /* losing the reader must not stop a write */
    signal(SIGXFSZ, SIG_IGN);
#endif
    ps3mca_cancel = cancelled;      /* also while a card is still being opened */

    for (int i = 1; i < argc; i++) {
        size_t k = sizeof(opts) / sizeof(opts[0]);
        if (!plain_only && strcmp(argv[i], "--") == 0) {
            plain_only = 1;
            continue;
        }
        if (!plain_only && argv[i][0] == '-') {
            for (k = 0; k < sizeof(opts) / sizeof(opts[0]); k++)
                if (strcmp(argv[i], opts[k].name) == 0)
                    break;
            if (k == sizeof(opts) / sizeof(opts[0]))
                die("usage", "unknown option %s", argv[i]);
            if (opts[k].flag)
                *opts[k].flag = 1;
            else if (i + 1 < argc)
                *opts[k].val = argv[++i];
            else
                die("usage", "%s needs a value", argv[i]);
        } else if (n < 8) {
            args[n++] = argv[i];
        } else {
            die("usage", "too many arguments");
        }
    }
    for (c = 0; n && c < NCMDS; c++)
        if (strcmp(args[0], cmds[c].name) == 0)
            break;
    if (!n || c == NCMDS) {
        for (c = 0; c < NCMDS; c++)
            fprintf(stderr, "ps3mca-cli %s %s\n", cmds[c].name, cmds[c].help);
        die("usage", n ? "unknown command %s" : "no command given%s", n ? args[0] : "");
    }
    if (n - 1 != cmds[c].args)
        die("usage", "usage: ps3mca-cli %s %s", cmds[c].name, cmds[c].help);
    opt.formatting = strcmp(cmds[c].name, "format") == 0;
    if (opt.no_pre && (!opt.formatting || opt.pre_backup))
        die("usage", "--no-pre-backup is only for format, and not together with --pre-backup");
    if (opt.whole && strcmp(cmds[c].name, "restore") != 0)
        die("usage", "--whole is only for restore");
    if (opt.expect && strcmp(cmds[c].name, "put") != 0)
        die("usage", "--expect-sha is only for put");
    if (opt.write && strcmp(cmds[c].name, "speed") != 0)
        die("usage", "--write is only for speed");
    if (opt.info && strcmp(cmds[c].name, "ls") != 0)
        die("usage", "--info is only for ls");
    if (opt.only && strcmp(cmds[c].name, "icons") != 0)
        die("usage", "--only is only for icons");
    if (opt.skip && strcmp(cmds[c].name, "watch") != 0)
        die("usage", "--skip is only for watch");
    if (opt.fast && strcmp(cmds[c].name, "import") != 0)
        die("usage", "--fast is only for import");
    ps3mca_readback = !opt.no_readback;
    J = need(open_memstream(&jbuf, &jlen));
    fputs("{\"ev\":\"result\"", J);
    void (*ps1)(char **) = p1_dispatch(args[0], args + 1);
    (ps1 ? ps1 : cmds[c].fn)(args + 1);
    if (*last_id)
        fprintf(J, ",\"card_id\":\"%s\"", last_id);
    if (fclose(J) != 0)
        die("io", "out of memory");
    finish(jbuf, jlen);
    free(jbuf);
    return 0;
}
