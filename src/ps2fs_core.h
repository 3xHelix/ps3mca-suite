/* ps2fs_core.h - PS2 memory card filesystem (backend-agnostic).
 *
 * Not thread-safe: run FUSE single-threaded. All writes go to a RAM cache
 * and reach the card, in crash-safe order, on ps2fs_sync(). */
#ifndef PS2FS_CORE_H
#define PS2FS_CORE_H

#include "mc_backend.h"
#include "superblock.h"
#include <stdint.h>
#include <time.h>
#include <sys/types.h>

#define PS2FS_NAME_MAX  31   /* 32-byte field, kept NUL-terminated */

#define DF_READ         0x0001
#define DF_WRITE        0x0002
#define DF_EXECUTE      0x0004
#define DF_FILE         0x0010
#define DF_DIRECTORY    0x0020
#define DF_0400         0x0400   /* set by the console on everything */
#define DF_EXISTS       0x8000

/* Longest name ps2fs_create and ps2fs_rename accept; default PS2FS_NAME_MAX.
 * Cards do hold 32-character names without a NUL; raise it to copy those. */
extern size_t ps2fs_name_limit;

typedef struct __attribute__((packed)) {
    uint16_t mode, unused1;
    uint32_t length;          /* bytes, or number of slots for a directory */
    uint8_t  created[8];
    uint32_t cluster;         /* relative to alloc_offset; ~0 = empty file */
    uint32_t dir_entry;       /* in ".": this directory's slot in its parent */
    uint8_t  modified[8];
    uint32_t attr;
    uint8_t  unused2[28];
    char     name[32];
    uint8_t  unused3[416];
} ps2fs_dirent_t;

typedef struct {
    ps2fs_dirent_t de;
    uint32_t dir;             /* first cluster of containing directory */
    uint32_t slot;
    int      is_dir;
} ps2fs_node_t;

int  ps2fs_mount(mc_backend_t *b, int writable);
void ps2fs_unmount(void);
int  ps2fs_sync(void);
int  ps2fs_gone(void);      /* card was removed; everything is refused */
int  ps2fs_unsaved(void);   /* safe from any thread */
int  ps2fs_lookup(const char *path, ps2fs_node_t *out);
int  ps2fs_readdir(const ps2fs_node_t *dir,
                   int (*cb)(const ps2fs_node_t *, void *), void *arg);
int  ps2fs_read(const ps2fs_node_t *n, char *buf, size_t size, off_t off);
int  ps2fs_write(ps2fs_node_t *n, const char *buf, size_t size, off_t off);
int  ps2fs_truncate(ps2fs_node_t *n, off_t size);
int  ps2fs_create(const char *path, int is_dir);
int  ps2fs_remove(const char *path, int want_dir);
int  ps2fs_rename(const char *from, const char *to, int noreplace);
int  ps2fs_set_mtime(ps2fs_node_t *n, time_t t);
/* Delete a file, or a directory and everything below it, as one change. */
int  ps2fs_remove_tree(const char *path);
/* Directory `from` takes the place (slot and name) of its sibling `to`, whose
 * contents are then freed. `to` is always whole on the card, old or new. */
int  ps2fs_replace_dir(const char *from, const char *to);
/* Set mode, attr and both timestamps as given; the type cannot change. */
int  ps2fs_set_meta(const char *path, const ps2fs_dirent_t *src);
void ps2fs_drop_cache(void);   /* re-read from the card; only when all is saved */
void ps2fs_stamp(uint8_t ts[8], time_t when);
/* The current time; PS3MCA_NOW (seconds since 1970) fixes it, so that tests can compare images byte for byte. */
time_t ps2fs_now(void);
void ps2fs_usage(uint32_t *total, uint32_t *avail);
int  ps2fs_has_free(uint32_t clusters);
void ps2fs_unmount_keep(void);                   /* cache kept for the next mount of this card */          /* without reading the whole table */
int  ps2fs_mkdir_room(const char *path, uint32_t entries);  /* a folder with room for this many */
time_t ps2fs_time(const uint8_t ts[8]);

/* Build a fresh filesystem; refuses nothing, so callers must confirm. */
int  ps2fs_format(mc_backend_t *b);

/* Write blocks that are entirely free on the card without the journal. Twice as fast, but a
 * power cut can leave an unreadable block in free space: for filling an empty card only. */
extern int ps2fs_direct;
/* A block that nothing on the card uses (by the table on the card), from the end; -ENOSPC. */
int  ps2fs_free_block(uint32_t *bl);

/* A freshly formatted card of `pages` pages in memory; *out is malloc'd. */
int  ps2fs_layout(uint32_t pages, uint32_t ppb, uint8_t **out);
/* Whether this program writes a filesystem with ppb pages per erase block to a medium that
 * erases erase_pages at a time (0: an image). */
int  ps2fs_layout_writable(uint32_t ppb, uint32_t erase_pages);
/* Page 0 lost while its erase block was being rewritten (it shares one with the allocation
 * table on cards with 32-page blocks): the superblock of a finished copy of block 0 in the
 * journal, which is always the last two erase blocks. 0 if found. */
int  ps2fs_sb_from_journal(uint32_t total, uint32_t erase_pages,
                           int (*rd)(void *ctx, uint32_t page, uint8_t *buf), void *ctx,
                           ps2fs_superblock_t *out);

/* What a PS2 makes of a card (Sony's mcman, mcman_setdevinfos and mcman_checkBackupBlocks). */
/* Format version 1.0 (bytes 28 and 30 of page 0): the console treats the card as unformatted. */
int  ps2fs_sb_unformatted(const ps2fs_superblock_t *s);
/* The console's corrections of alloc_end: version 1.1 cards whose alloc_end counts from cluster 0,
 * and never past the card. */
void ps2fs_sb_adjust(ps2fs_superblock_t *s);
/* The first two root entries must be named exactly "." and "..", or the card is unformatted. */
int  ps2fs_root_names_ok(const char n0[32], const char n1[32]);
/* Whether the journal's erased marks read as zeroes: the card's own flag on hardware (the
 * console takes it from the card, never from the superblock), the superblock's in an image. */
int  ps2fs_erases_to_zero(mc_backend_t *b, const ps2fs_superblock_t *s);
#endif
