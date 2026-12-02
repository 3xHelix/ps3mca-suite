/**
 * superblock.h - PS2FS superblock structure and geometry validation.
 *
 * The PS2 memory card filesystem superblock lives in page 0. Its layout
 * is fixed regardless of card capacity; the *values* inside it (page count,
 * cluster size, FAT offsets, etc.) scale with card size and are what let
 * ps2mcfs / this tool support 8/16/32/64/128 MB cards uniformly.
 *
 * Reference: http://www.csclub.uwaterloo.ca:11068/mymc/ps2mcfs.html
 */

#ifndef SUPERBLOCK_H
#define SUPERBLOCK_H

#include <stdint.h>

#define PS2FS_MAGIC "Sony PS2 Memory Card Format "
#define PS2FS_MAGIC_LEN 28
#define PS2FS_VERSION_LEN 12

/*
 * On-disk superblock layout (page 0), packed, little-endian.
 * Total declared size: 340 bytes (rest of page 0 is padding/unused).
 */
typedef struct __attribute__((packed)) {
    char     magic[PS2FS_MAGIC_LEN];   /* "Sony PS2 Memory Card Format "    */
    char     version[PS2FS_VERSION_LEN]; /* e.g. "1.2.0.0\0\0\0\0\0"        */
    uint16_t page_len;                 /* bytes per page, usually 512      */
    uint16_t pages_per_cluster;        /* usually 2                        */
    uint16_t pages_per_block;          /* usually 16                      */
    uint16_t unused1;
    uint32_t clusters_per_card;        /* total clusters on the card       */
    uint32_t alloc_offset;             /* first allocatable cluster        */
    uint32_t alloc_end;                /* last allocatable cluster + 1     */
    uint32_t rootdir_cluster;          /* cluster of root directory entry  */
    uint32_t backup_block1;
    uint32_t backup_block2;
    uint8_t  unused2[8];
    uint32_t ifc_list[32];             /* indirect FAT cluster list        */
    uint32_t bad_block_list[32];
    uint8_t  card_type;                /* 2 = PS2 card                     */
    uint8_t  card_flags;
    uint16_t unused3;
} ps2fs_superblock_t;

/* Derived geometry, computed after reading the superblock */
typedef struct {
    uint32_t total_pages;
    uint32_t page_size;
    uint32_t pages_per_cluster;
    uint32_t cluster_size;       /* page_size * pages_per_cluster          */
    uint32_t clusters_per_card;
    uint32_t fat_entries_per_cluster;
    uint32_t rootdir_cluster;
    uint32_t usable_bytes;       /* approx. usable space after FS overhead */
} mc_geometry_t;

/**
 * superblock_parse - Parse a raw page-0 buffer into a superblock struct
 *                     and derive full geometry.
 *
 * @page0:    512 bytes read from page 0 of the card
 * @sb_out:   receives the parsed superblock (can be NULL if not needed)
 * @geo_out:  receives derived geometry information
 *
 * Returns 0 on success, -1 if the magic string doesn't match (not a
 * valid / formatted PS2 memory card).
 */
int superblock_parse(const uint8_t *page0,
                     ps2fs_superblock_t *sb_out,
                     mc_geometry_t *geo_out);

/**
 * superblock_print - Print a human-readable geometry report to stdout.
 */
void superblock_print(const mc_geometry_t *geo);

#endif /* SUPERBLOCK_H */
