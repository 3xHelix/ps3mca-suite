/* ps2fs_ops.h - FUSE operation table. Must be run single-threaded (-s). */
#ifndef PS2FS_OPS_H
#define PS2FS_OPS_H
#include <fuse3/fuse.h>
extern int ps2fs_ready_fd;     /* a byte is written here once mounted, if >= 0 */
const struct fuse_operations *ps2fs_get_operations(void);
#endif
