#ifndef VORTEXREMOTEBROWSER_GUI_H
#define VORTEXREMOTEBROWSER_GUI_H

#include "app.h"

#ifndef VORTEXREMOTEBROWSER_RPI_HOST
#define VORTEXREMOTEBROWSER_RPI_HOST       "127.0.0.1"
#define VORTEXREMOTEBROWSER_RPI_PORT       7788
#define VORTEXREMOTEBROWSER_HOSTPC_HOST    "127.0.0.1"
#define VORTEXREMOTEBROWSER_HOSTPC_PORT    9757
#endif

/* Reaction Gadget IDs */
enum {
    GID_BACK = 1,
    GID_FORWARD,
    GID_RELOAD,
    GID_STOP,
    GID_HOME,
    GID_SCROLL_UP,
    GID_SCROLL_DOWN,
    GID_HOST,
    GID_CONNECT,
    GID_URL,
    GID_CLEAR_URL,
    GID_GO,
    GID_SEARCH_CHOOSER,
    GID_SEARCH,
    GID_SEARCH_GO,
    GID_ADD_FAV,
    GID_FAV_CHOOSER,
    GID_MENU,
    GID_SERVER_CHOOSER,
    GID_SPACE,
    GID_STATUS,
    GID_GAUGE,
    GID_QUICK_ADD,
    GID_QUICK_REMOVE,
    GID_CLICKTAB = 40,
    GID_TAB_NEW,
    GID_TAB_CLOSE,
    GID_DOWNLOADS,
    GID_URL_FAVICON = 45,
    GID_QUICK_BASE = 500,     /* 500 .. 500 + VB_MAX_QUICKLINKS - 1 */
    GID_QUICK_DEL_BASE = 600  /* 600 .. 600 + VB_MAX_QUICKLINKS - 1 */
};

/* Amiga Standard Pull-Down Menu Action IDs */
enum {
    MID_PROJ_NEW = 100,
    MID_PROJ_OPEN,
    MID_PROJ_CONNECT,
    MID_PROJ_CONNECT_RPI4,
    MID_PROJ_CONNECT_HOSTPC,
    MID_PROJ_DISCONNECT,
    MID_PROJ_ABOUT,
    MID_PROJ_PASSWORDS,
    MID_PROJ_DOWNLOADS,
    MID_STREAM_VIDEO_AUTO,
    MID_STREAM_VIDEO_LZ4,
    MID_STREAM_VIDEO_H264,
    MID_TAB_NEW,
    MID_TAB_CLOSE,
    MID_PROJ_QUIT,

    MID_EDIT_CUT,
    MID_EDIT_COPY,
    MID_EDIT_PASTE,
    MID_EDIT_FIND,

    MID_NAV_BACK,
    MID_NAV_FORWARD,
    MID_NAV_RELOAD,
    MID_NAV_STOP,
    MID_NAV_HOME,
    MID_FONT_LARGER,
    MID_FONT_SMALLER,
    MID_FONT_RESET,

    MID_FAV_ADD,
    MID_QUICK_ADD_CURRENT,
    MID_FAV_AMIGANEWS,
    MID_FAV_OS4DEPOT,
    MID_FAV_AMIGANS,
    MID_FAV_AMINET,
    MID_FAV_YOUTUBE,
    MID_FAV_WIKIPEDIA,

    MID_SET_SERVER_RPI4,
    MID_SET_SERVER_HOSTPC,
    MID_SET_SERVER_CUSTOM,
    MID_SET_SAVE,
    MID_SETTINGS,
    MID_TOGGLE_SCREEN,

    MID_RES_1024_768,
    MID_RES_1280_720,
    MID_RES_1920_1080,
    MID_RES_800_600,
    MID_RES_1280_1024,
    MID_RES_AUTO,

    MID_STREAM_RES_NATIVE,
    MID_STREAM_RES_720P,
    MID_STREAM_RES_540P,
    MID_STREAM_RES_1080P,
    MID_FPS_15,
    MID_FPS_25,
    MID_FPS_30,
    MID_FPS_50,
    MID_FPS_60,
    MID_TOGGLE_STATUSBAR,
    MID_TOGGLE_DARK_THEME,
    MID_WINDOW_SNAPSHOT,
    MID_WINDOW_UNSNAPSHOT,

    MID_SPOOF_DEFAULT,
    MID_SPOOF_WINDOWS,
    MID_SPOOF_MACOS,
    MID_SPOOF_LINUX,
    MID_SPOOF_ANDROID
};

BOOL gui_init(VortexApp *app);
void gui_cleanup(VortexApp *app);
void gui_rebuild_window(VortexApp *app);
void gui_reopen_screen(VortexApp *app);
void prompt_server_address(VortexApp *app);
void prompt_add_quicklink(VortexApp *app);
void gui_handle_events(VortexApp *app);
void gui_poll_mouse(VortexApp *app);
uint32 gui_get_signal_mask(VortexApp *app);
void gui_update_url_bar(VortexApp *app, const char *url);
void gui_tab_add(VortexApp *app, const char *title, const char *url, BOOL switch_to);
void gui_tab_add_remote(VortexApp *app, const char *title, const char *url, uint16 idx, BOOL switch_to);
void gui_tab_switch(VortexApp *app, uint16 idx);
void gui_tab_switch_remote(VortexApp *app, uint16 idx);
void gui_tab_close(VortexApp *app, uint16 idx);
void gui_tab_close_remote(VortexApp *app, uint16 idx, uint16 new_active_idx);
void gui_tab_set_title(VortexApp *app, uint16 idx, const char *title);
void gui_tabs_rebuild(VortexApp *app);
void gui_set_rmb_trap(VortexApp *app, BOOL trap);
void gui_iconify(VortexApp *app);
void gui_uniconify(VortexApp *app);
void gui_sync_spoof_menu_checks(uint8_t active_spoof, struct Window *win);
void gui_to_front(VortexApp *app);
void gui_try_close_pending_screen(VortexApp *app);
void gui_launch_external_player(VortexApp *app, const char *video_url);

#endif /* VORTEXREMOTEBROWSER_GUI_H */

