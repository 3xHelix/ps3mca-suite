/**
 * ps3mca_backend.c - mc_backend implementation for physical PS2 memory cards
 *                    accessed via the PS3 Memory Card Adaptor (CECHZM1).
 *
 * Hardware: Sony CECHZM1 / SCEH-0001
 *   USB VID: 0x054c  (Sony)
 *   USB PID: 0x02ea
 *   Interface 0, Alternate Setting 0
 *   Bulk OUT endpoint: 0x02
 *   Bulk IN  endpoint: 0x81
 *
 * Protocol derived from the ps3mca-tool reference implementation:
 *   https://github.com/israpps/ps3mca_tool
 *
 * All commands use a 4-byte wire header followed by payload:
 *   Bytes 0-1: dev_data handshake (0x42aa on write, checked for 0x5a55 on read)
 *   Byte  2:   mc_data_len (payload length)
 *   Byte  3:   padding
 *   Bytes 4+:  mc_data payload (first byte always 0x81, second byte = sub-command)
 *
 * Init sequence:
 *   1. Card_Changed    (0x81, 0x11)  — check if card is still same
 *   2. Card_Validate   (0x81, 0x28)  — validate card presence
 *   3. SetTermCode     (0x81, 0x27, 0x5a) — set termination code
 *   4. GetSpecs        (0x81, 0x26, 0x5a, ...) — get geometry
 *   5. ReadPage 0      — read superblock
 *
 * Page read uses:   (0x81, 0x23) initiate → (0x81, 0x43) data chunks → (0x81, 0x81) finalize
 * Page write uses:  (0x81, 0x22) initiate → (0x81, 0x42) data chunks → (0x81, 0x81) finalize
 */

#include "mc_backend.h"
#include "ecc.h"
#include "sha256.h"
#include "mecha_emu.h"
#include "config.h"
#include "superblock.h"

#include <libusb-1.0/libusb.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <stdint.h>
#include <unistd.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <time.h>

/* #define DEBUG 1 for verbose wire-level hex dump logging */
#if DEBUG
#define DPRINTF(fmt, ...) fprintf(stderr, "[ps3mca-dbg] " fmt, ##__VA_ARGS__)
#else
#define DPRINTF(fmt, ...) ((void)0)
#endif

/* -------------------------------------------------------------------------
 * USB constants
 * ---------------------------------------------------------------------- */

#define PS3MCA_VID           0x054c
#define PS3MCA_PID           0x02ea
#define PS3MCA_INTERFACE     0
#define PS3MCA_EP_OUT        0x02
#define PS3MCA_EP_IN         0x81
#define PS3MCA_TIMEOUT_MS    5000

/* Wire header: 4 bytes before every payload */
#define HDR_DEV_DATA_LO  0xaa
#define HDR_DEV_DATA_HI  0x42  /* 0x42aa on writes */
#define HDR_RESP_DEV_LO  0x55
#define HDR_RESP_DEV_HI  0x5a  /* 0x5a55 on successful reads */
#define USBIO_DATA_HDRLEN  4

/* Response success markers */
#define RESP_OK_BYTE      0x5a
#define RESP_CHANGED      0x66

/* Max I/O buffer (same as ps3mca-tool default) */
#define USBIO_BUFFER_SIZE  1024

/* Sub-commands (byte 1 of mc_data, byte 0 is always 0x81) */
#define SC_CHANGED          0x11
#define SC_WRITE_PAGE_INIT  0x22
#define SC_ERASE_BLOCK      0x21
#define SC_ERASE_CONFIRM    0x82
#define SC_ERASE_WAIT       0x12
#define SC_READ_PAGE_INIT   0x23
#define SC_GET_SPECS        0x26
#define SC_SET_TERM_CODE    0x27
#define SC_VALIDATE         0x28
#define SC_WRITE_CHUNK      0x42
#define SC_READ_CHUNK       0x43
#define SC_AUTH             0x81
#define SC_FINALIZE         0x81
#define SC_AUTH_RESET       0xF3

/* Card flag bits */
#define CF_USE_ECC       0x01
#define CF_BAD_BLOCK     0x08
#define CF_ERASE_ZEROES  0x10

#define SPARE_SIZE    16

/* -------------------------------------------------------------------------
 * Helper: LE read/write (same as util.c in ps3mca-tool)
 * ---------------------------------------------------------------------- */

int ps3mca_open_error;
int (*ps3mca_cancel)(void);

static uint16_t r16(const uint8_t *buf)
{
    return (uint16_t)buf[0] | ((uint16_t)buf[1] << 8);
}

static uint32_t r32(const uint8_t *buf)
{
    return (uint32_t)buf[0] | ((uint32_t)buf[1] << 8)
         | ((uint32_t)buf[2] << 16) | ((uint32_t)buf[3] << 24);
}

static void w32(uint8_t *buf, uint32_t val)
{
    buf[0] = (uint8_t)val;
    buf[1] = (uint8_t)(val >> 8);
    buf[2] = (uint8_t)(val >> 16);
    buf[3] = (uint8_t)(val >> 24);
}

/* Simple XOR checksum / EDC */
static uint8_t calc_edc(const uint8_t *buf, int size)
{
    uint8_t c = 0;
    for (int i = 0; i < size; i++)
        c ^= buf[i];
    return c;
}

/* -------------------------------------------------------------------------
 * Private state
 * ---------------------------------------------------------------------- */

typedef struct {
    libusb_context        *usb_ctx;
    libusb_device_handle  *dev;
    int                    writable;
    uint32_t               page_count;
    uint32_t               page_size;
    uint32_t               block_size;   /* pages per erase block */
    int                    card_flags;
    int                    card_type;    /* 0=none, 1=PS1, 2=PS2 */
    int                    want_ps1;
    int                    flag_clear;   /* PS1: the power-up flag has been seen cleared */
    int                    have_keys;
    const char            *keys_path;
    int                    trying;       /* a login attempt that may well fail: say nothing */
    int                    slot;         /* key slot to select, or -1: leave as it is */
    char                   maker[12], login[16], mmce[7];
    int                    readonly;     /* cards whose writing has never been proven */
    int                    known;        /* id[] is valid: card authenticated */
    uint8_t                id[16];       /* CardIV + CardMaterial, unique per card */
    int                    has_card;     /* set after successful init */
    int                    silent;       /* requests in a row that got no reply at all */
    int                    tmo;          /* reply timeout in ms for the next requests, 0: default */
    int                    bridge;       /* the adaptor is itself a card emulator; see wake() */
    int                    short_reads;  /* a long read failed: 128-byte pieces from then on */
    uint32_t               blank_jb;     /* bridge: 1 + a journal block blanked by us and not written since */

    atomic_int             removed;      /* latched by any removal evidence */
    atomic_int             stop;
    pthread_t              watcher;
    int                    watching;
    int64_t                grace_ms;     /* events before this (monotonic ms) are old ones */

    /* I/O buffer for USB transactions */
    uint8_t                buf[USBIO_BUFFER_SIZE];
} ps3mca_ctx_t;

/* -------------------------------------------------------------------------
 * Low-level USB framing helpers
 *
 * The PS3MCA protocol wraps every transaction in a 4-byte header followed
 * by a sub-command payload. All bulk transfers go OUT endpoint 0x02 and
 * come back IN endpoint 0x81.
 *
 * send_frame: write header + payload to the OUT endpoint
 * recv_frame: read from the IN endpoint and validate the response header
 * ---------------------------------------------------------------------- */

struct frame_hdr {
    uint8_t dev_data_lo;
    uint8_t dev_data_hi;
    uint8_t mc_data_len;
    uint8_t pad;
} __attribute__((packed));

ps3mca_stat_t ps3mca_stats[256];
int ps3mca_timing;
int ps3mca_readback = 1;
static uint64_t t_sent;
static uint8_t t_cmd;

static uint64_t now_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec;
}

static int send_frame(ps3mca_ctx_t *mc, const uint8_t *mc_data, int mc_len)
{
    /* An adaptor that has let two requests in a row go unanswered will not answer
     * the next either; waiting for each would take minutes. AA 40 clears this. */
    if (mc->silent >= 2)
        return -EIO;
    if (ps3mca_cancel && ps3mca_cancel())
        return -ECANCELED;
    if (ps3mca_timing) {
        t_cmd = mc_len > 1 ? mc_data[1] : 0;
        t_sent = now_ns();
    }
    uint8_t wire[USBIO_BUFFER_SIZE];
    struct frame_hdr *hdr = (struct frame_hdr *)wire;

    hdr->dev_data_lo  = HDR_DEV_DATA_LO;
    hdr->dev_data_hi  = HDR_DEV_DATA_HI;
    hdr->mc_data_len  = (uint8_t)mc_len;
    hdr->pad          = 0;
    memcpy(wire + USBIO_DATA_HDRLEN, mc_data, mc_len);

    int total_len = mc_len + USBIO_DATA_HDRLEN;
    int transferred = 0;
    int r = libusb_bulk_transfer(mc->dev, PS3MCA_EP_OUT,
                                 wire, total_len,
                                 &transferred, PS3MCA_TIMEOUT_MS);
    if (r != 0) {
        fprintf(stderr, "[ps3mca] send failed: %s\n", libusb_error_name(r));
        return -EIO;
    }
    if (transferred != total_len) {
        fprintf(stderr, "[ps3mca] send: short transfer %d/%d\n",
                transferred, total_len);
        return -EIO;
    }
#if DEBUG
    fprintf(stderr, "[ps3mca-dbg] SEND %d bytes:", total_len);
    for (int i = 0; i < total_len && i < 32; i++)
        fprintf(stderr, " %02x", wire[i]);
    fprintf(stderr, "\n");
#endif
    return 0;
}

static int recv_frame(ps3mca_ctx_t *mc, uint8_t *mc_data_out, int *mc_len_out,
                      int buf_size)
{
    int transferred = 0;
    int r = libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN,
                                 mc->buf, USBIO_BUFFER_SIZE,
                                 &transferred, mc->tmo ? (unsigned)mc->tmo : PS3MCA_TIMEOUT_MS);
    if (r != 0 && r != LIBUSB_ERROR_TIMEOUT) {
        fprintf(stderr, "[ps3mca] recv failed: %s\n", libusb_error_name(r));
        return -EIO;
    }
    if (transferred == 0 && r == LIBUSB_ERROR_TIMEOUT)
        mc->silent++;
    if (transferred < USBIO_DATA_HDRLEN) {
        return -EIO;
    }
    mc->silent = 0;

    struct frame_hdr *hdr = (struct frame_hdr *)mc->buf;
    if (hdr->dev_data_lo != HDR_RESP_DEV_LO ||
        hdr->dev_data_hi != HDR_RESP_DEV_HI) {
        fprintf(stderr, "[ps3mca] recv: bad handshake 0x%02x%02x (expected 0x%02x%02x)\n",
                hdr->dev_data_hi, hdr->dev_data_lo,
                HDR_RESP_DEV_HI, HDR_RESP_DEV_LO);
        return -EIO;
    }

    int payload_len = hdr->mc_data_len;
    if (payload_len > buf_size)
        payload_len = buf_size;

    memcpy(mc_data_out, mc->buf + USBIO_DATA_HDRLEN, payload_len);
    *mc_len_out = payload_len;
    if (ps3mca_timing && t_sent) {
        uint64_t d = now_ns() - t_sent;
        ps3mca_stat_t *s = &ps3mca_stats[t_cmd];
        if (!s->n || d < s->min) s->min = d;
        if (d > s->max) s->max = d;
        s->n++;
        s->ns += d;
        t_sent = 0;
    }

#if DEBUG
    fprintf(stderr, "[ps3mca-dbg] RECV %d bytes (payload %d):", transferred, payload_len);
    for (int i = 0; i < transferred && i < 48; i++)
        fprintf(stderr, " %02x", mc->buf[i]);
    fprintf(stderr, "\n");
#endif
    return 0;
}

/* Convenience: send a short command and receive response */
static int send_recv(ps3mca_ctx_t *mc,
                     const uint8_t *send_data, int send_len,
                     uint8_t *recv_data, int *recv_len, int recv_buf_size)
{
    int r = send_frame(mc, send_data, send_len);
    if (r != 0)
        return r;
    return recv_frame(mc, recv_data, recv_len, recv_buf_size);
}

/* -------------------------------------------------------------------------
 * Removal detection
 *
 * Endpoint 0x83 sends one byte per change: 0x02 removed, 0x03 inserted. It is
 * silent at startup, when command AA 40 gives the state: 0 none, 1 PS1, 2 PS2.
 * Either event after startup means the card has been out, so both latch: it
 * may have been altered elsewhere and nothing cached can be trusted.
 * ---------------------------------------------------------------------- */

#define PS3MCA_EP_INT  0x83
#define INT_REMOVED    0x02
#define INT_INSERTED   0x03

void (*mc_on_removed)(void) = NULL;

static void latch_removed(ps3mca_ctx_t *mc)
{
    if (atomic_exchange(&mc->removed, 1) == 0 && mc->watching && mc_on_removed)
        mc_on_removed();
}

/* Card type from the adaptor (0 none, 1 PS1, 2 PS2), PS3MCA_NOT_READY, or -1 if it
 * gave no usable answer. A MemCard PRO2 posing as the adaptor answers 55 AF while it
 * has no card ready, and then leaves every card command unanswered. */
static int card_status(ps3mca_ctx_t *mc)
{
    uint8_t q[2] = { 0xaa, 0x40 }, a[64];
    int n = 0;

    if (libusb_bulk_transfer(mc->dev, PS3MCA_EP_OUT, q, 2, &n, 1000) != 0 ||
        libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, a, sizeof(a), &n, 1000) != 0)
        return -1;
    if (n != 2 || a[0] != 0x55)
        return -1;
    if (a[1] > 2)
        return PS3MCA_NOT_READY;
    mc->silent = 0;
    return a[1];
}

/* A MemCard PRO2 acting as the adaptor (2026-12-02, its own USB port) leaves a card command it
 * does not know unanswered, and from then on answers no card command and AA 40 with 55 AF. A
 * one-page read (AA 52, which Sony's PS3 library uses and the Sony adaptor refuses) puts it
 * right. Reads page 0, the superblock; writes nothing. 0 if it answered as such a device. */
static int wake(ps3mca_ctx_t *mc)
{
    uint8_t q[9] = { 0xaa, 0x52, 0x03, 0, 0, 0, 0, 0x55, 0x2b }, a[USBIO_BUFFER_SIZE];
    int n = 0, got = 0;

    if (libusb_bulk_transfer(mc->dev, PS3MCA_EP_OUT, q, sizeof(q), &n, 1000) != 0 ||
        libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, a, sizeof(a), &n, 1500) != 0)
        return -1;
    /* The rest of the page, if it came in two parts (a refusal, 55 A4, has none). */
    while (n >= 4 && a[0] == 0x55 && a[1] == 0x5a && n + got < 4 + 512 + 14 &&
           libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, a + 600, 64, &got, 50) == 0 && got)
        ;
    if (n < 4 || a[0] != 0x55 || a[1] != 0x5a)
        return -1;
    mc->silent = 0;
    mc->bridge = 1;
    return 0;
}

/* card_status(), waking an emulator that acts as the adaptor if it needs it. */
static int awake_status(ps3mca_ctx_t *mc)
{
    int t = card_status(mc);
    if (t == PS3MCA_NOT_READY && wake(mc) == 0)
        t = card_status(mc);
    return t;
}

/* 0 if the card has stayed put. A missing answer is not proof of removal. */
static int still_here(ps3mca_ctx_t *mc)
{
    if (!atomic_load(&mc->removed) && card_status(mc) == 0)
        latch_removed(mc);
    return atomic_load(&mc->removed) ? -ENODEV : 0;
}

static int64_t now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static void *watch(void *arg)
{
    ps3mca_ctx_t *mc = arg;

    while (!atomic_load(&mc->stop) && !atomic_load(&mc->removed)) {
        uint8_t ev = 0;
        int n = 0;
        /* Short, as closing waits for it to end; an event that came is still seen (n), and
         * one not yet fetched stays on the device until the next request. */
        int r = libusb_interrupt_transfer(mc->dev, PS3MCA_EP_INT, &ev, 1, &n, 50);
        if (n == 1 && mc->grace_ms && now_ms() < mc->grace_ms) {
            /* From before we came (see watch_prepare): queued ones come one per poll. */
            if (mc->grace_ms < now_ms() + 150)
                mc->grace_ms = now_ms() + 150;
            continue;
        }
        if ((n == 1 && (ev == INT_REMOVED || ev == INT_INSERTED)) ||
            r == LIBUSB_ERROR_NO_DEVICE)
            latch_removed(mc);
        else if (r != 0 && r != LIBUSB_ERROR_TIMEOUT) {
            libusb_clear_halt(mc->dev, PS3MCA_EP_INT);
            usleep(200000);
        }
    }
    return NULL;
}

/* Throw away events from before. The endpoint is only polled every 100 ms, so a shorter
 * wait misses them, and they would then look like a removal that happens now. */
static void drain_events(ps3mca_ctx_t *mc)
{
    uint8_t ev;
    int n;

    for (int i = 0; i < 16; i++)
        if (libusb_interrupt_transfer(mc->dev, PS3MCA_EP_INT, &ev, 1, &n, 250) != 0)
            break;
}

/* Discard queued events, then require a card. Call before authenticating. */
static int watch_prepare(ps3mca_ctx_t *mc)
{
    int t;

    /* Before the login and before any ID is compared, so nothing is missed by it. Opening to
     * read only, the watcher thread throws them away instead, for as long as the wait would
     * have taken, while the card is already being read: a fifth of a second less per command.
     * Writing (and PS1 cards) waits: no old event may ever stop a write. */
    if (mc->writable || mc->want_ps1)
        drain_events(mc);
    else
        mc->grace_ms = now_ms() + 300;
    t = awake_status(mc);
    if (t == PS3MCA_NOT_READY) {
        fprintf(stderr, "[ps3mca] the adaptor has no card ready (it answered 55 AF)\n");
        ps3mca_open_error = EAGAIN;
        return -1;
    }
    if (t == 0)
        fprintf(stderr, "[ps3mca] no card is inserted\n");
    else if (t == 1 && !mc->want_ps1)
        fprintf(stderr, "[ps3mca] this is a PS1 card\n");
    if (mc->want_ps1) {
        ps3mca_open_error = t == 0 ? ENOMEDIUM : t == 2 ? EMEDIUMTYPE : EIO;
        return t == 1 ? 0 : -1;
    }
    if (t == 0 || t == 1)
        ps3mca_open_error = t ? EMEDIUMTYPE : ENOMEDIUM;
    return t == 0 || t == 1 ? -1 : 0;
}

static int watch_start(ps3mca_ctx_t *mc)
{
#ifdef _WIN32
    mc->watching = pthread_create(&mc->watcher, NULL, watch, mc) == 0;     /* no signals to keep away */
#else
    sigset_t all, old;

    /* Signals must reach the FUSE thread, not this one. */
    sigfillset(&all);
    pthread_sigmask(SIG_SETMASK, &all, &old);
    mc->watching = pthread_create(&mc->watcher, NULL, watch, mc) == 0;
    pthread_sigmask(SIG_SETMASK, &old, NULL);
#endif
    return mc->watching ? 0 : -1;
}

/* -------------------------------------------------------------------------
 * Card detection / init sequence
 *
 * These map 1:1 to the ps3mca-tool functions Card_Changed, Card_Validate,
 * Card_SetTerminationCode, Card_GetSpecs.
 * ---------------------------------------------------------------------- */

static int card_changed(ps3mca_ctx_t *mc)
{
    for (int retry = 0; retry < 5; retry++) {
        uint8_t cmd[4] = { 0x81, SC_CHANGED };
        uint8_t resp[16];
        int rlen = 0;
        int r = send_recv(mc, cmd, sizeof(cmd), resp, &rlen, sizeof(resp));
        if (r != 0)
            continue;
        if (rlen < 4)
            continue;
        if (resp[3] != RESP_CHANGED)  /* != 0x66 means same card */
            return 0;
    }
    return -1;  /* all retries returned 0x66 = card changed */
}

static int card_validate(ps3mca_ctx_t *mc)
{
    for (int retry = 0; retry < 5; retry++) {
        uint8_t cmd[5] = { 0x81, SC_VALIDATE };
        uint8_t resp[16];
        int rlen = 0;
        int r = send_recv(mc, cmd, sizeof(cmd), resp, &rlen, sizeof(resp));
        if (r != 0)
            continue;
        if (rlen < 5)
            continue;
        if (resp[4] != RESP_CHANGED)  /* != 0x66 means card present */
            return 0;
    }
    return -1;
}

static int card_set_term_code(ps3mca_ctx_t *mc)
{
    for (int retry = 0; retry < 5; retry++) {
        uint8_t cmd[5] = { 0x81, SC_SET_TERM_CODE, 0x5a };
        uint8_t resp[16];
        int rlen = 0;
        int r = send_recv(mc, cmd, sizeof(cmd), resp, &rlen, sizeof(resp));
        if (r != 0)
            continue;
        if (rlen < 5)
            continue;
        if (resp[4] == RESP_OK_BYTE)
            return 0;
    }
    return -1;
}

static int card_get_specs(ps3mca_ctx_t *mc)
{
    for (int retry = 0; retry < 5; retry++) {
        uint8_t cmd[13] = { 0x81, SC_GET_SPECS, 0x5a };
        uint8_t resp[32];
        int rlen = 0;
        int r = send_recv(mc, cmd, sizeof(cmd), resp, &rlen, sizeof(resp));
        if (r != 0)
            continue;
        if (rlen < 13)
            continue;
        if (resp[12] != RESP_OK_BYTE)
            continue;

        uint8_t edc = calc_edc(&resp[3], 8);
        if (edc != resp[11]) {
            fprintf(stderr, "[ps3mca] GetSpecs EDC mismatch: calc=%02x wire=%02x\n",
                    edc, resp[11]);
            continue;
        }

        mc->page_size  = r16(&resp[3]);
        mc->block_size = r16(&resp[5]);
        mc->card_flags = resp[2];
        mc->page_count = r32(&resp[7]);  /* raw value IS page count, not bytes */

        fprintf(stderr, "[ps3mca] card specs: %u pages, %u B/page, "
                        "%u pages/block, flags=0x%02x\n",
                mc->page_count, mc->page_size, mc->block_size,
                mc->card_flags);
        return 0;
    }
    return -1;
}

/* -------------------------------------------------------------------------
 * Page read/write protocol
 *
 * Read:
 *   1. Initiate:  [0x81, 0x23, page(LE32), edc]  (9 bytes)
 *   2. For each 128-byte chunk of page:
 *        Send:  [0x81, 0x43, 128] (134 bytes total, padded)
 *        Recv:  data in resp[4..131], EDC check with resp[132]
 *   3. If ECC enabled: send [0x81, 0x43, sparesize], recv ECC data
 *   4. Finalize: [0x81, 0x81] (4 bytes)
 *
 * Write:
 *   1. Initiate:  [0x81, 0x22, page(LE32), edc]  (9 bytes)
 *   2. For each 128-byte chunk:
 *        Send:  [0x81, 0x42, 128, data128, edc] (134 bytes)
 *   3. If ECC enabled: send [0x81, 0x42, sparesize, ecc_data, edc]
 *   4. Finalize: [0x81, 0x81] (4 bytes)
 * ---------------------------------------------------------------------- */

#define CHUNK_SIZE  128

/* One page by AA 52, as Sony's PS3 library reads, for an emulator acting as the adaptor (it
 * leaves 81 23 unanswered). Its reply carries 528 bytes after the 55 5A header, but a PRO2 sends
 * only 526: spare bytes 10 and 11 are missing (measured 2026-12-02; the 10 that come matched the
 * ECC computed from the data). Those two are filled in from the data, so the ECC still checks and
 * corrects the first three 128-byte chunks and the start of the last one. */
static int bridge_read(ps3mca_ctx_t *mc, uint32_t page, uint8_t *data, uint8_t *spare)
{
    uint8_t q[9] = { 0xaa, 0x52, 0x03, 0, 0, 0, 0, 0x55, 0x2b }, a[USBIO_BUFFER_SIZE];
    int n = 0, got = 0;
    const int full = 4 + MC_PAGE_SIZE + SPARE_SIZE, part = full - 6;

    if (ps3mca_cancel && ps3mca_cancel())
        return -ECANCELED;
    w32(&q[3], page);
    if (libusb_bulk_transfer(mc->dev, PS3MCA_EP_OUT, q, sizeof(q), &n, 1000) != 0 ||
        libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, a, sizeof(a), &n, 1500) != 0)
        return -EIO;
    while (n < part && libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, a + n, 64, &got, 200) == 0 && got)
        n += got;                   /* in case it comes in more than one transfer */
    if (n < part || a[0] != 0x55 || a[1] != 0x5a || r16(&a[2]) != MC_PAGE_SIZE + SPARE_SIZE)
        return -EIO;
    memcpy(data, a + 4, MC_PAGE_SIZE);
    ecc_compute(data, spare);
    if (n < full) {
        static const uint8_t ff[10] = { 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff };
        if (memcmp(a + 4 + MC_PAGE_SIZE, ff, 10) == 0)
            memset(spare, 0xff, SPARE_SIZE);        /* an erased page */
    }
    memcpy(spare, a + 4 + MC_PAGE_SIZE, n >= full ? SPARE_SIZE : 10);
    return 0;
}

/* One page by AA 57, as Sony's PS3 library writes (AA 57 03 <page LE32> <528 bytes> 55 2B; the
 * frame is from the library's code, see sd2psXtd's MCA notes). Measured on a MemCard PRO2,
 * 2026-12-04: 55 5A in about 1.2 ms; the page reads back as written; it overwrites without an
 * erase; and it keeps the error-check bytes it computes itself, not the ones sent. */
static int bridge_write(ps3mca_ctx_t *mc, uint32_t page, const uint8_t *data, const uint8_t *spare)
{
    uint8_t q[3 + 4 + MC_PAGE_SIZE + SPARE_SIZE + 2] = { 0xaa, 0x57, 0x03 }, a[64];
    int n = 0;

    w32(&q[3], page);
    memcpy(q + 7, data, MC_PAGE_SIZE);
    memcpy(q + 7 + MC_PAGE_SIZE, spare, SPARE_SIZE);
    q[sizeof(q) - 2] = 0x55;
    q[sizeof(q) - 1] = 0x2b;
    if (libusb_bulk_transfer(mc->dev, PS3MCA_EP_OUT, q, sizeof(q), &n, 2000) != 0 || n != (int)sizeof(q) ||
        libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, a, sizeof(a), &n, 3000) != 0)
        return -EIO;
    return n == 2 && a[0] == 0x55 && a[1] == 0x5a ? 0 : -EIO;
}

/* The page count for an emulator acting as the adaptor: GetSpecs gave 64 on an 8 MB PRO2 card,
 * apparently megabits. The superblock decides when there is one. 0, or -1 if unknown. */
static int bridge_size(ps3mca_ctx_t *mc)
{
    uint8_t p[MC_PAGE_SIZE], spare[SPARE_SIZE];
    ps2fs_superblock_t sb;
    uint32_t mbit = mc->page_count * 256, from_sb = 0;

    for (int t = 0; t < 3; t++)
        if (bridge_read(mc, 0, p, spare) == 0) {
            if (ecc_check(p, spare) >= 0 && superblock_parse(p, &sb, NULL) == 0 &&
                sb.page_len == MC_PAGE_SIZE && sb.pages_per_cluster)
                from_sb = sb.clusters_per_card * sb.pages_per_cluster;
            break;
        }
    mc->page_count = from_sb ? from_sb : mbit;
    if (from_sb && from_sb != mbit)
        fprintf(stderr, "[ps3mca] size: %u pages by the superblock, GetSpecs suggested %u\n", from_sb, mbit);
    return mc->page_count >= 16384 && mc->page_count <= 262144 &&
           !(mc->page_count & (mc->page_count - 1)) ? 0 : -1;
}

/* A page and its spare bytes, 528 bytes, in three pieces of 176 instead of 4 x 128 + 16: two
 * request/answer pairs fewer. Measured on a Sony card in the Sony adaptor, 2026-12-05: 5.41 ms a
 * page instead of 5.98 (a full 8 MB backup 89 s instead of 98), the same bytes. Each request takes
 * one at a time (several queued confuse the adaptor), and one costs ~0.2 ms besides ~8 us a byte,
 * the card's own link. 176 + 6 is near the most a frame's length byte holds. Only cards that answer
 * like Sony's, the only ones measured; any failure falls back to 128-byte pieces for good. */
#define LONG_PIECE 176
static int page_read_long(ps3mca_ctx_t *mc, uint32_t page, uint8_t *data, uint8_t *spare)
{
    uint8_t all[MC_PAGE_SIZE + SPARE_SIZE], cmd[LONG_PIECE + 6], resp[LONG_PIECE + 16];
    int rlen = 0, r;

    memset(cmd, 0, sizeof(cmd));
    cmd[0] = 0x81;
    cmd[1] = SC_READ_PAGE_INIT;
    w32(&cmd[2], page);
    cmd[6] = calc_edc(&cmd[2], 4);
    if ((r = send_recv(mc, cmd, 9, resp, &rlen, sizeof(resp))) != 0)
        return r;
    if (rlen < 9 || resp[8] != RESP_OK_BYTE)
        return -EIO;
    for (int done = 0; done < (int)sizeof(all); done += LONG_PIECE) {
        memset(cmd, 0, sizeof(cmd));
        cmd[0] = 0x81;
        cmd[1] = SC_READ_CHUNK;
        cmd[2] = LONG_PIECE;
        if ((r = send_recv(mc, cmd, LONG_PIECE + 6, resp, &rlen, sizeof(resp))) != 0)
            return r;
        if (rlen < LONG_PIECE + 6 || resp[LONG_PIECE + 5] != RESP_OK_BYTE ||
            calc_edc(&resp[4], LONG_PIECE) != resp[LONG_PIECE + 4])
            return -EIO;
        memcpy(all + done, &resp[4], LONG_PIECE);
    }
    const uint8_t fin[4] = { 0x81, SC_FINALIZE };
    if ((r = send_recv(mc, fin, sizeof(fin), resp, &rlen, sizeof(resp))) != 0)
        return r;
    if (rlen < 4 || resp[3] != RESP_OK_BYTE)
        return -EIO;
    memcpy(data, all, MC_PAGE_SIZE);
    memcpy(spare, all + MC_PAGE_SIZE, SPARE_SIZE);
    return 0;
}

static int page_data_read(ps3mca_ctx_t *mc, uint32_t page_num,
                          uint8_t *data_buf, uint8_t *ecc_buf)
{
    if (mc->bridge)
        return bridge_read(mc, page_num, data_buf, ecc_buf);
    if (!mc->short_reads && (mc->card_flags & CF_USE_ECC) && mc->page_size == MC_PAGE_SIZE &&
        strcmp(mc->maker, "sony") == 0) {
        int r = page_read_long(mc, page_num, data_buf, ecc_buf);
        if (r == 0 || r == -ECANCELED || atomic_load(&mc->removed))
            return r;
        mc->short_reads = 1;
        fprintf(stderr, "[ps3mca] long reads failed on page %u; reading in 128-byte pieces\n", page_num);
    }

    int count = mc->page_size / CHUNK_SIZE;
    int sparesize = mc->page_size >> 5;  /* page_size / 32 */

    /* Phase 1: initiate read */
    {
        uint8_t cmd[9];
        memset(cmd, 0, sizeof(cmd));
        cmd[0] = 0x81;
        cmd[1] = SC_READ_PAGE_INIT;
        w32(&cmd[2], page_num);
        cmd[6] = calc_edc(&cmd[2], 4);

        uint8_t resp[16];
        int rlen = 0;
        int r = send_recv(mc, cmd, sizeof(cmd), resp, &rlen, sizeof(resp));
        if (r != 0) return r;
        if (rlen < 9 || resp[8] != RESP_OK_BYTE)
            return -EIO;
    }

    /* Phase 2: read data chunks */
    for (int i = 0; i < count; i++) {
        uint8_t chunk_cmd[134];
        memset(chunk_cmd, 0, sizeof(chunk_cmd));
        chunk_cmd[0] = 0x81;
        chunk_cmd[1] = SC_READ_CHUNK;
        chunk_cmd[2] = CHUNK_SIZE;

        int r = send_frame(mc, chunk_cmd, 134);
        if (r != 0) return r;

        uint8_t resp[160];
        int rlen = 0;
        r = recv_frame(mc, resp, &rlen, sizeof(resp));
        if (r != 0) return r;
        if (rlen < 134) return -EIO;
        if (resp[133] != RESP_OK_BYTE) return -EIO;

        uint8_t edc = calc_edc(&resp[4], 128);
        if (edc != resp[132]) return -EIO;

        memcpy(data_buf + i * CHUNK_SIZE, &resp[4], CHUNK_SIZE);
    }

    /* Phase 3: read ECC spare data */
    if (mc->card_flags & CF_USE_ECC) {
        uint8_t ecc_cmd[6 + SPARE_SIZE];
        memset(ecc_cmd, 0, sizeof(ecc_cmd));
        ecc_cmd[0] = 0x81;
        ecc_cmd[1] = SC_READ_CHUNK;
        ecc_cmd[2] = (uint8_t)sparesize;

        int r = send_frame(mc, ecc_cmd, sparesize + 6);
        if (r != 0) return r;

        uint8_t resp[32];
        int rlen = 0;
        r = recv_frame(mc, resp, &rlen, sizeof(resp));
        if (r != 0) return r;
        if (rlen < (sparesize + 6)) return -EIO;
        if (resp[sparesize + 5] != RESP_OK_BYTE) return -EIO;

        uint8_t edc = calc_edc(&resp[4], sparesize);
        if (edc != resp[sparesize + 4]) return -EIO;

        memcpy(ecc_buf, &resp[4], sparesize);
    }

    /* Phase 4: finalize */
    {
        uint8_t final_cmd[4] = { 0x81, SC_FINALIZE };
        uint8_t resp[16];
        int rlen = 0;
        int r = send_recv(mc, final_cmd, sizeof(final_cmd), resp, &rlen, sizeof(resp));
        if (r != 0) return r;
        if (rlen < 4 || resp[3] != RESP_OK_BYTE)
            return -EIO;
    }

    return 0;
}

/* Send a command and require the card's 0x5a in the last response byte. */
static int cmd_ok(ps3mca_ctx_t *mc, const uint8_t *cmd, int len)
{
    uint8_t resp[160];
    int rlen = 0;
    int r = send_recv(mc, cmd, len, resp, &rlen, sizeof(resp));
    if (r != 0)
        return r;
    return rlen == len && resp[len - 1] == RESP_OK_BYTE ? 0 : -EIO;
}

/* One attempt only: NAND pages must not be programmed twice between erases. */
static int page_data_write(ps3mca_ctx_t *mc, uint32_t page_num,
                           const uint8_t *data, const uint8_t *spare)
{
    if (mc->readonly)
        return -EROFS;
    if (atomic_load(&mc->removed))
        return -ENODEV;
    if (mc->bridge) {
        if (mc->blank_jb && page_num / mc->block_size == mc->blank_jb - 1)
            mc->blank_jb = 0;               /* no longer known blank, whatever is written */
        int e = bridge_write(mc, page_num, data, spare);
        if (e != 0)
            fprintf(stderr, "[ps3mca] write failed, page %u\n", page_num);
        return e;
    }
    uint8_t cmd[134] = { 0x81, SC_WRITE_PAGE_INIT };
    w32(&cmd[2], page_num);
    cmd[6] = calc_edc(&cmd[2], 4);
    int r = cmd_ok(mc, cmd, 9);

    for (int i = 0; r == 0 && i < MC_PAGE_SIZE / CHUNK_SIZE; i++) {
        memset(cmd, 0, sizeof(cmd));
        cmd[0] = 0x81;
        cmd[1] = SC_WRITE_CHUNK;
        cmd[2] = CHUNK_SIZE;
        memcpy(&cmd[3], data + i * CHUNK_SIZE, CHUNK_SIZE);
        cmd[131] = calc_edc(&cmd[3], CHUNK_SIZE);
        r = cmd_ok(mc, cmd, 134);
    }
    if (r == 0 && (mc->card_flags & CF_USE_ECC)) {
        memset(cmd, 0, sizeof(cmd));
        cmd[0] = 0x81;
        cmd[1] = SC_WRITE_CHUNK;
        cmd[2] = SPARE_SIZE;
        memcpy(&cmd[3], spare, SPARE_SIZE);
        cmd[3 + SPARE_SIZE] = calc_edc(&cmd[3], SPARE_SIZE);
        r = cmd_ok(mc, cmd, SPARE_SIZE + 6);
    }
    if (r == 0) {
        const uint8_t fin[4] = { 0x81, SC_FINALIZE };
        r = cmd_ok(mc, fin, 4);
    }
    if (r != 0)
        fprintf(stderr, "[ps3mca] write failed, page %u\n", page_num);
    return r;
}

static int block_erase(ps3mca_ctx_t *mc, uint32_t block)
{
    if (mc->readonly)
        return -EROFS;
    /* Every write starts with an erase, so this is the gate for all of them. */
    if (still_here(mc) != 0)
        return -ENODEV;
    if (mc->bridge) {               /* no erase command there: blank pages written instead */
        uint8_t ff[MC_PAGE_SIZE], spare[SPARE_SIZE];
        int r = 0;
        memset(ff, 0xff, sizeof(ff));
        ecc_compute(ff, spare);
        /* Last page first: a stop part way leaves page 0 as it was. For the journal block that
         * means its two marks read (mark, blank), which the journal discards as unfinished;
         * blanking page 0 first could leave (blank, mark), which reads as damaged. */
        for (uint32_t i = mc->block_size; r == 0 && i-- > 0; )
            r = page_data_write(mc, block * mc->block_size + i, ff, spare);
        if (r != 0)
            fprintf(stderr, "[ps3mca] erase failed, block %u\n", block);
        return r;
    }
    uint8_t cmd[9] = { 0x81, SC_ERASE_BLOCK };
    w32(&cmd[2], block * mc->block_size);    /* an erase block of the card's own size */
    cmd[6] = calc_edc(&cmd[2], 4);
    const uint8_t confirm[4] = { 0x81, SC_ERASE_CONFIRM };
    const uint8_t wait[4]    = { 0x81, SC_ERASE_WAIT };

    int r = cmd_ok(mc, cmd, 9);
    if (r == 0)
        r = cmd_ok(mc, confirm, 4);
    if (r == 0) {
        for (int i = 0; i < 100; i++)
            if ((r = cmd_ok(mc, wait, 4)) == 0)
                break;
    }
    if (r != 0)
        fprintf(stderr, "[ps3mca] erase failed, block %u\n", block);
    return r;
}

/* -------------------------------------------------------------------------
 * MagicGate authentication
 *
 * Matches the auth flow from ps3mca-tool's Card_Authentificate() in mcio.c.
 *
 * The auth uses sub-commands under base 0xF0 (and auth reset under 0xF3):
 *
 *   Simple command  (CardAuth_Cmd):       mc_data = [0x81, 0xF0, subcmd, 0, 0]
 *   Read 8 bytes    (CardAuth_Cmd_Read):  mc_data = [0x81, 0xF0, subcmd, zeros(11)]
 *                                          response mc_data[4..11] = 8 bytes (byte-swapped)
 *   Write 8 bytes   (CardAuth_Cmd_Write): mc_data = [0x81, 0xF0, subcmd,
 *                                                      byte_swapped_data(8),
 *                                                      edc, zeros(2)]
 *
 * The 3DES operations live in mecha_emu.c; keys come from the user's ini.
 * ---------------------------------------------------------------------- */

/* Auth sub-commands for 0xF0 base */
#define AUTH_INIT          0x00
#define AUTH_READ_IV       0x01
#define AUTH_READ_MATERIAL 0x02
#define AUTH_NEXT          0x03
#define AUTH_READ_NONCE    0x04
#define AUTH_CONTINUE      0x05
#define AUTH_WRITE_CHAL3   0x06
#define AUTH_WRITE_CHAL2   0x07
#define AUTH_STEP_08       0x08
#define AUTH_STEP_09       0x09
#define AUTH_STEP_0A       0x0A
#define AUTH_WRITE_CHAL1   0x0B
#define AUTH_STEP_0C       0x0C
#define AUTH_STEP_0D       0x0D
#define AUTH_STEP_0E       0x0E
#define AUTH_READ_RESP1    0x0F
#define AUTH_STEP_10       0x10
#define AUTH_READ_RESP2    0x11
#define AUTH_STEP_12       0x12
#define AUTH_READ_RESP3    0x13
#define AUTH_STEP_14       0x14

#define SC_AUTH_BASE       0xF0
#define SC_AUTH_KEY_CHANGE 0xF7

/* Write 8 bytes byte-reversed, append EDC, pad to total_len bytes */
static void prep_auth_write(uint8_t *buf, int total_len,
                            const uint8_t *data8)
{
    memset(buf, 0, total_len);
    buf[0] = 0x81;
    buf[1] = SC_AUTH_BASE;
    /* memrcpy: data byte 7 goes to buf[3], 6 to buf[4], ... 0 to buf[10] */
    for (int i = 0; i < 8; i++)
        buf[3 + i] = data8[7 - i];
    buf[11] = calc_edc(&buf[3], 8);
}

/* ---- Auth protocol helpers ---- */

/* Simple command: send [0x81, cmd, subcmd, 0, 0], check header only */
static int card_auth_cmd(ps3mca_ctx_t *mc, uint8_t cmd, uint8_t subcmd)
{
    uint8_t buf[5];
    memset(buf, 0, sizeof(buf));
    buf[0] = 0x81;
    buf[1] = cmd;
    buf[2] = subcmd;

    uint8_t resp[16];
    int rlen = 0;
    int r = send_recv(mc, buf, sizeof(buf), resp, &rlen, sizeof(resp));
    return (r == 0) ? 0 : -1;
}

/* Read 8 bytes: send 14-byte payload, receive 8 bytes (byte-swapped) in data_out */
static int card_auth_cmd_read(ps3mca_ctx_t *mc, uint8_t cmd, uint8_t subcmd,
                              uint8_t *data_out)
{
    uint8_t buf[14];
    memset(buf, 0, sizeof(buf));
    buf[0] = 0x81;
    buf[1] = cmd;
    buf[2] = subcmd;

    uint8_t resp[16];
    int rlen = 0;
    int r = send_recv(mc, buf, sizeof(buf), resp, &rlen, sizeof(resp));
    if (r != 0) return -1;
    if (rlen < 12) return -1;

    /* Byte-swap: resp[4..11] → data_out[0..7] reversed */
    for (int i = 0; i < 8; i++)
        data_out[i] = resp[11 - i];
    return 0;
}

/* Write 8 bytes: payload = [0x81, cmd, subcmd, byte_swapped_data(8), edc, 0, 0] */
static int card_auth_cmd_write(ps3mca_ctx_t *mc, uint8_t cmd, uint8_t subcmd,
                               const uint8_t *data8)
{
    uint8_t buf[14];
    prep_auth_write(buf, sizeof(buf), data8);
    buf[1] = cmd;
    buf[2] = subcmd;

    uint8_t resp[16];
    int rlen = 0;
    int r = send_recv(mc, buf, sizeof(buf), resp, &rlen, sizeof(resp));
    return (r == 0) ? 0 : -1;
}

/* ---- Auth reset ---- */

static int card_auth_reset(ps3mca_ctx_t *mc)
{
    for (int retry = 0; retry < 5; retry++) {
        uint8_t cmd[5] = { 0x81, SC_AUTH_RESET, 0x00 };
        uint8_t resp[16];
        int rlen = 0;
        int r = send_recv(mc, cmd, sizeof(cmd), resp, &rlen, sizeof(resp));
        if (r == 0)
            return 0;
    }
    return -EIO;
}

/* ---- Full auth sequence ---- */

static int card_authenticate(ps3mca_ctx_t *mc)
{
    uint8_t CardIV[8], CardMaterial[8], CardNonce[8];
    uint8_t MechaChallenge1[8], MechaChallenge2[8], MechaChallenge3[8];
    uint8_t CardResponse1[8], CardResponse2[8], CardResponse3[8];

    /* Fixed mecha nonce — matches reference */
    uint8_t MechaNonce[8] = { 0xde, 0xad, 0xc0, 0xde,
                              0xde, 0xad, 0xc0, 0xde };

    int r = -1, auth_retry = 0;

    DPRINTF("authenticating\n");

    while (auth_retry++ < 5) {
        /* ---- Mechacon reset ---- */
        meResetCryptoContext();

        /* ---- Auth reset ---- */
        card_auth_reset(mc);

        /* ---- Key slot. The card remembers it until it loses power. ---- */
        if (mc->slot >= 0)
            card_auth_cmd(mc, SC_AUTH_KEY_CHANGE, (uint8_t)mc->slot);

        /* ---- Step 0x00: auth init ---- */
        card_auth_cmd(mc, SC_AUTH_BASE, AUTH_INIT);

        /* ---- Step 0x01: read CardIV ---- */
        r = card_auth_cmd_read(mc, SC_AUTH_BASE, AUTH_READ_IV, CardIV);
        if (r != 0) {
            fprintf(stderr, "[ps3mca]   auth step 0x01 (read IV) FAILED\n");
            continue;
        }

        /* ---- Step 0x02: read CardMaterial ---- */
        r = card_auth_cmd_read(mc, SC_AUTH_BASE, AUTH_READ_MATERIAL, CardMaterial);
        if (r != 0) {
            fprintf(stderr, "[ps3mca]   auth step 0x02 (read material) FAILED\n");
            continue;
        }

        /* ---- Step 0x03: mechacon: compute unique key ---- */
        meCardCalcUniqueKey(CardIV, CardMaterial);
        card_auth_cmd(mc, SC_AUTH_BASE, AUTH_NEXT);

        /* ---- Step 0x04: read CardNonce ---- */
        r = card_auth_cmd_read(mc, SC_AUTH_BASE, AUTH_READ_NONCE, CardNonce);
        if (r != 0) {
            fprintf(stderr, "[ps3mca]   auth step 0x04 (read nonce) FAILED\n");
            continue;
        }

        /* ---- Step 0x05: continue auth ---- */
        card_auth_cmd(mc, SC_AUTH_BASE, AUTH_CONTINUE);

        /* ---- Mechacon: generate challenges ---- */
        meCardGenerateChallenge(CardIV, CardNonce, MechaNonce,
                                MechaChallenge1, MechaChallenge2,
                                MechaChallenge3);

        /* ---- Steps 0x06-0x14: challenge-response exchange ---- */
        card_auth_cmd_write(mc, SC_AUTH_BASE, AUTH_WRITE_CHAL3, MechaChallenge3);
        card_auth_cmd_write(mc, SC_AUTH_BASE, AUTH_WRITE_CHAL2, MechaChallenge2);
        card_auth_cmd(mc, SC_AUTH_BASE, AUTH_STEP_08);
        card_auth_cmd(mc, SC_AUTH_BASE, AUTH_STEP_09);

        r = card_auth_cmd(mc, SC_AUTH_BASE, AUTH_STEP_0A);
        if (r != 0) {
            if (!mc->trying)
                fprintf(stderr, "[ps3mca]   auth step 0x0A failed — "
                            "card may use different MG keys\n");
            break;
        }

        card_auth_cmd_write(mc, SC_AUTH_BASE, AUTH_WRITE_CHAL1, MechaChallenge1);
        card_auth_cmd(mc, SC_AUTH_BASE, AUTH_STEP_0C);
        card_auth_cmd(mc, SC_AUTH_BASE, AUTH_STEP_0D);
        card_auth_cmd(mc, SC_AUTH_BASE, AUTH_STEP_0E);

        /* ---- Read card responses ---- */
        r = card_auth_cmd_read(mc, SC_AUTH_BASE, AUTH_READ_RESP1, CardResponse1);
        if (r != 0) continue;

        card_auth_cmd(mc, SC_AUTH_BASE, AUTH_STEP_10);

        r = card_auth_cmd_read(mc, SC_AUTH_BASE, AUTH_READ_RESP2, CardResponse2);
        if (r != 0) continue;

        card_auth_cmd(mc, SC_AUTH_BASE, AUTH_STEP_12);

        r = card_auth_cmd_read(mc, SC_AUTH_BASE, AUTH_READ_RESP3, CardResponse3);
        if (r != 0) continue;

        card_auth_cmd(mc, SC_AUTH_BASE, AUTH_STEP_14);

        /* ---- Mechacon: verify responses ---- */
        r = meCardVerifyResponse(CardResponse1, CardResponse2, CardResponse3);
        if (r == 0) {
            uint8_t id[16];
            memcpy(id, CardIV, 8);
            memcpy(id + 8, CardMaterial, 8);
            if (mc->known && memcmp(id, mc->id, 16) != 0) {
                fprintf(stderr, "[ps3mca] a DIFFERENT card is inserted\n");
                mc->has_card = 0;       /* refuse everything from here on */
                return -1;
            }
            memcpy(mc->id, id, 16);
            mc->known = 1;
            break;
        }
        if (!mc->trying)
            fprintf(stderr, "[ps3mca]   auth retry %d/5 failed\n", auth_retry);
    }

    if (r != 0 && !mc->trying)
        fprintf(stderr, "[ps3mca] MagicGate auth failed — card will not respond "
                        "to I/O commands\n");

    return (r == 0) ? 0 : -1;
}

/* Emulators (MMCE) answer this; the Sony and third-party cards tried did not. */
static int mmce_ping(ps3mca_ctx_t *mc)
{
    uint8_t cmd[7] = { 0x8b, 0x01, 0xff, 0xff, 0xff, 0xff, 0xff }, re[16];
    int n = 0, silent = mc->silent;

    mc->tmo = 1000;                 /* the Sony adaptor answers at once, whatever the card */
    int r = send_recv(mc, cmd, sizeof(cmd), re, &n, sizeof(re));
    mc->tmo = 0;
    if (r != 0 && mc->silent > silent && wake(mc) == 0) {
        snprintf(mc->mmce, sizeof(mc->mmce), "bridge");     /* an emulator, model unknown */
        return 1;
    }
    if (r != 0 || n != 7 || re[1] != 0xaa || re[2] != 0)
        return 0;
    snprintf(mc->mmce, sizeof(mc->mmce), "%02x%02x%02x", re[3], re[4], re[5]);
    return 1;
}

static int have_set(const char *path, const char *const names[2])
{
    for (int i = 0; i < 2; i++)
        if (loadkeys(path, names[i]) == 0)
            return 1;
    return 0;
}

/* Log in, trying what each kind of card accepts, and note what that says about it.
 * Sony cards: developer keys in slot 0. Third-party: retail keys, slot 1 only.
 * Emulators: retail keys whatever the slot. Only the first may be written. */
static void login(ps3mca_ctx_t *mc)
{
    static const char *const dev[2] = { "MG_Developer", "developer" };
    static const char *const ret[2] = { "MG_Retail", "retail" };
    int is_dev = mgkeys && (!strcmp(mgkeys, dev[0]) || !strcmp(mgkeys, dev[1]));
    int is_ret = mgkeys && (!strcmp(mgkeys, ret[0]) || !strcmp(mgkeys, ret[1]));
    int other = 0;

    mc->slot = -1;
    mc->trying = 1;
    if (card_authenticate(mc) == 0) {
        snprintf(mc->login, sizeof(mc->login), "%s", is_dev ? "developer" : is_ret ? "retail" : "configured");
        other = is_ret;
    } else if (have_set(mc->keys_path, dev) && (mc->slot = 0, card_authenticate(mc) == 0)) {
        snprintf(mc->login, sizeof(mc->login), "developer 0");
        is_dev = 1;
    } else if (have_set(mc->keys_path, ret) && (mc->slot = 1, card_authenticate(mc) == 0)) {
        snprintf(mc->login, sizeof(mc->login), "retail 1");
        other = 1;
    } else {
        loadconfig(mc->keys_path);
        mc->slot = -1;
    }
    mc->trying = 0;
    if (mc->known)
        fprintf(stderr, "[ps3mca] logged in (%s keys)\n", mc->login);
    else
        fprintf(stderr, "[ps3mca] no key set was accepted by this card\n");
    if (mc->known && !other) {
        snprintf(mc->maker, sizeof(mc->maker), "%s", is_dev ? "sony" : "unknown");
        return;
    }
    /* An emulator acting as the adaptor answers Sony's page read at once (the Sony adaptor
     * refuses it at once, 55 A4); the MMCE ping it would leave unanswered, costing 1 s. */
    if (mc->bridge || (mc->silent < 2 && wake(mc) == 0)) {
        snprintf(mc->mmce, sizeof(mc->mmce), "bridge");
        snprintf(mc->maker, sizeof(mc->maker), "mmce");
    } else if (mmce_ping(mc))
        snprintf(mc->maker, sizeof(mc->maker), "mmce");
    else
        snprintf(mc->maker, sizeof(mc->maker), "%s",
                 other && strcmp(mc->login, "retail 1") == 0 ? "third-party" : "unknown");
    mc->readonly = other || mc->mmce[0];    /* card_init() may lift it for emulators */
}

/* Leave the card as others expect to find it. */
static void restore_slot(ps3mca_ctx_t *mc)
{
    if (mc->slot <= 0 || atomic_load(&mc->removed) || card_status(mc) != 2)
        return;
    card_auth_reset(mc);
    card_auth_cmd(mc, SC_AUTH_KEY_CHANGE, 0);
}

/* -------------------------------------------------------------------------
 * Full card init sequence
 * ---------------------------------------------------------------------- */

static int card_init(ps3mca_ctx_t *mc)
{
    mc->blank_jb = 0;                       /* perhaps another card: nothing known about its journal */
    /* 1. Always authenticate when we can, even if the card still has a
     * session: it tells us which card this is (see session_recover). */
    int r = card_changed(mc);
    if (mc->have_keys)
        login(mc);
    else if (r != 0)
        card_auth_reset(mc);

    /* 2. Validate */
    r = card_validate(mc);
    if (r != 0 && mc->have_keys && card_authenticate(mc) == 0)
        r = card_validate(mc);
    if (r != 0) {
        fprintf(stderr, "[ps3mca] card validation failed — "
                        "card is not responding to commands.\n"
                        "[ps3mca] On official Sony memory cards this is expected\n"
                        "[ps3mca] without MagicGate authentication.\n");
        if (!mc->known)
            ps3mca_open_error = EACCES;
        return -ENODEV;
    }
    fprintf(stderr, "[ps3mca] card validated\n");

    /* 3. Set termination code */
    r = card_set_term_code(mc);
    if (r != 0) {
        fprintf(stderr, "[ps3mca] set termination code failed\n");
        return -EIO;
    }
    fprintf(stderr, "[ps3mca] termination code set\n");

    /* 4. Get specs */
    r = card_get_specs(mc);
    if (r != 0) {
        fprintf(stderr, "[ps3mca] get specs failed\n");
        return -ENODEV;
    }

    if (mc->bridge && bridge_size(mc) != 0) {
        fprintf(stderr, "[ps3mca] the emulator acting as the adaptor gave no usable card size\n");
        return -ENOTSUP;
    }

    /* Third-party cards that logged in and so have an identity can be written, whether they
     * erase 16 pages at a time or 32 (larger cards; see ps3mca_write_block). */
    if (strcmp(mc->maker, "third-party") == 0 && mc->known)
        mc->readonly = 0;
    if (mc->page_size != MC_PAGE_SIZE || mc->page_count == 0 ||
        (mc->block_size != MC_PAGES_PER_BLOCK && mc->block_size != 2 * MC_PAGES_PER_BLOCK)) {
        fprintf(stderr, "[ps3mca] unsupported card geometry\n");
        return -ENOTSUP;
    }

    /* Measured on a MemCard PRO2: standard blocks, and a switch looks like a removal. Also when
     * the emulator is itself the adaptor: pages are then written by AA 57 (bridge_write). */
    if (strcmp(mc->maker, "mmce") == 0 && mc->known && mc->block_size == MC_PAGES_PER_BLOCK &&
        mc->page_count == 16384)
        mc->readonly = 0;
    mc->card_type = 2;  /* PS2 card */
    mc->has_card   = 1;
    return 0;
}

/* -------------------------------------------------------------------------
 * vtable implementations
 * ---------------------------------------------------------------------- */

/* Cards sometimes drop their session. Log in again, but only to the very
 * same card; one without MagicGate cannot be identified, so is not retried. */
static int session_recover(ps3mca_ctx_t *mc)
{
    uint8_t junk[USBIO_BUFFER_SIZE];
    int got;

    mc->blank_jb = 0;                       /* after a lost session, nothing is assumed about the card */

    if (!mc->known || !mc->has_card)
        return -EIO;
    usleep(100000);                 /* let a removal event arrive first */
    if (still_here(mc) != 0)
        return -ENODEV;
    fprintf(stderr, "[ps3mca] card stopped responding; reconnecting\n");
    /* discard late replies so requests and responses stay in step */
    while (libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, junk, sizeof(junk), &got, 50) == 0)
        ;
    for (int t = 0; t < 3 && mc->has_card; t++) {
        usleep(50000);
        card_changed(mc);
        if (still_here(mc) != 0)
            return -ENODEV;
        if (card_authenticate(mc) == 0 && card_validate(mc) == 0 &&
            card_set_term_code(mc) == 0 && still_here(mc) == 0) {
            fprintf(stderr, "[ps3mca] reconnected\n");
            return 0;
        }
    }
    return -EIO;
}

static int ps3mca_read_raw(void *ctx, uint32_t page, uint8_t *data, uint8_t *spare)
{
    ps3mca_ctx_t *mc = ctx;
    int r = -EIO;

    if (!mc->has_card || atomic_load(&mc->removed))
        return -ENODEV;
    if (page >= mc->page_count)
        return -EINVAL;
    memset(spare, 0, SPARE_SIZE);
    for (int s = 0; s < 2 && r != 0; s++) {
        if (s && session_recover(mc) != 0)
            break;
        for (int t = 0; t < 3 && r != 0; t++)
            r = page_data_read(mc, page, data, spare);
    }
    return r;
}

static int ps3mca_read_page(void *ctx, uint32_t page, uint8_t *buf)
{
    ps3mca_ctx_t *mc = ctx;
    uint8_t spare[SPARE_SIZE];

    for (int t = 0; t < 5; t++) {
        int r = ps3mca_read_raw(mc, page, buf, spare);
        if (r != 0)
            return r;
        uint8_t erased = (mc->card_flags & CF_ERASE_ZEROES) ? 0x00 : 0xff;
        if (!(mc->card_flags & CF_USE_ECC) || spare[SPARE_SIZE - 1] == erased)
            return 0;
        r = ecc_check(buf, spare);
        if (r == 0 || (r > 0 && t == 4))
            return 0;
    }
    fprintf(stderr, "[ps3mca] uncorrectable ECC error, page %u\n", page);
    return -EBADMSG;
}

/* Erase and program one erase block of the card's size (mc->block_size pages). */
static int program_block(ps3mca_ctx_t *mc, uint32_t block, const uint8_t *data)
{
    uint8_t spare[SPARE_SIZE], back[MC_PAGE_SIZE];
    uint32_t n = mc->block_size;
    /* An emulator acting as the adaptor overwrites each page; erasing first would double the writes. */
    int r = mc->bridge ? (mc->readonly ? -EROFS : still_here(mc)) : block_erase(mc, block);

    for (uint32_t i = 0; r == 0 && i < n; i++) {
        ecc_compute(data + i * MC_PAGE_SIZE, spare);
        r = page_data_write(mc, block * n + i, data + i * MC_PAGE_SIZE, spare);
    }
    for (uint32_t i = 0; r == 0 && ps3mca_readback && i < n; i++) {
        r = ps3mca_read_page(mc, block * n + i, back);
        if (r == 0 && memcmp(back, data + i * MC_PAGE_SIZE, MC_PAGE_SIZE) != 0) {
            fprintf(stderr, "[ps3mca] verify mismatch, block %u page %u\n", block, i);
            r = -EIO;
        }
    }
    return r;
}

/* Journalled in the console's own format, so a PS2 can also finish a write
 * interrupted here: copy in jb1, target number in jb2 page 0, and "copy is
 * complete" in jb2 page 1. jb2 fully erased means nothing is pending. */
static int write_whole(ps3mca_ctx_t *mc, uint32_t block, const uint8_t *data, uint32_t jb1, uint32_t jb2);

/* 16 pages. On a card that erases 32, the other 16 of the erase block are kept as they
 * are on the card: read with their ECC applied, as the caller reads, so what was last read
 * is what is written back. */
static int ps3mca_write_block(void *ctx, uint32_t lblock, const uint8_t *ldata,
                              uint32_t jb1, uint32_t jb2)
{
    ps3mca_ctx_t *mc = ctx;
    uint8_t whole[2 * MC_BLOCK_SIZE];

    if (mc->block_size == MC_PAGES_PER_BLOCK)
        return write_whole(mc, lblock, ldata, jb1, jb2);
    if (mc->block_size != 2 * MC_PAGES_PER_BLOCK)
        return -ENOTSUP;
    if (!mc->writable || mc->readonly)
        return -EROFS;
    if (lblock >= mc->page_count / MC_PAGES_PER_BLOCK)
        return -EINVAL;
    uint32_t other = lblock ^ 1;
    for (uint32_t i = 0; i < MC_PAGES_PER_BLOCK; i++) {
        int r = ps3mca_read_page(mc, other * MC_PAGES_PER_BLOCK + i,
                                 whole + (other & 1) * MC_BLOCK_SIZE + i * MC_PAGE_SIZE);
        if (r != 0)
            return r == -EBADMSG ? -EIO : r;
    }
    memcpy(whole + (lblock & 1) * MC_BLOCK_SIZE, ldata, MC_BLOCK_SIZE);
    return write_whole(mc, lblock / 2, whole, jb1, jb2);
}

static int ps3mca_write_eblock(void *ctx, uint32_t block, const uint8_t *data, uint32_t jb1, uint32_t jb2)
{
    return write_whole(ctx, block, data, jb1, jb2);
}

/* Erase jb2. On an emulator acting as the adaptor that is 16 page writes, so it is skipped when
 * jb2 is still blank from our own last erase: every page write to it since, a lost session or
 * a failed erase forgets that. Still the gate for writing (read-only, removed). */
static int journal_clear(ps3mca_ctx_t *mc, uint32_t jb2)
{
    if (mc->bridge && mc->blank_jb == jb2 + 1) {
        if (mc->readonly)
            return -EROFS;
        return still_here(mc) != 0 ? -ENODEV : 0;
    }
    int r = block_erase(mc, jb2);
    if (r == 0 && mc->bridge)
        mc->blank_jb = jb2 + 1;
    return r;
}

/* One erase block of the card's size; block, jb1 and jb2 in erase blocks. */
static int write_whole(ps3mca_ctx_t *mc, uint32_t block, const uint8_t *data, uint32_t jb1, uint32_t jb2)
{
    uint8_t mark[MC_PAGE_SIZE] = {0}, spare[SPARE_SIZE];
    uint32_t nblocks = mc->page_count / mc->block_size;

    if (!mc->writable || mc->readonly)
        return -EROFS;
    if (block >= nblocks || block == jb1 || block == jb2)
        if (jb1 || jb2 || block >= nblocks)
            return -EINVAL;
    if (!jb1 && !jb2) {
        int e = -EIO;
        for (int t = 0; t < 3 && e != 0; t++) {
            if (t && session_recover(mc) != 0)
                break;
            e = program_block(mc, block, data);
        }
        return e;
    }

    w32(mark, block | 0x80000000u);
    ecc_compute(mark, spare);

    /* Before the page-1 mark lands the target is untouched, so retrying
     * from a fresh jb2 erase is safe. */
    int r = -EIO;
    for (int t = 0; t < 3 && r != 0; t++) {
        if (t && session_recover(mc) != 0)
            break;
        r = journal_clear(mc, jb2);
        if (r == 0) r = page_data_write(mc, jb2 * mc->block_size, mark, spare);
        if (r == 0) r = program_block(mc, jb1, data);
        if (r == 0) r = page_data_write(mc, jb2 * mc->block_size + 1, mark, spare);
    }
    if (r != 0)
        return r;

    r = -EIO;
    for (int t = 0; t < 3 && r != 0; t++) {
        if (t && session_recover(mc) != 0)
            break;
        r = program_block(mc, block, data);
    }
    if (r != 0) {
        fprintf(stderr, "[ps3mca] block %u could not be written; its contents "
                        "are kept in the card's journal\n", block);
        return r;
    }
    r = journal_clear(mc, jb2);
    if (r != 0 && session_recover(mc) == 0)
        r = journal_clear(mc, jb2);
    return r;
}

/* Erase the journal once the caller has replayed it. */
static int ps3mca_recover(void *ctx, uint32_t jb1, uint32_t jb2)
{
    (void)jb1;
    ps3mca_ctx_t *mc = ctx;
    if (!mc->writable || mc->readonly)
        return -EROFS;
    mc->blank_jb = 0;                       /* the caller found it written: a real erase */
    return journal_clear(mc, jb2);
}

static int ps3mca_gone(void *ctx)
{
    ps3mca_ctx_t *mc = ctx;
    return atomic_load(&mc->removed);
}

static int ps3mca_sync(void *ctx)
{
    (void)ctx;
    return 0;
}

static uint32_t ps3mca_get_page_count(void *ctx)
{
    ps3mca_ctx_t *mc = (ps3mca_ctx_t *)ctx;
    return mc->page_count;
}

static void ps3mca_describe(void *ctx, mc_desc_t *d)
{
    /* Part of every card ID: never change it (not even with the project's name), or all IDs change. */
    static const char label[] = "ps2mc card id 1";
    ps3mca_ctx_t *mc = ctx;
    uint8_t in[sizeof(label) + 16], h[32];

    memset(d, 0, sizeof(*d));
    d->hw = 1;
    d->ecc = !!(mc->card_flags & CF_USE_ECC);
    d->erased = (mc->card_flags & CF_ERASE_ZEROES) ? 0x00 : 0xff;
    d->card_type = mc->card_type;
    d->readonly = mc->readonly;
    d->erase_pages = mc->block_size;
    d->is_volatile = strcmp(mc->maker, "mmce") == 0;
    memcpy(d->maker, mc->maker, sizeof(d->maker));
    memcpy(d->login, mc->login, sizeof(d->login));
    memcpy(d->mmce, mc->mmce, sizeof(d->mmce));
    if (!mc->known)
        return;
    memcpy(in, label, sizeof(label));
    memcpy(in + sizeof(label), mc->id, 16);
    sha256(in, sizeof(in), h);
    for (int i = 0; i < 8; i++)
        snprintf(d->card_id + i * 2, 3, "%02x", h[i]);
}

int ps3mca_put_raw_block(mc_backend_t *b, uint32_t block, const uint8_t *data, const uint8_t *spare)
{
    ps3mca_ctx_t *mc = b->ctx;
    uint8_t er = (mc->card_flags & CF_ERASE_ZEROES) ? 0x00 : 0xff, d[MC_PAGE_SIZE], s[SPARE_SIZE];
    int ecc = mc->card_flags & CF_USE_ECC;

    if (!mc->writable || mc->readonly)
        return -EROFS;
    if (mc->block_size != MC_PAGES_PER_BLOCK)
        return -ENOTSUP;
    if (block >= mc->page_count / MC_PAGES_PER_BLOCK)
        return -EINVAL;
    int r = block_erase(mc, block);
    for (int i = 0; r == 0 && i < MC_PAGES_PER_BLOCK; i++) {
        const uint8_t *p = data + i * MC_PAGE_SIZE, *q = spare + i * SPARE_SIZE;
        int blank = 1;
        for (int k = 0; blank && k < MC_PAGE_SIZE; k++)
            blank = p[k] == er;
        for (int k = 0; blank && ecc && k < SPARE_SIZE; k++)
            blank = q[k] == er;
        if (!blank)
            r = page_data_write(mc, block * MC_PAGES_PER_BLOCK + i, p, q);
    }
    for (int i = 0; r == 0 && i < MC_PAGES_PER_BLOCK; i++) {
        r = ps3mca_read_raw(mc, block * MC_PAGES_PER_BLOCK + i, d, s);
        if (r == 0 && (memcmp(d, data + i * MC_PAGE_SIZE, MC_PAGE_SIZE) ||
                       (ecc && memcmp(s, spare + i * SPARE_SIZE, SPARE_SIZE))))
            r = -EIO;
    }
    return r;
}

void ps3mca_usb_info(mc_backend_t *b, int *mbps, int *hubs)
{
    ps3mca_ctx_t *mc = b->ctx;
    uint8_t ports[8];
    libusb_device *d = mc->dev ? libusb_get_device(mc->dev) : NULL;
    static const int sp[] = { 0, 1, 12, 480, 5000, 10000, 20000 };
    int s = d ? libusb_get_device_speed(d) : 0, n = d ? libusb_get_port_numbers(d, ports, 8) : 0;

    *mbps = s >= 0 && s < 7 ? sp[s] : 0;
    *hubs = n > 1 ? n - 1 : 0;
}

static void ps3mca_close(void *ctx)
{
    ps3mca_ctx_t *mc = (ps3mca_ctx_t *)ctx;

    atomic_store(&mc->stop, 1);
    if (mc->watching)
        pthread_join(mc->watcher, NULL);
    if (mc->dev) {
        restore_slot(mc);
        libusb_release_interface(mc->dev, PS3MCA_INTERFACE);
        libusb_close(mc->dev);
    }
    if (mc->usb_ctx)
        libusb_exit(mc->usb_ctx);

    free(mc);
}

/* -------------------------------------------------------------------------
 * Constructor
 * ---------------------------------------------------------------------- */

/* -------------------------------------------------------------------------
 * Which adaptor: by the USB port it is plugged into
 * ---------------------------------------------------------------------- */

const char *ps3mca_port;

/* "BUS-PORT.PORT...", as Linux names USB devices. 0, or -1 if the port is not known. */
static int port_name(libusb_device *d, char *out, size_t n)
{
    uint8_t p[8];
    int k = libusb_get_port_numbers(d, p, 8), at;

    if (k < 1)
        return -1;
    at = snprintf(out, n, "%u-%u", libusb_get_bus_number(d), p[0]);
    for (int i = 1; i < k && at > 0 && (size_t)at < n; i++)
        at += snprintf(out + at, n - at, ".%u", p[i]);
    return at > 0 && (size_t)at < n ? 0 : -1;
}

/* Numbers compared as numbers, so that 1-2 comes before 1-10. */
static int port_cmp(const char *a, const char *b)
{
    while (*a && *b) {
        if (*a >= '0' && *a <= '9' && *b >= '0' && *b <= '9') {
            unsigned long x = strtoul(a, (char **)&a, 10), y = strtoul(b, (char **)&b, 10);
            if (x != y)
                return x < y ? -1 : 1;
        } else if (*a != *b) {
            return (unsigned char)*a - (unsigned char)*b;
        } else {
            a++, b++;
        }
    }
    return (unsigned char)*a - (unsigned char)*b;
}

/* The adaptors plugged in, in port order. Returns how many (at most max), or -1. */
static int list_adaptors(libusb_context *ctx, char (*ports)[PS3MCA_PORT_LEN], libusb_device **devs, int max)
{
    libusb_device **all;
    ssize_t n = libusb_get_device_list(ctx, &all);
    int k = 0;

    if (n < 0)
        return -1;
    for (ssize_t i = 0; i < n && k < max; i++) {
        struct libusb_device_descriptor dd;
        char name[PS3MCA_PORT_LEN] = { 0 };     /* compared whole (memcmp) */
        if (libusb_get_device_descriptor(all[i], &dd) != 0 || dd.idVendor != PS3MCA_VID ||
            dd.idProduct != PS3MCA_PID || port_name(all[i], name, sizeof(name)) != 0)
            continue;
        int at = k++;
        while (at > 0 && port_cmp(ports[at - 1], name) > 0) {      /* insertion sort */
            memcpy(ports[at], ports[at - 1], PS3MCA_PORT_LEN);
            if (devs)
                devs[at] = devs[at - 1];
            at--;
        }
        memcpy(ports[at], name, PS3MCA_PORT_LEN);
        if (devs)
            devs[at] = libusb_ref_device(all[i]);
    }
    libusb_free_device_list(all, 1);
    return k;
}

/* The adaptor on that port, or the first one if port is NULL. NULL if there is none. */
static libusb_device_handle *open_adaptor(libusb_context *ctx, const char *port)
{
    char ports[PS3MCA_MAX_ADAPTORS][PS3MCA_PORT_LEN];
    libusb_device *devs[PS3MCA_MAX_ADAPTORS];
    libusb_device_handle *h = NULL;
    int n = list_adaptors(ctx, ports, devs, PS3MCA_MAX_ADAPTORS);

    for (int i = 0; i < n; i++) {
        if (!h && (!port || strcmp(port, ports[i]) == 0) && libusb_open(devs[i], &h) != 0)
            h = NULL;
        libusb_unref_device(devs[i]);
    }
    return h;
}

/* What answers on that port, judged by a standard request on endpoint 0 that never reaches the
 * card: the Sony adaptor's firmware has string descriptors (1 is "Renesas") that its device
 * descriptor does not list; a MemCard PRO2 acting as one copies the descriptor and refuses them.
 * Measured 2026-12-04, about 2 ms either way. Opening is enough, nothing is claimed. */
static int adaptor_kind(libusb_device *d)
{
    libusb_device_handle *h;
    unsigned char s[64];
    int r;

    if (libusb_open(d, &h) != 0)
        return PS3MCA_KIND_UNKNOWN;
    r = libusb_get_string_descriptor_ascii(h, 1, s, sizeof(s));
    libusb_close(h);
    return r > 0 ? PS3MCA_KIND_SONY : r == LIBUSB_ERROR_PIPE ? PS3MCA_KIND_EMULATOR : PS3MCA_KIND_UNKNOWN;
}

static int list_kinds(libusb_context *ctx, char (*ports)[PS3MCA_PORT_LEN], int *kinds, int max)
{
    libusb_device *devs[PS3MCA_MAX_ADAPTORS];
    int n = list_adaptors(ctx, ports, devs, max < PS3MCA_MAX_ADAPTORS ? max : PS3MCA_MAX_ADAPTORS);

    for (int i = 0; i < n; i++) {
        kinds[i] = adaptor_kind(devs[i]);
        libusb_unref_device(devs[i]);
    }
    return n;
}

int ps3mca_list(char (*ports)[PS3MCA_PORT_LEN], int *kinds, int max)
{
    libusb_context *ctx;
    int n;

    if (libusb_init(&ctx) != 0)
        return -1;
    libusb_set_option(ctx, LIBUSB_OPTION_LOG_LEVEL, LIBUSB_LOG_LEVEL_NONE);
    n = list_kinds(ctx, ports, kinds, max);
    libusb_exit(ctx);
    return n;
}

mc_backend_t *ps3mca_backend_open(int writable, const char *mg_keys_path)
{
    int have_keys = 0;
    if (mg_keys_path) {
        fprintf(stderr, "[ps3mca] loading MagicGate keys from '%s' ...\n",
                mg_keys_path);
        int r = loadconfig(mg_keys_path);
        if (r != 0) {
            fprintf(stderr, "[ps3mca] WARNING: key loading failed (%d); "
                            "authentication will be skipped\n", r);
        } else {
            have_keys = 1;
            fprintf(stderr, "[ps3mca] MagicGate keys loaded successfully\n");
        }
        meResetCryptoContext();
    } else {
        fprintf(stderr, "[ps3mca] no key file specified; "
                        "skipping MagicGate authentication\n");
    }

    ps3mca_ctx_t *mc = calloc(1, sizeof(*mc));
    if (!mc)
        return NULL;

    ps3mca_open_error = EIO;
    mc->writable = writable;
    mc->have_keys = have_keys;
    mc->keys_path = mg_keys_path;
    mc->slot = -1;

    /* Initialise libusb */
    int r = libusb_init(&mc->usb_ctx);
    if (r != 0) {
        fprintf(stderr, "[ps3mca] libusb_init failed: %s\n", libusb_error_name(r));
        free(mc);
        errno = EIO;
        return NULL;
    }

    libusb_set_option(mc->usb_ctx, LIBUSB_OPTION_LOG_LEVEL, LIBUSB_LOG_LEVEL_WARNING);

    /* Find and open the adaptor */
    mc->dev = open_adaptor(mc->usb_ctx, ps3mca_port);
    if (!mc->dev) {
        if (ps3mca_port)
            fprintf(stderr, "[ps3mca] no adaptor on USB port %s\n", ps3mca_port);
        fprintf(stderr, "[ps3mca] PS3 Memory Card Adaptor not found (054c:02ea)\n"
                        "         Check the device is connected and you have permission.\n"
                        "         Install udev/99-ps3mca.rules and re-plug the adaptor.\n");
        libusb_exit(mc->usb_ctx);
        free(mc);
        ps3mca_open_error = ENODEV;
        errno = ENODEV;
        return NULL;
    }

    /* Detach kernel driver if one is attached */
    if (libusb_kernel_driver_active(mc->dev, PS3MCA_INTERFACE) == 1) {
        r = libusb_detach_kernel_driver(mc->dev, PS3MCA_INTERFACE);
        if (r != 0) {
            fprintf(stderr, "[ps3mca] failed to detach kernel driver: %s\n",
                    libusb_error_name(r));
        }
    }

    r = libusb_claim_interface(mc->dev, PS3MCA_INTERFACE);
    if (r != 0) {
        fprintf(stderr, "[ps3mca] claim_interface failed: %s\n", libusb_error_name(r));
        if (r == LIBUSB_ERROR_BUSY)
            ps3mca_open_error = EBUSY;
        libusb_close(mc->dev);
        libusb_exit(mc->usb_ctx);
        free(mc);
        errno = EACCES;
        return NULL;
    }

    /* No settle delay: claiming sends nothing to the device (30 opens in a row on each adaptor, 2026-12-04). */

    /* Run card init sequence */
    r = watch_prepare(mc);
    if (r == 0)
        r = watch_start(mc);
    if (r == 0)
        r = card_init(mc);
    if (r != 0 && mc->watching && ps3mca_open_error == EIO && !mc->known && mc->silent < 2 &&
        card_status(mc) == 2) {
        usleep(300000);             /* just inserted, perhaps */
        r = card_init(mc);
    }
    if (r != 0 && (ps3mca_open_error == EIO || ps3mca_open_error == EACCES)) {
        if (ps3mca_cancel && ps3mca_cancel())
            ps3mca_open_error = ECANCELED;
        else if (mc->silent >= 2)
            ps3mca_open_error = ETIMEDOUT;
    }
    if (r != 0) {
        fprintf(stderr, "[ps3mca] card init failed: %d — "
                        "check a memory card is inserted in the adaptor\n", r);
        ps3mca_close(mc);
        errno = ENODEV;
        return NULL;
    }

    mc_backend_t *b = malloc(sizeof(*b));
    if (!b) {
        ps3mca_close(mc);
        return NULL;
    }

    b->read_page      = ps3mca_read_page;
    b->write_block    = ps3mca_write_block;
    b->write_eblock   = ps3mca_write_eblock;
    b->recover        = ps3mca_recover;
    b->read_raw       = ps3mca_read_raw;
    b->sync           = ps3mca_sync;
    b->gone           = ps3mca_gone;
    b->get_page_count = ps3mca_get_page_count;
    b->close          = ps3mca_close;
    b->describe       = ps3mca_describe;
    b->ctx            = mc;
    b->erase_pages    = mc->block_size;

    fprintf(stderr, "[ps3mca] ready — %u pages × %u bytes (%.1f MB)\n",
            mc->page_count, mc->page_size,
            (double)((uint64_t)mc->page_count * mc->page_size) / (1024.0 * 1024.0));

    return b;
}

/* -------------------------------------------------------------------------
 * Binding boot files to a card
 * ---------------------------------------------------------------------- */

/* One pass over the 32 bytes: base 0xf2, steps 50-53 wraps; 0xf1, 40-43 unwraps. */
static int rewrap(ps3mca_ctx_t *mc, uint8_t base, uint8_t step, uint8_t key[32])
{
    for (int i = 0; i < 4; i++) {
        if (card_auth_cmd(mc, base, step) || card_auth_cmd_write(mc, base, step + 1, key + i * 8) ||
            card_auth_cmd(mc, base, step + 2) || card_auth_cmd_read(mc, base, step + 3, key + i * 8))
            return -EIO;
    }
    return 0;
}

int ps3mca_bind(mc_backend_t *b, const uint8_t *header, uint32_t *offset, uint8_t key[32])
{
    static const char *const dev[2] = { "MG_Developer", "developer" };
    static const char *const ret[2] = { "MG_Retail", "retail" };
    ps3mca_ctx_t *mc = b->ctx;
    uint8_t h[128], id[16], plain[32], a[32], c[32];
    int slot = mc->slot, r = -EACCES;

    memcpy(h, header, sizeof(h));
    unsigned hs = h[20] | h[21] << 8, bits = h[26] | h[27] << 8;
    if (bits > 2 || hs < 72 || hs > 128)
        return -EINVAL;
    int off = meGetContentKeyOffset(h);
    if (off < 32 || off + 32 > (int)hs)
        return -EINVAL;
    if (mc->bridge)                 /* signing through an emulator acting as the adaptor: untried */
        return -ENOTSUP;
    if (!mc->known || mc->readonly || still_here(mc))
        return still_here(mc) ? -ENODEV : -EACCES;
    memcpy(id, mc->id, sizeof(id));
    mc->known = 0;                  /* the identity is different in each slot */
    mc->slot = 1;
    if (have_set(mc->keys_path, ret)) {
        for (int t = 0; t < 2; t++) {
            mc->known = 0;
            if (card_authenticate(mc)) {
                r = -EACCES;
                break;
            }
            meDecryptDiskContentKey(h);
            meEncryptWithSessionKey(plain);         /* the key as this session carries it */
            memcpy(t ? c : a, plain, 32);
            if ((r = rewrap(mc, 0xf2, 0x50, t ? c : a)))
                break;
        }
        if (r == 0 && memcmp(a, c, 32))
            r = -EILSEQ;
        if (r == 0) {               /* unwrap it in a third session and compare */
            mc->known = 0;
            if (card_authenticate(mc)) {
                r = -EACCES;
            } else {
                memcpy(c, a, 32);
                r = rewrap(mc, 0xf1, 0x40, c);
                meDecryptDiskContentKey(h);
                meEncryptWithSessionKey(plain);
                if (r == 0 && memcmp(c, plain, 32))
                    r = -EILSEQ;
            }
        }
    }
    /* Back to how the card was, and to the very same card. */
    mc->known = 1;
    memcpy(mc->id, id, sizeof(id));
    mc->slot = slot <= 0 ? 0 : slot;
    if (strncmp(mc->login, "developer", 9) == 0)
        have_set(mc->keys_path, dev);
    else if (strncmp(mc->login, "retail", 6) == 0)
        have_set(mc->keys_path, ret);
    else
        loadconfig(mc->keys_path);
    if (strcmp(mc->login, "retail") == 0)
        mc->slot = slot;
    if (card_authenticate(mc) || still_here(mc))
        r = -ENODEV;
    memset(plain, 0, sizeof(plain));
    if (r)
        return r;
    memcpy(key, a, 32);
    *offset = (uint32_t)off;
    return 0;
}

/* -------------------------------------------------------------------------
 * Hot-plug watcher: no card command is ever sent from here
 * ---------------------------------------------------------------------- */

/* A MemCard PRO2 that switches cards reads as a PS1 card for about 60 ms. */
static int settled_status(ps3mca_ctx_t *mc, int looks)
{
    int t = awake_status(mc);
    for (int i = 0; t == 1 && i < looks; i++) {
        usleep(100000);
        t = card_status(mc);
    }
    return t;
}

static int sd_probe(ps3mca_ctx_t *mc);

/* Returns 0 if stopped, -ENODEV when the adaptor is unplugged, or -EBUSY. */
static pthread_mutex_t watch_mu = PTHREAD_MUTEX_INITIALIZER;
static void (*watch_adaptor_cb)(const char *, int);
static void (*watch_card_cb)(const char *, int, int);

/* The callbacks, one at a time. */
static void tell_adaptor(const char *port, int present)
{
    pthread_mutex_lock(&watch_mu);
    watch_adaptor_cb(port, present);
    pthread_mutex_unlock(&watch_mu);
}

static void tell_card(const char *port, int present, int type)
{
    pthread_mutex_lock(&watch_mu);
    watch_card_cb(port, present, type);
    pthread_mutex_unlock(&watch_mu);
}

static int watch_adaptor(ps3mca_ctx_t *mc, const char *port, int (*stop)(void), atomic_int *shown)
{
    uint8_t ev, junk[64];
    int n, last = -1, fails = 0, idle = 0, recheck = 0;

    int r = libusb_claim_interface(mc->dev, PS3MCA_INTERFACE);
    if (r != 0)
        return r == LIBUSB_ERROR_BUSY ? -EBUSY :
               r == LIBUSB_ERROR_NO_DEVICE ? -ENODEV : -EIO;
    tell_adaptor(port, 1);
    atomic_store(shown, 1);
    drain_events(mc);
    while (!stop()) {
        if (last < 0 || recheck > 0 || idle >= 10) {
            int t = settled_status(mc, 5);
            /* An empty slot may hold an SD card adapter, which no card command sees and which sends no
             * insert or remove event (measured): asked each time, about 2 ms. Only while the adaptor
             * says the slot is empty, so a memory card never gets an SD command. */
            if (t == 0 && sd_probe(mc) == 1)
                t = PS3MCA_SD_ADAPTER;
            idle = 0;
            if (recheck > 0)
                recheck--;
            if (t >= 0) {
                fails = 0;
                if (t != last)
                    tell_card(port, t == 1 || t == 2, t);
                last = t;
            } else {
                /* keep requests and replies in step */
                r = libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, junk, sizeof(junk), &n, 50);
                if (r == LIBUSB_ERROR_NO_DEVICE || ++fails >= 10) {
                    r = -ENODEV;
                    break;
                }
            }
        }
        r = libusb_interrupt_transfer(mc->dev, PS3MCA_EP_INT, &ev, 1, &n, 200);
        if (r == LIBUSB_ERROR_NO_DEVICE) {
            r = -ENODEV;
            break;
        }
        if (n == 1 && (ev == INT_REMOVED || ev == INT_INSERTED)) {
            /* Out and back in between two looks is still a change. */
            if (ev == INT_REMOVED && last != 0) {
                tell_card(port, 0, 0);
                last = 0;
            }
            recheck = 5;               /* the type may take a moment to settle */
        } else if (r != 0 && r != LIBUSB_ERROR_TIMEOUT) {
            libusb_clear_halt(mc->dev, PS3MCA_EP_INT);
            usleep(200000);
        }
        r = 0;
        idle++;
    }
    libusb_release_interface(mc->dev, PS3MCA_INTERFACE);
    return r;
}

/* One thread per adaptor. */
typedef struct {
    pthread_t thread;
    atomic_int done, shown;         /* shown: told present (or busy) */
    int r, running;
    char port[PS3MCA_PORT_LEN];
    ps3mca_ctx_t *mc;
} watcher_t;

static int (*watch_stop_cb)(void);

static void *watch_one(void *arg)
{
    watcher_t *w = arg;
    ps3mca_ctx_t *mc = w->mc;

    mc->dev = open_adaptor(mc->usb_ctx, w->port);
    w->r = mc->dev ? watch_adaptor(mc, w->port, watch_stop_cb, &w->shown) : -ENODEV;
    if (mc->dev)
        libusb_close(mc->dev);
    mc->dev = NULL;
    atomic_store(&w->done, 1);
    return NULL;
}

/* Whether port is in the comma-separated list. */
static int port_listed(const char *list, const char *port)
{
    size_t n = strlen(port);

    for (const char *p = list; p && *p; p = strchr(p, ',') ? strchr(p, ',') + 1 : NULL)
        if (strncmp(p, port, n) == 0 && (p[n] == ',' || p[n] == '\0'))
            return 1;
    return 0;
}

const char *ps3mca_watch_skip;

int ps3mca_watch(int (*stop)(void), void (*adaptor)(const char *port, int present),
                 void (*card)(const char *port, int present, int type),
                 void (*plugged)(char (*ports)[PS3MCA_PORT_LEN], const int *kinds, int n))
{
    char said[PS3MCA_MAX_ADAPTORS][PS3MCA_PORT_LEN];
    int nsaid = -1;
    watcher_t w[PS3MCA_MAX_ADAPTORS];
    char busy[PS3MCA_MAX_ADAPTORS][PS3MCA_PORT_LEN];    /* told busy; "" if unused */
    libusb_context *ctx;
    int none_shown = 0;

    if (libusb_init(&ctx) != 0)
        return -EIO;
    libusb_set_option(ctx, LIBUSB_OPTION_LOG_LEVEL, LIBUSB_LOG_LEVEL_NONE);
    memset(w, 0, sizeof(w));
    memset(busy, 0, sizeof(busy));
    watch_stop_cb = stop;
    watch_adaptor_cb = adaptor;
    watch_card_cb = card;
    while (!stop()) {
        char ports[PS3MCA_MAX_ADAPTORS][PS3MCA_PORT_LEN];
        int n = list_adaptors(ctx, ports, NULL, PS3MCA_MAX_ADAPTORS), started = 0, any = 0, pending = 0, skipped = 0;

        if (n < 0)
            n = 0;
        /* Every adaptor plugged in, watched or not: a list that is not the last one said. */
        if (plugged && (n != nsaid || memcmp(said, ports, (size_t)n * PS3MCA_PORT_LEN) != 0)) {
            char again[PS3MCA_MAX_ADAPTORS][PS3MCA_PORT_LEN];
            int kinds[PS3MCA_MAX_ADAPTORS];
            /* Asked of each only when the list changes; the order is the same port order. */
            if (list_kinds(ctx, again, kinds, PS3MCA_MAX_ADAPTORS) != n || memcmp(again, ports, (size_t)n * PS3MCA_PORT_LEN))
                for (int i = 0; i < n; i++)
                    kinds[i] = PS3MCA_KIND_UNKNOWN;
            memcpy(said, ports, (size_t)n * PS3MCA_PORT_LEN);
            nsaid = n;
            pthread_mutex_lock(&watch_mu);
            plugged(ports, kinds, n);
            pthread_mutex_unlock(&watch_mu);
        }
        /* New ones. */
        for (int k = 0; k < n; k++) {
            int have = 0, slot = -1;
            if ((ps3mca_port && strcmp(ps3mca_port, ports[k]) != 0) || port_listed(ps3mca_watch_skip, ports[k])) {
                skipped += port_listed(ps3mca_watch_skip, ports[k]);
                continue;
            }
            for (int i = 0; i < PS3MCA_MAX_ADAPTORS; i++) {
                if (w[i].running && strcmp(w[i].port, ports[k]) == 0)
                    have = 1;
                if (!w[i].running && slot < 0)
                    slot = i;
            }
            if (have || slot < 0 || !(w[slot].mc = calloc(1, sizeof(ps3mca_ctx_t))))
                continue;
            w[slot].mc->usb_ctx = ctx;
            memcpy(w[slot].port, ports[k], PS3MCA_PORT_LEN);
            atomic_store(&w[slot].done, 0);
            atomic_store(&w[slot].shown, 0);
            if (pthread_create(&w[slot].thread, NULL, watch_one, &w[slot]) != 0) {
                free(w[slot].mc);
                continue;
            }
            w[slot].running = 1;
            started++;
        }
        /* Before saying there is none, give new watchers time to say there is one. */
        for (int t = 0; t < 40 && !stop(); t++) {
            pending = 0;
            for (int i = 0; i < PS3MCA_MAX_ADAPTORS; i++)
                pending |= w[i].running && !atomic_load(&w[i].shown) && !atomic_load(&w[i].done);
            if (!pending || !started)
                break;
            usleep(50000);
        }
        /* Finished watchers: unplugged, or in use by another program (also those just started). */
        for (int i = 0; i < PS3MCA_MAX_ADAPTORS; i++) {
            if (!w[i].running || !atomic_load(&w[i].done))
                continue;
            pthread_join(w[i].thread, NULL);
            w[i].running = 0;
            free(w[i].mc);
            int b = -1, freeb = -1;
            for (int j = 0; j < PS3MCA_MAX_ADAPTORS; j++) {
                if (busy[j][0] && strcmp(busy[j], w[i].port) == 0)
                    b = j;
                if (!busy[j][0] && freeb < 0)
                    freeb = j;
            }
            if (w[i].r == -EBUSY) {
                if (b < 0 && freeb >= 0) {
                    memcpy(busy[freeb], w[i].port, PS3MCA_PORT_LEN);
                    tell_adaptor(w[i].port, PS3MCA_ADAPTOR_BUSY);
                    tell_card(w[i].port, 0, 0);
                }
            } else if (b >= 0 || atomic_load(&w[i].shown)) {
                if (b >= 0)
                    busy[b][0] = 0;
                tell_adaptor(w[i].port, 0);
                tell_card(w[i].port, 0, 0);
            }
        }
        /* Busy ones that were unplugged, or that a watcher now has. */
        for (int j = 0; j < PS3MCA_MAX_ADAPTORS; j++) {
            int here = 0;
            if (!busy[j][0])
                continue;
            for (int k = 0; k < n; k++)
                here |= strcmp(ports[k], busy[j]) == 0;
            for (int i = 0; i < PS3MCA_MAX_ADAPTORS; i++)
                if (w[i].running && atomic_load(&w[i].shown) && strcmp(w[i].port, busy[j]) == 0)
                    busy[j][0] = 0;         /* it said present itself */
            if (busy[j][0] && !here) {
                tell_adaptor(busy[j], 0);
                tell_card(busy[j], 0, 0);
                busy[j][0] = 0;
            }
        }
        for (int i = 0; i < PS3MCA_MAX_ADAPTORS; i++)
            any |= (w[i].running && atomic_load(&w[i].shown) && !atomic_load(&w[i].done)) || busy[i][0];
        if (any || skipped) {           /* one left alone is still there */
            none_shown = 0;
        } else if (!none_shown && !pending) {
            tell_adaptor(NULL, 0);
            tell_card(NULL, 0, 0);
            none_shown = 1;
        }
        for (int i = 0; i < 10 && !stop(); i++)
            usleep(100000);
    }
    for (int i = 0; i < PS3MCA_MAX_ADAPTORS; i++)
        if (w[i].running) {
            pthread_join(w[i].thread, NULL);
            free(w[i].mc);
        }
    libusb_exit(ctx);
    return 0;
}

/* -------------------------------------------------------------------------
 * PS1 cards. Everything here was measured; see docs/PS1_SUPPORT.md.
 * ---------------------------------------------------------------------- */

#define PS1_FLAG_FRESH  0x08        /* set at power-up, cleared by the first write */
#ifndef PS1_BUSY_US                 /* after a write the card ignores commands for ~10 ms */
#define PS1_BUSY_US     12000
#endif

struct ps1hw { ps3mca_ctx_t c; };

/* One exchange. Returns the reply's length, 2 if the card refused, or <0. */
static int ps1_xfer(ps3mca_ctx_t *mc, const uint8_t *cmd, int n, uint8_t *re, int max)
{
    uint8_t b[160];
    int t = 0;

    b[0] = 0xaa;
    b[1] = 0x42;
    b[2] = (uint8_t)n;
    b[3] = 0;
    memcpy(b + 4, cmd, n);
    int r = libusb_bulk_transfer(mc->dev, PS3MCA_EP_OUT, b, n + 4, &t, 1500);
    if (r == 0)
        r = libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, re, max, &t, 1500);
    if (r == LIBUSB_ERROR_NO_DEVICE)
        latch_removed(mc);
    if (r != 0) {                   /* keep requests and replies in step */
        if (r != LIBUSB_ERROR_NO_DEVICE)
            libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, re, max, &t, 50);
        return -EIO;
    }
    if (t < 2 || re[0] != 0x55)
        return -EIO;
    if (t >= 6 && re[1] == 0x5a) {  /* the card was without power in between? */
        if (!(re[5] & PS1_FLAG_FRESH))
            mc->flag_clear = 1;
        else if (mc->flag_clear)
            latch_removed(mc);
    }
    return t;
}

static int ps1_once(ps3mca_ctx_t *mc, uint32_t s, uint8_t *data)
{
    uint8_t cmd[140] = { 0x81, 0x52, 0, 0, (uint8_t)(s >> 8), (uint8_t)s }, re[256];
    uint8_t x = (uint8_t)(s >> 8 ^ s);

    if (ps1_xfer(mc, cmd, sizeof(cmd), re, sizeof(re)) != 144 || re[1] != 0x5a ||
        re[6] != 0x5a || re[7] != 0x5d || re[10] != 0x5c || re[11] != 0x5d ||
        re[12] != (s >> 8) || re[13] != (s & 0xff) || re[143] != 0x47)
        return -EIO;
    for (int i = 0; i < 128; i++)
        x ^= re[14 + i];
    if (x != re[142])
        return -EIO;
    memcpy(data, re + 14, 128);
    return 0;
}

int ps1hw_read(ps1hw_t *h, uint32_t s, uint8_t *data)
{
    ps3mca_ctx_t *mc = &h->c;

    if (s >= 1024)
        return -EINVAL;
    for (int t = 0; t < 6; t++) {
        if (atomic_load(&mc->removed))
            return -ENODEV;
        if (ps1_once(mc, s, data) == 0)
            return atomic_load(&mc->removed) ? -ENODEV : 0;
        if (still_here(mc))
            return -ENODEV;
        usleep(PS1_BUSY_US);
    }
    return -EIO;
}

int ps1hw_write(ps1hw_t *h, uint32_t s, const uint8_t *data)
{
    ps3mca_ctx_t *mc = &h->c;
    uint8_t cmd[138] = { 0x81, 0x57, 0, 0, (uint8_t)(s >> 8), (uint8_t)s }, re[256], back[128];
    uint8_t x = (uint8_t)(s >> 8 ^ s);

    if (s >= 1024)
        return -EINVAL;
    memcpy(cmd + 6, data, 128);
    for (int i = 0; i < 128; i++)
        x ^= data[i];
    cmd[134] = x;
    for (int t = 0; t < 4; t++) {
        if (still_here(mc))         /* never to a card that has not been watched since open */
            return -ENODEV;
        int n = ps1_xfer(mc, cmd, sizeof(cmd), re, sizeof(re));
        if (atomic_load(&mc->removed))
            return -ENODEV;
        usleep(PS1_BUSY_US);
        if (n != 142 || re[139] != 0x5c || re[140] != 0x5d || re[141] != 0x47)
            continue;
        if (!ps3mca_readback)
            return 0;
        int r = ps1hw_read(h, s, back);
        if (r == -ENODEV)
            return r;
        if (r == 0 && memcmp(back, data, 128) == 0)
            return 0;
    }
    return -EBADMSG;
}

int ps1hw_sony(ps1hw_t *h)
{
    static const uint8_t want[8] = { 0x5a, 0x5d, 0x5c, 0x5d, 0x04, 0x00, 0x00, 0x80 };
    uint8_t cmd[10] = { 0x81, 0x53 }, re[256];

    return ps1_xfer(&h->c, cmd, sizeof(cmd), re, sizeof(re)) == 14 && memcmp(re + 6, want, 8) == 0;
}

int ps1hw_gone(ps1hw_t *h) { return atomic_load(&h->c.removed); }

void ps1hw_close(ps1hw_t *h) { ps3mca_close(&h->c); }

static ps1hw_t *ps1_attach(void)
{
    ps1hw_t *h = calloc(1, sizeof(*h));
    if (!h)
        return NULL;
    ps3mca_ctx_t *mc = &h->c;
    mc->want_ps1 = 1;
    ps3mca_open_error = EIO;
    if (libusb_init(&mc->usb_ctx) != 0) {
        free(h);
        return NULL;
    }
    libusb_set_option(mc->usb_ctx, LIBUSB_OPTION_LOG_LEVEL, LIBUSB_LOG_LEVEL_NONE);
    mc->dev = open_adaptor(mc->usb_ctx, ps3mca_port);
    int r = mc->dev ? libusb_claim_interface(mc->dev, PS3MCA_INTERFACE) : 0;
    if (!mc->dev || r != 0) {
        ps3mca_open_error = !mc->dev ? ENODEV : r == LIBUSB_ERROR_BUSY ? EBUSY : EIO;
        if (mc->dev)
            libusb_close(mc->dev);
        libusb_exit(mc->usb_ctx);
        free(h);
        return NULL;
    }
    return h;
}

int ps1hw_type(void)
{
    ps1hw_t *h = ps1_attach();
    if (!h)
        return -1;
    int t = settled_status(&h->c, 2);
    ps1hw_close(h);
    return t;
}

ps1hw_t *ps1hw_open(void)
{
    ps1hw_t *h = ps1_attach();
    if (h && (watch_prepare(&h->c) != 0 || watch_start(&h->c) != 0)) {
        ps1hw_close(h);
        return NULL;
    }
    return h;
}

/* ---- a microSD card in a memory card slot adapter (MC2SIO, MX4SIO) --------------------------------
 * Measured 2026-12-26 with an MC2SIO in the Sony adaptor: AA 40 says 00 (no card), and any AA 42 longer
 * than one byte is refused (55 AF) because the adaptor waits for an acknowledge after each byte. A
 * one-byte AA 42 is answered (55 5A 01 00 x), so the SD card's SPI mode works a byte at a time. The bus
 * sends the low bit first, SD the high bit first: every byte is reversed both ways. Several frames in
 * one USB write are refused (55 23). Only CMD0/8/9/10/16/17/55/41/58 are sent: nothing writes. */

struct sdhw { ps3mca_ctx_t c; sdhw_info_t info; int writable; };

static uint8_t bitrev(uint8_t b)
{
    b = (uint8_t)((b & 0xf0) >> 4 | (b & 0x0f) << 4);
    b = (uint8_t)((b & 0xcc) >> 2 | (b & 0x33) << 2);
    return (uint8_t)((b & 0xaa) >> 1 | (b & 0x55) << 1);
}

/* One byte out, one in. <0: -EIO, -ENODEV, -ECANCELED. */
static int sd_xbyte(ps3mca_ctx_t *mc, uint8_t out)
{
    uint8_t q[5] = { 0xaa, 0x42, 0x01, 0x00, bitrev(out) }, a[64];
    int t = 0;

    if (ps3mca_cancel && ps3mca_cancel())
        return -ECANCELED;
    int r = libusb_bulk_transfer(mc->dev, PS3MCA_EP_OUT, q, sizeof(q), &t, 1000);
    if (r == 0)
        r = libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, a, sizeof(a), &t, 1000);
    if (r == LIBUSB_ERROR_NO_DEVICE) {
        latch_removed(mc);
        return -ENODEV;
    }
    if (r != 0) {
        libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, a, sizeof(a), &t, 50);
        return -EIO;
    }
    if (t != 5 || a[0] != 0x55 || a[1] != 0x5a || a[2] != 1 || a[3] != 0)
        return -EIO;
    return bitrev(a[4]);
}

static int sd_byte(sdhw_t *h, uint8_t out) { return sd_xbyte(&h->c, out); }

/* Whether an SD card answers CMD0 (go idle, which changes nothing on it): 1, 0, or <0. */
static int sd_probe(ps3mca_ctx_t *mc)
{
    static const uint8_t cmd0[6] = { 0x40, 0, 0, 0, 0, 0x95 };
    int r;

    for (int i = 0; i < 10; i++)
        if ((r = sd_xbyte(mc, 0xff)) < 0)
            return r;
    for (int i = 0; i < 6; i++)
        if ((r = sd_xbyte(mc, cmd0[i])) < 0)
            return r;
    for (int i = 0; i < 8; i++) {
        if ((r = sd_xbyte(mc, 0xff)) < 0)
            return r;
        if (!(r & 0x80))
            return r == 0x01;
    }
    return 0;
}

static uint8_t sd_crc7(const uint8_t *d, int n)
{
    uint8_t c = 0;
    for (int i = 0; i < n; i++)
        for (int k = 7; k >= 0; k--) {
            int bit = ((d[i] >> k) & 1) ^ ((c >> 6) & 1);
            c = (uint8_t)((c << 1) & 0x7f);
            if (bit)
                c ^= 0x09;
        }
    return (uint8_t)(c << 1 | 1);
}

static uint16_t sd_crc16(const uint8_t *d, int n)
{
    uint16_t c = 0;
    for (int i = 0; i < n; i++) {
        c ^= (uint16_t)(d[i] << 8);
        for (int k = 0; k < 8; k++)
            c = (uint16_t)(c & 0x8000 ? (c << 1) ^ 0x1021 : c << 1);
    }
    return c;
}

/* A command; its R1 answer (0..0x7f), 0xff if none, or <0. */
static int sd_cmd(sdhw_t *h, int cmd, uint32_t arg)
{
    uint8_t f[6] = { (uint8_t)(0x40 | cmd), (uint8_t)(arg >> 24), (uint8_t)(arg >> 16), (uint8_t)(arg >> 8),
                     (uint8_t)arg, 0 };
    int r;

    f[5] = sd_crc7(f, 5);
    if ((r = sd_byte(h, 0xff)) < 0)
        return r;
    for (int i = 0; i < 6; i++)
        if ((r = sd_byte(h, f[i])) < 0)
            return r;
    for (int i = 0; i < 10; i++) {
        if ((r = sd_byte(h, 0xff)) < 0)
            return r;
        if (!(r & 0x80))
            return r;
    }
    return 0xff;
}

/* A data block after a command that sends one: wait for its start token, take n bytes and the CRC. */
static int sd_data(sdhw_t *h, uint8_t *buf, int n)
{
    int r = 0xff;

    for (int i = 0; i < 4000 && r == 0xff; i++)        /* SD allows 100 ms; this is about 0.8 s */
        if ((r = sd_byte(h, 0xff)) < 0)
            return r;
    if (r != 0xfe)
        return -EIO;
    for (int i = 0; i < n; i++) {
        if ((r = sd_byte(h, 0xff)) < 0)
            return r;
        buf[i] = (uint8_t)r;
    }
    int hi = sd_byte(h, 0xff), lo = hi < 0 ? hi : sd_byte(h, 0xff);
    if (lo < 0)
        return lo;
    return ((uint16_t)(hi << 8 | lo) == sd_crc16(buf, n)) ? 0 : -EIO;
}

static int sd_start(sdhw_t *h)
{
    sdhw_info_t *in = &h->info;
    uint8_t reg[16], ocr[4];
    int r, v2 = 0;

    for (int i = 0; i < 10; i++)                        /* 80 clocks to wake it */
        if ((r = sd_byte(h, 0xff)) < 0)
            return r;
    for (int i = 0; ; i++) {
        if ((r = sd_cmd(h, 0, 0)) < 0)
            return r;
        if (r == 0x01)
            break;
        if (i == 9)
            return -ENOMEDIUM;
    }
    if ((r = sd_cmd(h, 8, 0x1aa)) < 0)
        return r;
    if (r == 0x01) {
        for (int i = 0; i < 4; i++)
            if ((r = sd_byte(h, 0xff)) < 0)
                return r;
            else
                ocr[i] = (uint8_t)r;
        if ((ocr[2] & 0x0f) != 0x01 || ocr[3] != 0xaa)
            return -ENOMEDIUM;                          /* not the voltage asked for */
        v2 = 1;
    }
    int64_t until = now_ms() + 1500;
    do {
        if ((r = sd_cmd(h, 55, 0)) < 0 || (r = sd_cmd(h, 41, v2 ? 1u << 30 : 0)) < 0)
            return r;
    } while (r == 0x01 && now_ms() < until);
    if (r != 0)
        return -EIO;
    if (v2) {
        if ((r = sd_cmd(h, 58, 0)) < 0)
            return r;
        for (int i = 0; i < 4; i++)
            if ((r = sd_byte(h, 0xff)) < 0)
                return r;
            else
                ocr[i] = (uint8_t)r;
        in->high_capacity = (ocr[0] & 0x40) != 0;
    }
    if (!in->high_capacity && sd_cmd(h, 16, 512) != 0)
        return -EIO;
    if ((r = sd_cmd(h, 9, 0)) != 0 || (r = sd_data(h, reg, 16)) != 0)
        return r < 0 ? r : -EIO;
    if (reg[0] >> 6 == 1) {                             /* CSD 2.0 */
        uint32_t c_size = (uint32_t)(reg[7] & 0x3f) << 16 | reg[8] << 8 | reg[9];
        in->sectors = (uint64_t)(c_size + 1) * 1024;
    } else {                                            /* CSD 1.0 */
        uint32_t c_size = (uint32_t)(reg[6] & 0x03) << 10 | reg[7] << 2 | reg[8] >> 6;
        uint32_t mult = (uint32_t)(reg[9] & 0x03) << 1 | reg[10] >> 7, bl = reg[5] & 0x0f;
        in->sectors = ((uint64_t)(c_size + 1) << (mult + 2)) << bl >> 9;
    }
    if ((r = sd_cmd(h, 10, 0)) != 0 || (r = sd_data(h, reg, 16)) != 0)
        return r < 0 ? r : -EIO;
    in->maker = reg[0];
    for (int i = 0; i < 2; i++)
        in->oem[i] = reg[1 + i] >= 0x20 && reg[1 + i] < 0x7f ? (char)reg[1 + i] : '?';
    for (int i = 0; i < 5; i++)
        in->product[i] = reg[3 + i] >= 0x20 && reg[3 + i] < 0x7f ? (char)reg[3 + i] : '?';
    in->serial = (uint32_t)reg[9] << 24 | reg[10] << 16 | reg[11] << 8 | reg[12];
    return 0;
}

void sdhw_info(sdhw_t *h, sdhw_info_t *out) { *out = h->info; }

int sdhw_read(sdhw_t *h, uint64_t lba, uint32_t n, uint8_t *buf)
{
    for (uint32_t i = 0; i < n; i++) {
        uint64_t s = lba + i;
        if (s >= h->info.sectors)
            return -EIO;
        int r = -EIO;
        for (int t = 0; t < 3 && r == -EIO; t++) {      /* a byte lost on the way: ask again */
            r = sd_cmd(h, 17, (uint32_t)(h->info.high_capacity ? s : s * 512));
            if (r == 0)
                r = sd_data(h, buf + (size_t)i * 512, 512);
            else if (r > 0)
                r = -EIO;
        }
        if (r)
            return r;
    }
    return 0;
}

void sdhw_writable(sdhw_t *h) { h->writable = 1; }

/* CMD24, the data token, the sector and its CRC; then the card's data response (xxx00101 accepted) and its
 * busy time (DO held low) before it takes the next command. */
static int sd_put(sdhw_t *h, uint64_t s, const uint8_t *buf)
{
    uint16_t crc = sd_crc16(buf, 512);
    int r = sd_cmd(h, 24, (uint32_t)(h->info.high_capacity ? s : s * 512));
    if (r != 0)
        return r < 0 ? r : -EIO;
    if ((r = sd_byte(h, 0xff)) < 0 || (r = sd_byte(h, 0xfe)) < 0)
        return r;
    for (int i = 0; i < 512; i++)
        if ((r = sd_byte(h, buf[i])) < 0)
            return r;
    if ((r = sd_byte(h, (uint8_t)(crc >> 8))) < 0 || (r = sd_byte(h, (uint8_t)crc)) < 0)
        return r;
    int resp = 0xff;
    for (int i = 0; i < 16 && resp == 0xff; i++)
        if ((resp = sd_byte(h, 0xff)) < 0)
            return resp;
    int64_t until = now_ms() + 1000;            /* SD allows 250 ms of busy time per block */
    do {
        if ((r = sd_xbyte(&h->c, 0xff)) < 0)
            return r;
    } while (r != 0xff && now_ms() < until);
    if (r != 0xff)
        return -EIO;
    if ((resp & 0x1f) != 0x05)
        return -EIO;                            /* refused: CRC (0x0b) or write error (0x0d) */
    /* The card's status: protected, or a write error it noticed afterwards. */
    if ((r = sd_cmd(h, 13, 0)) < 0)
        return r;
    int r2 = sd_byte(h, 0xff);
    if (r2 < 0)
        return r2;
    if (r2 & 0x01)                              /* card is locked */
        return -EROFS;
    if (r != 0 || r2 != 0)
        return r2 & 0x20 ? -EROFS : -EIO;     /* write-protect violation, or another error */
    return 0;
}

int sdhw_write(sdhw_t *h, uint64_t lba, const uint8_t *buf)
{
    uint8_t back[512];
    if (!h->writable)
        return -EROFS;
    if (lba >= h->info.sectors)
        return -EIO;
    int r = -EIO;
    for (int t = 0; t < 3 && (r == -EIO || r == -EILSEQ); t++) {      /* stored wrongly: written again */
        r = sd_put(h, lba, buf);
        if (r == 0) {
            r = sdhw_read(h, lba, 1, back);
            if (r == 0 && memcmp(back, buf, 512) != 0)
                r = -EILSEQ;
        }
    }
    return r;
}

void sdhw_close(sdhw_t *h) { ps3mca_close(&h->c); }

sdhw_t *sdhw_open(void)
{
    sdhw_t *h = calloc(1, sizeof(*h));
    if (!h)
        return NULL;
    ps3mca_ctx_t *mc = &h->c;
    ps3mca_open_error = EIO;
    if (libusb_init(&mc->usb_ctx) != 0) {
        free(h);
        return NULL;
    }
    libusb_set_option(mc->usb_ctx, LIBUSB_OPTION_LOG_LEVEL, LIBUSB_LOG_LEVEL_NONE);
    mc->dev = open_adaptor(mc->usb_ctx, ps3mca_port);
    int r = mc->dev ? libusb_claim_interface(mc->dev, PS3MCA_INTERFACE) : 0;
    if (!mc->dev || r != 0) {
        ps3mca_open_error = !mc->dev ? ENODEV : r == LIBUSB_ERROR_BUSY ? EBUSY : EIO;
        if (mc->dev)
            libusb_close(mc->dev);
        libusb_exit(mc->usb_ctx);
        free(h);
        return NULL;
    }
    int t = card_status(mc);
    if (t != 0) {                       /* a memory card answers (or an emulator acting as the adaptor) */
        ps3mca_open_error = t == 1 || t == 2 ? EMEDIUMTYPE : EIO;
        sdhw_close(h);
        return NULL;
    }
    r = sd_start(h);
    if (r) {
        ps3mca_open_error = r == -ENOMEDIUM ? ENOMEDIUM : r == -ECANCELED ? ECANCELED : r == -ENODEV ? ENODEV : EIO;
        sdhw_close(h);
        return NULL;
    }
    return h;
}
