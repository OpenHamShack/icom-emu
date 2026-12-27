/* SHA-256 and CRC-32 for EEBACKUP. MIT license. */
#ifndef EEBACKUP_SHA256_H
#define EEBACKUP_SHA256_H
#include <stdint.h>

struct sha256 {
    uint32_t h[8];
    uint64_t len;
    uint32_t fill;
    uint8_t buf[64];
};

void sha256_init(struct sha256 *s);
void sha256_update(struct sha256 *s, const void *data, uint32_t n);
void sha256_final(struct sha256 *s, uint8_t out[32]);
uint32_t crc32_update(uint32_t crc, const void *data, uint32_t n);   /* start with 0 */

#endif
