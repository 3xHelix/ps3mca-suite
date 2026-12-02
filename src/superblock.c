/**
 * superblock.c - Parse and validate PS2FS superblocks across card sizes.
 */

#include "superblock.h"
#include <string.h>
#include <stdio.h>

int superblock_parse(const uint8_t *page0,
                     ps2fs_superblock_t *sb_out,
                     mc_geometry_t *geo_out)
{
    ps2fs_superblock_t sb;
    memcpy(&sb, page0, sizeof(sb));

    /* Validate magic string */
    if (memcmp(sb.magic, PS2FS_MAGIC, PS2FS_MAGIC_LEN) != 0) {
        return -1;
    }

    if (sb_out)
        memcpy(sb_out, &sb, sizeof(sb));

    if (geo_out) {
        geo_out->page_size            = sb.page_len;
        geo_out->pages_per_cluster    = sb.pages_per_cluster;
        geo_out->cluster_size         = sb.page_len * sb.pages_per_cluster;
        geo_out->clusters_per_card    = sb.clusters_per_card;
        geo_out->total_pages          = sb.clusters_per_card * sb.pages_per_cluster;
        geo_out->rootdir_cluster      = sb.rootdir_cluster;

        /*
         * Each FAT entry is 4 bytes; entries-per-cluster tells us how many
         * clusters a single indirect FAT cluster can address.
         */
        geo_out->fat_entries_per_cluster = geo_out->cluster_size / 4;

        /* Approximate usable space: allocatable clusters * cluster size */
        uint32_t alloc_clusters = sb.alloc_end - sb.alloc_offset;
        geo_out->usable_bytes = alloc_clusters * geo_out->cluster_size;
    }

    return 0;
}

void superblock_print(const mc_geometry_t *geo)
{
    printf("PS2 Memory Card Geometry\n");
    printf("-------------------------\n");
    printf("  Page size:             %u bytes\n", geo->page_size);
    printf("  Pages per cluster:     %u\n", geo->pages_per_cluster);
    printf("  Cluster size:          %u bytes\n", geo->cluster_size);
    printf("  Clusters per card:     %u\n", geo->clusters_per_card);
    printf("  Total pages:           %u\n", geo->total_pages);
    printf("  Root dir cluster:      %u\n", geo->rootdir_cluster);
    printf("  Usable space:          %.2f MB (%u bytes)\n",
           (double)geo->usable_bytes / (1024.0 * 1024.0), geo->usable_bytes);
    printf("  Total capacity:        %.2f MB\n",
           (double)((uint64_t)geo->total_pages * geo->page_size) / (1024.0 * 1024.0));
}
