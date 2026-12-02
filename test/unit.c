/* unit.c - ECC, timestamps, and journal replay. usage: unit SCRATCH_IMAGE */
#include "../src/ps2fs_core.h"
#include "../src/ecc.h"
#include <stdio.h>
#include <string.h>
static int pulled;
static int is_pulled(void *c) { (void)c; return pulled; }
#define T(x) do { if (!(x)) { printf("FAILED line %d: %s\n", __LINE__, #x); return 1; } } while (0)
int main(int c, char **v) { (void)c;
    uint8_t d[512] = {0}, o[512], s[16];
    ecc_compute(d, s); T(s[0] == 0x77 && s[1] == 0x7f && s[2] == 0x7f);
    for (int i = 0; i < 512; i++) d[i] = (uint8_t)(i * 37 + i / 7);
    memcpy(o, d, 512); ecc_compute(d, s);
    for (int b = 0; b < 4096; b++) { d[b/8] ^= 1 << b%8; T(ecc_check(d, s) == 1 && !memcmp(d, o, 512)); }
    for (int b = 0; b < 1000; b++) { d[3] ^= 1; d[(b % 100) + 4] ^= 2; T(ecc_check(d, s) == -1); memcpy(d, o, 512); }
    uint8_t t[8] = { 0, 49, 57, 13, 19, 10, 0xe7, 7 };  /* 2023-10-19 13:57:49 JST */
    T(ps2fs_time(t) == 1697691469);
    FILE *f = fopen(v[1], "wb"); T(f); fseek(f, (8 << 20) - 1, SEEK_SET); fputc(0, f); fclose(f);
    mc_backend_t *b = file_backend_open(v[1], 1, 0); T(b && !ps2fs_format(b));
    uint8_t bl[8192], mk[8192], p[512];
    memset(bl, 0x5a, sizeof bl); memset(mk, 0xff, sizeof mk); memset(mk, 0, 1024);
    uint32_t x = 500 | 0x80000000u; memcpy(mk, &x, 4); memcpy(mk + 512, &x, 4);
    T(!b->write_block(b->ctx, 1023, bl, 0, 0) && !b->write_block(b->ctx, 1022, mk, 0, 0));
    T(!ps2fs_mount(b, 0)); ps2fs_unmount(); mc_read_page(b, 8000, p); T(p[0] != 0x5a);   /* ro: untouched */
    T(!ps2fs_mount(b, 1)); ps2fs_unmount(); mc_read_page(b, 8000, p); T(p[0] == 0x5a);   /* replayed */
    mc_read_page(b, 1022 * 16, p); T(p[0] == 0xff);                                      /* cleared */
    x = 600 | 0x80000000u; memset(mk, 0xff, sizeof mk); memset(mk, 0, 512); memcpy(mk, &x, 4);
    T(!b->write_block(b->ctx, 1022, mk, 0, 0) && !ps2fs_mount(b, 1)); ps2fs_unmount();
    mc_read_page(b, 9600, p); T(p[0] != 0x5a); mc_read_page(b, 1022 * 16, p); T(p[0] == 0xff); /* discarded */
    ps2fs_node_t n; char q[8];                                                  /* card pulled while mounted */
    b->gone = is_pulled;
    T(!ps2fs_format(b) && !ps2fs_mount(b, 1) && !ps2fs_create("/a", 0) && !ps2fs_lookup("/a", &n));
    T(ps2fs_write(&n, "saved", 5, 0) == 5 && ps2fs_unsaved() && !ps2fs_sync() && !ps2fs_unsaved());
    pulled = 1;
    T(ps2fs_lookup("/a", &n) == -19 && ps2fs_lookup("/", &n) == -19 && ps2fs_create("/b", 0) == -19);
    T(ps2fs_sync() == 0);                                                       /* nothing pending: not a loss */
    pulled = 0; T(!ps2fs_lookup("/a", &n) && ps2fs_write(&n, "LOST!", 5, 0) == 5);
    pulled = 1; T(ps2fs_sync() == -5); pulled = 0; T(ps2fs_sync() == -5 && ps2fs_unsaved()); /* stays refused */
    ps2fs_unmount(); T(!ps2fs_mount(b, 0) && !ps2fs_lookup("/a", &n) && ps2fs_read(&n, q, 5, 0) == 5 && !memcmp(q, "saved", 5));
    ps2fs_unmount();
    mc_close(b); printf("unit ok\n"); return 0; }
