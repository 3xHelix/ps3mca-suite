/* ps1fs.c - PS1 memory card filesystem. Must survive arbitrary bytes. */
#include "ps1fs.h"
#include <stdio.h>
#include <string.h>

#define FRAME(d, i) ((d) + (size_t)(i) * PS1_SEC)
#define FIRST 0x51
#define MID   0x52
#define LAST  0x53
#define NOSEC 0xffffffffu

static uint32_t r32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }
static void w32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; i++) p[i] = (uint8_t)(v >> 8 * i); }
static uint8_t xor(const uint8_t *f) { uint8_t x = 0; for (int i = 0; i < 127; i++) x ^= f[i]; return x; }
static void seal(uint8_t *f) { f[127] = xor(f); }
static int sealed(const uint8_t *f) { return f[127] == xor(f); }
static uint32_t state(const uint8_t *d, int b) { return r32(FRAME(d, b)); }
static int is_used(uint32_t s) { return s == FIRST || s == MID || s == LAST; }
static int is_free(uint32_t s) { return s >= 0xa0 && s <= 0xa3; }

int ps1_formatted(const uint8_t *d) { return d[0] == 'M' && d[1] == 'C' && sealed(d); }

int ps1_bad_sectors(const uint8_t *d)
{
    int n = 0;
    for (int i = 16; i < 36; i++)
        n += r32(FRAME(d, i)) != NOSEC;
    return n;
}

void ps1_logical(const uint8_t *d, uint8_t *out)
{
    memcpy(out, d, PS1_SIZE);
    for (int i = 0; i < 20; i++) {
        uint32_t s = r32(FRAME(d, 16 + i));
        if (s >= 64 && s < PS1_SECS)
            memcpy(FRAME(out, s), FRAME(d, 36 + i), PS1_SEC);
    }
}

/* Chain of the save whose first frame is b. */
static void chain(const uint8_t *d, int b, ps1_save_t *s)
{
    uint32_t base = state(d, b) - FIRST, seen = 0;
    const uint8_t *f = FRAME(d, b);

    memset(s, 0, sizeof(*s));
    s->deleted = base != 0;
    memcpy(s->name, f + 10, PS1_NAME);
    for (int c = b; ; ) {
        s->blk[s->n++] = c;
        seen |= 1u << c;
        unsigned next = FRAME(d, c)[8] | FRAME(d, c)[9] << 8;
        if (next == 0xffff) {
            s->ok = s->n == 1 || state(d, c) == LAST + base;
            break;
        }
        if (next >= PS1_BLOCKS || seen & 1u << (next + 1))
            break;
        c = (int)next + 1;
        if (state(d, c) != MID + base && state(d, c) != LAST + base)
            break;
    }
    for (int i = 0; i < s->n; i++)
        s->ok &= sealed(FRAME(d, s->blk[i]));
    s->ok &= r32(f + 4) == (uint32_t)s->n * PS1_BLOCK && s->name[0] != 0;
}

int ps1_list(const uint8_t *d, ps1_save_t v[PS1_BLOCKS], int deleted)
{
    int n = 0;
    for (int b = 1; b <= PS1_BLOCKS; b++)
        if (state(d, b) == (deleted ? 0xa1u : FIRST)) {
            chain(d, b, &v[n]);
            n += !deleted || v[n].ok;
        }
    return n;
}

/* Blocks that no complete save reaches: marked free, or left by a cut-off write. */
static uint32_t free_mask(const uint8_t *d)
{
    ps1_save_t v[PS1_BLOCKS];
    uint32_t used = 0;
    int n = ps1_list(d, v, 0);

    for (int i = 0; i < n; i++)
        for (int k = 0; k < v[i].n; k++)
            used |= 1u << v[i].blk[k];
    for (int b = 1; b <= PS1_BLOCKS; b++)
        if (!is_free(state(d, b)) && state(d, b) != MID && state(d, b) != LAST)
            used |= 1u << b;        /* unknown state: leave it alone */
    return ~used & 0xfffe;
}

int ps1_free_blocks(const uint8_t *d) { return __builtin_popcount(free_mask(d)); }

void ps1_read(const uint8_t *l, const ps1_save_t *s, uint8_t *out)
{
    for (int i = 0; i < s->n; i++)
        memcpy(out + (size_t)i * PS1_BLOCK, l + (size_t)s->blk[i] * PS1_BLOCK, PS1_BLOCK);
}

void ps1_mcs_header(const ps1_save_t *s, uint8_t h[PS1_SEC])
{
    memset(h, 0, PS1_SEC);
    w32(h, FIRST);
    w32(h + 4, (uint32_t)s->n * PS1_BLOCK);
    /* Only name and size matter to readers; the pointer is conventional. */
    h[8] = s->n > 1 ? 1 : 0xff;
    h[9] = s->n > 1 ? 0 : 0xff;
    memcpy(h + 10, s->name, PS1_NAME);
    seal(h);
}

int ps1_check(const uint8_t *d, void (*err)(void *, const char *), void *arg)
{
    ps1_save_t v[PS1_BLOCKS];
    uint32_t owner = 0;
    char m[160];
    int bad = 0, n;

#define E(...) do { snprintf(m, sizeof(m), __VA_ARGS__); err(arg, m); bad++; } while (0)
    if (!ps1_formatted(d)) {
        E("the card is not formatted, or its header is damaged");
        return bad;
    }
    for (int b = 1; b <= PS1_BLOCKS; b++) {
        if (!sealed(FRAME(d, b)))
            E("directory entry %d: wrong checksum", b);
        if (!is_used(state(d, b)) && !is_free(state(d, b)))
            E("directory entry %d: unknown state", b);
    }
    for (int i = 16; i < 36; i++) {
        uint32_t s = r32(FRAME(d, i));
        if (!sealed(FRAME(d, i)))
            E("bad-sector list entry %d: wrong checksum", i - 16);
        if (s != NOSEC)
            E("the card has remapped sector %u to a spare", s);
    }
    n = ps1_list(d, v, 0);
    for (int i = 0; i < n; i++) {
        if (!v[i].ok)
            E("save in block %d: its blocks, size or name do not agree", v[i].blk[0]);
        for (int k = 0; k < v[i].n; k++) {
            if (owner & 1u << v[i].blk[k])
                E("block %d belongs to two saves", v[i].blk[k]);
            owner |= 1u << v[i].blk[k];
        }
        for (int j = 0; j < i; j++)
            if (memcmp(v[i].name, v[j].name, PS1_NAME) == 0)
                E("blocks %d and %d hold saves with the same name", v[j].blk[0], v[i].blk[0]);
    }
    for (int b = 1; b <= PS1_BLOCKS; b++)
        if ((state(d, b) == MID || state(d, b) == LAST) && !(owner & 1u << b))
            E("block %d is marked used but belongs to no save", b);
#undef E
    return bad;
}

void ps1_format(uint8_t *d)
{
    memset(d, 0, PS1_SIZE);
    d[0] = 'M';
    d[1] = 'C';
    seal(d);
    for (int b = 1; b <= PS1_BLOCKS; b++) {
        w32(FRAME(d, b), 0xa0);
        FRAME(d, b)[8] = FRAME(d, b)[9] = 0xff;
        seal(FRAME(d, b));
    }
    for (int i = 16; i < 36; i++) {
        w32(FRAME(d, i), NOSEC);
        seal(FRAME(d, i));
    }
    memcpy(FRAME(d, 63), d, PS1_SEC);
}

int ps1_add(uint8_t *d, const char *name, const uint8_t *data, int n)
{
    uint32_t m = free_mask(d);
    int blk[PS1_BLOCKS], k = 0;

    /* Blocks never used first: deleted saves stay recoverable for longer. */
    for (int pass = 0; pass < 2; pass++)
        for (int b = 1; b <= PS1_BLOCKS && k < n; b++)
            if (m & 1u << b && (state(d, b) == 0xa0) == (pass == 0))
                blk[k++] = b;
    if (n < 1 || k < n)
        return -1;
    for (int i = 0; i < n; i++) {
        uint8_t *f = FRAME(d, blk[i]);
        memset(f, 0, PS1_SEC);
        w32(f, i == 0 ? FIRST : i == n - 1 ? LAST : MID);
        f[8] = i == n - 1 ? 0xff : (uint8_t)(blk[i + 1] - 1);
        f[9] = i == n - 1 ? 0xff : 0;
        if (i == 0) {
            w32(f + 4, (uint32_t)n * PS1_BLOCK);
            strncpy((char *)f + 10, name, PS1_NAME);
        }
        seal(f);
        memcpy(d + (size_t)blk[i] * PS1_BLOCK, data + (size_t)i * PS1_BLOCK, PS1_BLOCK);
    }
    return 0;
}

/* Only the state changes, so that the save can be brought back. */
static void mark(uint8_t *d, const ps1_save_t *s, uint32_t base)
{
    for (int i = 0; i < s->n; i++) {
        w32(FRAME(d, s->blk[i]), base + (i == 0 ? 1 : i == s->n - 1 ? 3 : 2));
        seal(FRAME(d, s->blk[i]));
    }
}

void ps1_delete(uint8_t *d, const ps1_save_t *s) { mark(d, s, 0xa0); }

int ps1_undelete(uint8_t *d, const ps1_save_t *s)
{
    uint32_t m = free_mask(d);
    for (int i = 0; i < s->n; i++)
        if (!(m & 1u << s->blk[i]))
            return -1;
    mark(d, s, 0x50);
    return 0;
}

int ps1_parse_single(const uint8_t *f, size_t n, char name[PS1_NAME + 1], const uint8_t **data)
{
    size_t h = n > PS1_BLOCK ? n % PS1_BLOCK : 0;

    memset(name, 0, PS1_NAME + 1);
    if (n / PS1_BLOCK < 1 || n / PS1_BLOCK > PS1_BLOCKS)
        return 0;
    if (h == PS1_SEC && r32(f) == FIRST && r32(f + 4) == n - h)
        memcpy(name, f + 10, PS1_NAME);
    else if (h == 54)
        memcpy(name, f, PS1_NAME);
    else
        return 0;
    if (!name[0] || f[h] != 'S' || f[h + 1] != 'C')
        return 0;
    *data = f + h;
    return (int)((n - h) / PS1_BLOCK);
}

long ps1_image_offset(const uint8_t *p, size_t n, uint64_t size)
{
    if (size == PS1_SIZE)
        return 0;
    if (n >= 12 && size == PS1_SIZE + 3904 && memcmp(p, "123-456-STD", 11) == 0)
        return 3904;
    if (n >= 4 && size == PS1_SIZE + 64 && memcmp(p, "VgsM", 4) == 0)
        return 64;
    if (n >= 3 && size == PS1_SIZE + 256 && memcmp(p, "PSV", 3) == 0)
        return 256;
    return -1;
}
