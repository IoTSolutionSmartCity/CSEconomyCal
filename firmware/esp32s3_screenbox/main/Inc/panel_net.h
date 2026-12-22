#pragma once

#include <stdbool.h>
#include <stddef.h>
#include "panel_cfg.h"

typedef struct {
    bool wifi_ok;
    bool setup_mode;
    int ap_clients;
    char ip[16];
    char ap_ssid[24];
    char ap_pass[12];
    char status[48];
} panel_net_t;

typedef struct {
    int cpu;
    int ram;
    int disk;
    int gpu;
    int gpu_temp;
    float power_w;
    int cores;
    char host[32];
    int photos;
    bool ok;
} pc_stat_t;

typedef struct {
    int temp;
    int humidity;
    char place[24];
    bool ok;
} hko_stat_t;

typedef struct {
    char route[8];
    char dest[40];
    int mins[3];
    int count;
    bool ok;
} kmb_stat_t;

typedef struct {
    char title[40];
    char when[20];
    bool ok;
} agenda_stat_t;

typedef struct {
    char city[24];
    int temp;
    int hi;
    int lo;
    bool ok;
} weather_stat_t;

typedef struct {
    char pair[12];
    float rate;
    bool ok;
} fx_stat_t;

typedef struct {
    bool ok;
    int code;
    int ms;
    bool checked;
} site_stat_t;

typedef struct {
    char name[16];
    int money;
    int equip;
    int hp;
    bool alive;
    char gun[12];
} cs_player_t;

typedef struct {
    char name[12];
    char gun[12];
    int n;
} cs_kill_t;

typedef struct {
    bool ok;
    bool live;
    char mode[12];
    char map[16];
    char phase[16];
    int round;
    int score_ct;
    int score_t;
    char us[4];
    char enemy[4];
    int loss;
    int win;
    int win_bomb;
    int plant_loss;
    int team;
    int avg;
    int avg_low;
    int avg_high;
    char buy[8];
    int us_money;
    cs_player_t players[5];
    int player_count;
    cs_kill_t kills[5];
    int kill_count;
} cs_stat_t;

typedef struct {
    pc_stat_t pc;
    hko_stat_t hko;
    kmb_stat_t kmb;
    agenda_stat_t agenda[4];
    int agenda_count;
    weather_stat_t weather;
    fx_stat_t fx;
    site_stat_t site;
    site_stat_t link;
    cs_stat_t cs;
    char album[40];
    uint32_t version;
} panel_data_t;

void panel_net_start(panel_cfg_t *cfg, panel_net_t *net);
void panel_data_poll(const panel_cfg_t *cfg, panel_data_t *data);
void panel_cs_poll(const panel_cfg_t *cfg, panel_data_t *data);
bool panel_cs_apply_json(const char *json, panel_data_t *data);
bool panel_http_get(const char *url, char *out, size_t out_len);
