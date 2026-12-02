/* stress.c - drive the core against a RAM card and a model, with power cuts.
 *   stress IMAGE SEED OPS [CUT]   CUT = fail every write from the CUT-th on.
 * Leaves the resulting card in IMAGE (512-byte pages) for fsck.py. */
#include "../src/ps2fs_core.h"
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#define SZ (8u << 20)
static uint8_t *card; static long writes, cut = -1;
static int rd(void *c, uint32_t p, uint8_t *b) { (void)c; if (p >= SZ/512) return -EINVAL; memcpy(b, card + p*512u, 512); return 0; }
static int wr(void *c, uint32_t bl, const uint8_t *d, uint32_t a, uint32_t b) { (void)c; (void)a; (void)b;
    if (cut >= 0 && writes >= cut) return -EIO;
    writes++; memcpy(card + bl*8192u, d, 8192); return 0; }
static uint32_t pc(void *c) { (void)c; return SZ/512; }
static int rec(void *c, uint32_t a, uint32_t b) { (void)c; (void)a; (void)b; return 0; }
static int sy(void *c) { (void)c; return 0; }
#define NF 24
static struct { char path[64]; uint8_t *d; size_t len; int on; } f[NF];
#define FAIL(...) do { fprintf(stderr, __VA_ARGS__); exit(2); } while (0)
static void check(int i) { ps2fs_node_t n; int r = ps2fs_lookup(f[i].path, &n);
    if (!f[i].on) { if (r != -ENOENT) FAIL("ghost %s %d\n", f[i].path, r); return; }
    if (r || n.de.length != f[i].len) FAIL("bad %s r=%d len=%u want %zu\n", f[i].path, r, n.de.length, f[i].len);
    char *b = malloc(f[i].len + 1); int g = ps2fs_read(&n, b, f[i].len + 1, 0);
    if (g != (int)f[i].len || memcmp(b, f[i].d, f[i].len)) FAIL("content %s\n", f[i].path);
    free(b); }
int main(int c, char **v) {
    mc_backend_t B = { .read_page = rd, .write_block = wr, .recover = rec, .sync = sy, .get_page_count = pc };
    card = malloc(SZ); srand(atoi(v[2])); long ops = atol(v[3]); int full = 0, r = 0;
    if (ps2fs_format(&B) || ps2fs_mount(&B, 1)) FAIL("mount\n");
    for (int i = 0; i < 4; i++) { char p[16]; sprintf(p, "/D%d", i); if (ps2fs_create(p, 1)) FAIL("mkdir\n"); }
    for (int i = 0; i < NF; i++) { sprintf(f[i].path, "/D%d/f%d", i % 4, i); f[i].d = calloc(1, 4u << 20); }
    writes = 0; if (c > 4) cut = atol(v[4]);
    for (long k = 0; k < ops; k++) {
        int i = rand() % NF, o = rand() % 10; ps2fs_node_t n;
        if (!f[i].on) { r = ps2fs_create(f[i].path, 0); if (r == 0) { f[i].on = 1; f[i].len = 0; } }
        else if (o < 5) { size_t off = rand() % (f[i].len + 3000), len = 1 + rand() % ((rand() % 8) ? 9000 : 120000);
            char *b = malloc(len); for (size_t j = 0; j < len; j++) b[j] = (char)rand();
            if (ps2fs_lookup(f[i].path, &n)) FAIL("lookup\n");
            r = off + len > 3u << 20 ? 0 : ps2fs_write(&n, b, len, off);
            if (r > 0) { if (off > f[i].len) memset(f[i].d + f[i].len, 0, off - f[i].len);
                memcpy(f[i].d + off, b, len); if (off + len > f[i].len) f[i].len = off + len; }
            free(b); }
        else if (o < 7) { size_t len = rand() % (f[i].len + (rand() % 3 ? 1 : 5000)); if (ps2fs_lookup(f[i].path, &n)) FAIL("lookup\n");
            r = ps2fs_truncate(&n, len); if (!r) { if (len > f[i].len) memset(f[i].d + f[i].len, 0, len - f[i].len); f[i].len = len; } }
        else if (o < 8) { r = ps2fs_remove(f[i].path, 0); if (!r) f[i].on = 0; }
        else if (o < 9) { int j = rand() % NF; if (cut >= 0 && (j % 4 != i % 4 || f[j].on)) continue; /* those have a documented window */
            r = ps2fs_rename(f[i].path, f[j].path, 0);
            if (!r && i != j) { uint8_t *t = f[j].d; f[j].d = f[i].d; f[i].d = t; f[j].len = f[i].len; f[j].on = 1; f[i].on = 0; } }
        else r = ps2fs_sync();
        if (r == -ENOSPC) { full++; r = 0; }
        if (r < 0) { if (cut >= 0 && r == -EIO) break; FAIL("op %d failed %d\n", o, r); }
        check(i);
        if (k % 100 == 99) { ps2fs_sync(); ps2fs_unmount(); if (ps2fs_mount(&B, 1)) { if (cut >= 0) break; FAIL("remount\n"); }
            if (cut >= 0 && writes >= cut) break;
            for (int j = 0; j < NF; j++) check(j); }
    }
    r = ps2fs_sync(); if (r && cut < 0) FAIL("final sync\n");
    ps2fs_unmount();
    FILE *o = fopen(v[1], "wb"); fwrite(card, 1, SZ, o); fclose(o);
    for (int i = 0; i < NF; i++) free(f[i].d);
    free(card); printf("writes=%ld enospc=%d\n", writes, full); return 0; }
