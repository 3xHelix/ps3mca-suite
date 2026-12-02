/* ps1fs.h - PS1 memory card filesystem on a 128 KB image in memory. No I/O.
 * See docs/PS1_SUPPORT.md. */
#ifndef PS1FS_H
#define PS1FS_H
#include <stddef.h>
#include <stdint.h>

#define PS1_SIZE    131072u
#define PS1_SEC     128u
#define PS1_SECS    1024u
#define PS1_BLOCK   8192u
#define PS1_BLOCKS  15
#define PS1_NAME    20
#define PS1_ICON    512u            /* title frame and three icon frames */

typedef struct {
    char name[PS1_NAME + 1];        /* bytes as on the card */
    int  n, blk[PS1_BLOCKS];        /* blocks 1..15, in order */
    int  ok;                        /* chain and size agree */
    int  deleted;
} ps1_save_t;

/* Header and its checksum. */
int  ps1_formatted(const uint8_t *d);
/* Number of sectors on the bad-sector list. */
int  ps1_bad_sectors(const uint8_t *d);
/* Copy with the replacement sectors in place: use this for reading saves. */
void ps1_logical(const uint8_t *d, uint8_t *out);
int  ps1_list(const uint8_t *d, ps1_save_t v[PS1_BLOCKS], int deleted);
int  ps1_free_blocks(const uint8_t *d);
void ps1_read(const uint8_t *logical, const ps1_save_t *s, uint8_t *out);
void ps1_mcs_header(const ps1_save_t *s, uint8_t h[PS1_SEC]);
/* Problems found; calls err for each. */
int  ps1_check(const uint8_t *d, void (*err)(void *, const char *), void *arg);
void ps1_format(uint8_t *d);
/* Add a save. Uses only free blocks. 0, or -1 if there is no room. */
int  ps1_add(uint8_t *d, const char *name, const uint8_t *data, int n);
void ps1_delete(uint8_t *d, const ps1_save_t *s);
/* 0, or -1 if a block has been reused. */
int  ps1_undelete(uint8_t *d, const ps1_save_t *s);
/* Single-save file -> name and data pointer. Blocks, or 0 if not recognised. */
int  ps1_parse_single(const uint8_t *f, size_t n, char name[PS1_NAME + 1], const uint8_t **data);
/* Offset of the 128 KB in a card image file, or -1. */
long ps1_image_offset(const uint8_t *head, size_t n, uint64_t size);
#endif
