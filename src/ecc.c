/* ecc.c - PS2 memory card Hamming ECC (same code as the console / mymc). */
#include "ecc.h"
#include <string.h>

static void ecc_chunk(const uint8_t *d, uint8_t out[3])
{
    static const uint8_t mask[7] = { 0x55, 0x33, 0x0f, 0, 0xaa, 0xcc, 0xf0 };
    uint8_t col = 0x77, l0 = 0x7f, l1 = 0x7f;

    for (int i = 0; i < 128; i++) {
        for (int b = 0; b < 7; b++)
            col ^= (uint8_t)(__builtin_parity(d[i] & mask[b]) << b);
        if (__builtin_parity(d[i])) {
            l0 ^= (uint8_t)~i;
            l1 ^= (uint8_t)i;
        }
    }
    out[0] = col & 0x77;
    out[1] = l0 & 0x7f;
    out[2] = l1 & 0x7f;
}

void ecc_compute(const uint8_t *data, uint8_t *spare)
{
    memset(spare, 0, 16);
    for (int i = 0; i < 4; i++)
        ecc_chunk(data + i * 128, spare + i * 3);
}

int ecc_check(uint8_t *data, const uint8_t *spare)
{
    int result = 0;

    for (int i = 0; i < 4; i++) {
        uint8_t c[3];
        ecc_chunk(data + i * 128, c);
        int x0 = (c[0] ^ spare[i * 3]) & 0x77;
        int x1 = (c[1] ^ spare[i * 3 + 1]) & 0x7f;
        int x2 = (c[2] ^ spare[i * 3 + 2]) & 0x7f;
        if (!x0 && !x1 && !x2)
            continue;

        if ((x1 ^ x2) == 0x7f && ((x0 & 7) ^ (x0 >> 4)) == 7) {
            data[i * 128 + x2] ^= (uint8_t)(1 << (x0 >> 4));
            result = result < 0 ? result : 1;
        } else if (__builtin_popcount(x0) + __builtin_popcount(x1) +
                   __builtin_popcount(x2) == 1) {
            result = result < 0 ? result : 1;   /* only the ECC bit is bad */
        } else {
            result = -1;
        }
    }
    return result;
}
