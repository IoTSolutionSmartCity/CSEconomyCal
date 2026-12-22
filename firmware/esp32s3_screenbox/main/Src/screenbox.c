#define _DEFAULT_SOURCE
#include "../Inc/lcd.h"
#include "../Inc/panel_cfg.h"
#include "../Inc/panel_net.h"
#include "../Inc/qrcodegen.h"
#include "../Inc/screenbox.h"
#include "esp_attr.h"
#include "esp_cache.h"
#include "esp_heap_caps.h"
#include "esp_lcd_panel_ops.h"
#include "esp_lcd_panel_rgb.h"
#include "esp_log.h"
#include "driver/usb_serial_jtag.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <sys/time.h>

static const char *TAG = "SCREENBOX";
static const int PW = EXAMPLE_LCD_H_RES;
static const int PH = EXAMPLE_LCD_V_RES;
static const int W = EXAMPLE_LCD_V_RES;
static const int H = EXAMPLE_LCD_H_RES;
static const size_t FB_BYTES = (size_t)EXAMPLE_LCD_H_RES * EXAMPLE_LCD_V_RES * sizeof(uint16_t);
static const int PAGE_COUNT = 5;

static uint16_t rgb565(uint8_t r, uint8_t g, uint8_t b)
{
    return (uint16_t)(((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3));
}

static const uint16_t COL_BG = 0x0000;
static uint16_t COL_CARD;
static uint16_t COL_WHITE;
static uint16_t COL_MUTED;
static uint16_t COL_BLUE;
static uint16_t COL_GREEN;
static uint16_t COL_AMBER;
static uint16_t COL_RED;
static uint16_t COL_TRACK;

static const uint8_t FONT[][7] = {
    {0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E}, {0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E},
    {0x0E, 0x11, 0x01, 0x06, 0x08, 0x10, 0x1F}, {0x1F, 0x02, 0x04, 0x02, 0x01, 0x11, 0x0E},
    {0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02}, {0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E},
    {0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E}, {0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08},
    {0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E}, {0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C},
    {0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00}, {0x00, 0x04, 0x04, 0x00, 0x04, 0x04, 0x00},
};

extern const unsigned char ascii_1608[][16];

static SemaphoreHandle_t frame_done;
static panel_cfg_t cfg;
static panel_net_t net;
static panel_data_t data;

static void put_px(uint16_t *fb, int x, int y, uint16_t color)
{
    if ((unsigned)x < (unsigned)W && (unsigned)y < (unsigned)H) {
        fb[y * W + x] = color;
    }
}

static void fill_rect(uint16_t *fb, int x, int y, int w, int h, uint16_t color)
{
    if (x < 0) { w += x; x = 0; }
    if (y < 0) { h += y; y = 0; }
    if (x + w > W) w = W - x;
    if (y + h > H) h = H - y;
    for (int yy = y; yy < y + h; ++yy) {
        uint16_t *row = fb + yy * W + x;
        for (int xx = 0; xx < w; ++xx) {
            row[xx] = color;
        }
    }
}

static void fill_round_rect(uint16_t *fb, int x, int y, int w, int h, int r, uint16_t color)
{
    fill_rect(fb, x + r, y, w - 2 * r, h, color);
    fill_rect(fb, x, y + r, w, h - 2 * r, color);
    for (int yy = 0; yy < r; ++yy) {
        for (int xx = 0; xx < r; ++xx) {
            int dx = r - xx;
            int dy = r - yy;
            if (dx * dx + dy * dy <= r * r) {
                put_px(fb, x + xx, y + yy, color);
                put_px(fb, x + w - 1 - xx, y + yy, color);
                put_px(fb, x + xx, y + h - 1 - yy, color);
                put_px(fb, x + w - 1 - xx, y + h - 1 - yy, color);
            }
        }
    }
}

static void draw_glyph(uint16_t *fb, int x, int y, char c, int scale, uint16_t color)
{
    int index = 10;
    if (c >= '0' && c <= '9') index = c - '0';
    else if (c == ':') index = 11;
    const uint8_t *rows = FONT[index];
    for (int row = 0; row < 7; ++row) {
        for (int col = 0; col < 5; ++col) {
            if (rows[row] & (1 << (4 - col))) {
                fill_rect(fb, x + col * scale, y + row * scale, scale, scale, color);
            }
        }
    }
}

static void draw_big(uint16_t *fb, int x, int y, const char *text, int scale, uint16_t color)
{
    for (int i = 0; text[i]; ++i) {
        draw_glyph(fb, x + i * 6 * scale, y, text[i], scale, color);
    }
}

static void draw_ascii(uint16_t *fb, int x, int y, const char *text, int scale, uint16_t color)
{
    for (int i = 0; text[i]; ++i) {
        unsigned char c = (unsigned char)text[i];
        if (c < 32 || c > 126) c = ' ';
        const unsigned char *glyph = ascii_1608[c - 32];
        for (int row = 0; row < 16; ++row) {
            unsigned char bits = glyph[row];
            for (int col = 0; col < 8; ++col) {
                if (bits & (1 << col)) {
                    fill_rect(fb, x + (i * 9 + col) * scale, y + row * scale, scale, scale, color);
                }
            }
        }
    }
}

static void card(uint16_t *fb, int x, int y, int w, int h)
{
    fill_round_rect(fb, x, y, w, h, 14, COL_CARD);
}

static void bar(uint16_t *fb, int x, int y, int w, int value, uint16_t color)
{
    fill_rect(fb, x, y, w, 10, rgb565(40, 44, 52));
    int filled = value < 0 ? 0 : value;
    if (filled > 100) filled = 100;
    fill_rect(fb, x, y, w * filled / 100, 10, color);
}

static void meter(uint16_t *fb, int x, int y, const char *name, int value, const char *extra, uint16_t color)
{
    char num[16];
    snprintf(num, sizeof(num), value < 0 ? "--" : "%d%%", value);
    draw_ascii(fb, x, y, name, 1, COL_MUTED);
    draw_ascii(fb, x + 150, y, num, 1, COL_WHITE);
    if (extra && extra[0]) {
        draw_ascii(fb, x + 230, y, extra, 1, COL_BLUE);
    }
    bar(fb, x, y + 22, 320, value < 0 ? 0 : value, color);
}

static int countdown_days(const char *date)
{
    int y, m, d;
    if (sscanf(date, "%d-%d-%d", &y, &m, &d) != 3) {
        return 99999;
    }
    struct tm target = {.tm_year = y - 1900, .tm_mon = m - 1, .tm_mday = d};
    time_t now = time(NULL);
    struct tm today;
    localtime_r(&now, &today);
    today.tm_hour = today.tm_min = today.tm_sec = 0;
    return (int)((mktime(&target) - mktime(&today)) / 86400);
}

static void wifi_escape(const char *in, char *out, size_t out_len)
{
    size_t o = 0;
    for (size_t i = 0; in[i] && o + 2 < out_len; ++i) {
        char c = in[i];
        if (c == '\\' || c == ';' || c == ',' || c == ':' || c == '"') {
            out[o++] = '\\';
        }
        out[o++] = c;
    }
    out[o] = 0;
}

static void draw_setup_qr(uint16_t *fb, int x, int y, int box)
{
    char ssid[48];
    char pass[24];
    char payload[96];
    static uint8_t temp[qrcodegen_BUFFER_LEN_FOR_VERSION(10)];
    static uint8_t qr[qrcodegen_BUFFER_LEN_FOR_VERSION(10)];
    wifi_escape(net.ap_ssid, ssid, sizeof(ssid));
    wifi_escape(net.ap_pass, pass, sizeof(pass));
    snprintf(payload, sizeof(payload), "WIFI:T:WPA;S:%s;P:%s;;", ssid, pass);
    fill_rect(fb, x, y, box, box, COL_WHITE);
    if (!qrcodegen_encodeText(payload, temp, qr, qrcodegen_Ecc_MEDIUM, 1, 10, qrcodegen_Mask_AUTO, true)) {
        draw_ascii(fb, x + 16, y + box / 2, "QR failed", 1, COL_BG);
        return;
    }
    int modules = qrcodegen_getSize(qr);
    int quiet = 4;
    int scale = box / (modules + quiet * 2);
    if (scale < 1) {
        scale = 1;
    }
    int drawn = (modules + quiet * 2) * scale;
    int ox = x + (box - drawn) / 2 + quiet * scale;
    int oy = y + (box - drawn) / 2 + quiet * scale;
    for (int my = 0; my < modules; ++my) {
        for (int mx = 0; mx < modules; ++mx) {
            if (qrcodegen_getModule(qr, mx, my)) {
                fill_rect(fb, ox + mx * scale, oy + my * scale, scale, scale, COL_BG);
            }
        }
    }
}

static void draw_setup(uint16_t *fb)
{
    fill_rect(fb, 0, 0, W, H, COL_BG);
    card(fb, 16, 16, 470, H - 32);
    draw_ascii(fb, 40, 40, "SCREENBOX SETUP", 2, COL_BLUE);
    draw_ascii(fb, 40, 110, "1. Join this Wi-Fi", 1, COL_WHITE);
    draw_ascii(fb, 40, 140, net.ap_ssid, 2, COL_WHITE);
    draw_ascii(fb, 40, 190, net.ap_pass, 2, COL_WHITE);
    draw_ascii(fb, 40, 250, "2. Open the setup page", 1, COL_WHITE);
    draw_ascii(fb, 40, 290, "Choose home Wi-Fi, then the KMB", 1, COL_MUTED);
    draw_ascii(fb, 40, 316, "route and stop from the lists.", 1, COL_MUTED);

    card(fb, 502, 16, W - 518, H - 32);
    if (net.ap_clients <= 0) {
        draw_ascii(fb, 530, 36, "SCAN TO JOIN", 1, COL_BLUE);
        draw_setup_qr(fb, 530, 70, 280);
        draw_ascii(fb, 548, 370, "Point the phone camera", 1, COL_MUTED);
        draw_ascii(fb, 566, 396, "at this QR code", 1, COL_MUTED);
    } else {
        draw_ascii(fb, 530, 160, "PHONE CONNECTED", 1, COL_GREEN);
        draw_ascii(fb, 530, 210, "Choose Wi-Fi", 2, COL_WHITE);
        draw_ascii(fb, 530, 246, "and the bus stop", 1, COL_MUTED);
        draw_ascii(fb, 530, 270, "QR returns if the", 1, COL_MUTED);
        draw_ascii(fb, 530, 296, "phone disconnects", 1, COL_MUTED);
    }
}

static void draw_home(uint16_t *fb)
{
    time_t now = time(NULL);
    struct tm local;
    localtime_r(&now, &local);
    char clock[8];
    char date[32];
    snprintf(clock, sizeof(clock), "%02d:%02d", local.tm_hour, local.tm_min);
    snprintf(date, sizeof(date), "%04d-%02d-%02d", local.tm_year + 1900, local.tm_mon + 1, local.tm_mday);

    fill_rect(fb, 0, 0, W, H, COL_BG);
    card(fb, 16, 16, 500, H - 32);
    draw_ascii(fb, 40, 36, "HOME", 1, COL_BLUE);
    draw_big(fb, 70, 140, clock, 12, COL_WHITE);
    draw_ascii(fb, 150, 360, date, 2, COL_MUTED);
    if (net.ip[0]) {
        draw_ascii(fb, 40, 430, net.ip, 1, COL_MUTED);
    }

    card(fb, 532, 16, W - 548, 210);
    draw_ascii(fb, 552, 32, "HONG KONG", 1, COL_BLUE);
    if (data.hko.ok) {
        char temp[16];
        char humid[24];
        snprintf(temp, sizeof(temp), "%d C", data.hko.temp);
        snprintf(humid, sizeof(humid), "%d %% humidity", data.hko.humidity);
        draw_big(fb, 560, 80, temp, 6, COL_WHITE);
        draw_ascii(fb, 552, 160, data.hko.place[0] ? data.hko.place : "Observatory", 1, COL_MUTED);
        draw_ascii(fb, 552, 186, humid, 1, COL_MUTED);
    } else {
        draw_ascii(fb, 552, 100, "Waiting for weather", 1, COL_MUTED);
    }

    card(fb, 532, 242, W - 548, H - 258);
    draw_ascii(fb, 552, 258, "NEXT BUS", 1, COL_BLUE);
    if (data.kmb.ok && data.kmb.count) {
        char line[48];
        snprintf(line, sizeof(line), "%s  %d min", data.kmb.route, data.kmb.mins[0]);
        draw_ascii(fb, 552, 310, line, 2, COL_GREEN);
        draw_ascii(fb, 552, 360, data.kmb.dest, 1, COL_MUTED);
    } else if (!cfg.kmb_route[0]) {
        draw_ascii(fb, 552, 320, "Set a route in setup", 1, COL_MUTED);
    } else {
        draw_ascii(fb, 552, 320, "No bus data", 1, COL_MUTED);
    }
}

static uint16_t buy_color(const char *buy)
{
    if (!buy) return COL_MUTED;
    if (strcmp(buy, "FULL") == 0) return COL_RED;
    if (strcmp(buy, "FORCE") == 0) return COL_AMBER;
    if (strcmp(buy, "ECO") == 0 || strcmp(buy, "PISTOL") == 0) return COL_GREEN;
    return COL_WHITE;
}

static void money_bar(uint16_t *fb, int x, int y, int w, int money, uint16_t color)
{
    fill_rect(fb, x, y, w, 8, COL_TRACK);
    int filled = money < 0 ? 0 : money;
    if (filled > 16000) filled = 16000;
    fill_rect(fb, x, y, w * filled / 16000, 8, color);
}

static void draw_cs(uint16_t *fb)
{
    const cs_stat_t *cs = &data.cs;
    fill_rect(fb, 0, 0, W, H, COL_BG);
    card(fb, 12, 10, W - 24, 58);

    char line[64];
    snprintf(line, sizeof(line), "%s", cs->map[0] ? cs->map : "CS2");
    draw_ascii(fb, 28, 24, line, 2, COL_WHITE);

    snprintf(line, sizeof(line), "%d-%d", cs->score_ct, cs->score_t);
    draw_ascii(fb, 250, 24, line, 2, COL_MUTED);

    snprintf(line, sizeof(line), "R%d", cs->round);
    draw_ascii(fb, 400, 24, line, 2, COL_WHITE);

    bool exact = strcmp(cs->mode, "exact") == 0;
    draw_ascii(fb, 700, 24, exact ? "LIVE" : "EST", 2, exact ? COL_GREEN : COL_AMBER);

    card(fb, 12, 78, 390, 268);
    snprintf(line, sizeof(line), "ENEMY %s", cs->enemy[0] ? cs->enemy : "-");
    draw_ascii(fb, 28, 90, line, 2, strcmp(cs->enemy, "T") == 0 ? COL_AMBER : COL_BLUE);

    draw_ascii(fb, 28, 128, "LOSS", 2, COL_MUTED);
    snprintf(line, sizeof(line), "$%d", cs->loss);
    draw_ascii(fb, 28, 160, line, 3, COL_WHITE);

    draw_ascii(fb, 220, 128, "WIN", 2, COL_MUTED);
    snprintf(line, sizeof(line), "$%d", cs->win);
    draw_ascii(fb, 220, 160, line, 2, COL_GREEN);

    draw_ascii(fb, 28, 220, exact ? "TEAM" : "EST", 2, COL_MUTED);
    snprintf(line, sizeof(line), "$%d", exact ? cs->team : cs->avg);
    draw_ascii(fb, 28, 252, line, 2, COL_WHITE);
    if (!exact && cs->avg_high > cs->avg_low) {
        snprintf(line, sizeof(line), "$%d-%d", cs->avg_low, cs->avg_high);
        draw_ascii(fb, 28, 284, line, 1, COL_MUTED);
    }

    draw_ascii(fb, 220, 220, "BUY", 2, COL_MUTED);
    draw_ascii(fb, 220, 252, cs->buy[0] ? cs->buy : "--", 2, buy_color(cs->buy));

    if (cs->us_money >= 0) {
        snprintf(line, sizeof(line), "YOU $%d", cs->us_money);
        draw_ascii(fb, 28, 304, line, 2, COL_BLUE);
    }

    card(fb, 414, 78, W - 426, 268);
    draw_ascii(fb, 430, 90, "ENEMY", 2, COL_BLUE);
    int rows = cs->player_count > 0 ? cs->player_count : 5;
    for (int i = 0; i < rows; ++i) {
        const cs_player_t *p = &cs->players[i];
        int y = 126 + i * 42;
        uint16_t name_col = p->alive ? COL_WHITE : COL_MUTED;
        char short_name[9];
        snprintf(short_name, sizeof(short_name), "%.8s", p->name[0] ? p->name : "-");
        draw_ascii(fb, 430, y, short_name, 2, name_col);
        snprintf(line, sizeof(line), "$%d", p->money);
        draw_ascii(fb, 590, y, line, 2, p->alive ? COL_GREEN : COL_MUTED);
        if (p->gun[0]) {
            draw_ascii(fb, 720, y, p->gun, 1, COL_MUTED);
        }
    }

    card(fb, 12, 356, W - 24, H - 368);
    draw_ascii(fb, 28, 368, "LAST KILLS", 2, COL_AMBER);
    if (cs->kill_count <= 0) {
        draw_ascii(fb, 28, 412, exact ? "NO ENEMY KILLS" : "NEED SPECTATE", 2, COL_MUTED);
    } else {
        for (int i = 0; i < cs->kill_count; ++i) {
            const cs_kill_t *k = &cs->kills[i];
            int x = 28 + i * 164;
            char short_name[9];
            snprintf(short_name, sizeof(short_name), "%.8s", k->name[0] ? k->name : "-");
            draw_ascii(fb, x, 404, short_name, 1, COL_MUTED);
            snprintf(line, sizeof(line), "%s", k->gun[0] ? k->gun : "?");
            draw_ascii(fb, x, 424, line, 2, COL_WHITE);
            if (k->n > 1) {
                snprintf(line, sizeof(line), "x%d", k->n);
                draw_ascii(fb, x + 110, 428, line, 1, COL_AMBER);
            }
        }
    }
}

static void draw_pc(uint16_t *fb)
{
    fill_rect(fb, 0, 0, W, H, COL_BG);
    card(fb, 16, 16, W - 32, H - 32);
    draw_ascii(fb, 40, 36, "WINDOWS PC", 2, COL_BLUE);
    if (!cfg.pc_host[0]) {
        draw_ascii(fb, 40, 120, "Set the PC address in setup.", 1, COL_WHITE);
        draw_ascii(fb, 40, 160, "On the PC, run start_pc_agent.bat", 1, COL_MUTED);
        return;
    }
    if (!data.pc.ok) {
        char line[96];
        snprintf(line, sizeof(line), "Cannot reach %s:8765", cfg.pc_host);
        draw_ascii(fb, 40, 120, line, 1, COL_AMBER);
        return;
    }
    char extra[24];
    snprintf(extra, sizeof(extra), "%d cores", data.pc.cores);
    draw_ascii(fb, 40, 90, data.pc.host, 1, COL_WHITE);
    meter(fb, 40, 130, "CPU", data.pc.cpu, extra, COL_BLUE);
    extra[0] = 0;
    meter(fb, 420, 130, "RAM", data.pc.ram, "", COL_GREEN);
    char gpu_extra[16];
    gpu_extra[0] = 0;
    if (data.pc.gpu_temp >= 0) {
        snprintf(gpu_extra, sizeof(gpu_extra), "%d C", data.pc.gpu_temp);
    }
    meter(fb, 40, 220, "GPU", data.pc.gpu, gpu_extra, COL_AMBER);
    meter(fb, 420, 220, "DISK", data.pc.disk, "", COL_MUTED);
    if (data.pc.power_w >= 0) {
        char watts[24];
        snprintf(watts, sizeof(watts), "GPU power %.0f W", data.pc.power_w);
        draw_ascii(fb, 40, 330, watts, 2, COL_WHITE);
    } else {
        draw_ascii(fb, 40, 330, "GPU watts need NVIDIA", 1, COL_MUTED);
    }
    draw_ascii(fb, 40, 390, "Updated every 15 seconds", 1, COL_MUTED);
}

static void draw_bus(uint16_t *fb)
{
    fill_rect(fb, 0, 0, W, H, COL_BG);
    card(fb, 16, 16, W - 32, H - 32);
    draw_ascii(fb, 40, 36, "KMB BUS", 2, COL_BLUE);
    if (!cfg.kmb_route[0]) {
        draw_ascii(fb, 40, 120, "Add the route and stop id in setup.", 1, COL_WHITE);
        return;
    }
    char title[48];
    snprintf(title, sizeof(title), "Route %s", data.kmb.route[0] ? data.kmb.route : cfg.kmb_route);
    draw_ascii(fb, 40, 100, title, 2, COL_WHITE);
    draw_ascii(fb, 40, 150, data.kmb.dest[0] ? data.kmb.dest : "Waiting", 1, COL_MUTED);
    for (int i = 0; i < 3; ++i) {
        char line[24];
        if (i < data.kmb.count) snprintf(line, sizeof(line), "%d min", data.kmb.mins[i]);
        else snprintf(line, sizeof(line), "--");
        draw_big(fb, 80 + i * 240, 230, line, 5, i == 0 ? COL_GREEN : COL_WHITE);
    }
}

static void draw_calendar(uint16_t *fb)
{
    fill_rect(fb, 0, 0, W, H, COL_BG);
    card(fb, 16, 16, W - 32, H - 32);
    draw_ascii(fb, 40, 36, "CALENDAR", 2, COL_BLUE);
    if (!cfg.ical_url[0]) {
        draw_ascii(fb, 40, 120, "Paste a secret iCal link in setup.", 1, COL_WHITE);
        return;
    }
    if (!data.agenda_count) {
        draw_ascii(fb, 40, 120, "Nothing coming up", 1, COL_MUTED);
        return;
    }
    for (int i = 0; i < data.agenda_count; ++i) {
        int y = 110 + i * 80;
        draw_ascii(fb, 40, y, data.agenda[i].when, 1, COL_BLUE);
        draw_ascii(fb, 40, y + 24, data.agenda[i].title, 2, COL_WHITE);
    }
}

static void draw_widgets(uint16_t *fb)
{
    fill_rect(fb, 0, 0, W, H, COL_BG);
    card(fb, 16, 16, 400, 210);
    draw_ascii(fb, 32, 32, "WEATHER", 1, COL_BLUE);
    if (data.weather.ok) {
        char line[32];
        snprintf(line, sizeof(line), "%s %d C", data.weather.city, data.weather.temp);
        draw_ascii(fb, 32, 80, line, 2, COL_WHITE);
        snprintf(line, sizeof(line), "H %d  L %d", data.weather.hi, data.weather.lo);
        draw_ascii(fb, 32, 130, line, 1, COL_MUTED);
    } else {
        draw_ascii(fb, 32, 90, cfg.weather_city, 1, COL_MUTED);
    }

    card(fb, 432, 16, 406, 210);
    draw_ascii(fb, 448, 32, "EXCHANGE", 1, COL_BLUE);
    if (data.fx.ok) {
        char line[24];
        snprintf(line, sizeof(line), "%.3f", data.fx.rate);
        draw_ascii(fb, 448, 80, data.fx.pair, 1, COL_MUTED);
        draw_ascii(fb, 448, 120, line, 2, COL_GREEN);
    } else {
        draw_ascii(fb, 448, 90, "No rate", 1, COL_MUTED);
    }

    card(fb, 16, 242, 260, H - 258);
    draw_ascii(fb, 32, 258, cfg.countdown_title[0] ? cfg.countdown_title : "COUNTDOWN", 1, COL_BLUE);
    int days = countdown_days(cfg.countdown_date);
    if (days == 99999) {
        draw_ascii(fb, 32, 320, "Set a date", 1, COL_MUTED);
    } else {
        char line[16];
        snprintf(line, sizeof(line), "%d", days);
        draw_big(fb, 40, 310, line, 6, COL_WHITE);
        draw_ascii(fb, 32, 400, days == 1 ? "day" : "days", 1, COL_MUTED);
    }

    card(fb, 292, 242, 260, H - 258);
    draw_ascii(fb, 308, 258, "NOTE", 1, COL_BLUE);
    draw_ascii(fb, 308, 310, cfg.note, 1, COL_WHITE);

    card(fb, 568, 242, W - 584, H - 258);
    draw_ascii(fb, 584, 258, "WEB", 1, COL_BLUE);
    draw_ascii(fb, 584, 292, data.site.checked ? (data.site.ok ? "Site up" : "Site down") : "Site --", 1, data.site.ok ? COL_GREEN : COL_MUTED);
    draw_ascii(fb, 584, 322, data.link.checked ? (data.link.ok ? "Link up" : "Link down") : "Link --", 1, data.link.ok ? COL_GREEN : COL_MUTED);
    draw_ascii(fb, 584, 360, "ALBUM", 1, COL_BLUE);
    draw_ascii(fb, 584, 392, data.album, 1, COL_MUTED);
}

static void present_landscape(uint16_t *panel_fb, const uint16_t *canvas)
{
    for (int ny = 0; ny < PH; ++ny) {
        int lx = W - 1 - ny;
        uint16_t *dst = panel_fb + ny * PW;
        for (int nx = 0; nx < PW; ++nx) {
            dst[nx] = canvas[nx * W + lx];
        }
    }
}

static bool IRAM_ATTR on_frame_done(esp_lcd_panel_handle_t panel, const esp_lcd_rgb_panel_event_data_t *edata, void *user_ctx)
{
    BaseType_t woken = pdFALSE;
    xSemaphoreGiveFromISR(frame_done, &woken);
    return woken == pdTRUE;
}

static void wait_frames(int count)
{
    while (count-- > 0) {
        xSemaphoreTake(frame_done, pdMS_TO_TICKS(100));
    }
}

static void show(uint16_t *panel_fb, uint16_t *canvas)
{
    present_landscape(panel_fb, canvas);
    ESP_ERROR_CHECK(esp_cache_msync(panel_fb, FB_BYTES, ESP_CACHE_MSYNC_FLAG_DIR_C2M | ESP_CACHE_MSYNC_FLAG_UNALIGNED));
    ESP_ERROR_CHECK(esp_lcd_panel_draw_bitmap(panel_handle, 0, 0, PW, PH, panel_fb));
    wait_frames(2);
}

static void data_task(void *arg)
{
    int idle_ticks = 15;
    while (1) {
        panel_cs_poll(&cfg, &data);
        if (++idle_ticks >= 15) {
            panel_data_poll(&cfg, &data);
            idle_ticks = 0;
        }
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

static void serial_task(void *arg)
{
    usb_serial_jtag_driver_config_t cfg_usb = USB_SERIAL_JTAG_DRIVER_CONFIG_DEFAULT();
    esp_err_t installed = usb_serial_jtag_driver_install(&cfg_usb);
    if (installed != ESP_OK && installed != ESP_ERR_INVALID_STATE) {
        ESP_LOGW(TAG, "USB serial driver not ready");
    }
    char line[3072];
    int used = 0;
    while (1) {
        uint8_t ch = 0;
        int n = usb_serial_jtag_read_bytes(&ch, 1, pdMS_TO_TICKS(200));
        if (n <= 0) {
            continue;
        }
        if (ch == '\n' || ch == '\r') {
            if (used > 0) {
                line[used] = 0;
                const char *json = line;
                if (strncmp(line, "CSJSON:", 7) == 0) {
                    json = line + 7;
                }
                if (json[0] == '{') {
                    panel_cs_apply_json(json, &data);
                }
                used = 0;
            }
            continue;
        }
        if (used + 1 < (int)sizeof(line)) {
            line[used++] = (char)ch;
        } else {
            used = 0;
        }
    }
}

void screenbox_run(void)
{
    COL_CARD = rgb565(0x16, 0x18, 0x1D);
    COL_WHITE = rgb565(255, 255, 255);
    COL_MUTED = rgb565(0xB9, 0xC0, 0xCC);
    COL_BLUE = rgb565(0x66, 0xCC, 0xFF);
    COL_GREEN = rgb565(0x66, 0xFF, 0x99);
    COL_AMBER = rgb565(0xFF, 0xC1, 0x4D);
    COL_RED = rgb565(0xFF, 0x6B, 0x6B);
    COL_TRACK = rgb565(40, 44, 52);

    panel_net_start(&cfg, &net);

    frame_done = xSemaphoreCreateCounting(4, 0);
    esp_lcd_rgb_panel_event_callbacks_t cbs = {.on_frame_buf_complete = on_frame_done};
    ESP_ERROR_CHECK(esp_lcd_rgb_panel_register_event_callbacks(panel_handle, &cbs, NULL));

    void *fb0 = NULL;
    void *fb1 = NULL;
    ESP_ERROR_CHECK(esp_lcd_rgb_panel_get_frame_buffer(panel_handle, 2, &fb0, &fb1));
    uint16_t *panel_fb[2] = {(uint16_t *)fb0, (uint16_t *)fb1};
    uint16_t *canvas = heap_caps_malloc((size_t)W * H * sizeof(uint16_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    ESP_ERROR_CHECK(canvas ? ESP_OK : ESP_ERR_NO_MEM);
    xTaskCreate(data_task, "data", 16384, NULL, 4, NULL);
    xTaskCreate(serial_task, "serial", 8192, NULL, 5, NULL);

    ESP_LOGI(TAG, "ScreenBox pages on %dx%d", W, H);
    int page = 0;
    int hold = 0;
    int back = 1;
    int last_minute = -1;
    uint32_t seen = 0;
    bool setup_drawn = false;
    int last_clients = -1;
    bool first = true;
    while (1) {
        time_t now = time(NULL);
        struct tm local;
        localtime_r(&now, &local);
        bool dirty = first;
        first = false;
        if (data.cs.live) {
            hold = 0;
            if (data.version != seen) {
                dirty = true;
            }
        } else if (net.setup_mode) {
            if (!setup_drawn || net.ap_clients != last_clients) {
                last_clients = net.ap_clients;
                setup_drawn = true;
                dirty = true;
            }
        } else if (++hold >= 20) {
            page = (page + 1) % PAGE_COUNT;
            hold = 0;
            dirty = true;
        } else if (local.tm_min != last_minute || data.version != seen) {
            dirty = true;
        }
        if (dirty) {
            last_minute = local.tm_min;
            seen = data.version;
            if (data.cs.live) {
                draw_cs(canvas);
            } else if (net.setup_mode) {
                draw_setup(canvas);
                ESP_LOGI(TAG, "Setup screen with Wi-Fi QR");
            } else if (page == 0) {
                draw_home(canvas);
            } else if (page == 1) {
                draw_pc(canvas);
            } else if (page == 2) {
                draw_bus(canvas);
            } else if (page == 3) {
                draw_calendar(canvas);
            } else {
                draw_widgets(canvas);
            }
            show(panel_fb[back], canvas);
            back ^= 1;
        }
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}
