#include "../Inc/panel_net.h"
#include "cJSON.h"
#include "esp_crt_bundle.h"
#include "esp_event.h"
#include "esp_http_client.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_netif_sntp.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "esp_heap_caps.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "nvs_flash.h"
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

extern const char portal_html_start[] asm("_binary_portal_html_start");
extern const char portal_html_end[] asm("_binary_portal_html_end");

static panel_cfg_t *g_cfg;
static panel_net_t *g_net;
static EventGroupHandle_t wifi_events;
static const int WIFI_OK = BIT0;
static char *kmb_stops_json;
static char *kmb_routes_json;
static void form_value(const char *body, const char *key, char *out, size_t out_len);

static void wifi_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        if (g_cfg && g_cfg->wifi_ssid[0] && g_net && !g_net->setup_mode) {
            esp_wifi_connect();
        }
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        g_net->wifi_ok = false;
        snprintf(g_net->status, sizeof(g_net->status), "WiFi lost");
        if (g_cfg && g_cfg->wifi_ssid[0]) {
            esp_wifi_connect();
        }
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *event = data;
        snprintf(g_net->ip, sizeof(g_net->ip), IPSTR, IP2STR(&event->ip_info.ip));
        g_net->wifi_ok = true;
        snprintf(g_net->status, sizeof(g_net->status), "Online %s", g_net->ip);
        xEventGroupSetBits(wifi_events, WIFI_OK);
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STACONNECTED) {
        if (g_net->ap_clients < 4) {
            g_net->ap_clients++;
        }
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STADISCONNECTED) {
        if (g_net->ap_clients > 0) {
            g_net->ap_clients--;
        }
    }
}

bool panel_http_get(const char *url, char *out, size_t out_len)
{
    if (!url || !url[0] || out_len < 2) {
        return false;
    }
    esp_http_client_config_t config = {
        .url = url,
        .timeout_ms = 20000,
        .crt_bundle_attach = esp_crt_bundle_attach,
    };
    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (!client) {
        return false;
    }
    esp_http_client_set_header(client, "User-Agent", "ScreenBox");
    bool ok = false;
    if (esp_http_client_open(client, 0) == ESP_OK) {
        esp_http_client_fetch_headers(client);
        int status = esp_http_client_get_status_code(client);
        int got = 0;
        while (got < (int)out_len - 1) {
            int n = esp_http_client_read(client, out + got, out_len - 1 - got);
            if (n <= 0) {
                break;
            }
            got += n;
        }
        out[got] = 0;
        ok = status >= 200 && status < 400 && got > 0;
        if (ok && got == (int)out_len - 1) {
            char extra;
            if (esp_http_client_read(client, &extra, 1) > 0) {
                ok = false;
            }
        }
    }
    esp_http_client_close(client);
    esp_http_client_cleanup(client);
    return ok;
}

static char *panel_http_get_alloc(const char *url, size_t max_len)
{
    char *out = heap_caps_malloc(max_len, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!out) {
        return NULL;
    }
    if (!panel_http_get(url, out, max_len)) {
        free(out);
        return NULL;
    }
    return out;
}

static int json_int(cJSON *obj, const char *key, int fallback)
{
    cJSON *item = cJSON_GetObjectItem(obj, key);
    return cJSON_IsNumber(item) ? item->valueint : fallback;
}

static void json_str(cJSON *obj, const char *key, char *out, size_t out_len)
{
    cJSON *item = cJSON_GetObjectItem(obj, key);
    if (cJSON_IsString(item) && item->valuestring) {
        strncpy(out, item->valuestring, out_len - 1);
        out[out_len - 1] = 0;
    }
}

static bool json_bool(cJSON *obj, const char *key, bool fallback)
{
    cJSON *item = cJSON_GetObjectItem(obj, key);
    if (cJSON_IsBool(item)) {
        return cJSON_IsTrue(item);
    }
    return fallback;
}

static void poll_pc(const panel_cfg_t *cfg, panel_data_t *data)
{
    data->pc.ok = false;
    if (!cfg->pc_host[0]) {
        return;
    }
    char url[96];
    char body[768];
    snprintf(url, sizeof(url), "http://%s:8765/api/pc", cfg->pc_host);
    if (!panel_http_get(url, body, sizeof(body))) {
        return;
    }
    cJSON *root = cJSON_Parse(body);
    if (!root) {
        return;
    }
    data->pc.cpu = json_int(root, "cpu", 0);
    data->pc.ram = json_int(root, "ram", 0);
    data->pc.disk = json_int(root, "disk", 0);
    data->pc.cores = json_int(root, "cores", 0);
    cJSON *host = cJSON_GetObjectItem(root, "host");
    if (cJSON_IsString(host)) {
        strncpy(data->pc.host, host->valuestring, sizeof(data->pc.host) - 1);
    }
    cJSON *power = cJSON_GetObjectItem(root, "power_w");
    data->pc.power_w = cJSON_IsNumber(power) ? (float)power->valuedouble : -1;
    cJSON *gpu = cJSON_GetObjectItem(root, "gpu");
    if (cJSON_IsObject(gpu)) {
        data->pc.gpu = json_int(gpu, "util", -1);
        data->pc.gpu_temp = json_int(gpu, "temp", -1);
    } else {
        data->pc.gpu = -1;
        data->pc.gpu_temp = -1;
    }
    cJSON *photos = cJSON_GetObjectItem(root, "photos");
    data->pc.photos = cJSON_IsArray(photos) ? cJSON_GetArraySize(photos) : 0;
    data->pc.ok = true;
    cJSON_Delete(root);
}

static void poll_hko(panel_data_t *data)
{
    char body[4096];
    data->hko.ok = false;
    if (!panel_http_get("https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=rhrread&lang=en", body, sizeof(body))) {
        return;
    }
    cJSON *root = cJSON_Parse(body);
    if (!root) {
        return;
    }
    cJSON *temps = cJSON_GetObjectItem(cJSON_GetObjectItem(root, "temperature"), "data");
    cJSON *hum = cJSON_GetObjectItem(cJSON_GetObjectItem(root, "humidity"), "data");
    if (cJSON_IsArray(temps) && cJSON_GetArraySize(temps) > 0) {
        cJSON *chosen = cJSON_GetArrayItem(temps, 0);
        int n = cJSON_GetArraySize(temps);
        for (int i = 0; i < n; ++i) {
            cJSON *row = cJSON_GetArrayItem(temps, i);
            cJSON *place = cJSON_GetObjectItem(row, "place");
            if (cJSON_IsString(place) && strcmp(place->valuestring, "Hong Kong Observatory") == 0) {
                chosen = row;
                break;
            }
        }
        data->hko.temp = json_int(chosen, "value", 0);
        cJSON *place = cJSON_GetObjectItem(chosen, "place");
        if (cJSON_IsString(place)) {
            strncpy(data->hko.place, place->valuestring, sizeof(data->hko.place) - 1);
        }
    }
    if (cJSON_IsArray(hum)) {
        data->hko.humidity = json_int(cJSON_GetArrayItem(hum, 0), "value", 0);
    }
    data->hko.ok = true;
    cJSON_Delete(root);
}

static int eta_minutes(const char *iso)
{
    struct tm tm = {0};
    int y, mo, d, h, mi, s;
    if (sscanf(iso, "%d-%d-%dT%d:%d:%d", &y, &mo, &d, &h, &mi, &s) != 6) {
        return -1;
    }
    tm.tm_year = y - 1900;
    tm.tm_mon = mo - 1;
    tm.tm_mday = d;
    tm.tm_hour = h;
    tm.tm_min = mi;
    tm.tm_sec = s;
    time_t eta = mktime(&tm);
    time_t now = time(NULL);
    int mins = (int)((eta - now) / 60);
    return mins < 0 ? -1 : mins;
}

static void poll_kmb(const panel_cfg_t *cfg, panel_data_t *data)
{
    data->kmb.ok = false;
    data->kmb.count = 0;
    if (!cfg->kmb_route[0] || !cfg->kmb_stop[0]) {
        return;
    }
    char url[128];
    char body[4096];
    snprintf(url, sizeof(url), "https://data.etabus.gov.hk/v1/transport/kmb/eta/%s/%s/1", cfg->kmb_stop, cfg->kmb_route);
    if (!panel_http_get(url, body, sizeof(body))) {
        return;
    }
    cJSON *root = cJSON_Parse(body);
    cJSON *rows = root ? cJSON_GetObjectItem(root, "data") : NULL;
    if (!cJSON_IsArray(rows)) {
        cJSON_Delete(root);
        return;
    }
    strncpy(data->kmb.route, cfg->kmb_route, sizeof(data->kmb.route) - 1);
    int n = cJSON_GetArraySize(rows);
    for (int i = 0; i < n && data->kmb.count < 3; ++i) {
        cJSON *row = cJSON_GetArrayItem(rows, i);
        cJSON *dir = cJSON_GetObjectItem(row, "dir");
        cJSON *eta = cJSON_GetObjectItem(row, "eta");
        if (!cJSON_IsString(dir) || dir->valuestring[0] != cfg->kmb_dir[0] || !cJSON_IsString(eta)) {
            continue;
        }
        int mins = eta_minutes(eta->valuestring);
        if (mins < 0) {
            continue;
        }
        if (data->kmb.count == 0) {
            cJSON *dest = cJSON_GetObjectItem(row, "dest_en");
            if (cJSON_IsString(dest)) {
                strncpy(data->kmb.dest, dest->valuestring, sizeof(data->kmb.dest) - 1);
            }
        }
        data->kmb.mins[data->kmb.count++] = mins;
    }
    data->kmb.ok = true;
    cJSON_Delete(root);
}

static void poll_agenda(const panel_cfg_t *cfg, panel_data_t *data)
{
    data->agenda_count = 0;
    if (!cfg->ical_url[0]) {
        return;
    }
    char *body = malloc(24000);
    if (!body) {
        return;
    }
    if (!panel_http_get(cfg->ical_url, body, 24000)) {
        free(body);
        return;
    }
    char *cursor = body;
    while (data->agenda_count < 4) {
        char *start = strstr(cursor, "BEGIN:VEVENT");
        if (!start) {
            break;
        }
        char *end = strstr(start, "END:VEVENT");
        if (!end) {
            break;
        }
        *end = 0;
        agenda_stat_t *ev = &data->agenda[data->agenda_count];
        memset(ev, 0, sizeof(*ev));
        char *sum = strstr(start, "SUMMARY:");
        char *dt = strstr(start, "DTSTART");
        if (sum) {
            sum += 8;
            char *nl = strpbrk(sum, "\r\n");
            if (nl) {
                *nl = 0;
            }
            strncpy(ev->title, sum, sizeof(ev->title) - 1);
        }
        if (dt) {
            char *colon = strchr(dt, ':');
            if (colon) {
                strncpy(ev->when, colon + 1, sizeof(ev->when) - 1);
                char *nl = strpbrk(ev->when, "\r\n");
                if (nl) {
                    *nl = 0;
                }
            }
        }
        ev->ok = ev->title[0] != 0;
        if (ev->ok && strlen(ev->when) >= 8) {
            int y = 0, mo = 0, d = 0, h = 0, mi = 0;
            if (sscanf(ev->when, "%4d%2d%2dT%2d%2d", &y, &mo, &d, &h, &mi) >= 3) {
                time_t now = time(NULL);
                struct tm today;
                localtime_r(&now, &today);
                int stamp = y * 10000 + mo * 100 + d;
                int now_stamp = (today.tm_year + 1900) * 10000 + (today.tm_mon + 1) * 100 + today.tm_mday;
                if (stamp < now_stamp) {
                    ev->ok = false;
                } else if (strchr(ev->when, 'T')) {
                    snprintf(ev->when, sizeof(ev->when), "%04d-%02d-%02d %02d:%02d", y, mo, d, h, mi);
                } else {
                    snprintf(ev->when, sizeof(ev->when), "%04d-%02d-%02d", y, mo, d);
                }
            }
        }
        if (ev->ok) {
            data->agenda_count++;
        }
        cursor = end + 1;
    }
    free(body);
}

static void url_encode(const char *in, char *out, size_t out_len)
{
    size_t o = 0;
    for (size_t i = 0; in[i] && o + 4 < out_len; ++i) {
        unsigned char c = (unsigned char)in[i];
        if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.') {
            out[o++] = (char)c;
        } else {
            snprintf(out + o, out_len - o, "%%%02X", c);
            o += 3;
        }
    }
    out[o] = 0;
}

static void poll_weather(const panel_cfg_t *cfg, panel_data_t *data)
{
    data->weather.ok = false;
    char url[192];
    char body[2048];
    char city[96];
    url_encode(cfg->weather_city, city, sizeof(city));
    snprintf(url, sizeof(url),
             "https://geocoding-api.open-meteo.com/v1/search?name=%s&count=1&language=en",
             city);
    if (!panel_http_get(url, body, sizeof(body))) {
        return;
    }
    cJSON *root = cJSON_Parse(body);
    cJSON *results = root ? cJSON_GetObjectItem(root, "results") : NULL;
    cJSON *place = cJSON_IsArray(results) ? cJSON_GetArrayItem(results, 0) : NULL;
    if (!place) {
        cJSON_Delete(root);
        return;
    }
    cJSON *lat_item = cJSON_GetObjectItem(place, "latitude");
    cJSON *lon_item = cJSON_GetObjectItem(place, "longitude");
    if (!cJSON_IsNumber(lat_item) || !cJSON_IsNumber(lon_item)) {
        cJSON_Delete(root);
        return;
    }
    double lat = lat_item->valuedouble;
    double lon = lon_item->valuedouble;
    cJSON *name = cJSON_GetObjectItem(place, "name");
    if (cJSON_IsString(name)) {
        strncpy(data->weather.city, name->valuestring, sizeof(data->weather.city) - 1);
    }
    cJSON_Delete(root);
    snprintf(url, sizeof(url),
             "https://api.open-meteo.com/v1/forecast?latitude=%.4f&longitude=%.4f&current=temperature_2m&daily=temperature_2m_max,temperature_2m_min&forecast_days=1&timezone=auto",
             lat, lon);
    if (!panel_http_get(url, body, sizeof(body))) {
        return;
    }
    root = cJSON_Parse(body);
    if (!root) {
        return;
    }
    cJSON *current = cJSON_GetObjectItem(root, "current");
    cJSON *daily = cJSON_GetObjectItem(root, "daily");
    cJSON *temp_now = current ? cJSON_GetObjectItem(current, "temperature_2m") : NULL;
    if (cJSON_IsNumber(temp_now)) {
        data->weather.temp = (int)temp_now->valuedouble;
    }
    if (daily) {
        cJSON *hi = cJSON_GetArrayItem(cJSON_GetObjectItem(daily, "temperature_2m_max"), 0);
        cJSON *lo = cJSON_GetArrayItem(cJSON_GetObjectItem(daily, "temperature_2m_min"), 0);
        data->weather.hi = hi ? (int)hi->valuedouble : 0;
        data->weather.lo = lo ? (int)lo->valuedouble : 0;
    }
    data->weather.ok = true;
    cJSON_Delete(root);
}

static void poll_fx(const panel_cfg_t *cfg, panel_data_t *data)
{
    data->fx.ok = false;
    char url[128];
    char *body = malloc(12288);
    char from[6];
    if (!body) {
        return;
    }
    strncpy(from, cfg->fx_from, sizeof(from) - 1);
    from[sizeof(from) - 1] = 0;
    for (char *p = from; *p; ++p) {
        if (*p >= 'A' && *p <= 'Z') {
            *p = (char)(*p - 'A' + 'a');
        }
    }
    snprintf(url, sizeof(url), "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/%s.json", from);
    if (!panel_http_get(url, body, 12288)) {
        free(body);
        return;
    }
    cJSON *root = cJSON_Parse(body);
    free(body);
    cJSON *table = root ? cJSON_GetObjectItem(root, from) : NULL;
    char to[6];
    strncpy(to, cfg->fx_to, sizeof(to) - 1);
    to[sizeof(to) - 1] = 0;
    for (char *p = to; *p; ++p) {
        if (*p >= 'A' && *p <= 'Z') {
            *p = (char)(*p - 'A' + 'a');
        }
    }
    cJSON *rate = table ? cJSON_GetObjectItem(table, to) : NULL;
    if (cJSON_IsNumber(rate)) {
        snprintf(data->fx.pair, sizeof(data->fx.pair), "%s/%s", cfg->fx_from, cfg->fx_to);
        data->fx.rate = (float)rate->valuedouble;
        data->fx.ok = true;
    }
    cJSON_Delete(root);
}

static void poll_site(const char *url, site_stat_t *site)
{
    site->checked = false;
    site->ok = false;
    if (!url[0]) {
        return;
    }
    int64_t start = esp_timer_get_time();
    esp_http_client_config_t config = {
        .url = url,
        .timeout_ms = 6000,
        .crt_bundle_attach = esp_crt_bundle_attach,
    };
    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (!client) {
        return;
    }
    site->checked = true;
    if (esp_http_client_open(client, 0) == ESP_OK) {
        esp_http_client_fetch_headers(client);
        site->code = esp_http_client_get_status_code(client);
        site->ok = site->code >= 200 && site->code < 400;
    }
    site->ms = (int)((esp_timer_get_time() - start) / 1000);
    esp_http_client_close(client);
    esp_http_client_cleanup(client);
}

bool panel_cs_apply_json(const char *json, panel_data_t *data)
{
    cJSON *root = cJSON_Parse(json);
    if (!root) {
        return false;
    }
    data->cs.ok = json_bool(root, "ok", true);
    data->cs.live = json_bool(root, "live", false);
    json_str(root, "mode", data->cs.mode, sizeof(data->cs.mode));
    json_str(root, "map", data->cs.map, sizeof(data->cs.map));
    json_str(root, "phase", data->cs.phase, sizeof(data->cs.phase));
    json_str(root, "us", data->cs.us, sizeof(data->cs.us));
    json_str(root, "enemy", data->cs.enemy, sizeof(data->cs.enemy));
    json_str(root, "buy", data->cs.buy, sizeof(data->cs.buy));
    data->cs.round = json_int(root, "round", 0);
    data->cs.score_ct = json_int(root, "score_ct", 0);
    data->cs.score_t = json_int(root, "score_t", 0);
    data->cs.loss = json_int(root, "loss", 0);
    data->cs.win = json_int(root, "win", 0);
    data->cs.win_bomb = json_int(root, "win_bomb", 0);
    data->cs.plant_loss = json_int(root, "plant_loss", 0);
    data->cs.team = json_int(root, "team", 0);
    data->cs.avg = json_int(root, "avg", 0);
    data->cs.avg_low = json_int(root, "avg_low", data->cs.avg);
    data->cs.avg_high = json_int(root, "avg_high", data->cs.avg);
    data->cs.us_money = json_int(root, "us_money", -1);
    data->cs.player_count = 0;
    cJSON *players = cJSON_GetObjectItem(root, "players");
    if (cJSON_IsArray(players)) {
        int n = cJSON_GetArraySize(players);
        if (n > 5) n = 5;
        for (int i = 0; i < n; ++i) {
            cJSON *row = cJSON_GetArrayItem(players, i);
            cs_player_t *p = &data->cs.players[i];
            memset(p, 0, sizeof(*p));
            json_str(row, "name", p->name, sizeof(p->name));
            json_str(row, "gun", p->gun, sizeof(p->gun));
            p->money = json_int(row, "money", 0);
            p->equip = json_int(row, "equip", 0);
            p->hp = json_int(row, "hp", 0);
            p->alive = json_bool(row, "alive", p->hp > 0);
            data->cs.player_count++;
        }
    }
    data->cs.kill_count = 0;
    cJSON *kills = cJSON_GetObjectItem(root, "kills");
    if (cJSON_IsArray(kills)) {
        int n = cJSON_GetArraySize(kills);
        if (n > 5) n = 5;
        for (int i = 0; i < n; ++i) {
            cJSON *row = cJSON_GetArrayItem(kills, i);
            cs_kill_t *k = &data->cs.kills[i];
            memset(k, 0, sizeof(*k));
            json_str(row, "name", k->name, sizeof(k->name));
            json_str(row, "gun", k->gun, sizeof(k->gun));
            k->n = json_int(row, "n", 1);
            data->cs.kill_count++;
        }
    }
    cJSON_Delete(root);
    data->version++;
    return true;
}

void panel_cs_poll(const panel_cfg_t *cfg, panel_data_t *data)
{
    bool was_live = data->cs.live;
    if (!g_net || !g_net->wifi_ok || !cfg->pc_host[0]) {
        return;
    }
    char url[96];
    char body[3072];
    snprintf(url, sizeof(url), "http://%s:8765/api/cs", cfg->pc_host);
    if (!panel_http_get(url, body, sizeof(body))) {
        if (was_live) {
            data->cs.live = false;
            data->version++;
        }
        return;
    }
    if (!panel_cs_apply_json(body, data) && was_live) {
        data->cs.live = false;
        data->version++;
    }
}

void panel_data_poll(const panel_cfg_t *cfg, panel_data_t *data)
{
    if (!g_net || !g_net->wifi_ok) {
        return;
    }
    poll_pc(cfg, data);
    poll_hko(data);
    poll_kmb(cfg, data);
    poll_agenda(cfg, data);
    poll_weather(cfg, data);
    poll_fx(cfg, data);
    poll_site(cfg->site_url, &data->site);
    poll_site(cfg->link_url, &data->link);
    if (data->pc.ok) {
        snprintf(data->album, sizeof(data->album), "%d photos on PC", data->pc.photos);
    } else {
        snprintf(data->album, sizeof(data->album), "PC album offline");
    }
    data->version++;
}

static void json_escape(const char *in, char *out, size_t out_len)
{
    size_t o = 0;
    for (size_t i = 0; in[i] && o + 2 < out_len; ++i) {
        unsigned char c = (unsigned char)in[i];
        if (c == '"' || c == '\\') {
            if (o + 3 >= out_len) break;
            out[o++] = '\\';
            out[o++] = (char)c;
        } else if (c >= 32) {
            out[o++] = (char)c;
        }
    }
    out[o] = 0;
}

static esp_err_t send_json(httpd_req_t *req, const char *json)
{
    httpd_resp_set_type(req, "application/json");
    return httpd_resp_send(req, json, HTTPD_RESP_USE_STRLEN);
}

static esp_err_t portal_get(httpd_req_t *req)
{
    httpd_resp_set_type(req, "text/html");
    return httpd_resp_send(req, portal_html_start, HTTPD_RESP_USE_STRLEN);
}

static esp_err_t portal_redirect(httpd_req_t *req)
{
    httpd_resp_set_status(req, "302 Found");
    httpd_resp_set_hdr(req, "Location", "http://192.168.4.1/");
    return httpd_resp_send(req, "ScreenBox setup", HTTPD_RESP_USE_STRLEN);
}

static esp_err_t api_status(httpd_req_t *req)
{
    char json[96];
    snprintf(json, sizeof(json), "{\"online\":%s,\"ip\":\"%s\",\"setup\":%s}",
             g_net->wifi_ok ? "true" : "false",
             g_net->wifi_ok ? g_net->ip : "",
             g_net->setup_mode ? "true" : "false");
    return send_json(req, json);
}

static esp_err_t api_config(httpd_req_t *req)
{
    char json[768];
    char pc[80], route[16], stop[24], dir[4], city[48], note[120];
    json_escape(g_cfg->pc_host, pc, sizeof(pc));
    json_escape(g_cfg->kmb_route, route, sizeof(route));
    json_escape(g_cfg->kmb_stop, stop, sizeof(stop));
    json_escape(g_cfg->kmb_dir, dir, sizeof(dir));
    json_escape(g_cfg->weather_city, city, sizeof(city));
    json_escape(g_cfg->note, note, sizeof(note));
    snprintf(json, sizeof(json),
             "{\"pc\":\"%s\",\"route\":\"%s\",\"stop\":\"%s\",\"dir\":\"%s\",\"city\":\"%s\",\"note\":\"%s\","
             "\"fxfrom\":\"%s\",\"fxto\":\"%s\",\"ctitle\":\"%s\",\"cdate\":\"%s\"}",
             pc, route, stop, dir, city, note, g_cfg->fx_from, g_cfg->fx_to,
             g_cfg->countdown_title, g_cfg->countdown_date);
    return send_json(req, json);
}

static esp_err_t api_scan(httpd_req_t *req)
{
    wifi_scan_config_t scan = {0};
    if (esp_wifi_scan_start(&scan, true) != ESP_OK) {
        return send_json(req, "[]");
    }
    uint16_t count = 0;
    esp_wifi_scan_get_ap_num(&count);
    if (count > 24) count = 24;
    wifi_ap_record_t *recs = calloc(count ? count : 1, sizeof(*recs));
    if (!recs) return send_json(req, "[]");
    esp_wifi_scan_get_ap_records(&count, recs);
    char *json = malloc(2048);
    if (!json) {
        free(recs);
        return send_json(req, "[]");
    }
    size_t used = 0;
    json[used++] = '[';
    int written = 0;
    for (int i = 0; i < count; ++i) {
        if (!recs[i].ssid[0]) continue;
        bool dup = false;
        for (int j = 0; j < i; ++j) {
            if (strcmp((char *)recs[j].ssid, (char *)recs[i].ssid) == 0) dup = true;
        }
        if (dup) continue;
        char ssid[68];
        json_escape((char *)recs[i].ssid, ssid, sizeof(ssid));
        int n = snprintf(json + used, 2048 - used, "%s{\"ssid\":\"%s\",\"rssi\":%d,\"lock\":%s}",
                         written ? "," : "", ssid, recs[i].rssi,
                         recs[i].authmode == WIFI_AUTH_OPEN ? "false" : "true");
        if (n < 0 || used + (size_t)n >= 2048) break;
        used += (size_t)n;
        written++;
    }
    json[used++] = ']';
    json[used] = 0;
    free(recs);
    esp_err_t err = send_json(req, json);
    free(json);
    return err;
}

static esp_err_t api_wifi(httpd_req_t *req)
{
    char body[192] = {0};
    int got = httpd_req_recv(req, body, sizeof(body) - 1);
    if (got <= 0) return send_json(req, "{\"ok\":false,\"error\":\"Empty request\"}");
    char ssid[33] = {0};
    char pass[65] = {0};
    form_value(body, "ssid", ssid, sizeof(ssid));
    form_value(body, "pass", pass, sizeof(pass));
    if (!ssid[0]) return send_json(req, "{\"ok\":false,\"error\":\"Choose a Wi-Fi network\"}");
    strncpy(g_cfg->wifi_ssid, ssid, sizeof(g_cfg->wifi_ssid) - 1);
    strncpy(g_cfg->wifi_pass, pass, sizeof(g_cfg->wifi_pass) - 1);
    panel_cfg_save(g_cfg);
    wifi_config_t sta = {0};
    strncpy((char *)sta.sta.ssid, g_cfg->wifi_ssid, sizeof(sta.sta.ssid));
    strncpy((char *)sta.sta.password, g_cfg->wifi_pass, sizeof(sta.sta.password));
    esp_wifi_set_config(WIFI_IF_STA, &sta);
    xEventGroupClearBits(wifi_events, WIFI_OK);
    g_net->wifi_ok = false;
    esp_wifi_disconnect();
    esp_wifi_connect();
    EventBits_t bits = xEventGroupWaitBits(wifi_events, WIFI_OK, pdFALSE, pdTRUE, pdMS_TO_TICKS(15000));
    if (!(bits & WIFI_OK)) {
        return send_json(req, "{\"ok\":false,\"error\":\"Could not join that Wi-Fi\"}");
    }
    char json[80];
    snprintf(json, sizeof(json), "{\"ok\":true,\"ip\":\"%s\"}", g_net->ip);
    return send_json(req, json);
}

static bool route_ok(const char *route)
{
    size_t n = strlen(route);
    if (n < 1 || n > 4) return false;
    for (size_t i = 0; i < n; ++i) {
        char c = route[i];
        if (!((c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z'))) return false;
    }
    return true;
}

static esp_err_t api_kmb_routes(httpd_req_t *req)
{
    if (!g_net->wifi_ok) return send_json(req, "[]");
    if (!kmb_routes_json) {
        char *body = panel_http_get_alloc("https://data.etabus.gov.hk/v1/transport/kmb/route/", 512 * 1024);
        if (!body) return send_json(req, "[]");
        cJSON *root = cJSON_Parse(body);
        free(body);
        cJSON *rows = root ? cJSON_GetObjectItem(root, "data") : NULL;
        if (!cJSON_IsArray(rows)) {
            cJSON_Delete(root);
            return send_json(req, "[]");
        }
        char (*seen)[5] = calloc(800, 5);
        int nseen = 0;
        if (!seen) {
            cJSON_Delete(root);
            return send_json(req, "[]");
        }
        int count = cJSON_GetArraySize(rows);
        for (int i = 0; i < count && nseen < 800; ++i) {
            cJSON *route = cJSON_GetObjectItem(cJSON_GetArrayItem(rows, i), "route");
            if (!cJSON_IsString(route) || !route_ok(route->valuestring)) continue;
            bool dup = false;
            for (int j = 0; j < nseen; ++j) {
                if (strcmp(seen[j], route->valuestring) == 0) dup = true;
            }
            if (!dup) {
                strncpy(seen[nseen], route->valuestring, 4);
                seen[nseen][4] = 0;
                nseen++;
            }
        }
        cJSON_Delete(root);
        for (int i = 0; i < nseen; ++i) {
            for (int j = i + 1; j < nseen; ++j) {
                if (strcmp(seen[j], seen[i]) < 0) {
                    char tmp[5];
                    memcpy(tmp, seen[i], 5);
                    memcpy(seen[i], seen[j], 5);
                    memcpy(seen[j], tmp, 5);
                }
            }
        }
        kmb_routes_json = malloc((size_t)nseen * 8 + 4);
        if (!kmb_routes_json) {
            free(seen);
            return send_json(req, "[]");
        }
        size_t used = 0;
        kmb_routes_json[used++] = '[';
        for (int i = 0; i < nseen; ++i) {
            used += (size_t)snprintf(kmb_routes_json + used, 8, "%s\"%s\"", i ? "," : "", seen[i]);
        }
        kmb_routes_json[used++] = ']';
        kmb_routes_json[used] = 0;
        free(seen);
    }
    return send_json(req, kmb_routes_json);
}

static const char *stop_name(cJSON *stops, const char *id)
{
    if (!cJSON_IsArray(stops)) return id;
    int n = cJSON_GetArraySize(stops);
    for (int i = 0; i < n; ++i) {
        cJSON *row = cJSON_GetArrayItem(stops, i);
        cJSON *stop = cJSON_GetObjectItem(row, "stop");
        if (cJSON_IsString(stop) && strcmp(stop->valuestring, id) == 0) {
            cJSON *name = cJSON_GetObjectItem(row, "name_en");
            return cJSON_IsString(name) ? name->valuestring : id;
        }
    }
    return id;
}

static bool load_kmb_stops(void)
{
    if (kmb_stops_json) return true;
    kmb_stops_json = panel_http_get_alloc("https://data.etabus.gov.hk/v1/transport/kmb/stop", 1400 * 1024);
    return kmb_stops_json != NULL;
}

static void add_route_stops(cJSON *out, cJSON *stops, const char *route, const char *bound, const char *dir, const char *dest)
{
    char url[96];
    snprintf(url, sizeof(url), "https://data.etabus.gov.hk/v1/transport/kmb/route-stop/%s/%s/1", route, bound);
    char *body = panel_http_get_alloc(url, 16384);
    if (!body) return;
    cJSON *root = cJSON_Parse(body);
    free(body);
    cJSON *rows = root ? cJSON_GetObjectItem(root, "data") : NULL;
    if (cJSON_IsArray(rows)) {
        int n = cJSON_GetArraySize(rows);
        for (int i = 0; i < n; ++i) {
            cJSON *row = cJSON_GetArrayItem(rows, i);
            cJSON *seq = cJSON_GetObjectItem(row, "seq");
            cJSON *stop = cJSON_GetObjectItem(row, "stop");
            if (!cJSON_IsString(stop)) continue;
            cJSON *item = cJSON_CreateObject();
            char label[96];
            const char *seq_text = cJSON_IsString(seq) ? seq->valuestring : "";
            snprintf(label, sizeof(label), "%s %s. %s", dir[0] == 'O' ? "To" : "Back", seq_text, stop_name(stops, stop->valuestring));
            if (dest && dest[0]) {
                size_t used = strlen(label);
                snprintf(label + used, sizeof(label) - used, " -> %s", dest);
            }
            cJSON_AddStringToObject(item, "id", stop->valuestring);
            cJSON_AddStringToObject(item, "dir", dir);
            cJSON_AddStringToObject(item, "label", label);
            cJSON_AddItemToArray(out, item);
        }
    }
    cJSON_Delete(root);
}

static esp_err_t api_kmb_stops(httpd_req_t *req)
{
    char query[32] = {0};
    char route[8] = {0};
    if (httpd_req_get_url_query_str(req, query, sizeof(query)) != ESP_OK ||
        httpd_query_key_value(query, "route", route, sizeof(route)) != ESP_OK) {
        return send_json(req, "[]");
    }
    for (char *p = route; *p; ++p) {
        if (*p >= 'a' && *p <= 'z') *p = (char)(*p - 'a' + 'A');
    }
    if (!g_net->wifi_ok || !route_ok(route) || !load_kmb_stops()) return send_json(req, "[]");
    cJSON *stop_root = cJSON_Parse(kmb_stops_json);
    cJSON *stops = stop_root ? cJSON_GetObjectItem(stop_root, "data") : NULL;
    cJSON *out = cJSON_CreateArray();
    char dest_o[40] = {0};
    char dest_i[40] = {0};
    for (int d = 0; d < 2; ++d) {
        const char *bound = d == 0 ? "outbound" : "inbound";
        char url[96];
        snprintf(url, sizeof(url), "https://data.etabus.gov.hk/v1/transport/kmb/route/%s/%s/1", route, bound);
        char *body = panel_http_get_alloc(url, 2048);
        if (!body) continue;
        cJSON *root = cJSON_Parse(body);
        free(body);
        cJSON *data = root ? cJSON_GetObjectItem(root, "data") : NULL;
        cJSON *dest = data ? cJSON_GetObjectItem(data, "dest_en") : NULL;
        if (cJSON_IsString(dest)) {
            strncpy(d == 0 ? dest_o : dest_i, dest->valuestring, 39);
        }
        cJSON_Delete(root);
    }
    add_route_stops(out, stops, route, "outbound", "O", dest_o);
    add_route_stops(out, stops, route, "inbound", "I", dest_i);
    char *json = cJSON_PrintUnformatted(out);
    cJSON_Delete(out);
    cJSON_Delete(stop_root);
    if (!json) return send_json(req, "[]");
    esp_err_t err = send_json(req, json);
    free(json);
    return err;
}

static int hex_nibble(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static void form_value(const char *body, const char *key, char *out, size_t out_len)
{
    char pattern[24];
    snprintf(pattern, sizeof(pattern), "%s=", key);
    const char *found = strstr(body, pattern);
    if (!found) {
        return;
    }
    found += strlen(pattern);
    size_t o = 0;
    for (size_t i = 0; found[i] && found[i] != '&' && o + 1 < out_len; ++i) {
        if (found[i] == '+') {
            out[o++] = ' ';
        } else if (found[i] == '%' && hex_nibble(found[i + 1]) >= 0 && hex_nibble(found[i + 2]) >= 0) {
            out[o++] = (char)((hex_nibble(found[i + 1]) << 4) | hex_nibble(found[i + 2]));
            i += 2;
        } else {
            out[o++] = found[i];
        }
    }
    out[o] = 0;
}

static esp_err_t portal_save(httpd_req_t *req)
{
    char body[2048] = {0};
    int got = httpd_req_recv(req, body, sizeof(body) - 1);
    if (got <= 0) {
        return ESP_FAIL;
    }
    form_value(body, "ssid", g_cfg->wifi_ssid, sizeof(g_cfg->wifi_ssid));
    form_value(body, "pass", g_cfg->wifi_pass, sizeof(g_cfg->wifi_pass));
    form_value(body, "pc", g_cfg->pc_host, sizeof(g_cfg->pc_host));
    form_value(body, "route", g_cfg->kmb_route, sizeof(g_cfg->kmb_route));
    form_value(body, "stop", g_cfg->kmb_stop, sizeof(g_cfg->kmb_stop));
    form_value(body, "dir", g_cfg->kmb_dir, sizeof(g_cfg->kmb_dir));
    form_value(body, "ical", g_cfg->ical_url, sizeof(g_cfg->ical_url));
    form_value(body, "note", g_cfg->note, sizeof(g_cfg->note));
    form_value(body, "ctitle", g_cfg->countdown_title, sizeof(g_cfg->countdown_title));
    form_value(body, "cdate", g_cfg->countdown_date, sizeof(g_cfg->countdown_date));
    form_value(body, "city", g_cfg->weather_city, sizeof(g_cfg->weather_city));
    form_value(body, "fxfrom", g_cfg->fx_from, sizeof(g_cfg->fx_from));
    form_value(body, "fxto", g_cfg->fx_to, sizeof(g_cfg->fx_to));
    form_value(body, "site", g_cfg->site_url, sizeof(g_cfg->site_url));
    form_value(body, "link", g_cfg->link_url, sizeof(g_cfg->link_url));
    if (!g_cfg->wifi_ssid[0]) {
        httpd_resp_sendstr(req, "Connect the home Wi-Fi first.");
        return ESP_OK;
    }
    g_cfg->setup_done = true;
    panel_cfg_save(g_cfg);
    httpd_resp_sendstr(req, "Saved. The screen will restart.");
    vTaskDelay(pdMS_TO_TICKS(500));
    esp_restart();
    return ESP_OK;
}

static void dns_task(void *arg)
{
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock < 0) {
        vTaskDelete(NULL);
        return;
    }
    struct sockaddr_in addr = {
        .sin_family = AF_INET,
        .sin_port = htons(53),
        .sin_addr.s_addr = htonl(INADDR_ANY),
    };
    if (bind(sock, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(sock);
        vTaskDelete(NULL);
        return;
    }
    uint8_t buf[512];
    while (1) {
        struct sockaddr_in from;
        socklen_t from_len = sizeof(from);
        int n = recvfrom(sock, buf, sizeof(buf), 0, (struct sockaddr *)&from, &from_len);
        if (n < 12) continue;
        buf[2] = 0x81;
        buf[3] = 0x80;
        buf[6] = 0;
        buf[7] = 1;
        int out = n;
        if (out + 16 >= (int)sizeof(buf)) continue;
        buf[out++] = 0xC0;
        buf[out++] = 0x0C;
        buf[out++] = 0x00;
        buf[out++] = 0x01;
        buf[out++] = 0x00;
        buf[out++] = 0x01;
        buf[out++] = 0x00;
        buf[out++] = 0x00;
        buf[out++] = 0x00;
        buf[out++] = 0x1E;
        buf[out++] = 0x00;
        buf[out++] = 0x04;
        buf[out++] = 192;
        buf[out++] = 168;
        buf[out++] = 4;
        buf[out++] = 1;
        sendto(sock, buf, out, 0, (struct sockaddr *)&from, from_len);
    }
}

static void start_portal(void)
{
    httpd_handle_t server = NULL;
    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    config.stack_size = 16384;
    config.max_uri_handlers = 16;
    config.lru_purge_enable = true;
    config.uri_match_fn = httpd_uri_match_wildcard;
    if (httpd_start(&server, &config) != ESP_OK) {
        return;
    }
    httpd_uri_t root = {.uri = "/", .method = HTTP_GET, .handler = portal_get};
    httpd_uri_t save = {.uri = "/save", .method = HTTP_POST, .handler = portal_save};
    httpd_uri_t status = {.uri = "/api/status", .method = HTTP_GET, .handler = api_status};
    httpd_uri_t cfg = {.uri = "/api/config", .method = HTTP_GET, .handler = api_config};
    httpd_uri_t scan = {.uri = "/api/scan", .method = HTTP_GET, .handler = api_scan};
    httpd_uri_t wifi = {.uri = "/api/wifi", .method = HTTP_POST, .handler = api_wifi};
    httpd_uri_t routes = {.uri = "/api/kmb/routes", .method = HTTP_GET, .handler = api_kmb_routes};
    httpd_uri_t stops = {.uri = "/api/kmb/stops", .method = HTTP_GET, .handler = api_kmb_stops};
    httpd_register_uri_handler(server, &root);
    httpd_register_uri_handler(server, &save);
    httpd_register_uri_handler(server, &status);
    httpd_register_uri_handler(server, &cfg);
    httpd_register_uri_handler(server, &scan);
    httpd_register_uri_handler(server, &wifi);
    httpd_register_uri_handler(server, &routes);
    httpd_register_uri_handler(server, &stops);
    if (g_net->setup_mode) {
        httpd_uri_t any = {.uri = "/*", .method = HTTP_GET, .handler = portal_redirect};
        httpd_register_uri_handler(server, &any);
    }
}

static void start_setup_ap(panel_net_t *net)
{
    uint32_t chip = esp_random() & 0xFFFF;
    snprintf(net->ap_ssid, sizeof(net->ap_ssid), "ScreenBox-%04X", (unsigned)chip);
    snprintf(net->ap_pass, sizeof(net->ap_pass), "%08u", (unsigned)(esp_random() % 100000000));
    wifi_config_t ap = {0};
    strncpy((char *)ap.ap.ssid, net->ap_ssid, sizeof(ap.ap.ssid));
    strncpy((char *)ap.ap.password, net->ap_pass, sizeof(ap.ap.password));
    ap.ap.ssid_len = strlen(net->ap_ssid);
    ap.ap.max_connection = 4;
    ap.ap.authmode = WIFI_AUTH_WPA2_PSK;
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_APSTA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &ap));
    ESP_ERROR_CHECK(esp_wifi_start());
    net->setup_mode = true;
    snprintf(net->status, sizeof(net->status), "Setup %s", net->ap_ssid);
    ESP_LOGI("PANEL", "Setup AP %s pass %s", net->ap_ssid, net->ap_pass);
    start_portal();
    xTaskCreate(dns_task, "dns", 4096, NULL, 4, NULL);
}

void panel_net_start(panel_cfg_t *cfg, panel_net_t *net)
{
    g_cfg = cfg;
    g_net = net;
    memset(net, 0, sizeof(*net));
    ESP_ERROR_CHECK(nvs_flash_init());
    panel_cfg_load(cfg);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    wifi_events = xEventGroupCreate();

    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));

    if (!cfg->setup_done) {
        esp_netif_create_default_wifi_sta();
        esp_netif_create_default_wifi_ap();
        ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_event, NULL));
        ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_event, NULL));
        start_setup_ap(net);
        return;
    }

    esp_netif_create_default_wifi_sta();
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_event, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_event, NULL));
    wifi_config_t sta = {0};
    strncpy((char *)sta.sta.ssid, cfg->wifi_ssid, sizeof(sta.sta.ssid));
    strncpy((char *)sta.sta.password, cfg->wifi_pass, sizeof(sta.sta.password));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &sta));
    ESP_ERROR_CHECK(esp_wifi_start());
    snprintf(net->status, sizeof(net->status), "Joining WiFi");

    esp_sntp_config_t sntp = ESP_NETIF_SNTP_DEFAULT_CONFIG("pool.ntp.org");
    esp_netif_sntp_init(&sntp);
    setenv("TZ", "HKT-8", 1);
    tzset();
    start_portal();
}
