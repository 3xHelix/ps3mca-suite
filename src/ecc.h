/* ecc.h - PS2 memory card Hamming ECC: 3 bytes per 128 data bytes. */
#ifndef ECC_H
#define ECC_H
#include <stdint.h>

/* Fill the 16-byte spare area (12 ECC bytes + 4 zero bytes) for a 512B page. */
void ecc_compute(const uint8_t *data, uint8_t *spare);

/* Verify/correct a page in place: 0 good, 1 corrected, -1 uncorrectable. */
int ecc_check(uint8_t *data, const uint8_t *spare);
#endif
