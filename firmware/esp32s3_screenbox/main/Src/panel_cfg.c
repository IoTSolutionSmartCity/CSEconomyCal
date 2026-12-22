#include "../Inc/panel_cfg.h"
#include "nvs.h"
#include "nvs_flash.h"
#include <string.h>

static void copy_default(char *dst, size_t n, const char *value)
{
    if (dst[0] == 0) {
        strncpy(dst, value, n - 1);
    }
}

void panel_cfg_load(panel_cfg_t *cfg)
{
    memset(cfg, 0, sizeof(*cfg));
    char setup_flag[4] = {0};
    nvs_handle_t nvs;
    if (nvs_open("panel", NVS_READONLY, &nvs) == ESP_OK) {
        size_t len;
#define LOAD(key, field) do { len = sizeof(cfg->field); nvs_get_str(nvs, key, cfg->field, &len); } while (0)
        LOAD("ssid", wifi_ssid);
        LOAD("pass", wifi_pass);
        LOAD("pc", pc_host);
        LOAD("route", kmb_route);
        LOAD("stop", kmb_stop);
        LOAD("dir", kmb_dir);
        LOAD("ical", ical_url);
        LOAD("note", note);
        LOAD("ctitle", countdown_title);
        LOAD("cdate", countdown_date);
        LOAD("fxfrom", fx_from);
        LOAD("fxto", fx_to);
        LOAD("city", weather_city);
        LOAD("site", site_url);
        LOAD("slabel", site_label);
        LOAD("link", link_url);
#undef LOAD
        len = sizeof(setup_flag);
        nvs_get_str(nvs, "done", setup_flag, &len);
        nvs_close(nvs);
        cfg->setup_done = setup_flag[0] == '1';
    }
    copy_default(cfg->kmb_dir, sizeof(cfg->kmb_dir), "O");
    copy_default(cfg->note, sizeof(cfg->note), "ScreenBox");
    copy_default(cfg->countdown_title, sizeof(cfg->countdown_title), "Countdown");
    copy_default(cfg->fx_from, sizeof(cfg->fx_from), "USD");
    copy_default(cfg->fx_to, sizeof(cfg->fx_to), "HKD");
    copy_default(cfg->weather_city, sizeof(cfg->weather_city), "Hong Kong");
    copy_default(cfg->site_url, sizeof(cfg->site_url), "https://www.hko.gov.hk");
    copy_default(cfg->site_label, sizeof(cfg->site_label), "HKO");
}

void panel_cfg_save(const panel_cfg_t *cfg)
{
    nvs_handle_t nvs;
    if (nvs_open("panel", NVS_READWRITE, &nvs) != ESP_OK) {
        return;
    }
#define SAVE(key, field) nvs_set_str(nvs, key, cfg->field)
    SAVE("ssid", wifi_ssid);
    SAVE("pass", wifi_pass);
    SAVE("pc", pc_host);
    SAVE("route", kmb_route);
    SAVE("stop", kmb_stop);
    SAVE("dir", kmb_dir);
    SAVE("ical", ical_url);
    SAVE("note", note);
    SAVE("ctitle", countdown_title);
    SAVE("cdate", countdown_date);
    SAVE("fxfrom", fx_from);
    SAVE("fxto", fx_to);
    SAVE("city", weather_city);
    SAVE("site", site_url);
    SAVE("slabel", site_label);
    SAVE("link", link_url);
    nvs_set_str(nvs, "done", cfg->setup_done ? "1" : "0");
#undef SAVE
    nvs_commit(nvs);
    nvs_close(nvs);
}
