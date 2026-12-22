#pragma once

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    char wifi_ssid[33];
    char wifi_pass[65];
    char pc_host[64];
    char kmb_route[8];
    char kmb_stop[20];
    char kmb_dir[2];
    char ical_url[192];
    char note[96];
    char countdown_title[32];
    char countdown_date[12];
    char fx_from[6];
    char fx_to[6];
    char weather_city[32];
    char site_url[128];
    char site_label[32];
    char link_url[128];
    bool setup_done;
} panel_cfg_t;

void panel_cfg_load(panel_cfg_t *cfg);
void panel_cfg_save(const panel_cfg_t *cfg);
