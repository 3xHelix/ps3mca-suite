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

    atomic_int             removed;      /* latched by any removal evidence */
    atomic_int             stop;
    pthread_t              watcher;
    int                    watching;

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
                                 &transferred, PS3MCA_TIMEOUT_MS);
    if (r != 0 && r != LIBUSB_ERROR_TIMEOUT) {
        fprintf(stderr, "[ps3mca] recv failed: %s\n", libusb_error_name(r));
        return -EIO;
    }
    if (transferred < USBIO_DATA_HDRLEN) {
        return -EIO;
    }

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

/* Card type from the adaptor, or -1 if it gave no usable answer. */
static int card_status(ps3mca_ctx_t *mc)
{
    uint8_t q[2] = { 0xaa, 0x40 }, a[64];
    int n = 0;

    if (libusb_bulk_transfer(mc->dev, PS3MCA_EP_OUT, q, 2, &n, 1000) != 0 ||
        libusb_bulk_transfer(mc->dev, PS3MCA_EP_IN, a, sizeof(a), &n, 1000) != 0)
        return -1;
    return n == 2 && a[0] == 0x55 ? a[1] : -1;
}

/* 0 if the card has stayed put. A missing answer is not proof of removal. */
static int still_here(ps3mca_ctx_t *mc)
{
    if (!atomic_load(&mc->removed) && card_status(mc) == 0)
        latch_removed(mc);
    return atomic_load(&mc->removed) ? -ENODEV : 0;
}

static void *watch(void *arg)
{
    ps3mca_ctx_t *mc = arg;

    while (!atomic_load(&mc->stop) && !atomic_load(&mc->removed)) {
        uint8_t ev = 0;
        int n = 0;
        int r = libusb_interrupt_transfer(mc->dev, PS3MCA_EP_INT, &ev, 1, &n, 200);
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

    /* Before the login and before any ID is compared, so nothing is missed by it. */
    drain_events(mc);
    t = card_status(mc);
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

static int page_data_read(ps3mca_ctx_t *mc, uint32_t page_num,
                          uint8_t *data_buf, uint8_t *ecc_buf)
{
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
    int n = 0;

    if (send_recv(mc, cmd, sizeof(cmd), re, &n, sizeof(re)) != 0 || n != 7 ||
        re[1] != 0xaa || re[2] != 0)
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
    if (mmce_ping(mc))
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

    /* Third-party cards that logged in and so have an identity can be written, whether they
     * erase 16 pages at a time or 32 (larger cards; see ps3mca_write_block). */
    if (strcmp(mc->maker, "third-party") == 0 && mc->known)
        mc->readonly = 0;
    if (mc->page_size != MC_PAGE_SIZE || mc->page_count == 0 ||
        (mc->block_size != MC_PAGES_PER_BLOCK && mc->block_size != 2 * MC_PAGES_PER_BLOCK)) {
        fprintf(stderr, "[ps3mca] unsupported card geometry\n");
        return -ENOTSUP;
    }

    /* Measured on a MemCard PRO2: standard blocks, and a switch looks like a removal. */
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
    int r = block_erase(mc, block);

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
        r = block_erase(mc, jb2);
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
    r = block_erase(mc, jb2);
    if (r != 0 && session_recover(mc) == 0)
        r = block_erase(mc, jb2);
    return r;
}

/* Erase the journal once the caller has replayed it. */
static int ps3mca_recover(void *ctx, uint32_t jb1, uint32_t jb2)
{
    (void)jb1;
    ps3mca_ctx_t *mc = ctx;
    return mc->writable && !mc->readonly ? block_erase(mc, jb2) : -EROFS;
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
    mc->dev = libusb_open_device_with_vid_pid(mc->usb_ctx, PS3MCA_VID, PS3MCA_PID);
    if (!mc->dev) {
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

    /* Brief settle delay */
    usleep(50000);

    /* Run card init sequence */
    r = watch_prepare(mc);
    if (r == 0)
        r = watch_start(mc);
    if (r == 0)
        r = card_init(mc);
    if (r != 0 && mc->watching && ps3mca_open_error == EIO && !mc->known && card_status(mc) == 2) {
        usleep(300000);             /* just inserted, perhaps */
        r = card_init(mc);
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
    int t = card_status(mc);
    for (int i = 0; t == 1 && i < looks; i++) {
        usleep(100000);
        t = card_status(mc);
    }
    return t;
}

/* Returns 0 if stopped, -ENODEV when the adaptor is unplugged, or -EBUSY. */
static int watch_adaptor(ps3mca_ctx_t *mc, int (*stop)(void),
                         void (*adaptor)(int), void (*card)(int, int))
{
    uint8_t ev, junk[64];
    int n, last = -1, fails = 0, idle = 0, recheck = 0;

    int r = libusb_claim_interface(mc->dev, PS3MCA_INTERFACE);
    if (r != 0)
        return r == LIBUSB_ERROR_BUSY ? -EBUSY :
               r == LIBUSB_ERROR_NO_DEVICE ? -ENODEV : -EIO;
    adaptor(1);
    drain_events(mc);
    while (!stop()) {
        if (last < 0 || recheck > 0 || idle >= 10) {
            int t = settled_status(mc, 5);
            idle = 0;
            if (recheck > 0)
                recheck--;
            if (t >= 0) {
                fails = 0;
                if (t != last)
                    card(t != 0, t);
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
                card(0, 0);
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

int ps3mca_watch(int (*stop)(void), void (*adaptor)(int), void (*card)(int, int))
{
    int r = 0, shown = -1;
    ps3mca_ctx_t *mc = calloc(1, sizeof(*mc));

    if (!mc)
        return -ENOMEM;
    if (libusb_init(&mc->usb_ctx) != 0) {
        free(mc);
        return -EIO;
    }
    libusb_set_option(mc->usb_ctx, LIBUSB_OPTION_LOG_LEVEL, LIBUSB_LOG_LEVEL_NONE);
    while (!stop()) {
        mc->dev = libusb_open_device_with_vid_pid(mc->usb_ctx, PS3MCA_VID, PS3MCA_PID);
        if (mc->dev) {
            r = watch_adaptor(mc, stop, adaptor, card);
            libusb_close(mc->dev);
            mc->dev = NULL;
            if (r != -ENODEV)
                break;
            shown = -1;
        }
        r = 0;
        if (shown != 0) {
            adaptor(0);
            card(0, 0);
            shown = 0;
        }
        for (int i = 0; i < 10 && !stop(); i++)
            usleep(100000);
    }
    libusb_exit(mc->usb_ctx);
    free(mc);
    return r;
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
    mc->dev = libusb_open_device_with_vid_pid(mc->usb_ctx, PS3MCA_VID, PS3MCA_PID);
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
