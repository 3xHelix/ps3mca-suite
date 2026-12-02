#ifndef PS1_FUSE_H
#define PS1_FUSE_H
#include "mc_backend.h"
int ps1_load(const uint8_t *image, ps1hw_t *h);     /* one of the two; 0 or -errno */
int ps1_mount(char *argv0, const char *mnt, int ready_fd);
#endif
