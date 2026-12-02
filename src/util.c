/*
 * ps3mca-tool - PlayStation 3 Memory Card Adaptor Software
 * Copyright (C) 2011 - "someone who wants to stay anonymous"
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program.  If not, see <http://www.gnu.org/licenses/>.
 */

#include "util.h"

void memxor(const void *a, const void *b, void *Result, size_t Length)
{
    for (size_t i = 0; i < Length; i++)
        ((uint8_t *)Result)[i] = ((const uint8_t *)a)[i] ^ ((const uint8_t *)b)[i];
}

void append_le_uint64(uint8_t *buf, uint64_t val)
{
    for (int i = 7; i >= 0; i--, val >>= 8)
        buf[i] = (uint8_t)val;
}

uint16_t read_le_uint16(const uint8_t *buf)
{
    return (uint16_t)buf[0] | ((uint16_t)buf[1] << 8);
}

uint32_t read_le_uint32(const uint8_t *buf)
{
    return (uint32_t)buf[0]
         | ((uint32_t)buf[1] << 8)
         | ((uint32_t)buf[2] << 16)
         | ((uint32_t)buf[3] << 24);
}

uint64_t read_le_uint64(const uint8_t *buf)
{
    uint64_t val = 0;
    for (int i = 0; i < 8; i++)
        val = (val << 8) | buf[i];
    return val;
}
