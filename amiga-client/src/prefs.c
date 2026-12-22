#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <proto/exec.h>
#include <proto/dos.h>
#include <proto/intuition.h>
#include <proto/icon.h>
#include <workbench/startup.h>
#include <workbench/workbench.h>
#include <gadgets/button.h>
#include <gadgets/space.h>

#include "prefs.h"
#include "app.h"
#include "net.h"
#include "renderer.h"
#include "locale_strings.h"

/* Unified Resolution Presets: One setting for Screen, Window & Web Engine */
const ResPreset g_res_presets[NUM_RES_PRESETS] = {
    { "1024 x 768 (Standard XGA)", 1024, 768 },
    { "1280 x 720 (HD 720p)",      1280, 720 },
    { "1920 x 1080 (Full HD)",     1920, 1080 },
    { "800 x 600 (SVGA)",          800,  600 },
    { "1280 x 1024 (SXGA)",        1280, 1024 },
    { "Automatisch anpassen",      0,    0 },
    { "Benutzerdefiniert...",      0,    0 }
};

/* Search Engine Presets (Default: 0 = DuckDuckGo) */
const SearchEnginePreset g_search_engines[NUM_SEARCH_ENGINES] = {
    { "DuckDuckGo (Standard)", "DuckDuckGo", "https://duckduckgo.com/?q=%s" },
    { "Google",                "Google",     "https://www.google.de/search?q=%s" },
    { "Bing",                  "Bing",       "https://www.bing.com/search?q=%s" },
    { "Startpage",             "Startpage",  "https://www.startpage.com/sp/search?query=%s" },
    { "Ecosia",                "Ecosia",     "https://www.ecosia.org/search?q=%s" },
    { "Wikipedia (DE)",        "Wikipedia",  "https://de.wikipedia.org/w/index.php?search=%s" },
    { "YouTube",               "YouTube",    "https://www.youtube.com/results?search_query=%s" },
    { "Aminet",                "Aminet",     "https://aminet.net/search?query=%s" },
    { "OS4Depot",              "OS4Depot",   "https://os4depot.net/?function=search&ias=1&s=%s" }
};

const char *prefs_get_spoof_id(uint8_t spoof_idx)
{
    switch (spoof_idx) {
        case VB_SPOOF_WINDOWS: return "windows";
        case VB_SPOOF_MACOS:   return "macos";
        case VB_SPOOF_LINUX:   return "linux";
        case VB_SPOOF_ANDROID: return "android";
        default:               return "default";
    }
}

const char *prefs_get_core_id(uint8_t core_idx)
{
    switch (core_idx) {
        case VB_CORE_RUSTWRIGHT: return "rustwright";
        case VB_CORE_PATCHRIGHT: return "patchright";
        case VB_CORE_PLAYWRIGHT: return "playwright";
        default:                 return "auto";
    }
}

static uint8_t parse_browser_core_str(const char *val)
{
    if (!val || !val[0]) return VB_CORE_AUTO;
    if (strcasecmp(val, "1") == 0 || strcasecmp(val, "rustwright") == 0 || strcasecmp(val, "fast") == 0) {
        return VB_CORE_RUSTWRIGHT;
    }
    if (strcasecmp(val, "2") == 0 || strcasecmp(val, "patchright") == 0 || strcasecmp(val, "stealth") == 0) {
        return VB_CORE_PATCHRIGHT;
    }
    if (strcasecmp(val, "3") == 0 || strcasecmp(val, "playwright") == 0) {
        return VB_CORE_PLAYWRIGHT;
    }
    return VB_CORE_AUTO;
}

static uint8_t parse_spoof_profile_str(const char *val)
{
    if (!val || !val[0]) return VB_SPOOF_DEFAULT;
    if (strcasecmp(val, "1") == 0 || strcasecmp(val, "windows") == 0 || strcasecmp(val, "win") == 0 || strcasecmp(val, "win11") == 0) {
        return VB_SPOOF_WINDOWS;
    }
    if (strcasecmp(val, "2") == 0 || strcasecmp(val, "macos") == 0 || strcasecmp(val, "mac") == 0 || strcasecmp(val, "osx") == 0) {
        return VB_SPOOF_MACOS;
    }
    if (strcasecmp(val, "3") == 0 || strcasecmp(val, "linux") == 0 || strcasecmp(val, "x11") == 0) {
        return VB_SPOOF_LINUX;
    }
    if (strcasecmp(val, "4") == 0 || strcasecmp(val, "android") == 0 || strcasecmp(val, "mobile") == 0) {
        return VB_SPOOF_ANDROID;
    }
    return VB_SPOOF_DEFAULT;
}

static void ensure_dir_exists(const char *dir_path)
{
    BPTR lock = IDOS->Lock(dir_path, SHARED_LOCK);
    if (lock) {
        IDOS->UnLock(lock);
        return;
    }
    lock = IDOS->CreateDir(dir_path);
    if (lock) {
        IDOS->UnLock(lock);
    }
}

static void set_quicklink_entry(QuickLinkItem *item, const char *label, const char *url, const char *icon)
{
    if (!item) return;
    strncpy(item->label, label ? label : "", sizeof(item->label) - 1);
    item->label[sizeof(item->label) - 1] = '\0';

    strncpy(item->url, url ? url : "", sizeof(item->url) - 1);
    item->url[sizeof(item->url) - 1] = '\0';

    strncpy(item->icon, icon ? icon : "bookmark", sizeof(item->icon) - 1);
    item->icon[sizeof(item->icon) - 1] = '\0';
}

void prefs_init(VortexApp *app)
{
    if (!app) return;

    memset(&app->prefs, 0, sizeof(VortexPrefs));

    /* 1. Unified Resolution: Default to Auto-Fit window on Workbench screen */
    app->prefs.resolution.preset_idx        = 5; /* Automatisch anpassen */
    app->prefs.resolution.width             = 1024;
    app->prefs.resolution.height            = 768;
    app->prefs.resolution.custom_w          = 1024;
    app->prefs.resolution.custom_h          = 768;
    app->prefs.resolution.screen_mode       = VB_SCREEN_WORKBENCH;
    app->prefs.resolution.use_custom_screen = FALSE;
    app->prefs.resolution.mode_id           = 0;
    app->prefs.resolution.depth             = 24; /* RTG screen depth (16 or 24/32-bit RGB; never 12) */
    app->prefs.resolution.win_x             = 0;
    app->prefs.resolution.win_y             = 0;
    app->prefs.resolution.win_w             = 0;
    app->prefs.resolution.win_h             = 0;
    app->prefs.resolution.has_win_pos       = FALSE;
    app->prefs.resolution.win_pos_locked    = FALSE;
    app->prefs.soft_scroll                  = TRUE;
    app->prefs.ctrl_click_new_tab           = TRUE;
    app->prefs.show_status_bar              = FALSE; /* Default: OFF */
    app->prefs.pause_bg_media               = FALSE; /* Default: OFF */
    app->prefs.stream_res_mode              = STREAM_RES_NATIVE; /* Default: 1:1 Window Size */
    app->prefs.dark_theme                   = 0; /* Default: Hell (Standard) */
    strncpy(app->prefs.server_host, DEFAULT_SERVER_HOST, sizeof(app->prefs.server_host) - 1);
    app->prefs.server_host[sizeof(app->prefs.server_host) - 1] = '\0';
    app->prefs.server_port                  = DEFAULT_SERVER_PORT;
    app->prefs.target_fps                   = 60;  /* Default: 60 FPS */
    app->prefs.jpeg_quality                 = 100; /* Default: 100% */
    app->prefs.video_stream_mode            = STREAM_VIDEO_AUTO; /* Default: Auto (H.264 bei Video via va.library) */
    app->prefs.video_bitrate_k              = 8000; /* Default: 8000 kbps (8 Mbit/s) */
    app->prefs.dynamic_video_quality        = TRUE;
    app->prefs.save_server_on_exit          = TRUE;
    app->prefs.server_headed                = FALSE;
    app->prefs.spoof_profile                = VB_SPOOF_DEFAULT;
    app->prefs.browser_core                 = VB_CORE_AUTO;
    strncpy(app->prefs.download_dir, "RAM:", sizeof(app->prefs.download_dir) - 1);
    app->prefs.download_dir[sizeof(app->prefs.download_dir) - 1] = '\0';
    app->prefs.always_ask_download          = TRUE;
    app->prefs.auto_close_download          = FALSE;
    strncpy(app->prefs.external_player_cmd, "APPDIR:V-MPlayer \"%s\"", sizeof(app->prefs.external_player_cmd) - 1);
    app->prefs.external_player_cmd[sizeof(app->prefs.external_player_cmd) - 1] = '\0';
    app->prefs.auto_ext_youtube             = FALSE;
    app->prefs.has_dl_win_pos               = FALSE;
    app->prefs.dl_win_x                     = 0;
    app->prefs.dl_win_y                     = 0;
    app->prefs.dl_win_w                     = 0;
    app->prefs.dl_win_h                     = 0;
    strncpy(app->prefs.start_url, "@HOME", sizeof(app->prefs.start_url) - 1);
    app->prefs.start_url[sizeof(app->prefs.start_url) - 1] = '\0';
    app->prefs.save_last_url                = TRUE; /* Default: ON (letzte Seite speichern) */

    /* 2. Font & Charset Settings */
    app->prefs.font.gui_charset     = 0; /* ISO-8859-1 (Amiga Standard) */
    app->prefs.font.gui_font_size   = 0; /* System Standard */
    app->prefs.font.web_charset     = 0; /* UTF-8 */
    app->prefs.font.web_zoom_pct    = 100; /* 100% */
    app->prefs.font.web_font_size   = 16;  /* 16px Standard Headless Browser Font Size */
    app->prefs.font.web_font_family = 0; /* Sans-Serif */
    app->prefs.search_engine        = 0; /* DuckDuckGo (Default) */

    /* 3. Quick Links (with icons & variable count) */
    app->prefs.num_quick_links = 8;
    set_quicklink_entry(&app->prefs.quick_links[0], "OS4Welt",    "https://os4welt.de",        "globe");
    set_quicklink_entry(&app->prefs.quick_links[1], "Amiga-News", "https://www.amiga-news.de", "amiga-news");
    set_quicklink_entry(&app->prefs.quick_links[2], "OS4Depot",   "https://os4depot.net",      "os4depot");
    set_quicklink_entry(&app->prefs.quick_links[3], "Amigans",    "https://www.amigans.net",   "amigans");
    set_quicklink_entry(&app->prefs.quick_links[4], "Aminet",     "https://aminet.net",        "aminet");
    set_quicklink_entry(&app->prefs.quick_links[5], "YouTube",    "https://www.youtube.com",   "youtube");
    set_quicklink_entry(&app->prefs.quick_links[6], "Twitch",     "https://m.twitch.tv",       "twitch");
    set_quicklink_entry(&app->prefs.quick_links[7], "Wikipedia",  "https://de.wikipedia.org",  "wikipedia");
}

static BOOL load_from_file(VortexApp *app, const char *path)
{
    FILE *fp = fopen(path, "r");
    if (!fp) return FALSE;

    int cfg_version = 1;
    int loaded_links = 0;
    char line[640];
    while (fgets(line, sizeof(line), fp)) {
        size_t len = strlen(line);
        while (len > 0 && (line[len - 1] == '\r' || line[len - 1] == '\n')) {
            line[--len] = '\0';
        }
        if (len == 0 || line[0] == '#') continue;

        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq = '\0';
        const char *key = line;
        const char *val = eq + 1;

        if (strcmp(key, "version") == 0) {
            cfg_version = atoi(val);
            continue;
        }

        /* Quick-Launch items */
        if (strncmp(key, "quick", 5) == 0) {
            int qidx = 0;
            char field[32];
            if (sscanf(key, "quick%d_%31s", &qidx, field) == 2 && qidx >= 1 && qidx <= VB_MAX_QUICKLINKS) {
                int i = qidx - 1;
                if (strcmp(field, "label") == 0) {
                    strncpy(app->prefs.quick_links[i].label, val, sizeof(app->prefs.quick_links[i].label) - 1);
                    app->prefs.quick_links[i].label[sizeof(app->prefs.quick_links[i].label) - 1] = '\0';
                    if (qidx > loaded_links) loaded_links = qidx;
                } else if (strcmp(field, "url") == 0) {
                    strncpy(app->prefs.quick_links[i].url, val, sizeof(app->prefs.quick_links[i].url) - 1);
                    app->prefs.quick_links[i].url[sizeof(app->prefs.quick_links[i].url) - 1] = '\0';
                    if (qidx > loaded_links) loaded_links = qidx;
                } else if (strcmp(field, "icon") == 0) {
                    strncpy(app->prefs.quick_links[i].icon, val, sizeof(app->prefs.quick_links[i].icon) - 1);
                    app->prefs.quick_links[i].icon[sizeof(app->prefs.quick_links[i].icon) - 1] = '\0';
                }
            }
        }

        if (strcmp(key, "num_quicklinks") == 0) {
            int n = atoi(val);
            if (n >= 0 && n <= VB_MAX_QUICKLINKS) {
                app->prefs.num_quick_links = (uint16_t)n;
            }
        }
        /* Unified Resolution */
        else if (strcmp(key, "res_preset") == 0) {
            int p = atoi(val);
            if (p >= 0 && p < NUM_RES_PRESETS) {
                app->prefs.resolution.preset_idx = (uint16_t)p;
            }
        } else if (strcmp(key, "res_w") == 0 || strcmp(key, "custom_w") == 0) {
            int w = atoi(val);
            if (w >= 320 && w <= 1920) {
                app->prefs.resolution.width    = (uint16_t)w;
                app->prefs.resolution.custom_w = (uint16_t)w;
            }
        } else if (strcmp(key, "res_h") == 0 || strcmp(key, "custom_h") == 0) {
            int h = atoi(val);
            if (h >= 200 && h <= 1080) {
                app->prefs.resolution.height   = (uint16_t)h;
                app->prefs.resolution.custom_h = (uint16_t)h;
            }
        } else if (strcmp(key, "has_win_pos") == 0) {
            app->prefs.resolution.has_win_pos = (atoi(val) != 0);
        } else if (strcmp(key, "win_pos_locked") == 0) {
            app->prefs.resolution.win_pos_locked = (atoi(val) != 0);
        } else if (strcmp(key, "win_x") == 0) {
            app->prefs.resolution.win_x = (int16_t)atoi(val);
        } else if (strcmp(key, "win_y") == 0) {
            app->prefs.resolution.win_y = (int16_t)atoi(val);
        } else if (strcmp(key, "win_w") == 0) {
            int ww = atoi(val);
            if (ww >= 200 && ww <= 4096) app->prefs.resolution.win_w = (uint16_t)ww;
        } else if (strcmp(key, "win_h") == 0) {
            int wh = atoi(val);
            if (wh >= 150 && wh <= 4096) app->prefs.resolution.win_h = (uint16_t)wh;
        } else if (strcmp(key, "screen_mode") == 0) {
            app->prefs.resolution.screen_mode = (uint8_t)atoi(val);
            app->prefs.resolution.use_custom_screen = (app->prefs.resolution.screen_mode != VB_SCREEN_WORKBENCH);
        } else if (strcmp(key, "use_custom_screen") == 0) {
            app->prefs.resolution.use_custom_screen = (atoi(val) != 0);
            if (app->prefs.resolution.use_custom_screen && app->prefs.resolution.screen_mode == VB_SCREEN_WORKBENCH) {
                app->prefs.resolution.screen_mode = VB_SCREEN_CUSTOM;
            }
        } else if (strcmp(key, "res_mode_id") == 0) {
            app->prefs.resolution.mode_id = (uint32_t)strtoul(val, NULL, 0);
        } else if (strcmp(key, "res_depth") == 0) {
            int d = atoi(val);
            if (d == 12) {
                /* Heal broken config that forced 1920x1080 12-bit custom screen */
                app->prefs.resolution.preset_idx        = 5;
                app->prefs.resolution.width             = 1024;
                app->prefs.resolution.height            = 768;
                app->prefs.resolution.custom_w          = 1024;
                app->prefs.resolution.custom_h          = 768;
                app->prefs.resolution.screen_mode       = VB_SCREEN_WORKBENCH;
                app->prefs.resolution.use_custom_screen = FALSE;
                app->prefs.resolution.mode_id           = 0;
                d = 24;
            }
            if (d < 16 || d > 32) d = 24;
            app->prefs.resolution.depth = (uint16_t)d;
        } else if (strcmp(key, "ctrl_click_new_tab") == 0) {
            app->prefs.ctrl_click_new_tab = (atoi(val) != 0);
        } else if (strcmp(key, "soft_scroll") == 0) {
            app->prefs.soft_scroll = (atoi(val) != 0);
        } else if (strcmp(key, "pause_bg_media") == 0) {
            app->prefs.pause_bg_media = (atoi(val) != 0);
        } else if (strcmp(key, "show_status_bar") == 0) {
            app->prefs.show_status_bar = (atoi(val) != 0);
        } else if (strcmp(key, "stream_res_mode") == 0) {
            app->prefs.stream_res_mode = (uint8_t)atoi(val);
        } else if (strcmp(key, "dark_theme") == 0) {
            app->prefs.dark_theme = (uint8_t)atoi(val);
        } else if (strcmp(key, "server_host") == 0) {
            strncpy(app->prefs.server_host, val, sizeof(app->prefs.server_host) - 1);
            app->prefs.server_host[sizeof(app->prefs.server_host) - 1] = '\0';
        } else if (strcmp(key, "server_port") == 0) {
            int p = atoi(val);
            if (p > 0 && p <= 65535) app->prefs.server_port = (uint16_t)p;
        } else if (strcmp(key, "auth_token") == 0) {
            snprintf(app->prefs.auth_token, sizeof(app->prefs.auth_token), "%s", val);
        } else if (strcmp(key, "target_fps") == 0) {
            int f = atoi(val);
            if (f >= 1 && f <= 60) app->prefs.target_fps = (uint8_t)f;
        } else if (strcmp(key, "jpeg_quality") == 0) {
            int q = atoi(val);
            if (q >= 20 && q <= 100) app->prefs.jpeg_quality = (uint8_t)q;
        } else if (strcmp(key, "video_stream_mode") == 0) {
            int m = atoi(val);
            if (m >= 0 && m <= 2) app->prefs.video_stream_mode = (uint8_t)m;
        } else if (strcmp(key, "video_bitrate") == 0 || strcmp(key, "video_bitrate_k") == 0) {
            int br = atoi(val);
            if (br >= 500 && br <= 20000) app->prefs.video_bitrate_k = (uint16_t)br;
        } else if (strcmp(key, "dynamic_video_quality") == 0) {
            app->prefs.dynamic_video_quality = (atoi(val) != 0);
        } else if (strcmp(key, "save_server_on_exit") == 0) {
            app->prefs.save_server_on_exit = (atoi(val) != 0);
        } else if (strcmp(key, "start_url") == 0) {
            strncpy(app->prefs.start_url, val, sizeof(app->prefs.start_url) - 1);
            app->prefs.start_url[sizeof(app->prefs.start_url) - 1] = '\0';
        } else if (strcmp(key, "save_last_url") == 0) {
            app->prefs.save_last_url = (atoi(val) != 0);
        } else if (strcmp(key, "download_dir") == 0) {
            strncpy(app->prefs.download_dir, val, sizeof(app->prefs.download_dir) - 1);
            app->prefs.download_dir[sizeof(app->prefs.download_dir) - 1] = '\0';
        } else if (strcmp(key, "always_ask_download") == 0) {
            app->prefs.always_ask_download = (atoi(val) != 0);
        } else if (strcmp(key, "auto_close_download") == 0) {
            app->prefs.auto_close_download = (atoi(val) != 0);
        } else if (strcmp(key, "external_player_cmd") == 0) {
            if (val[0] != '\0') {
                strncpy(app->prefs.external_player_cmd, val, sizeof(app->prefs.external_player_cmd) - 1);
                app->prefs.external_player_cmd[sizeof(app->prefs.external_player_cmd) - 1] = '\0';
            }
        } else if (strcmp(key, "auto_ext_youtube") == 0) {
            app->prefs.auto_ext_youtube = (atoi(val) != 0);
        } else if (strcmp(key, "server_headed") == 0) {
            app->prefs.server_headed = (atoi(val) != 0);
        } else if (strcmp(key, "spoof_profile") == 0) {
            app->prefs.spoof_profile = parse_spoof_profile_str(val);
        } else if (strcmp(key, "browser_core") == 0) {
            app->prefs.browser_core = parse_browser_core_str(val);
        } else if (strcmp(key, "has_dl_win_pos") == 0) {
            app->prefs.has_dl_win_pos = (atoi(val) != 0);
        } else if (strcmp(key, "dl_win_x") == 0) {
            app->prefs.dl_win_x = (int16_t)atoi(val);
        } else if (strcmp(key, "dl_win_y") == 0) {
            app->prefs.dl_win_y = (int16_t)atoi(val);
        } else if (strcmp(key, "dl_win_w") == 0) {
            int w = atoi(val);
            if (w >= 200 && w <= 4096) app->prefs.dl_win_w = (uint16_t)w;
        } else if (strcmp(key, "dl_win_h") == 0) {
            int h = atoi(val);
            if (h >= 100 && h <= 4096) app->prefs.dl_win_h = (uint16_t)h;
        }
        /* Font & Charset */
        else if (strcmp(key, "gui_charset") == 0) {
            app->prefs.font.gui_charset = (uint8_t)atoi(val);
        } else if (strcmp(key, "gui_font_size") == 0) {
            app->prefs.font.gui_font_size = (uint8_t)atoi(val);
        } else if (strcmp(key, "web_charset") == 0) {
            app->prefs.font.web_charset = (uint8_t)atoi(val);
        } else if (strcmp(key, "web_zoom_pct") == 0) {
            int z = atoi(val);
            if (z >= 50 && z <= 300) app->prefs.font.web_zoom_pct = (uint16_t)z;
        } else if (strcmp(key, "web_font_size") == 0) {
            int fs = atoi(val);
            if (fs >= 10 && fs <= 36) app->prefs.font.web_font_size = (uint16_t)fs;
        } else if (strcmp(key, "web_font_family") == 0) {
            app->prefs.font.web_font_family = (uint8_t)atoi(val);
        } else if (strcmp(key, "search_engine") == 0) {
            int se = atoi(val);
            if (se >= 0 && se < NUM_SEARCH_ENGINES) app->prefs.search_engine = (uint8_t)se;
        }
        /* Open Tabs Persistence */
        else if (strcmp(key, "num_tabs") == 0) {
            int nt = atoi(val);
            if (nt >= 0 && nt <= VB_MAX_TABS) {
                app->prefs.saved_num_tabs = (uint16_t)nt;
            }
        } else if (strcmp(key, "active_tab") == 0) {
            int at = atoi(val);
            if (at >= 0 && at < VB_MAX_TABS) {
                app->prefs.saved_active_tab = (uint16_t)at;
            }
        } else if (strncmp(key, "tab", 3) == 0) {
            int tab_num = 0;
            char field[32];
            if (sscanf(key, "tab%d_%31s", &tab_num, field) == 2 && tab_num >= 1 && tab_num <= VB_MAX_TABS) {
                int idx = tab_num - 1;
                if (strcmp(field, "url") == 0) {
                    strncpy(app->prefs.saved_tab_urls[idx], val, sizeof(app->prefs.saved_tab_urls[idx]) - 1);
                    app->prefs.saved_tab_urls[idx][sizeof(app->prefs.saved_tab_urls[idx]) - 1] = '\0';
                } else if (strcmp(field, "title") == 0) {
                    /* Convert UTF-8 to AmigaOS local charset (codesets.library) if needed */
                    vb_utf8_to_local(val, app->prefs.saved_tab_titles[idx], sizeof(app->prefs.saved_tab_titles[idx]));
                    app->prefs.saved_tab_titles[idx][sizeof(app->prefs.saved_tab_titles[idx]) - 1] = '\0';
                }
            }
        }
    }

    if (loaded_links > 0 && app->prefs.num_quick_links == 0) {
        app->prefs.num_quick_links = (uint16_t)loaded_links;
    }

    /* Upgrade pre-v3 configs to modern window layout (below screen titlebar to screen edges) */
    if (cfg_version < 3) {
        app->prefs.resolution.preset_idx  = 5;
        app->prefs.resolution.has_win_pos = FALSE;
    }
    if (app->prefs.resolution.win_w < 200 || app->prefs.resolution.win_h < 150) {
        app->prefs.resolution.has_win_pos = FALSE;
    }

    /* Keep resolution consistent */
    uint16_t p = app->prefs.resolution.preset_idx;
    if (p < 5) {
        app->prefs.resolution.width  = g_res_presets[p].width;
        app->prefs.resolution.height = g_res_presets[p].height;
    } else if (p == 6) {
        if (app->prefs.resolution.custom_w == 0) app->prefs.resolution.custom_w = 1024;
        if (app->prefs.resolution.custom_h == 0) app->prefs.resolution.custom_h = 768;
        app->prefs.resolution.width  = app->prefs.resolution.custom_w;
        app->prefs.resolution.height = app->prefs.resolution.custom_h;
    }

    if (app->prefs.font.web_zoom_pct == 0)  app->prefs.font.web_zoom_pct  = 100;
    if (app->prefs.font.web_font_size == 0) app->prefs.font.web_font_size = 16;
    if (app->prefs.search_engine >= NUM_SEARCH_ENGINES) app->prefs.search_engine = 0;
    if (app->prefs.target_fps == 0 || app->prefs.target_fps > 60) app->prefs.target_fps = 60;
    if (app->prefs.jpeg_quality == 0) app->prefs.jpeg_quality = 100;
    if (app->prefs.server_port == 0) {
        app->prefs.server_port = DEFAULT_SERVER_PORT;
    }

    fclose(fp);
    return TRUE;
}

BOOL prefs_load(VortexApp *app)
{
    if (!app) return FALSE;

    BOOL loaded = FALSE;
    if (load_from_file(app, VB_PREFS_ENV_FILE)) {
        loaded = TRUE;
    } else if (load_from_file(app, VB_PREFS_ENVARC_FILE)) {
        loaded = TRUE;
    } else if (load_from_file(app, VB_PREFS_PROGDIR_FILE)) {
        loaded = TRUE;
    }

    /* Fallback: if the loaded prefs carry no server, take it from PROGDIR: prefs */
    if (app->prefs.server_host[0] == '\0') {
        if (load_from_file(app, VB_PREFS_PROGDIR_FILE)) loaded = TRUE;
    }

    /* Check DOS environment variables if set */
    if (IDOS) {
        char env_host[128];
        if (IDOS->GetVar("VortexRemoteBrowser/server_host", env_host, sizeof(env_host), GVF_GLOBAL_ONLY) > 0 && env_host[0] != '\0') {
            strncpy(app->prefs.server_host, env_host, sizeof(app->prefs.server_host) - 1);
            app->prefs.server_host[sizeof(app->prefs.server_host) - 1] = '\0';
        }
        char env_port[16];
        if (IDOS->GetVar("VortexRemoteBrowser/server_port", env_port, sizeof(env_port), GVF_GLOBAL_ONLY) > 0 && env_port[0] != '\0') {
            int ep = atoi(env_port);
            if (ep > 0 && ep <= 65535) app->prefs.server_port = (uint16_t)ep;
        }
        char env_tok[64];
        if (IDOS->GetVar("VortexRemoteBrowser/auth_token", env_tok, sizeof(env_tok), GVF_GLOBAL_ONLY) > 0 && env_tok[0] != '\0') {
            snprintf(app->prefs.auth_token, sizeof(app->prefs.auth_token), "%s", env_tok);
        }
    }

    /* Always synchronize active app server with loaded preferences */
    if (app->prefs.server_host[0] != '\0') {
        strncpy(app->server_host, app->prefs.server_host, sizeof(app->server_host) - 1);
        app->server_host[sizeof(app->server_host) - 1] = '\0';
        app->server_port = app->prefs.server_port;
    }

    return loaded;
}

void prefs_load_tooltypes(VortexApp *app, int argc, char **argv)
{
    if (!app || !IExec || !IDOS) return;

    struct Library *IconBase = IExec->OpenLibrary("icon.library", 50);
    if (!IconBase) return;
    struct IconIFace *IIcon = (struct IconIFace *)IExec->GetInterface(IconBase, "main", 1, NULL);
    if (!IIcon) {
        IExec->CloseLibrary(IconBase);
        return;
    }

    struct DiskObject *dobj = NULL;
    if (argc == 0 && argv) {
        /* Started from Workbench: argv is struct WBStartup * */
        struct WBStartup *wbmsg = (struct WBStartup *)argv;
        if (wbmsg && wbmsg->sm_NumArgs > 0 && wbmsg->sm_ArgList) {
            BPTR olddir = IDOS->SetCurrentDir(wbmsg->sm_ArgList[0].wa_Lock);
            dobj = IIcon->GetDiskObject(wbmsg->sm_ArgList[0].wa_Name);
            IDOS->SetCurrentDir(olddir);
        }
    } else if (argv && argv[0]) {
        /* Started from Shell: find icon for argv[0] or PROGDIR: */
        dobj = IIcon->GetDiskObject(argv[0]);
        if (!dobj) {
            dobj = IIcon->GetDiskObject("PROGDIR:VortexRemoteBrowser");
        }
        if (!dobj) {
            dobj = IIcon->GetDiskObject("PROGDIR:VortexRemoteBrowser-MUI");
        }
        if (!dobj) {
            dobj = IIcon->GetDiskObject("PROGDIR:VortexRemoteBrowser-AltiVec");
        }
    }

    if (dobj && dobj->do_ToolTypes) {
        CONST_STRPTR val;

        val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "SERVER");
        if (!val) val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "HOST");
        if (val && val[0]) {
            strncpy(app->prefs.server_host, val, sizeof(app->prefs.server_host) - 1);
            app->prefs.server_host[sizeof(app->prefs.server_host) - 1] = '\0';
            strncpy(app->server_host, val, sizeof(app->server_host) - 1);
            app->server_host[sizeof(app->server_host) - 1] = '\0';
        }

        val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "PORT");
        if (val && val[0]) {
            int p = atoi(val);
            if (p > 0 && p <= 65535) {
                app->prefs.server_port = (uint16_t)p;
                app->server_port = (uint16_t)p;
            }
        }

        val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "AUTHTOKEN");
        if (val && val[0]) {
            snprintf(app->prefs.auth_token, sizeof(app->prefs.auth_token), "%s", val);
        }

        val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "URL");
        if (!val) val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "STARTURL");
        if (val && val[0]) {
            strncpy(app->prefs.start_url, val, sizeof(app->prefs.start_url) - 1);
            app->prefs.start_url[sizeof(app->prefs.start_url) - 1] = '\0';
            strncpy(app->current_url, val, sizeof(app->current_url) - 1);
            app->current_url[sizeof(app->current_url) - 1] = '\0';
        }

        val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "STREAMMODE");
        if (!val) val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "STREAM_MODE");
        if (val && val[0]) {
            if (strcasecmp(val, "H264") == 0 || strcasecmp(val, "VIDEO") == 0) {
                app->prefs.video_stream_mode = STREAM_VIDEO_H264;
            } else if (strcasecmp(val, "LZ4") == 0 || strcasecmp(val, "DIRTYRECT") == 0 || strcasecmp(val, "JPEG") == 0) {
                app->prefs.video_stream_mode = STREAM_VIDEO_DIRTYRECT;
            } else if (strcasecmp(val, "AUTO") == 0) {
                app->prefs.video_stream_mode = STREAM_VIDEO_AUTO;
            }
        }

        val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "BITRATE");
        if (val && val[0]) {
            int br = atoi(val);
            if (br >= 500 && br <= 20000) {
                app->prefs.video_bitrate_k = (uint16_t)br;
            }
        }

        val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "FPS");
        if (val && val[0]) {
            int fps = atoi(val);
            if (fps >= 1 && fps <= 60) {
                app->prefs.target_fps = (uint8_t)fps;
            }
        }

        val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "DARKMODE");
        if (!val) val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "DARK_THEME");
        if (val && val[0]) {
            if (strcasecmp(val, "TRUE") == 0 || strcasecmp(val, "YES") == 0 || strcmp(val, "1") == 0) {
                app->prefs.dark_theme = 1;
            } else if (strcasecmp(val, "FALSE") == 0 || strcasecmp(val, "NO") == 0 || strcmp(val, "0") == 0) {
                app->prefs.dark_theme = 0;
            }
        }

        val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "DOWNLOADDIR");
        if (val && val[0]) {
            strncpy(app->prefs.download_dir, val, sizeof(app->prefs.download_dir) - 1);
            app->prefs.download_dir[sizeof(app->prefs.download_dir) - 1] = '\0';
        }

        val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "SPOOF");
        if (!val) val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "PROFILE");
        if (val && val[0]) {
            app->prefs.spoof_profile = parse_spoof_profile_str(val);
        }

        val = IIcon->FindToolType((STRPTR *)dobj->do_ToolTypes, "CORE");
        if (val && val[0]) {
            app->prefs.browser_core = parse_browser_core_str(val);
        }

        IIcon->FreeDiskObject(dobj);
    }

    IExec->DropInterface((struct Interface *)IIcon);
    IExec->CloseLibrary(IconBase);
}

void prefs_capture_window_box(VortexApp *app)
{
    if (!app || !app->win) return;
    if (app->prefs.resolution.win_pos_locked) return;
    if (app->win->Width >= 200 && app->win->Height >= 150) {
        app->prefs.resolution.win_x       = app->win->LeftEdge;
        app->prefs.resolution.win_y       = app->win->TopEdge;
        app->prefs.resolution.win_w       = app->win->Width;
        app->prefs.resolution.win_h       = app->win->Height;
        app->prefs.resolution.has_win_pos = TRUE;
    }
}

void prefs_capture_dl_window_box(VortexApp *app)
{
    if (!app || !app->dl_win) return;
    if (app->dl_win->Width >= 200 && app->dl_win->Height >= 100) {
        app->prefs.dl_win_x       = app->dl_win->LeftEdge;
        app->prefs.dl_win_y       = app->dl_win->TopEdge;
        app->prefs.dl_win_w       = app->dl_win->Width;
        app->prefs.dl_win_h       = app->dl_win->Height;
        app->prefs.has_dl_win_pos = TRUE;
    }
}

BOOL prefs_is_startpage_url(const char *url)
{
    if (!url || url[0] == '\0' || url[0] == '@') {
        return TRUE;
    }
    if (strncmp(url, "about:", 6) == 0 ||
        strncmp(url, "http://127.0.0.1:", 17) == 0 ||
        strncmp(url, "http://localhost:", 17) == 0) {
        return TRUE;
    }
    if (strncmp(url, "file://", 7) == 0 && strstr(url, "startpage.html") != NULL) {
        return TRUE;
    }
    return FALSE;
}

void prefs_capture_tabs(VortexApp *app)
{
    if (!app) return;
    if (app->num_tabs > 0) {
        int real_tabs = 0;
        for (int i = 0; i < app->num_tabs && i < VB_MAX_TABS; i++) {
            if (!prefs_is_startpage_url(app->tabs[i].url)) {
                real_tabs++;
            }
        }

        uint16_t count = 0;
        int mapped_active = -1;
        const char *home_str = GetVString(MSG_MENU_HOME);
        for (int i = 0; i < app->num_tabs && count < VB_MAX_TABS; i++) {
            const char *u = app->tabs[i].url;
            const char *t = app->tabs[i].title;
            BOOL is_startpage = (prefs_is_startpage_url(u) ||
                                 (t && (strcmp(t, "Startseite") == 0 || (home_str && strcmp(t, home_str) == 0)) && (!u || u[0] == '\0')));
            /* If there is at least one real web tab, don't persist redundant startpage tabs */
            if (real_tabs > 0 && is_startpage) {
                continue;
            }
            if (i == (int)app->active_tab_idx) {
                mapped_active = (int)count;
            }
            strncpy(app->prefs.saved_tab_urls[count], (!is_startpage && u) ? u : "", sizeof(app->prefs.saved_tab_urls[0]) - 1);
            app->prefs.saved_tab_urls[count][sizeof(app->prefs.saved_tab_urls[0]) - 1] = '\0';

            strncpy(app->prefs.saved_tab_titles[count], (t && t[0]) ? t : "Web", sizeof(app->prefs.saved_tab_titles[0]) - 1);
            app->prefs.saved_tab_titles[count][sizeof(app->prefs.saved_tab_titles[0]) - 1] = '\0';

            count++;
        }
        app->prefs.saved_num_tabs = count;
        if (mapped_active >= 0 && mapped_active < (int)count) {
            app->prefs.saved_active_tab = (uint16_t)mapped_active;
        } else {
            app->prefs.saved_active_tab = (count > 0) ? (uint16_t)(count - 1) : 0;
        }
    }
}

static BOOL save_to_file(const VortexApp *app, const char *path)
{
    FILE *fp = fopen(path, "w");
    if (!fp) return FALSE;

    fprintf(fp, "# VortexRemoteBrowser Configuration\n");
    fprintf(fp, "version=3\n\n");

    /* Unified Resolution & Saved Window Geometry */
    fprintf(fp, "# Unified Resolution (Screen, Window & Browser)\n");
    fprintf(fp, "res_preset=%u\n", (unsigned)app->prefs.resolution.preset_idx);
    fprintf(fp, "res_w=%u\n",      (unsigned)app->prefs.resolution.width);
    fprintf(fp, "res_h=%u\n",      (unsigned)app->prefs.resolution.height);
    fprintf(fp, "custom_w=%u\n",   (unsigned)app->prefs.resolution.custom_w);
    fprintf(fp, "custom_h=%u\n",   (unsigned)app->prefs.resolution.custom_h);
    fprintf(fp, "has_win_pos=%d\n", app->prefs.resolution.has_win_pos ? 1 : 0);
    fprintf(fp, "win_pos_locked=%d\n", app->prefs.resolution.win_pos_locked ? 1 : 0);
    fprintf(fp, "win_x=%d\n",       (int)app->prefs.resolution.win_x);
    fprintf(fp, "win_y=%d\n",       (int)app->prefs.resolution.win_y);
    fprintf(fp, "win_w=%u\n",       (unsigned)app->prefs.resolution.win_w);
    fprintf(fp, "win_h=%u\n",       (unsigned)app->prefs.resolution.win_h);
    fprintf(fp, "screen_mode=%u\n",       (unsigned)app->prefs.resolution.screen_mode);
    /* Kiosk mode (F11) is temporary: save the screen choice from before it */
    fprintf(fp, "use_custom_screen=%d\n",
            (app->kiosk_mode ? app->kiosk_prev_custom : app->prefs.resolution.use_custom_screen) ? 1 : 0);
    fprintf(fp, "res_mode_id=0x%08lx\n",  (unsigned long)app->prefs.resolution.mode_id);
    fprintf(fp, "res_depth=%u\n",         (unsigned)app->prefs.resolution.depth);
    fprintf(fp, "soft_scroll=%d\n",       app->prefs.soft_scroll ? 1 : 0);
    fprintf(fp, "ctrl_click_new_tab=%d\n", app->prefs.ctrl_click_new_tab ? 1 : 0);
    fprintf(fp, "pause_bg_media=%d\n",    app->prefs.pause_bg_media ? 1 : 0);
    fprintf(fp, "show_status_bar=%d\n",   app->prefs.show_status_bar ? 1 : 0);
    fprintf(fp, "stream_res_mode=%u\n",   (unsigned)app->prefs.stream_res_mode);
    fprintf(fp, "dark_theme=%u\n",         (unsigned)app->prefs.dark_theme);
    fprintf(fp, "start_url=%s\n",         app->prefs.start_url);
    fprintf(fp, "save_last_url=%d\n\n",   app->prefs.save_last_url ? 1 : 0);

    /* Server & Streaming */
    fprintf(fp, "# Server & Streaming Configuration\n");
    const char *sh = app->prefs.server_host[0] ? app->prefs.server_host :
                    (app->server_host[0] ? app->server_host : DEFAULT_SERVER_HOST);
    uint16_t sp    = app->prefs.server_port ? app->prefs.server_port :
                    (app->server_port ? app->server_port : DEFAULT_SERVER_PORT);
    fprintf(fp, "server_host=%s\n", sh);
    fprintf(fp, "server_port=%u\n", (unsigned)sp);
    if (app->prefs.auth_token[0] != '\0') {
        fprintf(fp, "auth_token=%s\n", app->prefs.auth_token);
    }
    fprintf(fp, "target_fps=%u\n", (unsigned)(app->prefs.target_fps ? app->prefs.target_fps : 60));
    fprintf(fp, "jpeg_quality=%u\n", (unsigned)(app->prefs.jpeg_quality ? app->prefs.jpeg_quality : 100));
    fprintf(fp, "video_stream_mode=%u\n", (unsigned)app->prefs.video_stream_mode);
    fprintf(fp, "video_bitrate=%u\n", (unsigned)(app->prefs.video_bitrate_k ? app->prefs.video_bitrate_k : 8000));
    fprintf(fp, "dynamic_video_quality=%d\n", app->prefs.dynamic_video_quality ? 1 : 0);
    fprintf(fp, "save_server_on_exit=%d\n", app->prefs.save_server_on_exit ? 1 : 0);
    fprintf(fp, "server_headed=%d\n", app->prefs.server_headed ? 1 : 0);
    fprintf(fp, "spoof_profile=%u\n", (unsigned)app->prefs.spoof_profile);
    fprintf(fp, "browser_core=%s\n\n", prefs_get_core_id(app->prefs.browser_core));

    /* Download Manager */
    fprintf(fp, "# Download Manager Configuration\n");
    fprintf(fp, "download_dir=%s\n", app->prefs.download_dir[0] ? app->prefs.download_dir : "RAM:");
    fprintf(fp, "always_ask_download=%d\n", app->prefs.always_ask_download ? 1 : 0);
    fprintf(fp, "auto_close_download=%d\n", app->prefs.auto_close_download ? 1 : 0);
    fprintf(fp, "external_player_cmd=%s\n", app->prefs.external_player_cmd[0] ? app->prefs.external_player_cmd : "APPDIR:V-MPlayer \"%s\"");
    fprintf(fp, "auto_ext_youtube=%d\n", app->prefs.auto_ext_youtube ? 1 : 0);
    fprintf(fp, "has_dl_win_pos=%d\n", app->prefs.has_dl_win_pos ? 1 : 0);
    fprintf(fp, "dl_win_x=%d\n",       (int)app->prefs.dl_win_x);
    fprintf(fp, "dl_win_y=%d\n",       (int)app->prefs.dl_win_y);
    fprintf(fp, "dl_win_w=%u\n",       (unsigned)app->prefs.dl_win_w);
    fprintf(fp, "dl_win_h=%u\n\n",     (unsigned)app->prefs.dl_win_h);

    /* Font & Charset */
    fprintf(fp, "# Font & Charset Configuration\n");
    fprintf(fp, "gui_charset=%u\n",     (unsigned)app->prefs.font.gui_charset);
    fprintf(fp, "gui_font_size=%u\n",   (unsigned)app->prefs.font.gui_font_size);
    fprintf(fp, "web_charset=%u\n",     (unsigned)app->prefs.font.web_charset);
    fprintf(fp, "web_zoom_pct=%u\n",    (unsigned)app->prefs.font.web_zoom_pct);
    fprintf(fp, "web_font_size=%u\n",   (unsigned)app->prefs.font.web_font_size);
    fprintf(fp, "web_font_family=%u\n", (unsigned)app->prefs.font.web_font_family);
    fprintf(fp, "search_engine=%u\n\n", (unsigned)app->prefs.search_engine);

    /* Quick Links */
    fprintf(fp, "# Quick Links\n");
    fprintf(fp, "num_quicklinks=%u\n", (unsigned)app->prefs.num_quick_links);
    for (int i = 0; i < app->prefs.num_quick_links && i < VB_MAX_QUICKLINKS; i++) {
        fprintf(fp, "quick%d_label=%s\n", i + 1, app->prefs.quick_links[i].label);
        fprintf(fp, "quick%d_url=%s\n",   i + 1, app->prefs.quick_links[i].url);
        fprintf(fp, "quick%d_icon=%s\n",  i + 1, app->prefs.quick_links[i].icon);
    }

    /* Open Tabs */
    if (app->prefs.saved_num_tabs > 0) {
        fprintf(fp, "\n# Open Tabs\n");
        fprintf(fp, "num_tabs=%u\n", (unsigned)app->prefs.saved_num_tabs);
        fprintf(fp, "active_tab=%u\n", (unsigned)app->prefs.saved_active_tab);
        for (int i = 0; i < app->prefs.saved_num_tabs && i < VB_MAX_TABS; i++) {
            fprintf(fp, "tab%d_url=%s\n", i + 1, app->prefs.saved_tab_urls[i]);
            fprintf(fp, "tab%d_title=%s\n", i + 1, app->prefs.saved_tab_titles[i]);
        }
    }

    fclose(fp);
    return TRUE;
}

static BOOL prefs_save_impl(VortexApp *app, BOOL permanent, BOOL capture_win)
{
    if (!app) return FALSE;

    /* Capture open tabs and window position before saving */
    prefs_capture_tabs(app);
    if (capture_win) {
        prefs_capture_window_box(app);
    }
    prefs_capture_dl_window_box(app);

    /* Always synchronize active app server into prefs if set */
    if (app->server_host[0] != '\0' && (app->prefs.save_server_on_exit || app->prefs.server_host[0] == '\0')) {
        strncpy(app->prefs.server_host, app->server_host, sizeof(app->prefs.server_host) - 1);
        app->prefs.server_host[sizeof(app->prefs.server_host) - 1] = '\0';
        app->prefs.server_port = app->server_port;
    }

    ensure_dir_exists(VB_PREFS_ENV_DIR);
    BOOL ok_env = save_to_file(app, VB_PREFS_ENV_FILE);

    BOOL ok_arc = TRUE;
    if (permanent) {
        ensure_dir_exists(VB_PREFS_ENVARC_DIR);
        ok_arc = save_to_file(app, VB_PREFS_ENVARC_FILE);
    }

    if (app->prefs.server_host[0] != '\0' && IDOS) {
        char port_str[16];
        snprintf(port_str, sizeof(port_str), "%u", (unsigned)app->prefs.server_port);
        IDOS->SetVar("VortexRemoteBrowser/server_host", (STRPTR)app->prefs.server_host, -1, GVF_GLOBAL_ONLY | (permanent ? GVF_SAVE_VAR : 0));
        IDOS->SetVar("VortexRemoteBrowser/server_port", port_str, -1, GVF_GLOBAL_ONLY | (permanent ? GVF_SAVE_VAR : 0));
    }

    return ok_env && ok_arc;
}

BOOL prefs_save(VortexApp *app, BOOL permanent)
{
    return prefs_save_impl(app, permanent, TRUE);
}

BOOL prefs_save_keep_window_box(VortexApp *app, BOOL permanent)
{
    return prefs_save_impl(app, permanent, FALSE);
}

void prefs_resize_window_to_resolution(VortexApp *app, uint16_t req_w, uint16_t req_h)
{
    if (!app || !app->win || req_w == 0 || req_h == 0) return;

    /* Do not resize window box if running on custom full-screen */
    if (app->custom_screen && app->win->WScreen == app->custom_screen) {
        return;
    }

    int overhead_w = (int)(app->win->BorderLeft + app->win->BorderRight);
    int overhead_h = (int)(app->win->BorderTop + app->win->BorderBottom);

    if (app->gad_space) {
        struct IBox *area = NULL;
        IIntuition->GetAttr(SPACE_AreaBox, app->gad_space, (uint32 *)&area);
        if (area && area->Width > 0 && area->Height > 0) {
            overhead_w = (int)app->win->Width - (int)area->Width;
            overhead_h = (int)app->win->Height - (int)area->Height;
        } else {
            overhead_h += 95;
            overhead_w += 16;
        }
    }

    int target_w = (int)req_w + overhead_w;
    int target_h = (int)req_h + overhead_h;

    struct Screen *scr = app->win->WScreen;
    if (scr) {
        if (target_w > (int)scr->Width)  target_w = (int)scr->Width;
        if (target_h > (int)scr->Height) target_h = (int)scr->Height;
    }

    int new_left = (int)app->win->LeftEdge;
    int new_top  = (int)app->win->TopEdge;

    if (scr) {
        if (new_left + target_w > (int)scr->Width) {
            new_left = ((int)scr->Width - target_w) / 2;
        }
        if (new_top + target_h > (int)scr->Height) {
            new_top = ((int)scr->Height - target_h) / 2;
        }
        if (new_left < 0) new_left = 0;
        if (new_top < 0)  new_top = 0;
    }

    if (target_w != (int)app->win->Width || target_h != (int)app->win->Height ||
        new_left != (int)app->win->LeftEdge || new_top != (int)app->win->TopEdge) {
        IIntuition->ChangeWindowBox(app->win, (int16)new_left, (int16)new_top, (int16)target_w, (int16)target_h);
        if (!app->prefs.resolution.win_pos_locked) {
            app->prefs.resolution.win_x       = (int16_t)new_left;
            app->prefs.resolution.win_y       = (int16_t)new_top;
            app->prefs.resolution.win_w       = (uint16_t)target_w;
            app->prefs.resolution.win_h       = (uint16_t)target_h;
            app->prefs.resolution.has_win_pos = TRUE;
        }
    }
}

void prefs_apply(VortexApp *app)
{
    if (!app) return;

    /* 1. Determine active unified resolution */
    uint16_t req_w = 1024;
    uint16_t req_h = 768;

    uint16_t idx = app->prefs.resolution.preset_idx;
    if (idx == 6) {
        /* Custom mode */
        req_w = app->prefs.resolution.custom_w ? app->prefs.resolution.custom_w : 1024;
        req_h = app->prefs.resolution.custom_h ? app->prefs.resolution.custom_h : 768;
        app->prefs.resolution.width  = req_w;
        app->prefs.resolution.height = req_h;
    } else if (idx < 5) {
        req_w = g_res_presets[idx].width;
        req_h = g_res_presets[idx].height;
        app->prefs.resolution.width  = req_w;
        app->prefs.resolution.height = req_h;
    }

    /* Synchronize the ACTUAL inner rendering viewport (space.gadget) to the remote browser */
    renderer_sync_viewport_size(app);

    /* 2. Apply Font, Zoom & Charset to Browser Engine */
    if (app->connected) {
        /* Web Zoom */
        uint16_t zoom = app->prefs.font.web_zoom_pct ? app->prefs.font.web_zoom_pct : 100;
        char zcmd[32];
        snprintf(zcmd, sizeof(zcmd), "@ZOOM:%u", (unsigned)zoom);
        net_send_url(app, zcmd);

        /* Web Font Size (Headless Browser base font size in px) */
        uint16_t fsize = app->prefs.font.web_font_size ? app->prefs.font.web_font_size : 16;
        char fscmd[32];
        snprintf(fscmd, sizeof(fscmd), "@FONTSIZE:%u", (unsigned)fsize);
        net_send_url(app, fscmd);

        /* Web Font Family */
        const char *fam = "sans-serif";
        if (app->prefs.font.web_font_family == 1) fam = "serif";
        else if (app->prefs.font.web_font_family == 2) fam = "monospace";
        char fcmd[48];
        snprintf(fcmd, sizeof(fcmd), "@FONT:%s", fam);
        net_send_url(app, fcmd);

        /* Softscrolling */
        char scmd[32];
        snprintf(scmd, sizeof(scmd), "@SOFTSCROLL:%d", app->prefs.soft_scroll ? 1 : 0);
        net_send_url(app, scmd);

        /* Pause background tab media on switch/new tab */
        char pcmd[32];
        snprintf(pcmd, sizeof(pcmd), "@PAUSE_BG_MEDIA:%d", app->prefs.pause_bg_media ? 1 : 0);
        net_send_url(app, pcmd);

        /* Web Charset */
        const char *enc = "utf-8";
        if (app->prefs.font.web_charset == 1) enc = "iso-8859-1";
        else if (app->prefs.font.web_charset == 2) enc = "windows-1252";
        char ccmd[48];
        snprintf(ccmd, sizeof(ccmd), "@CHARSET:%s", enc);
        net_send_url(app, ccmd);

        /* System Browser Locale from AmigaOS locale.library */
        const char *bcp47 = locale_get_bcp47_code();
        if (bcp47 && bcp47[0] != '\0') {
            char lcmd[32];
            snprintf(lcmd, sizeof(lcmd), "@LANG:%s", bcp47);
            net_send_url(app, lcmd);
        }

        /* Dark Theme / Dark Mode */
        char dcmd[32];
        snprintf(dcmd, sizeof(dcmd), "@DARKMODE:%u", (unsigned)app->prefs.dark_theme);
        net_send_url(app, dcmd);

        /* JPEG Quality */
        char qcmd[32];
        snprintf(qcmd, sizeof(qcmd), "@JPEG_QUALITY:%u", (unsigned)(app->prefs.jpeg_quality ? app->prefs.jpeg_quality : 100));
        net_send_url(app, qcmd);

        /* Target FPS */
        if (app->prefs.target_fps >= 1 && app->prefs.target_fps <= 60) {
            char fcmd[32];
            snprintf(fcmd, sizeof(fcmd), "@FPS:%u", (unsigned)app->prefs.target_fps);
            net_send_url(app, fcmd);
        }

        /* Video Stream Mode */
        if (app->prefs.video_stream_mode == STREAM_VIDEO_H264) {
            net_send_url(app, "@STREAM_MODE:h264");
        } else if (app->prefs.video_stream_mode == STREAM_VIDEO_DIRTYRECT) {
            net_send_url(app, "@STREAM_MODE:lz4");
        } else {
            net_send_url(app, "@STREAM_MODE:auto");
        }

        /* Video Bitrate */
        uint16_t br = (app->prefs.video_bitrate_k >= 500 && app->prefs.video_bitrate_k <= 20000) ? app->prefs.video_bitrate_k : 8000;
        char brcmd[32];
        snprintf(brcmd, sizeof(brcmd), "@VIDEO_BITRATE:%u", (unsigned)br);
        net_send_url(app, brcmd);

        /* Automatic external player on YouTube video clicks */
        char epcmd[32];
        snprintf(epcmd, sizeof(epcmd), "@EXTPLAY_AUTO:%d", app->prefs.auto_ext_youtube ? 1 : 0);
        net_send_url(app, epcmd);

        /* Server headed browser mode (X11 / Xvfb, applies on next connect) */
        char hdcmd[32];
        snprintf(hdcmd, sizeof(hdcmd), "@HEADED:%d", app->prefs.server_headed ? 1 : 0);
        net_send_url(app, hdcmd);

        /* Browser automation core (Rustwright / Patchright / Playwright, applies on next connect) */
        char corecmd[32];
        snprintf(corecmd, sizeof(corecmd), "@CORE:%s", prefs_get_core_id(app->prefs.browser_core));
        net_send_url(app, corecmd);

        /* Browser OS / Device Spoofing Profile (Windows, macOS, Linux, Android, Standard) */
        char spcmd[48];
        snprintf(spcmd, sizeof(spcmd), "@SPOOF:%s", prefs_get_spoof_id(app->prefs.spoof_profile));
        net_send_url(app, spcmd);
    }
}

void prefs_set_resolution(VortexApp *app, uint16_t preset_idx, uint16_t custom_w, uint16_t custom_h)
{
    if (!app) return;
    app->prefs.resolution.preset_idx = preset_idx;
    if (preset_idx < 5) {
        app->prefs.resolution.width  = g_res_presets[preset_idx].width;
        app->prefs.resolution.height = g_res_presets[preset_idx].height;
        app->prefs.resolution.mode_id = 0;
        if (app->prefs.resolution.use_custom_screen) {
            app->reopen_screen_needed = TRUE;
        } else {
            prefs_resize_window_to_resolution(app, app->prefs.resolution.width, app->prefs.resolution.height);
        }
    } else if (preset_idx == 6) {
        if (custom_w >= 320 && custom_w <= 1920) app->prefs.resolution.custom_w = custom_w;
        if (custom_h >= 200 && custom_h <= 1080) app->prefs.resolution.custom_h = custom_h;
        app->prefs.resolution.width  = app->prefs.resolution.custom_w;
        app->prefs.resolution.height = app->prefs.resolution.custom_h;
        app->prefs.resolution.mode_id = 0;
        if (app->prefs.resolution.use_custom_screen) {
            app->reopen_screen_needed = TRUE;
        } else {
            prefs_resize_window_to_resolution(app, app->prefs.resolution.width, app->prefs.resolution.height);
        }
    }
    prefs_apply(app);
}

BOOL prefs_quicklink_add(VortexApp *app, const char *label, const char *url, const char *icon)
{
    if (!app || !label || label[0] == '\0' || !url || url[0] == '\0') {
        return FALSE;
    }
    if (app->prefs.num_quick_links >= VB_MAX_QUICKLINKS) {
        return FALSE;
    }
    int idx = app->prefs.num_quick_links;
    set_quicklink_entry(&app->prefs.quick_links[idx], label, url, icon);
    app->prefs.num_quick_links++;
    return TRUE;
}

BOOL prefs_quicklink_remove(VortexApp *app, int index)
{
    if (!app || index < 0 || index >= app->prefs.num_quick_links) {
        return FALSE;
    }
    for (int i = index; i < app->prefs.num_quick_links - 1; i++) {
        app->prefs.quick_links[i] = app->prefs.quick_links[i + 1];
    }
    app->prefs.num_quick_links--;
    return TRUE;
}
