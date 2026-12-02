/**
 * file_backend.c - mc_backend implementation for .ps2 / .vmc image files.
 *
 * Supports two on-disk layouts:
 *
 *   ECC mode (PCSX2 .ps2 files):
 *     Each page is stored as 528 bytes: 512 data + 16 ECC/spare.
 *     On read we extract the 512 data bytes and verify ECC.
 *     On write we recompute ECC and store the full 528 bytes.
 *
 *   Raw mode (OPL .vmc files):
 *     Each page is stored as 512 bytes with no ECC on disk.
 *     ECC verification is skipped; writes store only data bytes.
 *
 * This backend is the "safe" path for testing without hardware.
 */

#include "mc_backend.h"
#include "ecc.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <stdint.h>
#include <unistd.h>
#include <sys/file.h>

/* -------------------------------------------------------------------------
 * Private state
 * ---------------------------------------------------------------------- */

typedef struct {
    FILE    *fp;
    int      writable;
    int      ecc;          /* 1 = 528-byte pages on disk, 0 = 512-byte pages */
    uint32_t page_count;   /* total pages; derived from file size at open     */
} file_ctx_t;

/* -------------------------------------------------------------------------
 * vtable implementations
 * ---------------------------------------------------------------------- */

static int file_read_page(void *ctx, uint32_t page_num, uint8_t *buf)
{
    file_ctx_t *fc = (file_ctx_t *)ctx;

    if (page_num >= fc->page_count)
        return -EINVAL;

    if (fc->ecc) {
        /* 528-byte on-disk page: read data + spare, verify ECC */
        uint8_t raw[MC_RAW_PAGE_SIZE];
        long offset = (long)page_num * MC_RAW_PAGE_SIZE;

        if (fseek(fc->fp, offset, SEEK_SET) != 0)
            return -errno;
        if (fread(raw, 1, MC_RAW_PAGE_SIZE, fc->fp) != MC_RAW_PAGE_SIZE)
            return ferror(fc->fp) ? -errno : -EIO;

        memcpy(buf, raw, MC_PAGE_SIZE);
        if (raw[MC_RAW_PAGE_SIZE - 1] != 0xff &&
            ecc_check(buf, raw + MC_PAGE_SIZE) < 0) {
            fprintf(stderr, "[file] uncorrectable ECC error, page %u\n", page_num);
            return -EBADMSG;
        }
    } else {
        /* 512-byte on-disk page: straight read */
        long offset = (long)page_num * MC_PAGE_SIZE;

        if (fseek(fc->fp, offset, SEEK_SET) != 0)
            return -errno;
        if (fread(buf, 1, MC_PAGE_SIZE, fc->fp) != MC_PAGE_SIZE)
            return ferror(fc->fp) ? -errno : -EIO;
    }

    return 0;
}

static int file_write_block(void *ctx, uint32_t block, const uint8_t *data,
                            uint32_t jb1, uint32_t jb2)
{
    (void)jb1; (void)jb2;
    file_ctx_t *fc = ctx;
    uint8_t out[MC_RAW_PAGE_SIZE * MC_PAGES_PER_BLOCK];
    size_t ps = fc->ecc ? MC_RAW_PAGE_SIZE : MC_PAGE_SIZE;

    if (!fc->writable)
        return -EROFS;
    if ((uint64_t)(block + 1) * MC_PAGES_PER_BLOCK > fc->page_count)
        return -EINVAL;

    for (int i = 0; i < MC_PAGES_PER_BLOCK; i++) {
        memcpy(out + i * ps, data + i * MC_PAGE_SIZE, MC_PAGE_SIZE);
        if (fc->ecc)
            ecc_compute(data + i * MC_PAGE_SIZE, out + i * ps + MC_PAGE_SIZE);
    }
    size_t len = ps * MC_PAGES_PER_BLOCK;
    if (fseek(fc->fp, (long)block * (long)len, SEEK_SET) != 0 ||
        fwrite(out, 1, len, fc->fp) != len || fflush(fc->fp) != 0)
        return -EIO;
    return 0;
}

static int file_recover(void *ctx, uint32_t jb1, uint32_t jb2)
{
    (void)ctx; (void)jb1; (void)jb2;   /* core replays journals via write_block */
    return 0;
}

static int file_read_raw(void *ctx, uint32_t page, uint8_t *data, uint8_t *spare)
{
    file_ctx_t *fc = ctx;
    if (page >= fc->page_count)
        return -EINVAL;
    long ps = fc->ecc ? MC_RAW_PAGE_SIZE : MC_PAGE_SIZE;
    if (fseek(fc->fp, (long)page * ps, SEEK_SET) != 0 ||
        fread(data, 1, MC_PAGE_SIZE, fc->fp) != MC_PAGE_SIZE)
        return -EIO;
    if (!fc->ecc)
        ecc_compute(data, spare);
    else if (fread(spare, 1, MC_SPARE_SIZE, fc->fp) != MC_SPARE_SIZE)
        return -EIO;
    return 0;
}

static int file_sync(void *ctx)
{
    file_ctx_t *fc = ctx;
    return fc->writable && fsync(fileno(fc->fp)) != 0 ? -errno : 0;
}

static void file_describe(void *ctx, mc_desc_t *d)
{
    memset(d, 0, sizeof(*d));
    d->ecc = ((file_ctx_t *)ctx)->ecc;
    d->erased = 0xff;
    d->card_type = 2;
}

static uint32_t file_get_page_count(void *ctx)
{
    file_ctx_t *fc = (file_ctx_t *)ctx;
    return fc->page_count;
}

static void file_close(void *ctx)
{
    file_ctx_t *fc = (file_ctx_t *)ctx;
    if (fc->fp)
        fclose(fc->fp);
    free(fc);
}

/* -------------------------------------------------------------------------
 * Constructor
 * ---------------------------------------------------------------------- */

mc_backend_t *file_backend_open(const char *path, int writable, int ecc)
{
    file_ctx_t *fc = calloc(1, sizeof(*fc));
    if (!fc)
        return NULL;

    fc->writable = writable;
    fc->ecc      = ecc;
#ifdef _WIN32
    fc->fp       = fopen(path, writable ? "r+bN" : "rbN");    /* N: not inherited; Windows refuses "e" */
#else
    fc->fp       = fopen(path, writable ? "r+be" : "rbe");
#endif
    if (!fc->fp) {
        free(fc);
        return NULL;
    }

    /* One writer, or any number of readers, at a time. Filesystems without
     * lock support are let through, as before. */
    if (flock(fileno(fc->fp), (writable ? LOCK_EX : LOCK_SH) | LOCK_NB) != 0 &&
        errno == EWOULDBLOCK) {
        fclose(fc->fp);
        free(fc);
        errno = EWOULDBLOCK;
        return NULL;
    }

    /* Determine page count from file size */
    if (fseek(fc->fp, 0, SEEK_END) != 0) {
        fclose(fc->fp);
        free(fc);
        return NULL;
    }
    long file_size = ftell(fc->fp);
    if (file_size <= 0) {
        fclose(fc->fp);
        free(fc);
        errno = EINVAL;
        return NULL;
    }

    if (ecc < 0)    /* 528-byte pages carry a factor of 33; raw cards never do */
        ecc = file_size % (MC_RAW_PAGE_SIZE * MC_PAGES_PER_BLOCK) == 0;
    fc->ecc = ecc;
    size_t page_bytes = ecc ? MC_RAW_PAGE_SIZE : MC_PAGE_SIZE;
    fc->page_count    = (uint32_t)(file_size / page_bytes);

    fprintf(stderr, "[file_backend] opened '%s' — %u pages, %s ECC, %s\n",
            path, fc->page_count,
            ecc      ? "with"     : "without",
            writable ? "writable" : "read-only");

    mc_backend_t *b = malloc(sizeof(*b));
    if (!b) {
        fclose(fc->fp);
        free(fc);
        return NULL;
    }

    b->read_page      = file_read_page;
    b->write_block    = file_write_block;
    b->write_eblock   = NULL;
    b->recover        = file_recover;
    b->read_raw       = file_read_raw;
    b->sync           = file_sync;
    b->gone           = NULL;
    b->get_page_count = file_get_page_count;
    b->close          = file_close;
    b->describe       = file_describe;
    b->erase_pages    = 0;              /* any layout */
    b->ctx            = fc;

    return b;
}
