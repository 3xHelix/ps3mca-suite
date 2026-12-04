/* tool_ps1.inc - the PS1 half of ps3mca-cli, included by tool.c.
 *
 * A PS1 card has no ID. Its "card_id" is a fingerprint of its whole contents, so
 * --confirm-id means "exactly what I was shown". Every write to a physical card
 * also needs --pre-backup; a removal, or the card's power-up flag coming back,
 * stops everything. Nothing is sent to the card before p1_commit(). */

typedef struct {
    const char *path;
    int      hw, fd, part;
    ps1hw_t *h;
    long     off;
    uint8_t  raw[PS1_SIZE], l[PS1_SIZE];
    char     id[17];
} p1_t;

static p1_t *p1_open_list[2];

static void p1_close(p1_t *c)
{
    for (int i = 0; i < 2; i++)
        if (p1_open_list[i] == c)
            p1_open_list[i] = NULL;
    if (c->h)
        ps1hw_close(c->h);
    if (c->fd >= 0)
        close(c->fd);
    free(c);
}

static void p1_close_all(void)
{
    for (int i = 0; i < 2; i++)
        if (p1_open_list[i])
            p1_close(p1_open_list[i]);
}

static void p1_die(int r, const char *what)
{
    if (r == -ENODEV)
        die("removed", "%s: the card was removed", what);
    die("io", "%s: the card did not answer correctly", what);
}

static void p1_read_all(p1_t *c, uint8_t *to, const char *phase)
{
    for (uint32_t s = 0; s < PS1_SECS; s++) {
        cancel_point();
        int r = ps1hw_read(c->h, s, to + s * PS1_SEC);
        if (r)
            p1_die(r, "reading");
        progress(phase, s + 1, PS1_SECS);
    }
}

#define P1_PART 2                   /* p1_open: only the directory, for now */

static void p1_read_some(p1_t *c, uint32_t s, uint32_t n)
{
    for (; n--; s++) {
        cancel_point();
        int r = ps1hw_read(c->h, s, c->raw + s * PS1_SEC);
        if (r)
            p1_die(r, "reading");
    }
}

static void p1_ident(p1_t *c)
{
    /* Part of every PS1 card ID: never change it, or all IDs change. */
    static const char label[] = "ps2mc ps1 contents 1";
    uint8_t h[32];
    sha256_t s;

    sha256_init(&s);
    sha256_update(&s, label, sizeof(label));
    sha256_update(&s, c->raw, PS1_SIZE);
    sha256_final(&s, h);
    for (int i = 0; i < 8; i++)
        snprintf(c->id + i * 2, 3, "%02x", h[i]);
    ps1_logical(c->raw, c->l);
}

/* A PS1 image file? Never opens anything but a regular file. */
static int p1_is_image(const char *path)
{
    struct stat st;
    uint8_t h[16] = {0};
    int fd, ok = 0;

    if (stat(path, &st) || !S_ISREG(st.st_mode) || st.st_size < (off_t)PS1_SIZE ||
        st.st_size > (off_t)PS1_SIZE + 4096)
        return 0;
    if ((fd = open(path, O_RDONLY | O_CLOEXEC)) < 0)
        return 0;
    if (pread(fd, h, sizeof(h), 0) == (ssize_t)sizeof(h))
        ok = ps1_image_offset(h, sizeof(h), (uint64_t)st.st_size) >= 0;
    close(fd);
    return ok;
}

static int p1_is(const char *path)
{
    static int hw_type[2] = { -2, -2 };     /* asked once per run and adaptor */
    static const char *asked[2];
    int i;
    if (!use_hw(path))
        return p1_is_image(path);
    for (i = 0; i < 2 && asked[i] && strcmp(asked[i], path) != 0; i++)
        ;
    if (i == 2)
        return ps1hw_type() == 1;
    asked[i] = path;
    if (hw_type[i] == -2)
        hw_type[i] = ps1hw_type();
    return hw_type[i] == 1;
}

static p1_t *p1_open(const char *path, int writable)
{
    p1_t *c = need(calloc(1, sizeof(*c)));
    c->path = path;
    c->fd = -1;
    if (writable == P1_PART && !is_hw(path))
        writable = 0;
    c->hw = is_hw(path);
    if (p1_open_list[0])
        p1_open_list[1] = c;
    else
        p1_open_list[0] = c;
    cancel_point();
    if (c->hw) {
        use_hw(path);
        if (!(c->h = ps1hw_open()))
            die_open_hw();
        if (writable != P1_PART)
            p1_read_all(c, c->raw, "read");
        else
            p1_read_some(c, 0, 64);
    } else {
        struct stat st;
        uint8_t h[16];
        c->fd = open(path, (writable ? O_RDWR : O_RDONLY) | O_CLOEXEC);
        if (c->fd < 0)
            die(errno == EACCES || errno == EPERM || errno == EROFS ? "readonly" : "io", "%s: %s", path,
                strerror(errno));
        if (flock(c->fd, (writable ? LOCK_EX : LOCK_SH) | LOCK_NB))
            die("busy", "%s: in use by another program", path);
        if (fstat(c->fd, &st) || pread(c->fd, h, sizeof(h), 0) != (ssize_t)sizeof(h) ||
            (c->off = ps1_image_offset(h, sizeof(h), (uint64_t)st.st_size)) < 0)
            die("badfs", "%s is not a PS1 card image", path);
        if (writable && c->off)
            die("unsupported", "only raw 128 KB images can be written; convert it first");
        if (pread(c->fd, c->raw, PS1_SIZE, c->off) != (ssize_t)PS1_SIZE)
            die("io", "%s: could not be read", path);
    }
    if (writable != P1_PART || !c->hw)
        p1_ident(c);
    c->part = c->hw && writable == P1_PART;
    return c;
}

static void p1_need_fs(const p1_t *c)
{
    if (!ps1_formatted(c->raw))
        die("badfs", "there is no PS1 filesystem here");
}

static int p1_find(const p1_t *c, const char *name, ps1_save_t *s, int deleted)
{
    ps1_save_t v[PS1_BLOCKS];
    int n = ps1_list(c->raw, v, deleted);

    for (int i = 0; i < n; i++)
        if (strcmp(v[i].name, name) == 0) {
            *s = v[i];
            return 1;
        }
    return 0;
}

static void p1_get(const p1_t *c, const char *name, ps1_save_t *s, int icon)
{
    p1_need_fs(c);
    if (!p1_find(c, name, s, 0))
        die("notfound", "%s: not found", name);
    if (!s->ok)
        die("badfs", "this save is damaged");
    if (c->part) {
        p1_t *w = (p1_t *)c;
        for (int i = 0; i < s->n; i++)
            p1_read_some(w, (uint32_t)s->blk[i] * 64, icon ? PS1_ICON / PS1_SEC : 64);
        ps1_logical(w->raw, w->l);
    }
}

/* Options every write to a physical PS1 card needs, before anything is opened. */
static void p1_write_options(const char *dst)
{
    hw_write_options(dst, 1);
}

/* ---- writing ---------------------------------------------------------- */

static void p1_put(p1_t *c, uint32_t s, const uint8_t *data)
{
    if (c->hw) {
        int r = ps1hw_write(c->h, s, data);
        if (r == -EBADMSG)
            die("io", "sector %u could not be written; the safety backup holds the old contents", s);
        if (r)
            p1_die(r, "writing");
    } else if (pwrite(c->fd, data, PS1_SEC, (off_t)s * PS1_SEC) != (ssize_t)PS1_SEC) {
        die(errno == ENOSPC || errno == EDQUOT ? "space" : "io", "%s: %s", c->path, strerror(errno));
    }
    memcpy(c->raw + s * PS1_SEC, data, PS1_SEC);
}

static void p1_flush(p1_t *c)
{
    if (!c->hw && fsync(c->fd))
        die("io", "%s: %s", c->path, strerror(errno));
}

/* Stage of a changed sector. Ordinary changes: save data into blocks that were free,
 * then the new links (52, 53), then the new first frames (51), and only then frames
 * that stop being 51, so that a replaced save is there until its successor is. Last
 * the other frames of deleted saves. A whole-card change blanks the header first and
 * writes it last, so an interrupted one reads as unformatted, not as a wrong mixture. */
static int p1_stage(const p1_t *c, const uint8_t *to, uint32_t s)
{
    if (s >= 64)
        return 0;
    if (s >= 1 && s <= 15) {
        uint8_t was = c->raw[s * PS1_SEC], now = to[s * PS1_SEC];
        if (was == 0x51 && now != 0x51)
            return 3;
        if (now == 0x51)
            return 2;
        return now == 0x52 || now == 0x53 ? 1 : 4;
    }
    return 1;
}

static void p1_commit(p1_t *c, const uint8_t *to, int whole)
{
    uint8_t todo[PS1_SECS] = {0}, stage[PS1_SECS] = {0}, back[PS1_SEC];
    uint32_t total = 0, done = 0;

    if (ps1_bad_sectors(c->raw))
        die("unsupported", "the card has remapped bad sectors; it can only be read");
    if (c->hw && (!opt.confirm || strcmp(opt.confirm, c->id) != 0))
        die("confirm", "the card's contents are not the ones that were confirmed");
    for (uint32_t s = 0; s < PS1_SECS; s++)
        if (memcmp(c->raw + s * PS1_SEC, to + s * PS1_SEC, PS1_SEC)) {
            todo[s] = 1;
            stage[s] = whole ? (s != 0) ? 0 : 1 : p1_stage(c, to, s);
            total++;
        }
    if (whole && total && !todo[0])
        todo[0] = stage[0] = 1, total++;
    if (opt.pre_backup) {           /* and compare with a second reading of the card */
        out_open(opt.pre_backup);
        out_write(c->raw, PS1_SIZE);
        out_flush();
        if (c->hw && !(opt.formatting && opt.no_verify) && !opt.verify_card) {
            uint8_t h[32];
            sha256(c->raw, PS1_SIZE, h);
            out_check(h, "pre-backup-verify");
        } else if (c->hw && !(opt.formatting && opt.no_verify)) {
            uint8_t *again = need(malloc(PS1_SIZE));
            p1_read_all(c, again, "pre-backup-verify");
            if (memcmp(again, c->raw, PS1_SIZE))
                die("mismatch", "the card read differently the second time");
            free(again);
        }
        cancel_point();
        out_commit();
    }
    cancel_point();
    cancellable = 0;                /* point of no return */
    progress("write", 0, total);
    if (whole && total) {
        uint8_t zero[PS1_SEC] = {0};
        p1_put(c, 0, zero);
        p1_flush(c);
    }
    for (int k = 0; k <= 4; k++) {
        for (uint32_t s = 0; s < PS1_SECS; s++)
            if (todo[s] && stage[s] == k) {
                p1_put(c, s, to + s * PS1_SEC);
                progress("write", ++done, total);
            }
        p1_flush(c);
    }
    for (uint32_t s = 0; s < PS1_SECS && !(opt.no_readback && c->hw); s++) {
        if (opt.no_pre && !todo[s])
            continue;               /* not touched */
        int r = c->hw ? ps1hw_read(c->h, s, back) :
                pread(c->fd, back, PS1_SEC, (off_t)s * PS1_SEC) == (ssize_t)PS1_SEC ? 0 : -EIO;
        if (r)
            p1_die(r, "verifying");
        if (memcmp(back, to + s * PS1_SEC, PS1_SEC))
            die("mismatch", "sector %u does not hold what was written to it", s);
        progress("verify", s + 1, PS1_SECS);
    }
    p1_ident(c);
}

static void p1_result_id(const p1_t *c)
{
    fputs(",\"card_id\":", J);
    if (c->hw)
        js(J, c->id);
    else
        fputs("null", J);
}

static void p1_new_name(const char *n)
{
    valid_new_name(n, "the save name", PS1_NAME);
}

/* Put a save on c, replacing one of the same name only if told to. */
static void p1_store(p1_t *c, const char *name, const uint8_t *data, int n, int *replaced)
{
    ps1_save_t old;
    uint8_t *to = need(malloc(PS1_SIZE));

    p1_need_fs(c);
    memcpy(to, c->raw, PS1_SIZE);
    *replaced = p1_find(c, name, &old, 0);
    if (*replaced && !opt.overwrite)
        die("exists", "%s: already exists", name);
    if (ps1_add(to, name, data, n))
        die("space", "not enough free space: %d blocks are needed, %d are free", n, ps1_free_blocks(to));
    if (*replaced)
        ps1_delete(to, &old);
    p1_commit(c, to, 0);
    free(to);
}

/* ---- commands --------------------------------------------------------- */

static void p1_info_into(p1_t *c, const char *path)
{
    int fmt = ps1_formatted(c->raw), fr = fmt ? ps1_free_blocks(c->raw) : 0;

    fprintf(J, ",\"system\":\"ps1\",\"kind\":\"%s\",\"path\":", c->hw ? "hw" : "image");
    js(J, path);
    fprintf(J, ",\"format\":\"raw\",\"total_bytes\":%u,\"pages\":%u,\"formatted\":%s,\"page_size\":%u,"
            "\"pages_per_cluster\":64,\"cluster_size\":%u,\"pages_per_block\":64,\"clusters\":16,"
            "\"alloc_offset\":1,\"alloc_end\":15,\"max_alloc\":15,\"rootdir\":0,\"ifc\":[],\"bad_blocks\":[",
            PS1_SIZE, PS1_SECS, fmt ? "true" : "false", PS1_SEC, PS1_BLOCK);
    int first = 1;
    for (int i = 16; fmt && i < 36; i++) {
        uint32_t s;
        memcpy(&s, c->raw + i * PS1_SEC, 4);
        if (s != NONE) {
            fprintf(J, "%s%u", first ? "" : ",", s);
            first = 0;
        }
    }
    fputs("],\"backup_blocks\":[],\"version\":null,\"flags\":0,\"ecc\":false,\"card_type\":1", J);
    if (fmt)
        fprintf(J, ",\"free_kb\":%d,\"used_kb\":%d,\"total_kb\":120", fr * 8, 120 - fr * 8);
    else
        fputs(",\"free_kb\":null,\"used_kb\":null,\"total_kb\":null", J);
    p1_result_id(c);
    fprintf(J, ",\"sony_id\":%s,\"auth\":\"none\",\"journal\":\"clean\",\"fmcb\":false,\"damaged\":false,"
            "\"fault\":\"%s\",\"keyfile\":null", c->hw && ps1hw_sony(c->h) ? "true" : "false",
            fmt ? "" : "unformatted");
}

static void p1_info(char **a)
{
    p1_t *c = p1_open(a[0], 0);
    p1_info_into(c, a[0]);
    p1_close(c);
}

static void p1_entry(const char *dir, const char *file, uint32_t size, int *first)
{
    char p[64];
    snprintf(p, sizeof(p), file ? "%s/%s" : "%s", dir, file);
    fprintf(J, "%s{\"path\":", *first ? "" : ",");
    js_card(J, p, sizeof(p));
    fprintf(J, ",\"dir\":%s,\"size\":%u,\"mode\":%u,\"created\":0,\"modified\":0,\"protected\":false}",
            file ? "false" : "true", size, file ? 0x8497 : 0x8427);
    *first = 0;
}

static void p1_ls(char **a)
{
    p1_t *c = p1_open(a[0], opt.info ? 0 : P1_PART);    /* info reads the whole card */
    ps1_save_t v[PS1_BLOCKS];
    int first = 1, n;

    if (opt.info) {
        fputs(",\"info\":{\"ev\":\"info\"", J);
        p1_info_into(c, a[0]);
        fputc('}', J);
        if (!ps1_formatted(c->raw)) {           /* a plain `ls` says why */
            fputs(",\"entries\":null,\"damaged\":null", J);
            p1_close(c);
            return;
        }
    }
    p1_need_fs(c);
    n = ps1_list(c->raw, v, 0);
    fputs(",\"system\":\"ps1\",\"entries\":[", J);
    for (int i = 0; i < n; i++)
        if (v[i].name[0]) {
            p1_entry(v[i].name, NULL, 0, &first);
            p1_entry(v[i].name, "icon.ps1", PS1_ICON, &first);
            p1_entry(v[i].name, "save.mcs", PS1_SEC + (uint32_t)v[i].n * PS1_BLOCK, &first);
        }
    fputs("],\"damaged\":[", J);
    first = 1;
    for (int i = 0; i < n; i++)
        if (!v[i].ok && v[i].name[0]) {
            fputs(first ? "" : ",", J);
            js_card(J, v[i].name, sizeof(v[i].name));
            first = 0;
        }
    n = ps1_list(c->raw, v, 1);
    fputs("],\"deleted\":[", J);
    for (int i = 0; i < n; i++) {
        uint8_t *t = need(malloc(PS1_SIZE));
        memcpy(t, c->raw, PS1_SIZE);
        fprintf(J, "%s{\"name\":", i ? "," : "");
        js_card(J, v[i].name, sizeof(v[i].name));
        fprintf(J, ",\"blocks\":%d,\"recoverable\":%s}", v[i].n, ps1_undelete(t, &v[i]) ? "false" : "true");
        free(t);
    }
    putc(']', J);
    p1_close(c);
}

/* The .mcs form of a save; caller frees. */
static uint8_t *p1_mcs(const p1_t *c, const ps1_save_t *s, size_t *n)
{
    uint8_t *m = need(malloc(PS1_SEC + (size_t)s->n * PS1_BLOCK));
    ps1_mcs_header(s, m);
    ps1_read(c->l, s, m + PS1_SEC);
    *n = PS1_SEC + (size_t)s->n * PS1_BLOCK;
    return m;
}

static void p1_out(const char *path, const void *p, size_t n)
{
    out_open(path);
    out_write(p, n);
    cancel_point();
    out_commit();
}

static void p1_cat(char **a)
{
    char *arg = card_arg(a[1]), *f;
    if (*arg == '/')
        arg++;
    f = strrchr(arg, '/');
    if (!f)
        die("notfound", "%s: not found", a[1]);
    *f++ = 0;
    p1_t *c = p1_open(a[0], P1_PART);
    ps1_save_t s;
    size_t n;

    p1_get(c, arg, &s, strcmp(f, "icon.ps1") == 0);
    uint8_t *m = p1_mcs(c, &s, &n);
    int icon = strcmp(f, "icon.ps1") == 0;
    if (!icon && strcmp(f, "save.mcs"))
        die("notfound", "%s: not found", a[1]);
    if (icon)
        n = PS1_ICON;
    p1_out(a[2], icon ? m + PS1_SEC : m, n);
    fputs(",\"path\":", J);
    js(J, a[2]);
    fprintf(J, ",\"bytes\":%zu", n);
    free(m);
    p1_close(c);
}

static void p1_export(char **a)
{
    const char *name = folder_arg(a[1]);
    p1_t *c = p1_open(a[0], P1_PART);
    ps1_save_t s;
    size_t n;

    p1_get(c, name, &s, 0);
    uint8_t *m = p1_mcs(c, &s, &n);
    p1_out(a[2], m, n);
    fputs(",\"path\":", J);
    js(J, a[2]);
    fprintf(J, ",\"files\":1,\"bytes\":%zu", n);
    free(m);
    p1_close(c);
}

static void p1_stored(const p1_t *c, const char *name, int n, int replaced)
{
    fputs(",\"name\":", J);
    js_card(J, name, PS1_NAME);
    fprintf(J, ",\"files\":1,\"bytes\":%u,\"replaced\":%s,\"verified\":%s", (unsigned)n * PS1_BLOCK,
            replaced ? "true" : "false", c->hw ? CHECKED : "true");
    p1_result_id(c);
}

static void p1_import(char **a)
{
    uint8_t *f = need(malloc(PS1_SIZE));
    const uint8_t *data;
    char in[PS1_NAME + 1];
    struct stat st;
    int replaced, fd, n;
    ssize_t k;

    p1_write_options(a[0]);
    if (stat(a[1], &st))
        die(errno == ENOENT ? "notfound" : "io", "%s: %s", a[1], strerror(errno));
    if (!S_ISREG(st.st_mode) || st.st_size >= (off_t)PS1_SIZE)
        die("unsupported", "%s is not a PS1 save", a[1]);
    if ((fd = open(a[1], O_RDONLY | O_CLOEXEC)) < 0)
        die("io", "%s: %s", a[1], strerror(errno));
    k = read(fd, f, PS1_SIZE);
    close(fd);
    if (k != st.st_size || !(n = ps1_parse_single(f, (size_t)k, in, &data)))
        die("unsupported", "%s is not a PS1 save (.mcs)", a[1]);
    const char *name = opt.as ? card_arg(opt.as) : in;
    p1_new_name(name);
    p1_t *c = p1_open(a[0], 1);
    p1_store(c, name, data, n, &replaced);
    p1_stored(c, name, n, replaced);
    free(f);
    p1_close(c);
}

static void p1_copy(char **a)
{
    const char *dir = folder_arg(a[1]), *name = opt.as ? card_arg(opt.as) : dir;
    ps1_save_t s;
    int replaced;
    size_t n;

    if (is_hw(a[0]) && is_hw(a[2]) && !other_adaptor(a[0], a[2]))
        die("unsupported", "the same adaptor cannot be both; copy through an image, or name two adaptors as hw@PORT");
    p1_write_options(a[2]);
    p1_new_name(name);
    p1_t *c = p1_open(a[0], P1_PART);
    p1_get(c, dir, &s, 0);
    uint8_t *m = p1_mcs(c, &s, &n);
    p1_close(c);
    c = p1_open(a[2], 1);
    p1_store(c, name, m + PS1_SEC, s.n, &replaced);
    p1_stored(c, name, s.n, replaced);
    free(m);
    p1_close(c);
}

static void p1_rm(char **a)
{
    const char *name = folder_arg(a[1]);
    uint8_t *to = need(malloc(PS1_SIZE));
    ps1_save_t s;

    p1_write_options(a[0]);
    p1_t *c = p1_open(a[0], 1);
    p1_need_fs(c);
    if (!p1_find(c, name, &s, 0))
        die("notfound", "%s: not found", a[1]);
    memcpy(to, c->raw, PS1_SIZE);
    ps1_delete(to, &s);
    p1_commit(c, to, 0);
    fputs(",\"name\":", J);
    js_card(J, name, PS1_NAME);
    p1_result_id(c);
    free(to);
    p1_close(c);
}

static void cmd_undelete(char **a)
{
    const char *name = folder_arg(a[1]);
    uint8_t *to = need(malloc(PS1_SIZE));
    ps1_save_t s;

    p1_write_options(a[0]);
    if (!p1_is(a[0]))
        die("unsupported", "only PS1 cards keep deleted saves");
    p1_t *c = p1_open(a[0], 1);
    p1_need_fs(c);
    if (p1_find(c, name, &s, 0))
        die("exists", "%s: already exists", a[1]);
    if (!p1_find(c, name, &s, 1))
        die("notfound", "%s: not found", a[1]);
    memcpy(to, c->raw, PS1_SIZE);
    if (ps1_undelete(to, &s))
        die("space", "its space has been reused");
    p1_commit(c, to, 0);
    fputs(",\"name\":", J);
    js_card(J, name, PS1_NAME);
    p1_result_id(c);
    free(to);
    p1_close(c);
}

static void p1_sha(const uint8_t *d, uint8_t h[32]) { sha256(d, PS1_SIZE, h); }

static void p1_backup(char **a)
{
    uint8_t h[32];
    if (opt.format && strcmp(opt.format, "raw"))
        die("unsupported", "PS1 cards have no ECC; use --format raw");
    p1_t *c = p1_open(a[0], 0);
    out_open(a[1]);
    out_write(c->raw, PS1_SIZE);
    out_flush();
    if (c->hw && !opt.no_verify && !opt.verify_card) {
        uint8_t h0[32];
        sha256(c->raw, PS1_SIZE, h0);
        out_check(h0, "verify");
    } else if (c->hw && !opt.no_verify) {
        uint8_t *again = need(malloc(PS1_SIZE));
        p1_read_all(c, again, "verify");
        if (memcmp(again, c->raw, PS1_SIZE))
            die("mismatch", "the card read differently the second time");
        free(again);
    }
    cancel_point();
    out_commit();
    p1_sha(c->raw, h);
    fputs(",\"path\":", J);
    js(J, a[1]);
    fprintf(J, ",\"format\":\"raw\",\"bytes\":%u,\"ecc_corrected\":0,\"ecc_bad\":0,\"verified\":%s,\"sha256\":",
            PS1_SIZE, opt.no_verify ? "false" : "true");
    jhex(J, h);
    p1_close(c);
}

static void p1_whole_result(const p1_t *c)
{
    fprintf(J, ",\"verified\":%s,\"journal_completed\":false,\"pre_backup\":", c->hw ? CHECKED : "true");
    if (opt.pre_backup)
        js(J, opt.pre_backup);
    else
        fputs("null", J);
    p1_result_id(c);
}

static void p1_restore(char **a)
{
    uint8_t *to = need(malloc(PS1_SIZE));
    p1_write_options(a[1]);
    if (is_hw(a[0]))
        die("unsupported", "only images can be restored");
    p1_t *c = p1_open(a[0], 0);
    p1_need_fs(c);
    if (ps1_bad_sectors(c->raw))
        die("mismatch", "the image comes from a card with remapped sectors");
    memcpy(to, c->raw, PS1_SIZE);
    p1_close(c);
    c = p1_open(a[1], 1);
    uint32_t n = 0;
    for (uint32_t s = 0; s < PS1_SECS; s++)
        n += memcmp(c->raw + s * PS1_SEC, to + s * PS1_SEC, PS1_SEC) != 0;
    p1_commit(c, to, 1);
    fprintf(J, ",\"blocks_written\":%u", n);
    p1_whole_result(c);
    free(to);
    p1_close(c);
}

static void p1_format_cmd(char **a)
{
    uint8_t *to = need(malloc(PS1_SIZE));
    p1_write_options(a[0]);
    p1_t *c = p1_open(a[0], 1);
    ps1_format(to);
    if (opt.no_pre)                 /* quick: only the system block; nothing refers to the rest */
        memcpy(to + PS1_BLOCK, c->raw + PS1_BLOCK, PS1_SIZE - PS1_BLOCK);
    p1_commit(c, to, 1);
    p1_whole_result(c);
    free(to);
    p1_close(c);
}

static void p1_verify(char **a)
{
    p1_t *c[2];
    uint8_t h[2][32];
    int n = 0;

    for (int i = 0; i < 2; i++) {
        c[i] = p1_open(a[i], 0);
        p1_sha(c[i]->raw, h[i]);
    }
    char list[128] = "";
    for (int b = 0; b < 16; b++)
        if (memcmp(c[0]->raw + b * PS1_BLOCK, c[1]->raw + b * PS1_BLOCK, PS1_BLOCK))
            sprintf(list + strlen(list), "%s%d", n++ ? "," : "", b);
    fprintf(J, ",\"equal\":%s,\"blocks_differ\":[%s],\"sha256_a\":", n ? "false" : "true", list);
    jhex(J, h[0]);
    fputs(",\"sha256_b\":", J);
    jhex(J, h[1]);
    p1_close(c[1]);
    p1_close(c[0]);
}

static void p1_err(void *arg, const char *m)
{
    int *first = arg;
    fputs(*first ? "" : ",", J);
    js(J, m);
    *first = 0;
}

static void p1_check(char **a)
{
    int first = 1, n;
    ps1_save_t v[PS1_BLOCKS];
    p1_t *c = p1_open(a[0], 0);

    fputs(",\"errors\":[", J);
    n = ps1_check(c->raw, p1_err, &first);
    fprintf(J, "],\"error_count\":%d,\"ecc_corrected\":0,\"ecc_bad\":0,\"lost_clusters\":0,\"files\":%d,"
            "\"journal\":\"clean\"", n, ps1_formatted(c->raw) ? ps1_list(c->raw, v, 0) : 0);
    p1_close(c);
}

static void p1_convert(char **a)
{
    if (!opt.format || strcmp(opt.format, "raw"))
        die("unsupported", "PS1 images can only be converted to --format raw");
    p1_t *c = p1_open(a[0], 0);
    p1_out(a[1], c->raw, PS1_SIZE);
    fputs(",\"path\":", J);
    js(J, a[1]);
    fprintf(J, ",\"format\":\"raw\",\"bytes\":%u", PS1_SIZE);
    p1_close(c);
}

static void p1_create(char **a)
{
    uint8_t *d = need(malloc(PS1_SIZE));
    if (opt.format && strcmp(opt.format, "raw"))
        die("unsupported", "PS1 images have no ECC; use --format raw");
    ps1_format(d);
    p1_out(a[0], d, PS1_SIZE);
    fputs(",\"path\":", J);
    js(J, a[0]);
    fputs(",\"size_mb\":0,\"system\":\"ps1\",\"format\":\"raw\"", J);
    free(d);
}

/* Which half of the tool handles a command. Operands that are cards must agree. */
static void (*p1_dispatch(const char *cmd, char **a))(char **)
{
    static const struct { const char *name; void (*fn)(char **); int c1, c2; } t[] = {
        { "info", p1_info, 0, -1 }, { "ls", p1_ls, 0, -1 }, { "cat", p1_cat, 0, -1 },
        { "export", p1_export, 0, -1 }, { "import", p1_import, 0, -1 }, { "copy", p1_copy, 0, 2 },
        { "rm", p1_rm, 0, -1 }, { "backup", p1_backup, 0, -1 }, { "restore", p1_restore, 0, 1 },
        { "verify", p1_verify, 0, 1 }, { "check", p1_check, 0, -1 }, { "convert", p1_convert, 0, -1 },
        { "format", p1_format_cmd, 0, -1 },
    };
    if (strcmp(cmd, "create") == 0 && opt.size && strcmp(opt.size, "ps1") == 0)
        return p1_create;
    for (size_t i = 0; i < sizeof(t) / sizeof(t[0]); i++) {
        if (strcmp(cmd, t[i].name))
            continue;
        int x = p1_is(a[t[i].c1]), y = t[i].c2 < 0 ? x : p1_is(a[t[i].c2]);
        if (x != y) {               /* let the PS2 side report a file that is not there */
            const char *other = a[x ? t[i].c2 : t[i].c1];
            struct stat st;
            if (is_hw(other) || stat(other, &st) == 0)
                die("unsupported", "a PS1 card and a PS2 card cannot be combined");
        }
        return x && y ? t[i].fn : NULL;
    }
    return NULL;
}
