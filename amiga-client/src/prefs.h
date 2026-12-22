#ifndef VORTEXREMOTEBROWSER_PREFS_H
#define VORTEXREMOTEBROWSER_PREFS_H

#include <stdint.h>
#include <stdbool.h>
#include <exec/types.h>

#define VB_PREFS_ENV_DIR      "ENV:VortexRemoteBrowser"
#define VB_PREFS_ENVARC_DIR   "ENVARC:VortexRemoteBrowser"
#define VB_PREFS_ENV_FILE     "ENV:VortexRemoteBrowser/vortexremotebrowser.prefs"
#define VB_PREFS_ENVARC_FILE  "ENVARC:VortexRemoteBrowser/vortexremotebrowser.prefs"
#define VB_PREFS_PROGDIR_FILE "PROGDIR:vortexremotebrowser.prefs"

#define DEFAULT_SERVER_HOST   ""
#define DEFAULT_SERVER_PORT   7788

#define VB_MAX_QUICKLINKS 64

typedef struct QuickLinkItem {
    char label[32];
    char url[512];
    char icon[32];   /* e.g. "news", "drawer", "video", "globe", "network", "bookmark" */
} QuickLinkItem;

/* Resolution Presets: One unified setting for Screen, Window & Web Viewport */
typedef struct ResPreset {
    const char *name;
    uint16_t    width;
    uint16_t    height;
} ResPreset;

#define NUM_RES_PRESETS 7
extern const ResPreset g_res_presets[NUM_RES_PRESETS];

enum {
    VB_SCREEN_WORKBENCH = 0,   /* Workbench (Fenster-Modus) */
    VB_SCREEN_CUSTOM    = 1,   /* Eigener Public Screen (Manuelle Aufloesung / Vollbild) */
    VB_SCREEN_CLONE_WB  = 2    /* Workbench klonen (Eigener Screen mit Workbench-ScreenMode) */
};

typedef struct ResolutionConfig {
    uint16_t preset_idx;        /* 0..NUM_RES_PRESETS-1 (Default: 5 = Auto-Fit window) */
    uint16_t width;             /* Current active width (1024) */
    uint16_t height;            /* Current active height (768) */
    uint16_t custom_w;          /* If custom: 1024 */
    uint16_t custom_h;          /* If custom: 768 */
    uint8_t  screen_mode;       /* 0 = Workbench, 1 = Eigener Screen, 2 = Workbench klonen */
    BOOL     use_custom_screen; /* FALSE = Workbench, TRUE = Eigener Screen (mode 1 or 2) */
    uint32_t mode_id;           /* AmigaOS DisplayID (from ASL ScreenMode or INVALID_ID) */
    uint16_t depth;             /* 16, 24, or 32 */
    int16_t  win_x;             /* Saved window LeftEdge */
    int16_t  win_y;             /* Saved window TopEdge */
    uint16_t win_w;             /* Saved window outer Width */
    uint16_t win_h;             /* Saved window outer Height */
    BOOL     has_win_pos;       /* TRUE if window position & size were saved */
    BOOL     win_pos_locked;    /* TRUE if user explicitly snapshotted window geometry */
} ResolutionConfig;

/* Search Engine Presets (Default: 0 = DuckDuckGo) */
typedef struct SearchEnginePreset {
    const char *name;
    const char *short_name;
    const char *query_url_fmt;
} SearchEnginePreset;

#define NUM_SEARCH_ENGINES 9
extern const SearchEnginePreset g_search_engines[NUM_SEARCH_ENGINES];

/* Font & Charset Settings for Program & Web Browser */
typedef struct FontConfig {
    /* GUI / Program Font & Charset */
    uint8_t  gui_charset;       /* 0 = ISO-8859-1 (Amiga Standard), 1 = UTF-8, 2 = Windows-1252, 3 = ISO-8859-15 */
    uint8_t  gui_font_size;     /* 0 = Standard (System), 1 = Klein (8pt), 2 = Mittel (10pt), 3 = Gross (12pt), 4 = Sehr gross (14pt) */

    /* Web Browser Font & Charset */
    uint8_t  web_charset;       /* 0 = UTF-8, 1 = ISO-8859-1, 2 = Windows-1252, 3 = Auto */
    uint16_t web_zoom_pct;      /* 75, 90, 100, 110, 125, 150, 175, 200 (Default: 100) */
    uint16_t web_font_size;     /* 12, 14, 16, 18, 20, 22, 24 px in Headless Browser (Default: 16) */
    uint8_t  web_font_family;   /* 0 = Sans-Serif, 1 = Serif, 2 = Monospace */
} FontConfig;

#define STREAM_RES_NATIVE 0  /* 1:1 Window Size (native) */
#define STREAM_RES_720P   1  /* 1280x720 HD (30-50 FPS) */
#define STREAM_RES_540P   2  /* 960x540 qHD (Turbo) */
#define STREAM_RES_1080P  3  /* 1920x1080 Full HD */

/* Browser OS / Device Spoofing Profiles (keeps full Amiga window viewport) */
enum {
    VB_SPOOF_DEFAULT = 0,  /* Standard (Server OS) */
    VB_SPOOF_WINDOWS = 1,  /* Windows 11 (Chrome Desktop) */
    VB_SPOOF_MACOS   = 2,  /* macOS (Chrome Desktop) */
    VB_SPOOF_LINUX   = 3,  /* Linux x86_64 (Chrome Desktop) */
    VB_SPOOF_ANDROID = 4,  /* Android 14 (Pixel 7 Mobile + Touch, full Amiga window) */
    NUM_SPOOF_PROFILES = 5
};

/* Browser automation core on the server (Chromium), applies on next connect */
enum {
    VB_CORE_AUTO       = 0,  /* Server setting (VORTEX_USE_PATCHRIGHT etc.) */
    VB_CORE_RUSTWRIGHT = 1,  /* Rustwright + DirectCDP: fastest */
    VB_CORE_PATCHRIGHT = 2,  /* Patchright: stealth, best against Cloudflare (with headed) */
    VB_CORE_PLAYWRIGHT = 3,  /* Plain Playwright: most compatible */
    NUM_BROWSER_CORES  = 4
};

#ifndef VB_MAX_TABS
#define VB_MAX_TABS 16
#endif
#ifndef VB_MAX_URL_LEN
#define VB_MAX_URL_LEN 512
#endif

typedef struct VortexPrefs {
    ResolutionConfig resolution;
    FontConfig       font;
    uint8_t          search_engine;     /* 0 = DuckDuckGo (default), 1..NUM_SEARCH_ENGINES-1 */
    BOOL             soft_scroll;       /* TRUE = Softscrolling (default: TRUE) */
    BOOL             ctrl_click_new_tab; /* TRUE = Ctrl+Klick oeffnet Link in neuem Tab (default: TRUE) */
    BOOL             show_status_bar;   /* TRUE = Statusleiste anzeigen (default: FALSE) */
    BOOL             pause_bg_media;    /* TRUE = Video/Audio bei Tab-Wechsel pausieren */
    char             start_url[512];    /* Startseite / Letzte aufgerufene Seite */
    BOOL             save_last_url;     /* TRUE = Automatisch letzte Seite als Startseite speichern */
    QuickLinkItem    quick_links[VB_MAX_QUICKLINKS];
    uint16_t         num_quick_links;
    uint8_t          stream_res_mode;   /* STREAM_RES_NATIVE, STREAM_RES_720P, etc. */
    uint8_t          dark_theme;        /* 0 = Hell (Standard), 1 = Dunkel (Dark Mode), 2 = Auto */
    char             server_host[128];  /* Gespeicherte Server-Adresse (z.B. 127.0.0.1) */
    uint16_t         server_port;       /* Gespeicherter Server-Port (z.B. 9757 oder 7788) */
    char             auth_token[64];    /* Optionales Server-Token (VORTEX_AUTH_TOKEN), leer = aus */
    uint8_t          target_fps;        /* Gewuenschte Streaming-Framerate (1..60, Default: 25) */
    uint8_t          jpeg_quality;      /* JPEG Streaming Qualitaet 20..100 (Default: 100) */
    uint8_t          video_stream_mode; /* STREAM_VIDEO_AUTO (0), STREAM_VIDEO_DIRTYRECT (1), STREAM_VIDEO_H264 (2) */
    uint16_t         video_bitrate_k;   /* H.264 Video-Bitrate in kbps (1000..20000, Default: 8000) */
    BOOL             dynamic_video_quality; /* TRUE = Dynamische Video-Qualitaet bei Video (Default: TRUE) */
    BOOL             save_server_on_exit;   /* TRUE = Aktuellen Server beim Beenden merken (Default: TRUE) */
    BOOL             server_headed;         /* TRUE = Headed-Browser (X11/Xvfb) auf dem Server (Default: FALSE) */
    uint8_t          spoof_profile;         /* VB_SPOOF_DEFAULT (0), WINDOWS (1), MACOS (2), LINUX (3), ANDROID (4) */
    uint8_t          browser_core;          /* VB_CORE_AUTO (0), RUSTWRIGHT (1), PATCHRIGHT (2), PLAYWRIGHT (3) */
    char             download_dir[256];     /* Standard Download-Ordner (Default: "RAM:") */
    BOOL             always_ask_download;  /* TRUE = Immer nach Zielordner fragen (ASL-Requester) */
    BOOL             auto_close_download;  /* TRUE = Download-Fenster nach Abschluss automatisch schliessen */
    char             external_player_cmd[256]; /* Externer Video-Player (Default: "APPDIR:V-MPlayer \"%s\"") */
    BOOL             auto_ext_youtube;     /* TRUE = Angeklickte YouTube-Videos im externen Player starten */
    BOOL             has_dl_win_pos;       /* TRUE = Gespeicherte Download-Fensterposition vorhanden */
    int16_t          dl_win_x;             /* LeftEdge des Download-Fensters */
    int16_t          dl_win_y;             /* TopEdge des Download-Fensters */
    uint16_t         dl_win_w;             /* Breite des Download-Fensters */
    uint16_t         dl_win_h;             /* Hoehe des Download-Fensters */

    /* Open Tabs Persistence */
    uint16_t         saved_num_tabs;
    uint16_t         saved_active_tab;
    char             saved_tab_urls[VB_MAX_TABS][VB_MAX_URL_LEN];
    char             saved_tab_titles[VB_MAX_TABS][64];
} VortexPrefs;

struct VortexApp;

void prefs_init(struct VortexApp *app);
BOOL prefs_load(struct VortexApp *app);
void prefs_load_tooltypes(struct VortexApp *app, int argc, char **argv);
BOOL prefs_save(struct VortexApp *app, BOOL permanent);
BOOL prefs_save_keep_window_box(struct VortexApp *app, BOOL permanent);
void prefs_capture_window_box(struct VortexApp *app);
void prefs_capture_dl_window_box(struct VortexApp *app);
BOOL prefs_is_startpage_url(const char *url);
void prefs_capture_tabs(struct VortexApp *app);
void prefs_apply(struct VortexApp *app);
void prefs_resize_window_to_resolution(struct VortexApp *app, uint16_t req_w, uint16_t req_h);

BOOL prefs_quicklink_add(struct VortexApp *app, const char *label, const char *url, const char *icon);
BOOL prefs_quicklink_remove(struct VortexApp *app, int index);
void prefs_set_resolution(struct VortexApp *app, uint16_t preset_idx, uint16_t custom_w, uint16_t custom_h);
const char *prefs_get_spoof_id(uint8_t spoof_idx);
const char *prefs_get_core_id(uint8_t core_idx);

#endif /* VORTEXREMOTEBROWSER_PREFS_H */
