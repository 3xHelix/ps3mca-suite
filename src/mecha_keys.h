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

#ifndef MECHA_KEYS_H
#define MECHA_KEYS_H

#include <stdint.h>

static const uint8_t MG_IV_NULL[8] = { 0 };

/* These are filled at runtime by loadconfig() from ps3mca.ini.
 * When the ini file is absent or lacks a key, the array stays zeroed
 * and authentication will fail (as expected). */
uint8_t MC_CARDKEY_MATERIAL_1[8];
uint8_t MC_CARDKEY_HASHKEY_1[16];
uint8_t MC_CARDKEY_MATERIAL_2[8];
uint8_t MC_CARDKEY_HASHKEY_2[16];
uint8_t MC_CHALLENGE_MATERIAL[8];

uint8_t MG_KBIT_MATERIAL[8];
uint8_t MG_KC_MATERIAL[8];
uint8_t MG_KBIT_MASTER_KEY[16];
uint8_t MG_KC_MASTER_KEY[16];

#endif
