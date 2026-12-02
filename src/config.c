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

#include "ini.h"
#include "util.h"
#include "config.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>

extern uint8_t MC_CARDKEY_MATERIAL_1[8];
extern uint8_t MC_CARDKEY_HASHKEY_1[16];
extern uint8_t MC_CARDKEY_MATERIAL_2[8];
extern uint8_t MC_CARDKEY_HASHKEY_2[16];
extern uint8_t MC_CHALLENGE_MATERIAL[8];
extern uint8_t MG_KBIT_MATERIAL[8];
extern uint8_t MG_KC_MATERIAL[8];
extern uint8_t MG_KBIT_MASTER_KEY[16];
extern uint8_t MG_KC_MASTER_KEY[16];

typedef struct {
    uint8_t *ptr;
    unsigned size;
    const char *name;
    const char *alt;
} key_entry_t;

static key_entry_t keymap[9] = {
    { MC_CARDKEY_MATERIAL_1,  8,  "MC_CARDKEY_MATERIAL_1",  "MG_CARDIV_0" },
    { MC_CARDKEY_HASHKEY_1,   16, "MC_CARDKEY_HASHKEY_1",   "MG_CARDKEY_0" },
    { MC_CARDKEY_MATERIAL_2,  8,  "MC_CARDKEY_MATERIAL_2",  "MG_CARDIV2_0" },
    { MC_CARDKEY_HASHKEY_2,   16, "MC_CARDKEY_HASHKEY_2",   "MG_CARDKEY2_0" },
    { MC_CHALLENGE_MATERIAL,  8,  "MC_CHALLENGE_MATERIAL",  "MG_CHALLENGE_IV" },
    { MG_KBIT_MATERIAL,       8,  "MG_KBIT_MATERIAL",       "MG_KBIT_IV" },
    { MG_KC_MATERIAL,         8,  "MG_KC_MATERIAL",         "MG_KC_IV" },
    { MG_KBIT_MASTER_KEY,     16, "MG_KBIT_MASTER_KEY",     NULL },
    { MG_KC_MASTER_KEY,       16, "MG_KC_MASTER_KEY",       NULL },
};

int VERBOSE = 0;
char *mgkeys = NULL;

static char fpath[256];

const char *get_globalconf(void)
{
#if defined(_WIN32)
    snprintf(fpath, sizeof(fpath), "%s\\%s", getenv("USERPROFILE"), "ps3mca.ini");
#else
    snprintf(fpath, sizeof(fpath), "%s/%s", getenv("HOME"), "ps3mca.ini");
#endif
    return fpath;
}

static int get_byte_array(int size, const char *origin, uint8_t *out)
{
    if (strlen(origin) != (size_t)(size * 2)) {
        fprintf(stderr, "Invalid hex string length: expected %d chars, got %zu\n",
                size * 2, strlen(origin));
        return EINVAL;
    }
    for (int i = 0; i < size; i++)
        sscanf(origin + i * 2, "%2hhx", &out[i]);
    return 0;
}

int loadconfig(const char *source)
{
    int ret = 0;
    struct ini_info *ini = ini_load(source, 0);
    if (!ini) {
        fprintf(stderr, "Failed to load config from '%s' (errno=%d)\n",
                source, errno);
        return errno;
    }

    const char *t = ini_get(ini, "ps3mca", "mgkey");
    if (t) mgkeys = strdup(t);

    t = ini_get(ini, "ps3mca", "verbose");
    if (t) VERBOSE = atoi(t);

    if (mgkeys) {
        for (int i = 0; i < 9; i++) {
            t = ini_get(ini, mgkeys, keymap[i].name);
            if (!t && keymap[i].alt)
                t = ini_get(ini, mgkeys, keymap[i].alt);
            if (!t) {
                fprintf(stderr, "ERROR: missing key '%s' in section [%s]\n",
                        keymap[i].name, mgkeys);
                ret = 47;
                break;
            }
            if ((ret = get_byte_array(keymap[i].size, t, keymap[i].ptr)) != 0)
                break;
        }
    }

    ini_free(ini);
    return ret;
}

int loadkeys(const char *source, const char *section)
{
    struct ini_info *ini = ini_load(source, 0);
    const char *v[9];
    int ret = ini ? 0 : -1;

    for (int i = 0; ret == 0 && i < 9; i++) {
        v[i] = ini_get(ini, section, keymap[i].name);
        if (!v[i] && keymap[i].alt)
            v[i] = ini_get(ini, section, keymap[i].alt);
        if (!v[i] || strlen(v[i]) != keymap[i].size * 2)
            ret = -1;
    }
    for (int i = 0; ret == 0 && i < 9; i++)
        ret = get_byte_array((int)keymap[i].size, v[i], keymap[i].ptr);
    if (ini)
        ini_free(ini);
    return ret;
}
