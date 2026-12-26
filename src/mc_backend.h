/**
 * mc_backend.h - Pluggable I/O backend interface for PS2 memory card access.
 *
 * This abstraction sits between ps2mcfs (the FUSE filesystem logic) and the
 * actual storage medium. Two backends are provided:
 *
 *   - file_backend:   reads/writes a .ps2 / .vmc image file (existing behaviour)
 *   - ps3mca_backend: reads/writes a physical PS2 memory card via the PS3
 *                     Memory Card Adaptor (CECHZM1 / SCEH-0001, USB 054c:02ea)
 *                     using libusb-1.0.
 *
 * Every backend exposes the same small vtable. Upper layers call only
 * these functions and never touch the medium directly.
 *
 * Page layout on all PS2 memory cards:
 *   - Page size: 512 bytes of data + 16 bytes ECC (528 bytes total on wire)
 *   - Page 0 is the superblock
 *   - All addresses passed to read_page / write_page are zero-based page numbers
 */

#ifndef MC_BACKEND_H
#define MC_BACKEND_H

#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>

/* -------------------------------------------------------------------------
 * Constants
 * ---------------------------------------------------------------------- */

#define MC_PAGE_SIZE        512   /* data bytes per page                   */
#define MC_SPARE_SIZE        16   /* ECC/spare bytes per page              */
#define MC_PAGES_PER_BLOCK   16   /* pages per erase block                 */
#define MC_BLOCK_SIZE      (MC_PAGE_SIZE * MC_PAGES_PER_BLOCK)
#define MC_RAW_PAGE_SIZE   (MC_PAGE_SIZE + MC_SPARE_SIZE)  /* wire size    */

/* -------------------------------------------------------------------------
 * Backend vtable
 * ---------------------------------------------------------------------- */

typedef struct mc_backend mc_backend_t;

typedef struct {
    int     hw;              /* physical card */
    int     ecc;             /* spare bytes returned by read_raw are real */
    uint8_t erased;          /* value of erased bytes: 0xff or 0x00 */
    int     card_type;       /* 2 = PS2 */
    char    maker[12];       /* "sony" answers like one, "third-party", "mmce", "unknown", "" */
    char    login[16];       /* key set and slot that worked, or "" */
    char    mmce[7];         /* MMCE product, id and revision as hex, or "" */
    int     readonly;        /* never written by this program */
    uint32_t erase_pages;    /* pages one erase wipes: 16 or 32; 0 for images */
    int     is_volatile;     /* the same device can present another card: its ID is not enough */
    char    card_id[17];     /* one-way hash of the MagicGate identity, or "" */
} mc_desc_t;

struct mc_backend {
    /**
     * read_page - Read one 512-byte page of data from the card.
     *
     * @ctx:      opaque backend context returned by the open function
     * @page_num: zero-based page index
     * @buf:      caller-allocated buffer of at least MC_PAGE_SIZE bytes
     *
     * Returns 0 on success, -EBADMSG if the page is damaged beyond what
     * its ECC can correct, or another negative errno on failure.
     * ECC bytes are NOT returned; the backend validates them internally.
     */
    int (*read_page)(void *ctx, uint32_t page_num, uint8_t *buf);

    /**
     * write_block - Replace one block of 16 pages (MC_BLOCK_SIZE bytes).
     *
     * Blocks, not pages, are the unit of writing because flash must be
     * erased a block at a time. Hardware verifies by reading back.
     * jb1/jb2 are the superblock's backup blocks used as a power-loss
     * journal, in the superblock's own units (pages_per_block); pass 0,0
     * to write without journalling. On a card that erases 32 pages at a
     * time the backend keeps the other 16 pages of the erase block as they
     * are on the card, and journals the whole erase block.
     */
    int (*write_block)(void *ctx, uint32_t block, const uint8_t *data,
                       uint32_t jb1, uint32_t jb2);

    /* Replace one whole erase block of erase_pages pages, as write_block does for 16.
     * Used for cards that erase 32 pages at a time, so that changing both halves costs one
     * erase and one journal entry rather than two. NULL where not needed (images). */
    int (*write_eblock)(void *ctx, uint32_t eblock, const uint8_t *data,
                        uint32_t jb1, uint32_t jb2);

    /* Finish a pending journal entry. Returns 0, or negative errno. */
    int (*recover)(void *ctx, uint32_t jb1, uint32_t jb2);

    /* Read a page with its spare bytes, unmodified (for raw backups). */
    int (*read_raw)(void *ctx, uint32_t page, uint8_t *data, uint8_t *spare);

    /* Non-zero, for good, once the card has been removed. May be NULL. */
    int (*gone)(void *ctx);

    /* Force written data to stable storage. */
    int (*sync)(void *ctx);

    /**
     * get_page_count - Return total number of pages on this card.
     *
     * @ctx: opaque backend context
     *
     * This should match the value declared in the card superblock.
     * File backends derive this from the file size; hardware backends
     * read it from the superblock after open.
     */
    uint32_t (*get_page_count)(void *ctx);

    /**
     * close - Release all resources held by this backend instance.
     *
     * @ctx: opaque backend context (must not be used after this call)
     */
    void (*close)(void *ctx);

    /* Facts for display and for write confirmation. May be NULL. */
    void (*describe)(void *ctx, mc_desc_t *out);

    /** Opaque per-backend state (do not access directly). */
    void *ctx;

    /* Pages one erase wipes on the medium: 16 or 32. 0 for images, where
     * any layout can be written. */
    uint32_t erase_pages;
};

/* Convenience wrappers so callers don't have to dereference twice */
static inline int mc_read_page(mc_backend_t *b, uint32_t pg, uint8_t *buf)
{
    return b->read_page(b->ctx, pg, buf);
}

static inline uint32_t mc_page_count(mc_backend_t *b)
{
    return b->get_page_count(b->ctx);
}

static inline void mc_close(mc_backend_t *b)
{
    b->close(b->ctx);
    free(b);
}

/* -------------------------------------------------------------------------
 * Backend constructors
 * ---------------------------------------------------------------------- */

/**
 * file_backend_open - Open a .ps2 / .vmc image file as a backend.
 *
 * @path:     path to the memory card image file
 * @writable: non-zero to open read-write, zero for read-only
 * @ecc:      non-zero if the file contains ECC bytes (528-byte pages, PCSX2
 *            style); zero for raw 512-byte pages (OPL VMC style)
 *
 * Returns a fully initialised mc_backend_t on success, or NULL on failure
 * (errno is set).
 */
mc_backend_t *file_backend_open(const char *path, int writable, int ecc);

/**
 * ps3mca_backend_open - Open a physical PS2 memory card via the PS3 adaptor.
 *
 * Locates the PS3 Memory Card Adaptor (USB VID 054c PID 02ea) on ps3mca_port,
 * performs the adaptor initialisation sequence, optionally runs MagicGate
 * authentication if mg_keys is non-NULL, then reads the superblock to
 * determine card geometry.
 *
 * @writable: non-zero to enable write operations
 * @mg_keys:  path to a file containing MagicGate keys in the ps3mca-tool
 *            INI format.  NULL skips MagicGate,
 *            which official Sony cards require for any access.
 *
 * Returns a fully initialised mc_backend_t on success, or NULL on failure
 * (errno is set).  Must be called as root or with appropriate udev rules
 * granting access to the USB device.
 */
mc_backend_t *ps3mca_backend_open(int writable, const char *mg_keys);

/* Which adaptor ps3mca_backend_open, ps1hw_open and ps1hw_type use: the USB port it is plugged
 * into ("BUS-PORT.PORT...", as Linux names it), or NULL for the first one in port order. */
extern const char *ps3mca_port;
#define PS3MCA_PORT_LEN      32
#define PS3MCA_MAX_ADAPTORS  8

/* The ports of the adaptors plugged in, in port order, and what each is: a Sony adaptor, an
 * emulator acting as one (a MemCard PRO2), or not known. Returns how many, or -1. Claims nothing
 * and sends nothing to a card (one standard string request each). */
#define PS3MCA_KIND_UNKNOWN   0
#define PS3MCA_KIND_SONY      1
#define PS3MCA_KIND_EMULATOR  2
int ps3mca_list(char (*ports)[PS3MCA_PORT_LEN], int *kinds, int max);

/* Why ps3mca_backend_open failed: ENODEV no adaptor, ENOMEDIUM no card, EBUSY
 * adaptor in use, EACCES no MagicGate login, EMEDIUMTYPE PS1 card, EAGAIN the
 * adaptor has no card ready (PS3MCA_NOT_READY), ETIMEDOUT the adaptor stopped
 * answering, ECANCELED ps3mca_cancel() said so, EIO other. */
extern int ps3mca_open_error;

/* Card type reported for an adaptor that answers, but not with 0, 1 or 2. */
#define PS3MCA_NOT_READY 3
/* Card type the watch reports for an empty slot holding an SD card adapter (MC2SIO, MX4SIO): see sdhw_open. */
#define PS3MCA_SD_ADAPTER 4

/* If set and it returns non-zero, requests to the card fail with -ECANCELED. */
extern int (*ps3mca_cancel)(void);

/* Have the physical card wrap the content key of a KELF header (at least 128 bytes) for
 * itself. Writes nothing to flash. Checked by asking the card to unwrap it again.
 * 0, -EACCES no retail login, -EINVAL not a KELF, -EILSEQ check failed, -EIO, -ENODEV. */
int ps3mca_bind(mc_backend_t *b, const uint8_t *header, uint32_t *offset, uint8_t key[32]);

/* Report adaptor and card changes until stop() is non-zero, for every adaptor (or only the
 * one on ps3mca_port), each from its own thread; the callbacks are called one at a time.
 * Sends only AA 40 (and AA 52 page 0 to wake a MemCard PRO2) and reads the interrupt endpoint.
 * port is NULL when there is no adaptor at all. present: 0, 1, or PS3MCA_ADAPTOR_BUSY (in use
 * by another program, retried). Ports in the comma-separated ps3mca_watch_skip are left alone.
 * plugged (may be NULL) gets every adaptor plugged in, skipped ones too, first and on each change.
 * Returns 0, or -errno. */
#define PS3MCA_ADAPTOR_BUSY  2
extern const char *ps3mca_watch_skip;
int ps3mca_watch(int (*stop)(void), void (*adaptor)(const char *port, int present),
                 void (*card)(const char *port, int present, int type),
                 void (*plugged)(char (*ports)[PS3MCA_PORT_LEN], const int *kinds, int n));

/* PS1 cards: no login, 1024 sectors of 128 bytes, no erase. */
typedef struct ps1hw ps1hw_t;
int      ps1hw_type(void);          /* 0 none, 1 PS1, 2 PS2, PS3MCA_NOT_READY, <0 unknown; sends only AA 40 */
ps1hw_t *ps1hw_open(void);          /* NULL: see ps3mca_open_error */
int      ps1hw_read(ps1hw_t *h, uint32_t sector, uint8_t *data);
/* Writes and reads back. -EBADMSG: the sector does not take the data. */
int      ps1hw_write(ps1hw_t *h, uint32_t sector, const uint8_t *data);
int      ps1hw_sony(ps1hw_t *h);    /* answers Get ID as Sony cards do */
int      ps1hw_gone(ps1hw_t *h);
void     ps1hw_close(ps1hw_t *h);

/* A microSD card in a memory card slot adapter (MC2SIO, MX4SIO) in the Sony adaptor: an SD card in SPI
 * mode on the card's lines. The adaptor waits for the card's acknowledge after every byte but the last,
 * which an SD card never gives, so every exchange is a single byte (about 4 KB/s). No command that
 * writes is sent unless sdhw_writable() was called. */
typedef struct sdhw sdhw_t;
typedef struct {
    uint64_t sectors;               /* 512-byte sectors */
    int      high_capacity;         /* SDHC/SDXC (block addressed) */
    uint8_t  maker;                 /* CID manufacturer ID */
    char     oem[3], product[6];    /* from the CID, printable ASCII */
    uint32_t serial;
} sdhw_info_t;
/* NULL: ps3mca_open_error is ENODEV no adaptor, EBUSY in use, EMEDIUMTYPE a memory card is in it,
 * ENOMEDIUM nothing answers as an SD card, EIO other. */
sdhw_t  *sdhw_open(void);
void     sdhw_info(sdhw_t *h, sdhw_info_t *out);
/* n sectors from lba into buf (n * 512 bytes), checked by their CRC. 0, -EIO, -ECANCELED, -ENODEV. */
int      sdhw_read(sdhw_t *h, uint64_t lba, uint32_t n, uint8_t *buf);
/* One sector written (CMD24), then read back and compared. 0, -EIO, -EILSEQ (read back differently),
 * -EROFS (the card's write-protect), -ECANCELED, -ENODEV. Only after sdhw_writable(h). */
int      sdhw_write(sdhw_t *h, uint64_t lba, const uint8_t *buf);
void     sdhw_writable(sdhw_t *h);
void     sdhw_close(sdhw_t *h);

/* Speed test. While ps3mca_timing is set every command/answer pair is timed, by sub-command
 * (the byte after 0x81). ps3mca_put_raw_block erases a block and writes pages exactly as read
 * by read_raw, leaving erased pages erased, then compares. ps3mca_usb_info: 12 = USB 1.1. */
typedef struct { uint32_t n; uint64_t ns, min, max; } ps3mca_stat_t;
extern ps3mca_stat_t ps3mca_stats[256];
extern int ps3mca_timing;
/* 0: writes are not read back (PS2 blocks, PS1 sectors). The caller skips its own checks too. */
extern int ps3mca_readback;
int  ps3mca_put_raw_block(mc_backend_t *b, uint32_t block, const uint8_t *data, const uint8_t *spare);
void ps3mca_usb_info(mc_backend_t *b, int *mbps, int *hubs);

/* Called once, from a watcher thread, when a physical card is removed. */
extern void (*mc_on_removed)(void);

#endif /* MC_BACKEND_H */
