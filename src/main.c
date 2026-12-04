/* main.c - ps3mca-fuse command line. See usage() below. */
#define FUSE_USE_VERSION 31
#include "mc_backend.h"
#include "superblock.h"
#include "ps2fs_core.h"
#include "ps2fs_ops.h"
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "ps1fs.h"
#include "ps1_fuse.h"
#include <fcntl.h>
#include <sys/stat.h>
#include <spawn.h>
#include <sys/wait.h>

static void usage(const char *p)
{
    fprintf(stderr,
        "Usage: %s [-f] [-o opts] <source> <mountpoint>\n"
        "       %s -i [-o opts] <source>            show card geometry\n"
        "       %s -d <backup.ps2> <source>         back up the whole card\n"
        "\n"
        "  <source>        'hw' (PS3 Memory Card Adaptor), 'hw@PORT' (the one on that\n"
        "                  USB port, see ps3mca-cli adaptors) or an image file\n"
        "  -f              stay in the foreground\n"
        "  -o ro           read-only\n"
        "  -o ecc / noecc  force image page format (default: auto-detect)\n"
        "  -o mgkeys=PATH  MagicGate keys (default: ~/.config/ps3mca/ps3mca.ini,\n"
        "                  then ~/ps3mca.ini)\n"
        "  -o format       ERASE an image file and create an empty filesystem\n",
        p, p, p);
}

extern char **environ;

/* Watcher thread: the card has just been pulled out. */
static void on_removed(void)
{
    const char *msg = ps2fs_unsaved()
        ? "Card removed while data was unsaved: some changes were NOT saved. "
          "Unmount, reinsert the card and mount again."
        : "Card removed while in use. Access is blocked until you unmount and "
          "mount again.";
    char *av[] = { "notify-send", "-u", "critical", "-a", "PS2 Memory Card", "-i",
                   "dialog-warning", "PS2 Memory Card", (char *)msg, NULL };
    pid_t pid;

    fprintf(stderr, "[ps3mca] %s\n", msg);
    if (!getenv("PS3MCA_CARD_QUIET") &&
        posix_spawnp(&pid, "notify-send", NULL, NULL, av, environ) == 0)
        waitpid(pid, NULL, 0);
}

/* Is it a PS1 card image? Also reads it, if img is given. */
static int ps1_image(const char *path, uint8_t *img)
{
    struct stat st;
    uint8_t h[16] = {0};
    long off = -1;
    int fd, ok = 0;

    if (stat(path, &st) || !S_ISREG(st.st_mode) || st.st_size > (off_t)PS1_SIZE + 4096 ||
        (fd = open(path, O_RDONLY | O_CLOEXEC)) < 0)
        return 0;
    if (pread(fd, h, sizeof(h), 0) == (ssize_t)sizeof(h))
        off = ps1_image_offset(h, sizeof(h), (uint64_t)st.st_size);
    if (off >= 0)
        ok = !img || pread(fd, img, PS1_SIZE, off) == (ssize_t)PS1_SIZE;
    close(fd);
    return ok;
}

static char *default_keys(void)
{
    static char path[4096];
    /* As ps3mca-cli: the current place, the one before the rename, the home folder. */
    const char *rel[] = { ".config/ps3mca/ps3mca.ini", ".config/ps2mc-fuse/ps3mca.ini", "ps3mca.ini" };
    const char *home = getenv("HOME");
    for (int i = 0; home && i < 3; i++) {
        snprintf(path, sizeof(path), "%s/%s", home, rel[i]);
        if (access(path, R_OK) == 0)
            return path;
    }
    return NULL;
}

/* Raw 528-byte-page backup. Never overwrites an existing file. */
static int backup(mc_backend_t *b, const char *path)
{
    uint8_t p[MC_RAW_PAGE_SIZE];
    uint32_t n = mc_page_count(b), i;
    int fd = open(path, O_WRONLY | O_CREAT | O_EXCL, 0644);
    FILE *f = fd < 0 ? NULL : fdopen(fd, "wb");

    if (!f) {
        perror(path);
        return 1;
    }
    for (i = 0; i < n; i++) {
        if (b->read_raw(b->ctx, i, p, p + MC_PAGE_SIZE)) {
            fprintf(stderr, "\nread error at page %u\n", i);
            break;
        }
        if (fwrite(p, 1, sizeof(p), f) != sizeof(p)) {
            perror(path);
            break;
        }
        if (i % 256 == 255 || i + 1 == n)
            fprintf(stderr, "\rbacking up: %u%%", (unsigned)((uint64_t)(i + 1) * 100 / n));
    }
    int bad = fflush(f) != 0 || fsync(fd) != 0;
    bad |= fclose(f) != 0;
    if (i != n || bad) {
        fprintf(stderr, "\nbackup FAILED; removing incomplete %s\n", path);
        unlink(path);
        return 1;
    }
    fprintf(stderr, "\n");
    return 0;
}

int main(int argc, char *argv[])
{
    int fg = 0, info = 0, ro = 0, format = 0, ecc = -1, opt;
    char *keys = NULL, *dump = NULL;

    while ((opt = getopt(argc, argv, "fio:d:h")) != -1) {
        switch (opt) {
        case 'f': fg = 1; break;
        case 'i': info = 1; break;
        case 'd': dump = optarg; break;
        case 'o':
            for (char *t = strtok(optarg, ","); t; t = strtok(NULL, ",")) {
                if (!strcmp(t, "ro")) ro = 1;
                else if (!strcmp(t, "rw")) ro = 0;
                else if (!strcmp(t, "format")) format = 1;
                else if (!strcmp(t, "ecc")) ecc = 1;
                else if (!strcmp(t, "noecc")) ecc = 0;
                else if (!strncmp(t, "mgkeys=", 7)) keys = t + 7;
                else {
                    fprintf(stderr, "Unknown option: %s\n", t);
                    return 1;
                }
            }
            break;
        default:
            usage(argv[0]);
            return opt != 'h';
        }
    }
    int mount = !info && !dump;
    if (argc - optind != 1 + (mount && !(format && argc - optind == 1))) {
        usage(argv[0]);
        return 1;
    }
    const char *src = argv[optind], *mnt = argv[optind + 1];
    /* "hw": the first adaptor in USB port order; "hw@PORT": the one on that port. */
    int hw = !strcmp(src, "hw") || !strncmp(src, "hw@", 3);
    if (hw && src[2] == '@') {
        const char *port = src + 3;
        if (!*port || strlen(port) >= PS3MCA_PORT_LEN || strspn(port, "0123456789-.") != strlen(port)) {
            fprintf(stderr, "%s: an adaptor is hw or hw@PORT, with PORT as `ps3mca-cli adaptors` lists it\n", src);
            return 1;
        }
        ps3mca_port = port;
    }
    if (format && (hw || ro || !mount)) {
        fprintf(stderr, "-o format is only allowed on writable image files\n");
        return 1;
    }
    if (!mnt)
        mount = 0;
    if (!mount && !format)
        ro = 1;

    /* Fork before touching USB (libusb handles do not survive fork), and let
     * the parent wait so failures are still reported to the shell. */
    if (mount && !fg) {
        int p[2];
        char c;
        if (pipe(p)) {
            perror("pipe");
            return 1;
        }
        pid_t pid = fork();
        if (pid < 0) {
            perror("fork");
            return 1;
        }
        if (pid) {
            close(p[1]);
            return read(p[0], &c, 1) == 1 ? 0 : 1;
        }
        close(p[0]);
        fcntl(p[1], F_SETFD, FD_CLOEXEC);
        setsid();
        ps2fs_ready_fd = p[1];
    }

    int p1 = hw ? ps1hw_type() == 1 : ps1_image(src, NULL);
    if (p1) {
        static uint8_t img[PS1_SIZE];
        if (!mount || format) {
            fprintf(stderr, "For PS1 cards, use ps3mca-cli.\n");
            return 1;
        }
        if (!ro) {
            fprintf(stderr, "PS1 cards can only be mounted read-only (-o ro).\n");
            return 1;
        }
        mc_on_removed = on_removed;
        ps1hw_t *h = hw ? ps1hw_open() : NULL;
        if (hw ? !h : !ps1_image(src, img)) {
            fprintf(stderr, "Cannot open %s\n", src);
            return 1;
        }
        int r = ps1_load(img, h);
        r = r ? 1 : ps1_mount(argv[0], mnt, ps2fs_ready_fd);
        if (h)
            ps1hw_close(h);
        return r;
    }

    mc_backend_t *b = hw ? ps3mca_backend_open(!ro, keys ? keys : default_keys())
                         : file_backend_open(src, !ro, ecc);
    if (!b) {
        fprintf(stderr, "Cannot open %s: %s\n", src, strerror(errno));
        if (hw)
            fprintf(stderr, "Check the adaptor (lsusb -d 054c:02ea), the card, "
                            "udev permissions and the key file.\n");
        return 1;
    }

    mc_desc_t desc = {0};
    if (b->describe)
        b->describe(b->ctx, &desc);
    if (hw && !ro && mount && (desc.readonly || desc.is_volatile)) {
        fprintf(stderr, "This card (%s) can only be mounted read-only (-o ro).\n", desc.maker);
        mc_close(b);
        return 1;
    }
    mc_on_removed = on_removed;
    int ret = 1;
    uint8_t page0[MC_PAGE_SIZE];
    mc_geometry_t geo;
    if (format) {
        int r = ps2fs_format(b);
        fprintf(stderr, "format: %s\n", r ? strerror(-r) : "ok");
        ret = r != 0;
    }
    if (dump) {
        ret = backup(b, dump);
    } else if (info) {
        if (mc_read_page(b, 0, page0) || superblock_parse(page0, NULL, &geo))
            fprintf(stderr, "No PS2 filesystem found.\n");
        else {
            superblock_print(&geo);
            ret = 0;
        }
    } else if (mount && !(format && ret) && ps2fs_mount(b, !ro) == 0) {
        char *fa[] = { argv[0], (char *)mnt, "-f", "-s", "-o",
                       ro ? "ro,fsname=ps3mca" : "fsname=ps3mca" };
        ret = fuse_main(6, fa, ps2fs_get_operations(), NULL);
        ps2fs_unmount();
    }
    mc_close(b);
    return ret;
}
