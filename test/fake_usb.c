/* fake_usb.c - replaces libusb and the MagicGate code with a simulated adaptor
 * and NAND card, so that ps3mca_backend.c and tool.c run unmodified without any
 * hardware. Linked INSTEAD of libusb: this binary cannot reach a USB device.
 * The card is the 528-byte-page file $FAKE_CARD, rewritten at exit. Faults:
 *   FAKE_CUT=N       card pulled (power lost) during the N-th erase/program
 *   FAKE_PULL_READ=N card pulled at the N-th page read
 *   FAKE_SIG_OP=N / FAKE_SIG_READ=N   SIGTERM to self at that point
 *   FAKE_BADBLOCK=N  block N never programs     FAKE_ID=x  card identity
 *   FAKE_STATE=none|nocard|ps1|busy|noauth      FAKE_EVENTS=ms:ev,...  (watch)
 *   FAKE_STATE=notready: AA 40 answers 55 AF and card commands get no reply, like a MemCard
 *   PRO2 in adaptor mode with no card ready; mute: AA 40 says PS2, card commands unanswered.
 *   FAKE_STATE=pro2: a PRO2 acting as the adaptor as measured: it starts jammed (AA 40 55 AF, card
 *   commands unanswered); an AA 52 page read answers and clears that; the 8b ping goes unanswered
 *   and jams it again, as do page commands (81 2x but 26/27/28/11); GetSpecs gives megabits. AA 57
 *   writes a page (it overwrites, no erase); FAKE_CUT, FAKE_PULL_READ and FAKE_BADBLOCK apply (FAKE_NOTEAR=1: the cut page is not written at all). Unanswered commands are counted in a fourth FAKE_STATS field.
 *   FAKE_KILL=N      exit at the N-th image block write (file_backend.c is built
 *                    with -Dfwrite=cut_fwrite)      FAKE_TRACE=FILE  pages programmed
 *   FAKE_FLIP=N FAKE_AT=K   byte K of the N-th image block write is stored wrongly
 *   PS1 card: FAKE_STATE=ps1 and a 131072-byte FAKE_CARD. Writes count as operations;
 *   after one the card refuses the next command (busy). FAKE_TORN=1: a cut write is half
 *   done. FAKE_BADSEC=N never takes data. FAKE_SWAP=N: power-cycled at command N, unnoticed.
 *   FAKE_KIND=third|mmce: which keys and slots are accepted (default: a Sony card); third-party
 *   cards answer reads only once logged in. FAKE_SLOT=N slot selected before we start,
 *   FAKE_SLOTOUT=FILE slot left behind, FAKE_PINGS=FILE pings received. FAKE_PPB=32 erase block.
 *   FAKE_STALE=N  N events from before we started; like the real endpoint, polled every 64 ms, one
 *   arrives per poll, to a request that is waiting then (however short its own timeout).
 *   FAKE_STATS=FILE  "erases+programs reads illegal" written at exit
 *   FAKE_SHORT=1     the card refuses reads of more than 128 bytes at a time (55 AF)
 *   FAKE_RLOG=FILE   every page read ("r N"), block erased ("e N") and page programmed ("w N"), in order
 * A second adaptor, on USB port 1-2 (the first is on 1-1), is there if FAKE_CARD2 is set. It reads
 * every variable above with a 2 appended (FAKE_STATE2, FAKE_STATS2, FAKE_EVENTS2, ...) and
 * none without. The MagicGate key set is shared: a login only ever follows its own loadkeys.
 * FAKE_STATE=sd: a microSD in a memory card slot adapter (MC2SIO), FAKE_CARD a disk image: AA 40 says
 * no card, AA 42 of more than one byte is refused (55 AF, no acknowledge), one byte is an SD card in SPI
 * mode, bits reversed. FAKE_SDFLIP=N: a byte of the N-th sector read arrives wrong (bad CRC, once).
 * FAKE_SDMUTE=1: nothing answers. FAKE_SDREADS=FILE: "reads writes" counted. Writes (CMD24) land in FAKE_CARD at exit;
 * FAKE_SDRO=1 the card is write-protected; FAKE_SDBAD=N the N-th write is stored wrongly; FAKE_SDCUT=N power is
 * lost at the N-th write (it does not land, nothing answers after).
 * FAKE_ADAPTOR=emulator: string descriptor 1 is refused, as by a MemCard PRO2 acting as the adaptor
 * (a Sony adaptor answers "Renesas"). */
#include <libusb-1.0/libusb.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include "../src/mecha_emu.h"
#include "../src/config.h"
char *mgkeys;
#define PG 528
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
/* One simulated adaptor with its card. D is the one being talked to; it is only switched with mu held. */
struct fdev { int idx; unsigned char *nand, *used, reply[1100], pagebuf[PG];
    long pages, ops, reads, illegal, unanswered; int jam, rlen, out, removed, off, wpage, rpage, eblk, dirty;
    unsigned char ps1[131072]; FILE *trace, *rlog; long ev_i; int slot, logged, pings, p1flag, p1busy, p1cmds, stale; long poll_at; };
static struct fdev devs[2], *D = &devs[0];
#define nand D->nand
#define used D->used
#define reply D->reply
#define pagebuf D->pagebuf
#define pages D->pages
#define ops D->ops
#define reads D->reads
#define illegal D->illegal
#define unanswered D->unanswered
#define jam D->jam
#define rlen D->rlen
#define out D->out
#define removed D->removed
#define off D->off
#define wpage D->wpage
#define rpage D->rpage
#define eblk D->eblk
#define dirty D->dirty
#define ps1 D->ps1
#define trace D->trace
#define rlog D->rlog
#define ev_i D->ev_i
#define slot D->slot
#define logged D->logged
#define pings D->pings
#define p1flag D->p1flag
#define p1busy D->p1busy
#define p1cmds D->p1cmds
static struct timespec t0;
static const char *env(const char *n) { char b[64]; if (!D->idx) return getenv(n); snprintf(b, sizeof b, "%s2", n); return getenv(b); }
static long num(const char *n) { const char *e = env(n); return e ? atol(e) : -1; }
static int state(const char *s) { const char *e = env("FAKE_STATE"); return e && !strcmp(e, s); }
static unsigned char *sdimg; static long sdsecs, sdreads, sdwrites; static int sddirty, sddead;
static void save(void) { for (int k = 0; k < 2; k++) { D = &devs[k]; const char *p = env("FAKE_CARD"), *s = env("FAKE_STATS"); FILE *f;
    if (nand && dirty && state("ps1") && (f = fopen(p, "wb"))) { fwrite(ps1, 1, sizeof ps1, f); fclose(f); }
    else if (nand && dirty && (f = fopen(p, "wb"))) { fwrite(nand, PG, pages, f); fclose(f); }
    if (sdimg && env("FAKE_SDREADS") && (f = fopen(env("FAKE_SDREADS"), "w"))) { fprintf(f, "%ld %ld\n", sdreads, sdwrites); fclose(f); }
    if (sdimg && sddirty && (f = fopen(env("FAKE_CARD"), "r+b"))) { fwrite(sdimg, 512, sdsecs, f); fclose(f); }
    if (s && (f = fopen(s, "w"))) { fprintf(f, "%ld %ld %ld %ld\n", ops, reads, illegal, unanswered); fclose(f); } } }
static void load1(void) { if (nand || !env("FAKE_CARD")) return;
    FILE *f = fopen(env("FAKE_CARD"), "rb"); if (!f) exit(99);
    fseek(f, 0, SEEK_END); pages = ftell(f) / PG; rewind(f); nand = malloc(pages * PG); used = calloc(pages, 1);
    if (fread(nand, PG, pages, f) != (size_t)pages) exit(99);
    fclose(f);
    for (long p = 0; p < pages; p++) for (int i = 0; i < PG; i++) if (nand[p * PG + i] != 0xff) { used[p] = 1; break; }
    if (state("ps1")) { f = fopen(env("FAKE_CARD"), "rb"); if (fread(ps1, 1, sizeof ps1, f) != sizeof ps1) exit(99); fclose(f); }
    if (env("FAKE_TRACE")) trace = fopen(env("FAKE_TRACE"), "w");
    if (env("FAKE_RLOG")) rlog = fopen(env("FAKE_RLOG"), "w"); }
static unsigned long r32be(const unsigned char *p) { return (unsigned long)p[0] << 24 | p[1] << 16 | p[2] << 8 | p[3]; }
static void sd_load(void) { FILE *f;
    if (sdimg || !state("sd")) { return; }
    if (!(f = fopen(env("FAKE_CARD"), "rb"))) { exit(99); }
    fseek(f, 0, SEEK_END); sdsecs = ftell(f) / 512; rewind(f); sdimg = malloc(sdsecs * 512 + 1);
    if (fread(sdimg, 512, sdsecs, f) != (size_t)sdsecs) { exit(99); }
    fclose(f); }
static unsigned char rev8(unsigned char b) { unsigned char r = 0; for (int i = 0; i < 8; i++) if (b & 1 << i) r |= 0x80 >> i; return r; }
static unsigned char crc7f(const unsigned char *d, int n) { unsigned char c = 0;
    for (int i = 0; i < n; i++) { for (int k = 7; k >= 0; k--) { int bit = ((d[i] >> k) & 1) ^ ((c >> 6) & 1); c = (c << 1) & 0x7f; if (bit) c ^= 9; } }
    return c << 1 | 1; }
static unsigned crc16f(const unsigned char *d, int n) { unsigned c = 0; for (int i = 0; i < n; i++) { c ^= d[i] << 8;
    for (int k = 0; k < 8; k++) c = (c & 0x8000 ? (c << 1) ^ 0x1021 : c << 1) & 0xffff; } return c; }
static unsigned char sdq[700], sdc[6], sdrx[514]; static int sdqn, sdqi, sdcn, sd_idle, sd_ready, sd_app, sd_acmd41, sdrxn = -1;
static unsigned long sdrxat; static int sdlocked_err;
static void sdput(const unsigned char *d, int n) { memcpy(sdq + sdqn, d, n); sdqn += n; }
static void sdblock(const unsigned char *d, int n, int flip) { unsigned char t[3] = { 0xff, 0xff, 0xfe }, c[2]; unsigned k = crc16f(d, n);
    sdput(t, 3); sdput(d, n); if (flip) sdq[sdqn - n + 100] ^= 0x10; c[0] = k >> 8; c[1] = k & 0xff; sdput(c, 2); }
static void sd_command(void) { unsigned char r[8] = { 0xff }, reg[16] = { 0 }; int cmd = sdc[0] & 0x3f; unsigned long arg = r32be(sdc + 1);
    sdqn = sdqi = 0;
    if ((cmd == 0 || cmd == 8) && crc7f(sdc, 5) != sdc[5]) { r[1] = 0x09; sdput(r, 2); return; }      /* CRC error */
    if (cmd == 0) { sd_idle = 1; sd_ready = 0; r[1] = 1; sdput(r, 2); }
    else if (!sd_idle && !sd_ready) { }                                                                  /* not in SPI mode: silent */
    else if (cmd == 8) { r[1] = 1; r[2] = r[3] = 0; r[4] = 1; r[5] = arg & 0xff; sdput(r, 6); }
    else if (cmd == 55) { sd_app = 1; r[1] = sd_ready ? 0 : 1; sdput(r, 2); return; }
    else if (cmd == 41 && sd_app) { if (++sd_acmd41 >= 2) sd_ready = 1, sd_idle = 0; r[1] = sd_ready ? 0 : 1; sdput(r, 2); }
    else if (cmd == 58) { r[1] = sd_ready ? 0 : 1; r[2] = sd_ready ? 0xc0 : 0x00; r[3] = 0xff; r[4] = 0x80; r[5] = 0; sdput(r, 6); }
    else if (!sd_ready) { r[1] = 0x01 | 0x04; sdput(r, 2); }
    else if (cmd == 9) { unsigned long c = sdsecs / 1024 - 1; reg[0] = 0x40; reg[7] = c >> 16 & 0x3f; reg[8] = c >> 8; reg[9] = c; r[1] = 0; sdput(r, 2); sdblock(reg, 16, 0); }
    else if (cmd == 10) { reg[0] = 0x27; memcpy(reg + 1, "SMFAKE1", 7); r[1] = 0; sdput(r, 2); sdblock(reg, 16, 0); }
    else if (cmd == 24) { r[1] = arg >= (unsigned long)sdsecs ? 0x40 : 0; sdput(r, 2); if (!r[1]) { sdrxn = -2; sdrxat = arg; } }
    else if (cmd == 13) { r[1] = 0; r[2] = (unsigned char)sdlocked_err; sdlocked_err = 0; sdput(r, 3); }
    else if (cmd == 17) { r[1] = arg >= (unsigned long)sdsecs ? 0x40 : 0; sdput(r, 2); if (!r[1]) { sdreads++; sdblock(sdimg + arg * 512, 512, sdreads == num("FAKE_SDFLIP")); } }
    else { r[1] = 0x04; sdput(r, 2); }
    sd_app = 0; }
static void sd_written(void) { unsigned char w = 0xe5, busy[3] = { 0, 0, 0 }; unsigned k = sdrx[512] << 8 | sdrx[513];
    sdqn = sdqi = 0;
    if (k != crc16f(sdrx, 512)) { w = 0xeb; sdput(&w, 1); return; }                  /* CRC refused */
    if (++sdwrites == num("FAKE_SDCUT")) { sddead = 1; return; }
    if (num("FAKE_SDRO") == 1) { sdput(&w, 1); sdput(busy, 3); sdlocked_err = 0x20; return; }
    memcpy(sdimg + sdrxat * 512, sdrx, 512); sddirty = 1;
    if (sdwrites == num("FAKE_SDBAD")) sdimg[sdrxat * 512 + 7] ^= 0x40;
    sdput(&w, 1); sdput(busy, 3); }
static unsigned char sd_xfer(unsigned char in) { unsigned char o = sdqi < sdqn ? sdq[sdqi++] : 0xff;
    if (num("FAKE_SDMUTE") == 1 || sddead) return 0xff;
    if (sdrxn == -2) { if (in == 0xfe) sdrxn = 0; return o; }                            /* waiting for the data token */
    if (sdrxn >= 0) { sdrx[sdrxn++] = in; if (sdrxn == 514) { sdrxn = -1; sd_written(); } return 0xff; }
    if (sdcn || (in & 0xc0) == 0x40) { sdc[sdcn++] = in; if (sdcn == 6) { sdcn = 0; sd_command(); } }
    return o; }
static void load(void) { static int done; if (done) return; done = 1;
    for (int k = 0; k < 2; k++) { D = &devs[k]; D->idx = k; jam = 1; wpage = eblk = -1; slot = -2; p1flag = 8; D->stale = -2; if (state("sd")) sd_load(); else load1(); }
    D = &devs[0]; clock_gettime(CLOCK_MONOTONIC, &t0); atexit(save); }
/* One flash operation; returns 1 if the card dies during it. */
static int op(void) { ops++; dirty = 1; if (ops == num("FAKE_SIG_OP")) raise(SIGTERM);
    if (ops == num("FAKE_CUT")) return removed = 1;
    return 0; }
static void ok(int len) { memset(reply, 0, sizeof reply); reply[0] = 0x55; reply[1] = 0x5a; reply[2] = len; rlen = len + 4; reply[4 + len - 1] = 0x5a; }
static int keyset;
#define EB (num("FAKE_PPB") > 0 ? num("FAKE_PPB") : 16L)   /* pages per erase */
static int kind(const char *s) { const char *e = env("FAKE_KIND"); return e && !strcmp(e, s); }
static void note(const char *n, int v) { const char *p = env(n); FILE *f; if (p && (f = fopen(p, "w"))) { fprintf(f, "%d\n", v); fclose(f); } }
static int login_ok(void) { if (slot == -2) slot = env("FAKE_SLOT") ? atoi(env("FAKE_SLOT")) : 0;
    return kind("third") ? keyset == 2 && slot == 1 : kind("mmce") ? keyset == 2 : (keyset == 1 && slot == 0) || (keyset == 2 && slot == 1); }
static unsigned r32(const unsigned char *p) { return p[0] | p[1] << 8 | p[2] << 16 | (unsigned)p[3] << 24; }
static unsigned char edc(const unsigned char *p, int n) { unsigned char c = 0; while (n--) c ^= *p++; return c; }
static void cmd1(const unsigned char *p, int len) { int i, s = p[4] << 8 | p[5]; unsigned char x = p[4] ^ p[5];
    rlen = 0; if (removed) return;
    if (++p1cmds == num("FAKE_SWAP")) p1flag = 8;
    reply[0] = 0x55; reply[1] = 0xaf; rlen = 2;
    if (p1busy) { p1busy = 0; return; }
    if (p[0] != 0x81 || (p[1] != 0x53 && (s >= 1024 || len != (p[1] == 0x52 ? 140 : 138)))) { illegal++; return; }
    memset(reply, 0, sizeof reply); reply[0] = 0x55; reply[1] = 0x5a; reply[2] = len; rlen = len + 4;
    reply[4] = 0xff; reply[5] = p1flag; reply[6] = 0x5a; reply[7] = 0x5d;
    if (p[1] == 0x53) { memcpy(reply + 8, "\x5c\x5d\x04\x00\x00\x80", 6); return; }
    if (p[1] == 0x52) {
        if (++reads == num("FAKE_SIG_READ")) raise(SIGTERM);
        if (reads == num("FAKE_PULL_READ")) { removed = 1; rlen = 0; return; }
        reply[10] = 0x5c; reply[11] = 0x5d; reply[12] = p[4]; reply[13] = p[5];
        for (i = 0; i < 128; i++) x ^= reply[14 + i] = ps1[s * 128 + i];
        reply[142] = x; reply[143] = 0x47;
        if (reads == num("FAKE_NOISE")) reply[20] ^= 1;
        return; }
    for (i = 0; i < 128; i++) x ^= p[6 + i];
    reply[139] = 0x5c; reply[140] = 0x5d; reply[141] = 0x4e;
    if (x != p[134]) { illegal++; return; }
    ops++; dirty = 1; if (ops == num("FAKE_SIG_OP")) raise(SIGTERM);
    if (ops == num("FAKE_CUT")) { if (num("FAKE_TORN") == 1) memcpy(ps1 + s * 128, p + 6, 64); removed = 1; rlen = 0; return; }
    if (trace) fprintf(trace, "%d\n", s);
    p1flag = 0; p1busy = 1; reply[141] = 0x47;
    if (s == num("FAKE_BADSEC")) { reply[141] = 0xff; return; }
    memcpy(ps1 + s * 128, p + 6, 128); }
static void cmd(const unsigned char *p, int len) { if (state("ps1")) { cmd1(p, len); return; } unsigned char *r = reply + 4; int n, i;
    rlen = 0; if (removed) return;
    if (p[0] == 0x8b) { pings++; note("FAKE_PINGS", pings); reply[0] = 0x55; reply[1] = 0xaf; rlen = 2;
        if (kind("mmce")) { ok(len); memcpy(reply + 4, "\xff\xaa\x00\x8b\x27\x00\x00", 7); }
        return; }
    ok(len);
    switch (p[1]) {
    case 0xf7: slot = p[2]; logged = 0; note("FAKE_SLOTOUT", slot); break;
    case 0x11: case 0x27: case 0x12: case 0xf3: break;
    case 0x28: if (state("noauth")) r[4] = 0x66; break;
    case 0x26: r[2] = 0x2b; r[3] = 0; r[4] = 2; r[5] = num("FAKE_PPB") > 0 ? num("FAKE_PPB") : 16; r[6] = 0;
        for (i = 0; i < 4; i++) r[7 + i] = (state("pro2") ? pages / 256 : pages) >> (8 * i);
        r[11] = edc(r + 3, 8); r[12] = 0x5a; break;
    case 0xf0: if (p[2] == 1 || p[2] == 2) memset(r + 4, 0x41 + (env("FAKE_ID") ? atoi(env("FAKE_ID")) : 0), 8);
        break;
    case 0xf1: case 0xf2: { static unsigned char k8[8]; int w = p[1] == 0xf2, s0 = w ? 0x50 : 0x40;
        if (!logged || (!kind("mmce") && slot != 1)) { reply[0] = 0x55; reply[1] = 0xaf; rlen = 2; return; }
        if (p[2] == s0 + 1) memcpy(k8, p + 3, 8);
        if (p[2] == s0 + 3) for (i = 0; i < 8; i++) { r[4 + i] = k8[i] ^ (0xC5 + i) ^ (env("FAKE_ID") ? atoi(env("FAKE_ID")) : 0); if (num("FAKE_BADSIGN") == 1 && !w) r[4 + i] ^= 1; }
        break; }
    case 0x23: if (kind("third") && !logged) { reply[0] = 0x55; reply[1] = 0xaf; rlen = 2; return; }
        if (++reads == num("FAKE_SIG_READ")) raise(SIGTERM);
        if (reads == num("FAKE_PULL_READ")) { removed = 1; rlen = 0; return; }
        rpage = r32(p + 2); off = 0; wpage = -1; if (rpage >= pages) illegal++, rpage = 0;
        if (rlog) fprintf(rlog, "r %ld\n", (long)rpage);
        break;
    case 0x43: n = p[2]; if (off + n > PG) { illegal++; break; }
        if (n > 128 && num("FAKE_SHORT") == 1) { reply[0] = 0x55; reply[1] = 0xaf; rlen = 2; return; }   /* a card that reads 128 at most */
        memcpy(r + 4, nand + (long)rpage * PG + off, n); off += n; r[4 + n] = edc(r + 4, n); r[5 + n] = 0x5a; break;
    case 0x22: wpage = r32(p + 2); off = 0; if (wpage >= pages) illegal++, wpage = 0;
        break;
    case 0x42: n = p[2]; if (wpage < 0 || off + n > PG || edc(p + 3, n) != p[3 + n]) { illegal++; break; }
        memcpy(pagebuf + off, p + 3, n); off += n; break;
    case 0x81: if (wpage >= 0) {
            if (used[wpage]) { illegal++; fprintf(stderr, "fake: page %d programmed twice\n", wpage); }
            if (op()) { memcpy(nand + (long)wpage * PG, pagebuf, 200); used[wpage] = 1; rlen = 0; return; }   /* torn */
            if (trace) fprintf(trace, "%d\n", wpage);
            if (rlog) fprintf(rlog, "w %ld\n", (long)wpage);
            used[wpage] = 1; memcpy(nand + (long)wpage * PG, pagebuf, PG);
            if (wpage / 16 == num("FAKE_BADBLOCK")) { nand[(long)wpage * PG] ^= 0xff; r[len - 1] = 0; }
            wpage = -1; }
        break;
    case 0x21: eblk = r32(p + 2) / EB; if (eblk * EB >= pages) illegal++, eblk = 0;   /* like the real card: */
        break;                                     /* any page of a block erases all of it */
    case 0x82: if (eblk < 0) { illegal++; break; }
        if (rlog) fprintf(rlog, "e %ld\n", (long)eblk);
        if (op()) { for (i = 0; i < EB / 2; i++) memset(nand + (eblk * EB + i) * PG, 0x5a, PG), used[eblk * EB + i] = 1; rlen = 0; return; }
        memset(nand + eblk * EB * PG, 0xff, EB * PG); memset(used + eblk * EB, 0, EB); eblk = -1; break;
    default: illegal++; } }
int LIBUSB_CALL libusb_bulk_transfer(libusb_device_handle *d, unsigned char e, unsigned char *b, int n, int *got, unsigned t) { (void)t;
    int r = 0; pthread_mutex_lock(&mu); D = (struct fdev *)(void *)d; *got = 0;
    if (e == 2) { *got = n; out++;
        if (state("sd") && n == 2 && b[0] == 0xaa && b[1] == 0x40) { reply[0] = 0x55; reply[1] = 0; rlen = 2; }
        else if (state("sd") && n >= 5 && b[0] == 0xaa && b[1] == 0x42) {
            if (n != 5 || b[2] != 1 || b[3] != 0) { reply[0] = 0x55; reply[1] = 0xaf; rlen = 2; }
            else { reply[0] = 0x55; reply[1] = 0x5a; reply[2] = 1; reply[3] = 0; reply[4] = rev8(sd_xfer(rev8(b[4]))); rlen = 5; } }
        else if (state("sd")) { reply[0] = 0x55; reply[1] = 0x23; rlen = 2; illegal++; }
        else if (n == 2 && b[0] == 0xaa && b[1] == 0x40) { reply[0] = 0x55; reply[1] = state("notready") || (state("pro2") && jam) ? 0xaf : removed || state("nocard") ? 0 : state("ps1") ? 1 : 2; rlen = 2; }
        else if (state("pro2") && n == 9 && b[0] == 0xaa && b[1] == 0x52 && b[2] == 3 && b[7] == 0x55 && b[8] == 0x2b) {
            long pg = b[3] | b[4] << 8 | (long)b[5] << 16 | (long)b[6] << 24; if (pg >= pages) { illegal++; pg = 0; }
            if (!removed && ++reads == num("FAKE_SIG_READ")) raise(SIGTERM);
            if (!removed && reads == num("FAKE_PULL_READ")) removed = 1;
            if (rlog && !removed) fprintf(rlog, "r %ld\n", pg);
            if (!removed) { reply[0] = 0x55; reply[1] = 0x5a; reply[2] = PG & 0xff; reply[3] = PG >> 8; memcpy(reply + 4, nand + pg * PG, 512 + 10); memcpy(reply + 4 + 522, nand + pg * PG + 524, 4); rlen = PG + 2; jam = 0; } }
        else if (state("pro2") && !jam && n == 537 && b[0] == 0xaa && b[1] == 0x57 && b[2] == 3 && b[535] == 0x55 && b[536] == 0x2b) {
            long pg = r32(b + 3); if (pg >= pages) { illegal++; pg = 0; }    /* overwrites: no erase needed */
            if (removed) ;                                                      /* no reply */
            else if (op()) { if (num("FAKE_NOTEAR") != 1) memcpy(nand + pg * PG, b + 7, 200); }  /* pulled: half written (FAKE_NOTEAR=1: not at all), no reply */
            else {
                if (trace) fprintf(trace, "%ld\n", pg);
                if (rlog) fprintf(rlog, "w %ld\n", pg);
                memcpy(nand + pg * PG, b + 7, PG); used[pg] = 1;
                if (pg / 16 == num("FAKE_BADBLOCK")) nand[pg * PG] ^= 0xff;
                reply[0] = 0x55; reply[1] = 0x5a; rlen = 2; } }
        else if (n == 9 && b[0] == 0xaa && b[1] == 0x52 && !state("pro2") && !state("notready") && !state("mute")) {
            reply[0] = 0x55; reply[1] = 0xa4; rlen = 2; }  /* the Sony adaptor refuses Sony's own page read */
        else if (state("notready") || state("mute") || (state("pro2") && (jam || (n >= 6 && (b[4] == 0x8b || (b[4] == 0x81 && b[5] < 0x30)
                                                                                              && b[5] != 0x11 && b[5] != 0x26 && b[5] != 0x27 && b[5] != 0x28))))) { unanswered++; jam = 1; }
        else if (n == 5 && b[0] == 0xaa && b[1] == 0x42 && b[2] == 1 && b[3] == 0 && (removed || state("nocard"))) {
            reply[0] = 0x55; reply[1] = 0x5a; reply[2] = 1; reply[3] = 0; reply[4] = 0xff; rlen = 5; }  /* an empty slot: nothing drives the line */
        else if (n >= 6 && b[0] == 0xaa && b[1] == 0x42 && b[2] == n - 4) cmd(b + 4, n - 4);
        else illegal++; }
    else if (!rlen) r = LIBUSB_ERROR_TIMEOUT;
    else { *got = rlen < n ? rlen : n; memcpy(b, reply, *got); rlen = 0; }
    pthread_mutex_unlock(&mu); return r; }
int LIBUSB_CALL libusb_interrupt_transfer(libusb_device_handle *d, unsigned char e, unsigned char *b, int n, int *got, unsigned t) { (void)e; (void)n;
    *got = 0; pthread_mutex_lock(&mu); D = (struct fdev *)(void *)d; const char *s = env("FAKE_EVENTS"); int ev = -1;
    if (D->stale == -2) D->stale = num("FAKE_STALE");
    if (D->stale > 0) {
        struct timespec now; clock_gettime(CLOCK_MONOTONIC, &now);
        long ms = (now.tv_sec - t0.tv_sec) * 1000 + (now.tv_nsec - t0.tv_nsec) / 1000000;
        if (!D->poll_at) D->poll_at = ms;
        long wait = D->poll_at + 64 - ms; if (wait < 0) wait = 0;
        if (wait <= (long)t) {      /* the next poll comes while this request waits */
            D->stale--; D->poll_at = ms + wait; int k = D->stale; pthread_mutex_unlock(&mu);
            usleep(wait * 1000); *b = 3 - k % 2; *got = 1; return 0; }
        pthread_mutex_unlock(&mu); usleep(t * 1000); return LIBUSB_ERROR_TIMEOUT; }
    if (s) { struct timespec now; clock_gettime(CLOCK_MONOTONIC, &now);
        long ms = (now.tv_sec - t0.tv_sec) * 1000 + (now.tv_nsec - t0.tv_nsec) / 1000000, i = 0;
        for (; s && i < ev_i; i++) { s = strchr(s, ','); if (s) s++; }
        if (s && *s) { long when = strtol(s, (char **)&s, 10); int x = s[0] == ':' ? atoi(s + 1) : 0;
            if (ms >= when) { ev_i++; ev = x; if (ev != 9 && ev != 15) removed = ev == 2; } } }
    pthread_mutex_unlock(&mu);
    if (ev == 9) return LIBUSB_ERROR_NO_DEVICE;
    if (ev == 15) { raise(SIGTERM); return LIBUSB_ERROR_TIMEOUT; }
    if (ev >= 0) { *b = ev; *got = 1; return 0; }
    usleep(3000); return LIBUSB_ERROR_TIMEOUT; }
int LIBUSB_CALL libusb_init(libusb_context **c) { (void)c; load(); return 0; }
int libusb_set_option(libusb_context *c, enum libusb_option o, ...) { (void)c; (void)o; return 0; }
/* Plugged in: its card was given and its state is not "none". Call with mu held. */
static int here(int k) { D = &devs[k]; return (nand || (state("sd") && sdimg)) && !state("none"); }
libusb_device_handle *LIBUSB_CALL libusb_open_device_with_vid_pid(libusb_context *c, uint16_t v, uint16_t p) { (void)c; (void)v; (void)p;
    pthread_mutex_lock(&mu); int h = here(0); pthread_mutex_unlock(&mu); return h ? (libusb_device_handle *)(void *)&devs[0] : NULL; }
ssize_t LIBUSB_CALL libusb_get_device_list(libusb_context *c, libusb_device ***list) { (void)c; static libusb_device *l[3]; int n = 0;
    pthread_mutex_lock(&mu); for (int k = 0; k < 2; k++) if (here(k)) l[n++] = (libusb_device *)(void *)&devs[k]; pthread_mutex_unlock(&mu);
    l[n] = NULL; *list = l; return n; }
void LIBUSB_CALL libusb_free_device_list(libusb_device **l, int u) { (void)l; (void)u; }
libusb_device *LIBUSB_CALL libusb_ref_device(libusb_device *d) { return d; }
void LIBUSB_CALL libusb_unref_device(libusb_device *d) { (void)d; }
int LIBUSB_CALL libusb_get_device_descriptor(libusb_device *d, struct libusb_device_descriptor *dd) { (void)d;
    memset(dd, 0, sizeof *dd); dd->idVendor = 0x054c; dd->idProduct = 0x02ea; return 0; }
uint8_t LIBUSB_CALL libusb_get_bus_number(libusb_device *d) { (void)d; return 1; }
int LIBUSB_CALL libusb_get_string_descriptor_ascii(libusb_device_handle *d, uint8_t i, unsigned char *b, int n) {
    pthread_mutex_lock(&mu); D = (struct fdev *)(void *)d; const char *k = env("FAKE_ADAPTOR"); int emu = k && !strcmp(k, "emulator"); pthread_mutex_unlock(&mu);
    if (emu || i != 1) return LIBUSB_ERROR_PIPE;
    snprintf((char *)b, n, "Renesas"); return 7; }
int LIBUSB_CALL libusb_open(libusb_device *d, libusb_device_handle **h) {
    pthread_mutex_lock(&mu); int k = (int)((struct fdev *)(void *)d - devs), on = here(k); pthread_mutex_unlock(&mu);
    if (!on) return LIBUSB_ERROR_NO_DEVICE;
    *h = (libusb_device_handle *)(void *)d; return 0; }
int LIBUSB_CALL libusb_kernel_driver_active(libusb_device_handle *d, int i) { (void)d; (void)i; return 0; }
int LIBUSB_CALL libusb_detach_kernel_driver(libusb_device_handle *d, int i) { (void)d; (void)i; return 0; }
int LIBUSB_CALL libusb_claim_interface(libusb_device_handle *d, int i) { (void)i;
    pthread_mutex_lock(&mu); D = (struct fdev *)(void *)d; int b = state("busy"); pthread_mutex_unlock(&mu); return b ? LIBUSB_ERROR_BUSY : 0; }
int LIBUSB_CALL libusb_release_interface(libusb_device_handle *d, int i) { (void)d; (void)i; return 0; }
int LIBUSB_CALL libusb_clear_halt(libusb_device_handle *d, unsigned char e) { (void)d; (void)e; return 0; }
void LIBUSB_CALL libusb_close(libusb_device_handle *d) { (void)d; }
void LIBUSB_CALL libusb_exit(libusb_context *c) { (void)c; }
libusb_device *LIBUSB_CALL libusb_get_device(libusb_device_handle *d) { return (libusb_device *)(void *)d; }
int LIBUSB_CALL libusb_get_device_speed(libusb_device *d) { (void)d; return LIBUSB_SPEED_FULL; }
int LIBUSB_CALL libusb_get_port_numbers(libusb_device *d, uint8_t *p, int n) { if (n < 1) return 0; p[0] = 1 + ((struct fdev *)(void *)d)->idx; return 1; }
const char *LIBUSB_CALL libusb_error_name(int e) { return e == LIBUSB_ERROR_TIMEOUT ? "TIMEOUT" : "ERROR"; }
static long gnum(const char *n) { const char *e = getenv(n); return e ? atol(e) : -1; }      /* image files: no adaptor */
size_t cut_fwrite(const void *p, size_t a, size_t b, FILE *f) { static long n; if (++n == gnum("FAKE_KILL")) _exit(77);
    if (n == gnum("FAKE_FLIP") && a * b <= 8448) { unsigned char t[8448]; memcpy(t, p, a * b); t[gnum("FAKE_AT") % (a * b)] ^= 0x10; return fwrite(t, a, b, f); }
    return fwrite(p, a, b, f); }
int loadconfig(const char *s) { (void)s; keyset = 1; mgkeys = "MG_Developer"; return 0; }
int loadkeys(const char *s, const char *n) { (void)s; keyset = strstr(n, "eveloper") ? 1 : strstr(n, "etail") ? 2 : 0; return keyset ? 0 : -1; }                 /* no key file is ever opened */
static unsigned char ck[32];
int meGetContentKeyOffset(uint8_t *h) { (void)h; return 40; }
void meDecryptDiskContentKey(uint8_t *h) { for (int i = 0; i < 32; i++) ck[i] = h[40 + i] ^ 0x33; }
void meEncryptWithSessionKey(uint8_t *k) { memcpy(k, ck, 32); }
void meDecryptWithSessionKey(uint8_t *k) { (void)k; }
void meResetCryptoContext(void) {}
void meCardCalcUniqueKey(uint8_t *a, uint8_t *b) { (void)a; (void)b; }
void meCardGenerateChallenge(uint8_t *a, uint8_t *b, uint8_t *c, uint8_t *d, uint8_t *e, uint8_t *f) { (void)a; (void)b; (void)c; (void)d; (void)e; (void)f; }
int meCardVerifyResponse(uint8_t *a, uint8_t *b, uint8_t *c) { (void)a; (void)b; (void)c; logged = !state("noauth") && login_ok(); return logged ? 0 : -1; }
