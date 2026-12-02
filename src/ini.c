/* ini.c : INI file parser */
/* Jon Mayo - PUBLIC DOMAIN - July 13, 2007 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#include <errno.h>
#include "ini.h"

struct parameter {
    char *name;
    char *value;
    struct parameter *next;
};

struct section {
    char *name;
    struct parameter *head;
    struct section *next;
};

struct ini_info {
    struct section *head;
    char *filename;
    unsigned line;
    struct section *curr_sect;
    struct parameter *curr_param;
};

void ini_free(struct ini_info *ii)
{
    if (!ii) return;
    for (struct section *s = ii->head, *ns; s; s = ns) {
        ns = s->next;
        for (struct parameter *p = s->head, *np; p; p = np) {
            np = p->next;
            free(p->name);
            free(p->value);
            free(p);
        }
        free(s->name);
        free(s);
    }
    free(ii->filename);
    free(ii);
}

struct ini_info *ini_load(const char *filename, int verbose)
{
    (void)verbose;

    FILE *f = fopen(filename, "r");
    if (!f) return NULL;

    struct ini_info *ret = malloc(sizeof(*ret));
    ret->filename = strdup(filename);
    ret->line = 0;
    ret->curr_sect = NULL;
    ret->curr_param = NULL;
    ret->head = NULL;

    struct section **prev_sect = &ret->head;
    struct parameter **prev = NULL;

    char buf[512];
    while (fgets(buf, sizeof(buf), f)) {
        ret->line++;
        char *s = buf;
        while (isspace((unsigned char)*s)) s++;
        if (*s == ';' || *s == '#' || *s == '\0')
            continue;

        if (*s == '[') {
            char *tmp = strchr(s + 1, ']');
            if (!tmp) {
                ini_free(ret);
                fclose(f);
                return NULL;
            }
            *tmp = '\0';
            struct section *sec = malloc(sizeof(*sec));
            sec->name = strdup(s + 1);
            sec->head = NULL;
            sec->next = NULL;
            *prev_sect = sec;
            prev_sect = &sec->next;
            prev = &sec->head;
        } else if (prev) {
            char *value = s;
            while (*value && *value != '=') value++;
            if (!*value) {
                ini_free(ret);
                fclose(f);
                return NULL;
            }
            *value = '\0';
            value++;
            while (isspace((unsigned char)*value)) value++;

            /* trim trailing whitespace from key */
            char *tmp = s + strlen(s);
            while (tmp != s && isspace((unsigned char)tmp[-1])) tmp--;
            *tmp = '\0';

            char *vtmp = value + strlen(value);
            while (vtmp != value && isspace((unsigned char)vtmp[-1])) vtmp--;
            *vtmp = '\0';

            struct parameter *p = malloc(sizeof(*p));
            p->name = strdup(s);
            p->value = strdup(value);
            p->next = NULL;
            *prev = p;
            prev = &p->next;
        } else {
            /* parameter outside section - error */
            ini_free(ret);
            fclose(f);
            return NULL;
        }
    }

    fclose(f);
    return ret;
}

const char *ini_next_section(struct ini_info *ii)
{
    ii->curr_param = NULL;
    ii->curr_sect = ii->curr_sect ? ii->curr_sect->next : ii->head;
    return ii->curr_sect ? ii->curr_sect->name : NULL;
}

const char *ini_next_parameter(struct ini_info *ii, const char **parameter)
{
    ii->curr_param = ii->curr_param ? ii->curr_param->next
                                    : ii->curr_sect->head;
    if (!ii->curr_param) return NULL;
    if (parameter) *parameter = ii->curr_param->name;
    return ii->curr_param->value;
}

void ini_rewind(struct ini_info *ii)
{
    if (ii) {
        ii->curr_param = NULL;
        ii->curr_sect = NULL;
    }
}

const char *ini_get(struct ini_info *ii, const char *section,
                    const char *parameter)
{
    for (struct section *s = ii->head; s; s = s->next) {
        if (strcasecmp(s->name, section) == 0) {
            for (struct parameter *p = s->head; p; p = p->next) {
                if (strcasecmp(p->name, parameter) == 0)
                    return p->value;
            }
            return NULL;
        }
    }
    return NULL;
}
