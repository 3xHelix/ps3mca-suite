/* fake_usb.c - replaces libusb and the MagicGate code with a simulated adaptor
 * and NAND card, so that ps3mca_backend.c and tool.c run unmodified without any
 * hardware. Linked INSTEAD of libusb: this binary cannot reach a USB device.
 * The card is the 528-byte-page file $FAKE_CARD, rewritten at exit. Faults:
 *   FAKE_CUT=N       card pulled (power lost) during the N-th erase/program
 *   FAKE_PULL_READ=N card pulled at the N-th page read
 *   FAKE_SIG_OP=N / FAKE_SIG_READ=N   SIGTERM to self at that point
 *   FAKE_BADBLOCK=N  block N never programs     FAKE_ID=x  card identity
 *   FAKE_STATE=none|nocard|ps1|busy|noauth      FAKE_EVENTS=ms:ev,...  (watch)
 *   FAKE_KILL=N      exit at the N-th image block write (file_backend.c is built
 *                    with -Dfwrite=cut_fwrite)      FAKE_TRACE=FILE  pages programmed
 *   FAKE_FLIP=N FAKE_AT=K   byte K of the N-th image block write is stored wrongly
 *   PS1 card: FAKE_STATE=ps1 and a 131072-byte FAKE_CARD. Writes count as operations;
 *   after one the card refuses the next command (busy). FAKE_TORN=1: a cut write is half
 *   done. FAKE_BADSEC=N never takes data. FAKE_SWAP=N: power-cycled at command N, unnoticed.
 *   FAKE_KIND=third|mmce: which keys and slots are accepted (default: a Sony card); third-party
 *   cards answer reads only once logged in. FAKE_SLOT=N slot selected before we start,
 *   FAKE_SLOTOUT=FILE slot left behind, FAKE_PINGS=FILE pings received. FAKE_PPB=32 erase block.
 *   FAKE_STALE=N  N events from before we started; like the real endpoint, which is polled every
 *   100 ms, they only arrive if the caller waits that long.
 *   FAKE_STATS=FILE  "erases+programs reads illegal" written at exit
 *   FAKE_RLOG=FILE   every page read ("r N") and programmed ("w N"), in order */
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
static unsigned char *nand, *used, reply[1100], pagebuf[PG];
static long pages, ops, reads, illegal; static int rlen, out, removed, off, wpage = -1, rpage, eblk = -1, dirty;
static unsigned char ps1[131072];
static FILE *trace, *rlog; static long ev_i; static struct timespec t0;
static long num(const char *n) { const char *e = getenv(n); return e ? atol(e) : -1; }
static int state(const char *s) { const char *e = getenv("FAKE_STATE"); return e && !strcmp(e, s); }
static void save(void) { const char *p = getenv("FAKE_CARD"), *s = getenv("FAKE_STATS"); FILE *f;
    if (nand && dirty && state("ps1") && (f = fopen(p, "wb"))) { fwrite(ps1, 1, sizeof ps1, f); fclose(f); }
    else if (nand && dirty && (f = fopen(p, "wb"))) { fwrite(nand, PG, pages, f); fclose(f); }
    if (s && (f = fopen(s, "w"))) { fprintf(f, "%ld %ld %ld\n", ops, reads, illegal); fclose(f); } }
static void load(void) { if (nand || !getenv("FAKE_CARD")) return;
    FILE *f = fopen(getenv("FAKE_CARD"), "rb"); if (!f) exit(99);
    fseek(f, 0, SEEK_END); pages = ftell(f) / PG; rewind(f); nand = malloc(pages * PG); used = calloc(pages, 1);
    if (fread(nand, PG, pages, f) != (size_t)pages) exit(99);
    fclose(f);
    for (long p = 0; p < pages; p++) for (int i = 0; i < PG; i++) if (nand[p * PG + i] != 0xff) { used[p] = 1; break; }
    if (state("ps1")) { f = fopen(getenv("FAKE_CARD"), "rb"); if (fread(ps1, 1, sizeof ps1, f) != sizeof ps1) exit(99); fclose(f); }
    if (getenv("FAKE_TRACE")) trace = fopen(getenv("FAKE_TRACE"), "w");
    if (getenv("FAKE_RLOG")) rlog = fopen(getenv("FAKE_RLOG"), "w");
    clock_gettime(CLOCK_MONOTONIC, &t0); atexit(save); }
/* One flash operation; returns 1 if the card dies during it. */
static int op(void) { ops++; dirty = 1; if (ops == num("FAKE_SIG_OP")) raise(SIGTERM);
    if (ops == num("FAKE_CUT")) return removed = 1;
    return 0; }
static void ok(int len) { memset(reply, 0, sizeof reply); reply[0] = 0x55; reply[1] = 0x5a; reply[2] = len; rlen = len + 4; reply[4 + len - 1] = 0x5a; }
static int slot = -2, keyset, logged, pings;
#define EB (num("FAKE_PPB") > 0 ? num("FAKE_PPB") : 16L)   /* pages per erase */
static int kind(const char *s) { const char *e = getenv("FAKE_KIND"); return e && !strcmp(e, s); }
static void note(const char *n, int v) { const char *p = getenv(n); FILE *f; if (p && (f = fopen(p, "w"))) { fprintf(f, "%d\n", v); fclose(f); } }
static int login_ok(void) { if (slot == -2) slot = getenv("FAKE_SLOT") ? atoi(getenv("FAKE_SLOT")) : 0;
    return kind("third") ? keyset == 2 && slot == 1 : kind("mmce") ? keyset == 2 : (keyset == 1 && slot == 0) || (keyset == 2 && slot == 1); }
static unsigned r32(const unsigned char *p) { return p[0] | p[1] << 8 | p[2] << 16 | (unsigned)p[3] << 24; }
static unsigned char edc(const unsigned char *p, int n) { unsigned char c = 0; while (n--) c ^= *p++; return c; }
static int p1flag = 8, p1busy, p1cmds;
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
        for (i = 0; i < 4; i++) r[7 + i] = pages >> (8 * i);
        r[11] = edc(r + 3, 8); r[12] = 0x5a; break;
    case 0xf0: if (p[2] == 1 || p[2] == 2) memset(r + 4, 0x41 + (getenv("FAKE_ID") ? atoi(getenv("FAKE_ID")) : 0), 8);
        break;
    case 0xf1: case 0xf2: { static unsigned char k8[8]; int w = p[1] == 0xf2, s0 = w ? 0x50 : 0x40;
        if (!logged || (!kind("mmce") && slot != 1)) { reply[0] = 0x55; reply[1] = 0xaf; rlen = 2; return; }
        if (p[2] == s0 + 1) memcpy(k8, p + 3, 8);
        if (p[2] == s0 + 3) for (i = 0; i < 8; i++) { r[4 + i] = k8[i] ^ (0xC5 + i) ^ (getenv("FAKE_ID") ? atoi(getenv("FAKE_ID")) : 0); if (num("FAKE_BADSIGN") == 1 && !w) r[4 + i] ^= 1; }
        break; }
    case 0x23: if (kind("third") && !logged) { reply[0] = 0x55; reply[1] = 0xaf; rlen = 2; return; }
        if (++reads == num("FAKE_SIG_READ")) raise(SIGTERM);
        if (reads == num("FAKE_PULL_READ")) { removed = 1; rlen = 0; return; }
        rpage = r32(p + 2); off = 0; wpage = -1; if (rpage >= pages) illegal++, rpage = 0;
        if (rlog) fprintf(rlog, "r %ld\n", (long)rpage);
        break;
    case 0x43: n = p[2]; if (off + n > PG) { illegal++; break; }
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
        if (op()) { for (i = 0; i < EB / 2; i++) memset(nand + (eblk * EB + i) * PG, 0x5a, PG), used[eblk * EB + i] = 1; rlen = 0; return; }
        memset(nand + eblk * EB * PG, 0xff, EB * PG); memset(used + eblk * EB, 0, EB); eblk = -1; break;
    default: illegal++; } }
int LIBUSB_CALL libusb_bulk_transfer(libusb_device_handle *d, unsigned char e, unsigned char *b, int n, int *got, unsigned t) { (void)d; (void)t;
    int r = 0; pthread_mutex_lock(&mu); *got = 0;
    if (e == 2) { *got = n; out++;
        if (n == 2 && b[0] == 0xaa && b[1] == 0x40) { reply[0] = 0x55; reply[1] = removed || state("nocard") ? 0 : state("ps1") ? 1 : 2; rlen = 2; }
        else if (n >= 6 && b[0] == 0xaa && b[1] == 0x42 && b[2] == n - 4) cmd(b + 4, n - 4);
        else illegal++; }
    else if (!rlen) r = LIBUSB_ERROR_TIMEOUT;
    else { *got = rlen < n ? rlen : n; memcpy(b, reply, *got); rlen = 0; }
    pthread_mutex_unlock(&mu); return r; }
int LIBUSB_CALL libusb_interrupt_transfer(libusb_device_handle *d, unsigned char e, unsigned char *b, int n, int *got, unsigned t) { (void)d; (void)e; (void)n; (void)t;
    static int stale = -2; *got = 0; const char *s = getenv("FAKE_EVENTS");
    pthread_mutex_lock(&mu); if (stale == -2) stale = num("FAKE_STALE"); int old = stale > 0 && t >= 100; if (old) stale--; pthread_mutex_unlock(&mu);
    if (old) { *b = 3 - stale % 2; *got = 1; return 0; }
    if (s) { struct timespec now; clock_gettime(CLOCK_MONOTONIC, &now);
        long ms = (now.tv_sec - t0.tv_sec) * 1000 + (now.tv_nsec - t0.tv_nsec) / 1000000, i = 0;
        for (; s && i < ev_i; i++) { s = strchr(s, ','); if (s) s++; }
        if (s && *s) { long when = strtol(s, (char **)&s, 10); int ev = s[0] == ':' ? atoi(s + 1) : 0;
            if (ms >= when) { ev_i++; if (ev == 9) return LIBUSB_ERROR_NO_DEVICE;
                if (ev == 15) { raise(SIGTERM); return LIBUSB_ERROR_TIMEOUT; }
                pthread_mutex_lock(&mu); removed = ev == 2; pthread_mutex_unlock(&mu); *b = ev; *got = 1; return 0; } } }
    usleep(3000); return LIBUSB_ERROR_TIMEOUT; }
int LIBUSB_CALL libusb_init(libusb_context **c) { (void)c; load(); return 0; }
int libusb_set_option(libusb_context *c, enum libusb_option o, ...) { (void)c; (void)o; return 0; }
libusb_device_handle *LIBUSB_CALL libusb_open_device_with_vid_pid(libusb_context *c, uint16_t v, uint16_t p) { (void)c; (void)v; (void)p;
    return state("none") || !nand ? NULL : (libusb_device_handle *)(void *)&mu; }
int LIBUSB_CALL libusb_kernel_driver_active(libusb_device_handle *d, int i) { (void)d; (void)i; return 0; }
int LIBUSB_CALL libusb_detach_kernel_driver(libusb_device_handle *d, int i) { (void)d; (void)i; return 0; }
int LIBUSB_CALL libusb_claim_interface(libusb_device_handle *d, int i) { (void)d; (void)i; return state("busy") ? LIBUSB_ERROR_BUSY : 0; }
int LIBUSB_CALL libusb_release_interface(libusb_device_handle *d, int i) { (void)d; (void)i; return 0; }
int LIBUSB_CALL libusb_clear_halt(libusb_device_handle *d, unsigned char e) { (void)d; (void)e; return 0; }
void LIBUSB_CALL libusb_close(libusb_device_handle *d) { (void)d; }
void LIBUSB_CALL libusb_exit(libusb_context *c) { (void)c; }
libusb_device *LIBUSB_CALL libusb_get_device(libusb_device_handle *d) { return (libusb_device *)(void *)d; }
int LIBUSB_CALL libusb_get_device_speed(libusb_device *d) { (void)d; return LIBUSB_SPEED_FULL; }
int LIBUSB_CALL libusb_get_port_numbers(libusb_device *d, uint8_t *p, int n) { (void)d; if (n < 1) return 0; p[0] = 1; return 1; }
const char *LIBUSB_CALL libusb_error_name(int e) { return e == LIBUSB_ERROR_TIMEOUT ? "TIMEOUT" : "ERROR"; }
size_t cut_fwrite(const void *p, size_t a, size_t b, FILE *f) { static long n; if (++n == num("FAKE_KILL")) _exit(77);
    if (n == num("FAKE_FLIP") && a * b <= 8448) { unsigned char t[8448]; memcpy(t, p, a * b); t[num("FAKE_AT") % (a * b)] ^= 0x10; return fwrite(t, a, b, f); }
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
