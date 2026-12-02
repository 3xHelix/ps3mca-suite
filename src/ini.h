/* ini.h : header file for INI file parser */
/* Jon Mayo - PUBLIC DOMAIN - July 13, 2007 */
#ifndef INI_H
#define INI_H

struct ini_info;

void ini_free(struct ini_info *ii);
struct ini_info *ini_load(const char *filename, int verbose);
const char *ini_next_section(struct ini_info *ii);
const char *ini_next_parameter(struct ini_info *ii, const char **parameter);
void ini_rewind(struct ini_info *ii);
const char *ini_get(struct ini_info *ii, const char *section,
                    const char *parameter);

#endif
