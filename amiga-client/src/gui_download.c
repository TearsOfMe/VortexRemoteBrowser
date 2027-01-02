#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <proto/intuition.h>
#include <proto/exec.h>
#include <proto/dos.h>
#include <proto/listbrowser.h>
#include <gadgets/listbrowser.h>
#include <gadgets/layout.h>
#include <gadgets/button.h>
#include <gadgets/checkbox.h>
#include <gadgets/clicktab.h>
#include <classes/window.h>

#include "app.h"
#include "download.h"
#include "gui_download.h"
#include "locale_strings.h"

extern struct ListBrowserIFace *IListBrowser;

enum {
    GID_DL_LIST = 300,
    GID_DL_STATUS_TXT,
    GID_DL_BTN_OPEN_FILE,
    GID_DL_BTN_OPEN_DIR,
    GID_DL_BTN_CANCEL,
    GID_DL_BTN_REMOVE,
    GID_DL_BTN_CLEAR,
    GID_DL_BTN_CLOSE,
    GID_DL_CHK_AUTOCLOSE,
    GID_DL_TABS
};

#define DL_COLUMNS 7

static const char *s_view_labels[DL_VIEW_COUNT + 1];

static void format_size(uint64_t bytes, char *out, size_t out_len)
{
    if (bytes >= (1048576ULL * 1024ULL)) {
        snprintf(out, out_len, "%.2f GB", (double)bytes / (1048576.0 * 1024.0));
    } else if (bytes >= 1048576ULL) {
        snprintf(out, out_len, "%.1f MB", (double)bytes / 1048576.0);
    } else if (bytes >= 1024ULL) {
        snprintf(out, out_len, "%.1f KB", (double)bytes / 1024.0);
    } else {
        snprintf(out, out_len, "%llu B", (unsigned long long)bytes);
    }
}

static void format_speed(uint32_t bps, char *out, size_t out_len)
{
    if (bps >= 1048576) {
        snprintf(out, out_len, "%.1f MB/s", (double)bps / 1048576.0);
    } else if (bps >= 1024) {
        snprintf(out, out_len, "%.1f KB/s", (double)bps / 1024.0);
    } else {
        snprintf(out, out_len, "%u B/s", (unsigned)bps);
    }
}

static void open_file(const char *path)
{
    if (!path || path[0] == '\0') return;
    char cmd[600];
    snprintf(cmd, sizeof(cmd), "WBRun \"%s\"", path);
    DBG_LOG("[Download] Executing file: %s\n", cmd);
    IDOS->SystemTags(cmd, SYS_Asynch, TRUE, TAG_DONE);
}

static void open_drawer(const char *path)
{
    if (!path || path[0] == '\0') return;
    char drawer[512];
    snprintf(drawer, sizeof(drawer), "%s", path);

    CONST_STRPTR fp = IDOS->FilePart(drawer);
    if (fp && fp > drawer) {
        drawer[fp - drawer] = '\0';
    } else {
        char *colon = strchr(drawer, ':');
        if (colon) *(colon + 1) = '\0';
    }

    char cmd[600];
    snprintf(cmd, sizeof(cmd), "WBRun \"%s\"", drawer[0] ? drawer : "RAM:");
    DBG_LOG("[Download] Opening drawer: %s\n", cmd);
    IDOS->SystemTags(cmd, SYS_Asynch, TRUE, TAG_DONE);
}

/* Entries move inside their array when others are removed, so look them up by node. */
static DownloadEntry *selected_entry(VortexApp *app)
{
    if (!app || !app->dl_gad_listbrowser) return NULL;

    struct Node *sel_node = NULL;
    IIntuition->GetAttr(LISTBROWSER_SelectedNode, app->dl_gad_listbrowser, (uint32 *)&sel_node);
    if (!sel_node) return NULL;
    for (int i = 0; i < app->download_mgr.count; i++) {
        DownloadEntry *e = &app->download_mgr.entries[i];
        if (e->lb_node == sel_node && e->lb_visible) return e;
    }
    return NULL;
}

static void update_button_states(VortexApp *app)
{
    if (!app || !app->dl_win || !app->dl_gad_listbrowser || !IListBrowser) return;

    DownloadEntry *e = selected_entry(app);

    BOOL can_open_file = (e != NULL && e->status == DL_STATUS_COMPLETED && e->dest_path[0] != '\0');
    BOOL can_open_dir  = (e != NULL && e->dest_path[0] != '\0');
    BOOL can_cancel    = (e != NULL && e->status == DL_STATUS_DOWNLOADING);
    BOOL can_remove    = (e != NULL);

    BOOL can_clear = FALSE;
    for (int i = 0; i < app->download_mgr.count && app->dl_view != DL_VIEW_ACTIVE; i++) {
        if ((int)download_view_of(&app->download_mgr.entries[i]) == app->dl_view) {
            can_clear = TRUE;
            break;
        }
    }

    if (app->dl_gad_btn_open_file) {
        IIntuition->SetGadgetAttrs((struct Gadget *)app->dl_gad_btn_open_file, app->dl_win, NULL,
                                   GA_Disabled, !can_open_file, TAG_DONE);
        IIntuition->RefreshGList((struct Gadget *)app->dl_gad_btn_open_file, app->dl_win, NULL, 1);
    }
    if (app->dl_gad_btn_open_dir) {
        IIntuition->SetGadgetAttrs((struct Gadget *)app->dl_gad_btn_open_dir, app->dl_win, NULL,
                                   GA_Disabled, !can_open_dir, TAG_DONE);
        IIntuition->RefreshGList((struct Gadget *)app->dl_gad_btn_open_dir, app->dl_win, NULL, 1);
    }
    if (app->dl_gad_btn_cancel) {
        IIntuition->SetGadgetAttrs((struct Gadget *)app->dl_gad_btn_cancel, app->dl_win, NULL,
                                   GA_Disabled, !can_cancel, TAG_DONE);
        IIntuition->RefreshGList((struct Gadget *)app->dl_gad_btn_cancel, app->dl_win, NULL, 1);
    }
    if (app->dl_gad_btn_remove) {
        IIntuition->SetGadgetAttrs((struct Gadget *)app->dl_gad_btn_remove, app->dl_win, NULL,
                                   GA_Disabled, !can_remove, TAG_DONE);
        IIntuition->RefreshGList((struct Gadget *)app->dl_gad_btn_remove, app->dl_win, NULL, 1);
    }
    if (app->dl_gad_btn_clear) {
        IIntuition->SetGadgetAttrs((struct Gadget *)app->dl_gad_btn_clear, app->dl_win, NULL,
                                   GA_Disabled, !can_clear, TAG_DONE);
        IIntuition->RefreshGList((struct Gadget *)app->dl_gad_btn_clear, app->dl_win, NULL, 1);
    }
}

/* The gadget must not use the list while nodes change. gui_download_manager_update() attaches it again. */
static void detach_list(VortexApp *app)
{
    if (app->dl_win && app->dl_gad_listbrowser) {
        IIntuition->SetGadgetAttrs((struct Gadget *)app->dl_gad_listbrowser, app->dl_win, NULL,
                                   LISTBROWSER_Labels, (Tag)NULL,
                                   TAG_DONE);
    }
}

void gui_download_manager_free_node(VortexApp *app, DownloadEntry *e)
{
    if (!app || !e || !e->lb_node || !IListBrowser) return;

    detach_list(app);
    IExec->Remove(e->lb_node);
    IListBrowser->FreeListBrowserNode(e->lb_node);
    e->lb_node    = NULL;
    e->lb_visible = FALSE;
}

static void update_node_texts(DownloadEntry *e)
{
    char rec_str[24], tot_str[24], size_str[64], pct_str[16], spd_str[24], time_str[32];
    CONST_STRPTR status_str;

    format_size(e->received_size, rec_str, sizeof(rec_str));
    format_size(e->total_size, tot_str, sizeof(tot_str));
    if (e->speed_bps > 0) {
        format_speed(e->speed_bps, spd_str, sizeof(spd_str));
    } else {
        snprintf(spd_str, sizeof(spd_str), "-");
    }

    int pct = (e->total_size > 0) ? (int)((e->received_size * 100ULL) / e->total_size) : 0;
    if (pct > 100) pct = 100;
    snprintf(pct_str, sizeof(pct_str), "%d%%", pct);

    if (e->status == DL_STATUS_DOWNLOADING) {
        status_str = GetVString(MSG_DL_STATUS_RUNNING);
        if (e->total_size > 0) {
            snprintf(size_str, sizeof(size_str), "%s / %s", rec_str, tot_str);
        } else {
            snprintf(size_str, sizeof(size_str), "%s", rec_str);
            snprintf(pct_str, sizeof(pct_str), "-");
        }
        snprintf(time_str, sizeof(time_str), "%s", e->eta_str);
    } else {
        if (e->status == DL_STATUS_COMPLETED) {
            status_str = GetVString(MSG_DL_STATUS_DONE);
            snprintf(pct_str, sizeof(pct_str), "100%%");
            snprintf(size_str, sizeof(size_str), "%s", rec_str);
        } else {
            status_str = GetVString((e->status == DL_STATUS_CANCELLED) ? MSG_DL_STATUS_CANCELLED : MSG_DL_STATUS_ERROR);
            if (e->total_size > 0) {
                snprintf(size_str, sizeof(size_str), "%s / %s", rec_str, tot_str);
            } else {
                snprintf(size_str, sizeof(size_str), "%s", rec_str);
                snprintf(pct_str, sizeof(pct_str), "-");
            }
        }
        time_t     fin = (time_t)e->finish_seconds;
        struct tm *tm  = e->finish_seconds ? localtime(&fin) : NULL;
        if (!tm || strftime(time_str, sizeof(time_str), "%Y-%m-%d %H:%M", tm) == 0) {
            snprintf(time_str, sizeof(time_str), "-");
        }
    }

    IListBrowser->SetListBrowserNodeAttrs(e->lb_node,
        LBNA_Column, 1,
            LBNCA_CopyText, TRUE,
            LBNCA_Text, (Tag)status_str,
        LBNA_Column, 2,
            LBNCA_CopyText, TRUE,
            LBNCA_Text, (Tag)size_str,
        LBNA_Column, 3,
            LBNCA_CopyText, TRUE,
            LBNCA_Text, (Tag)pct_str,
        LBNA_Column, 4,
            LBNCA_CopyText, TRUE,
            LBNCA_Text, (Tag)spd_str,
        LBNA_Column, 5,
            LBNCA_CopyText, TRUE,
            LBNCA_Text, (Tag)time_str,
        TAG_DONE);
}

static struct Node *alloc_node(const DownloadEntry *e)
{
    return IListBrowser->AllocListBrowserNode(DL_COLUMNS,
        LBNA_Column, 0,
            LBNCA_CopyText, TRUE,
            LBNCA_Text, (Tag)e->filename,
        LBNA_Column, 1,
            LBNCA_CopyText, TRUE,
            LBNCA_Text, (Tag)"-",
        LBNA_Column, 2,
            LBNCA_CopyText, TRUE,
            LBNCA_Text, (Tag)"-",
            LBNCA_HorizJustify, LCJ_RIGHT,
        LBNA_Column, 3,
            LBNCA_CopyText, TRUE,
            LBNCA_Text, (Tag)"-",
            LBNCA_HorizJustify, LCJ_RIGHT,
        LBNA_Column, 4,
            LBNCA_CopyText, TRUE,
            LBNCA_Text, (Tag)"-",
            LBNCA_HorizJustify, LCJ_RIGHT,
        LBNA_Column, 5,
            LBNCA_CopyText, TRUE,
            LBNCA_Text, (Tag)"-",
            LBNCA_HorizJustify, LCJ_CENTER,
        LBNA_Column, 6,
            LBNCA_CopyText, TRUE,
            LBNCA_Text, (Tag)e->dest_path,
        TAG_DONE);
}

void gui_download_manager_update(VortexApp *app)
{
    /* Without an open window nothing is shown; opening it brings all nodes up to date */
    if (!app || !IListBrowser || !app->dl_win || !app->dl_gad_listbrowser) return;

    BOOL           view_changed = (app->dl_shown_view != app->dl_view);
    DownloadEntry *sel          = selected_entry(app);

    detach_list(app);

    int      active_count    = 0;
    int      completed_count = 0;
    int      view_count      = 0;
    uint32_t total_spd       = 0;

    for (int i = 0; i < app->download_mgr.count; i++) {
        DownloadEntry *e = &app->download_mgr.entries[i];

        if (e->status == DL_STATUS_DOWNLOADING) {
            active_count++;
            total_spd += e->speed_bps;
            if (e->id == app->dl_select_id) {
                sel = e;
                app->dl_select_id = 0;
            }
        } else if (e->status == DL_STATUS_COMPLETED) {
            completed_count++;
        }

        BOOL visible = ((int)download_view_of(e) == app->dl_view);
        if (visible) view_count++;

        if (!e->lb_node) {
            e->lb_node = alloc_node(e);
            if (!e->lb_node) continue;
            IExec->AddHead(visible ? &app->dl_node_list : &app->dl_hidden_list, e->lb_node);
            e->lb_visible = visible;
            e->lb_dirty   = TRUE;
        } else if (e->lb_visible != visible) {
            /* Newest entry first; walking the array in order keeps that order */
            IExec->Remove(e->lb_node);
            IExec->AddHead(visible ? &app->dl_node_list : &app->dl_hidden_list, e->lb_node);
            e->lb_visible = visible;
        }

        if (e->lb_dirty || e->status == DL_STATUS_DOWNLOADING) {
            update_node_texts(e);
            e->lb_dirty = FALSE;
        }
    }

    if (sel && !sel->lb_visible) sel = NULL;

    if (view_changed) {
        struct ColumnInfo *ci = (app->dl_view == DL_VIEW_ACTIVE) ? app->dl_col_info : app->dl_col_info_hist;
        if (ci) {
            IIntuition->SetGadgetAttrs((struct Gadget *)app->dl_gad_listbrowser, app->dl_win, NULL,
                                       LISTBROWSER_ColumnInfo, (Tag)ci,
                                       LISTBROWSER_Top, 0,
                                       TAG_DONE);
        }
        if (app->dl_gad_tabs) {
            IIntuition->SetGadgetAttrs((struct Gadget *)app->dl_gad_tabs, app->dl_win, NULL,
                                       CLICKTAB_Current, (uint32)app->dl_view,
                                       TAG_DONE);
            IIntuition->RefreshGList((struct Gadget *)app->dl_gad_tabs, app->dl_win, NULL, 1);
        }
        app->dl_shown_view = app->dl_view;
    }

    IIntuition->SetGadgetAttrs((struct Gadget *)app->dl_gad_listbrowser, app->dl_win, NULL,
                               LISTBROWSER_Labels, (Tag)&app->dl_node_list,
                               sel ? LISTBROWSER_SelectedNode : TAG_IGNORE, (Tag)(sel ? sel->lb_node : NULL),
                               sel ? TAG_IGNORE : LISTBROWSER_Selected, (Tag)-1,
                               TAG_DONE);
    if (view_changed) {
        IIntuition->RefreshGList((struct Gadget *)app->dl_gad_listbrowser, app->dl_win, NULL, 1);
    }

    /* Update status bar summary */
    if (app->dl_win && app->dl_gad_status_txt) {
        char summary[128];
        if (active_count > 0) {
            char spd_buf[32];
            format_speed(total_spd, spd_buf, sizeof(spd_buf));
            snprintf(summary, sizeof(summary), GetVString(MSG_DL_STATUS_ACTIVE),
                     active_count, (active_count > 1 ? "s" : ""), spd_buf, completed_count);
        } else if (app->dl_view != DL_VIEW_ACTIVE) {
            snprintf(summary, sizeof(summary), GetVString(MSG_DL_COUNT), view_count);
        } else {
            snprintf(summary, sizeof(summary), "%s", GetVString(MSG_DL_STATUS_NONE));
        }

        IIntuition->SetGadgetAttrs((struct Gadget *)app->dl_gad_status_txt, app->dl_win, NULL,
                                   GA_Text, (Tag)summary,
                                   TAG_DONE);
        IIntuition->RefreshGList((struct Gadget *)app->dl_gad_status_txt, app->dl_win, NULL, 1);
    }

    /* Update button states based on currently selected item */
    update_button_states(app);
}

/* Ended downloads show the date where running ones show the time left */
static struct ColumnInfo *alloc_columns(BOOL history)
{
    return IListBrowser->AllocLBColumnInfo(DL_COLUMNS,
        LBCIA_Column, 0,
            LBCIA_Title, GetVString(MSG_DL_COL_FILE),
            LBCIA_Weight, history ? 25 : 26,
            LBCIA_DraggableSeparator, TRUE,
        LBCIA_Column, 1,
            LBCIA_Title, GetVString(MSG_DL_COL_STATUS),
            LBCIA_Weight, 12,
            LBCIA_DraggableSeparator, TRUE,
        LBCIA_Column, 2,
            LBCIA_Title, GetVString(MSG_DL_COL_SIZE),
            LBCIA_Weight, history ? 13 : 16,
            LBCIA_DraggableSeparator, TRUE,
            LBCIA_HorizJustify, LCJ_RIGHT,
        LBCIA_Column, 3,
            LBCIA_Title, GetVString(MSG_DL_COL_PERCENT),
            LBCIA_Weight, history ? 7 : 8,
            LBCIA_DraggableSeparator, TRUE,
            LBCIA_HorizJustify, LCJ_RIGHT,
        LBCIA_Column, 4,
            LBCIA_Title, GetVString(MSG_DL_COL_SPEED),
            LBCIA_Weight, history ? 11 : 12,
            LBCIA_DraggableSeparator, TRUE,
            LBCIA_HorizJustify, LCJ_RIGHT,
        LBCIA_Column, 5,
            LBCIA_Title, GetVString(history ? MSG_DL_COL_DATE : MSG_DL_COL_ETA),
            LBCIA_Weight, history ? 17 : 10,
            LBCIA_DraggableSeparator, TRUE,
            LBCIA_HorizJustify, LCJ_CENTER,
        LBCIA_Column, 6,
            LBCIA_Title, GetVString(MSG_DL_COL_TARGET),
            LBCIA_Weight, history ? 15 : 16,
            LBCIA_DraggableSeparator, TRUE,
        TAG_DONE);
}

void gui_open_download_manager(VortexApp *app)
{
    if (!app || !IListBrowser) return;

    if (app->dl_win) {
        IIntuition->WindowToFront(app->dl_win);
        IIntuition->ActivateWindow(app->dl_win);
        gui_download_manager_update(app);
        return;
    }

    struct Screen *target_scr = (app->win && app->win->WScreen) ? app->win->WScreen : app->custom_screen;

    if (!app->dl_col_info)      app->dl_col_info      = alloc_columns(FALSE);
    if (!app->dl_col_info_hist) app->dl_col_info_hist = alloc_columns(TRUE);

    s_view_labels[DL_VIEW_ACTIVE]    = (const char *)GetVString(MSG_DL_TAB_ACTIVE);
    s_view_labels[DL_VIEW_COMPLETED] = (const char *)GetVString(MSG_DL_TAB_COMPLETED);
    s_view_labels[DL_VIEW_CANCELLED] = (const char *)GetVString(MSG_DL_TAB_CANCELLED);
    s_view_labels[DL_VIEW_COUNT]     = NULL;

    app->dl_gad_tabs = IIntuition->NewObject(NULL, "clicktab.gadget",
        GA_ID,                    GID_DL_TABS,
        GA_RelVerify,             TRUE,
        GA_Text,                  (Tag)s_view_labels,
        CLICKTAB_Current,         (uint32)app->dl_view,
        CLICKTAB_PageGroupBorder, FALSE,
        TAG_DONE);

    app->dl_gad_listbrowser = IIntuition->NewObject(NULL, "listbrowser.gadget",
        GA_ID,                       GID_DL_LIST,
        GA_RelVerify,                TRUE,
        LISTBROWSER_ColumnInfo,      (Tag)((app->dl_view == DL_VIEW_ACTIVE) ? app->dl_col_info : app->dl_col_info_hist),
        LISTBROWSER_Labels,          (Tag)&app->dl_node_list,
        LISTBROWSER_ColumnTitles,    TRUE,
        LISTBROWSER_Separators,      TRUE,
        LISTBROWSER_Striping,        LBS_ROWS,
        LISTBROWSER_ShowSelected,    TRUE,
        LISTBROWSER_AutoFit,         FALSE,
        LISTBROWSER_Position,        0,
        TAG_DONE);

    app->dl_gad_status_txt = IIntuition->NewObject(NULL, "button.gadget",
        GA_ID,                GID_DL_STATUS_TXT,
        GA_ReadOnly,          TRUE,
        GA_Text,              (Tag)GetVString(MSG_DL_STATUS_NONE),
        BUTTON_Justification, BCJ_LEFT,
        BUTTON_BevelStyle,    BVS_FIELD,
        TAG_DONE);

    app->dl_gad_btn_open_file = IIntuition->NewObject(NULL, "button.gadget",
        GA_ID,        GID_DL_BTN_OPEN_FILE,
        GA_RelVerify, TRUE,
        GA_Text,      GetVString(MSG_DL_BTN_OPEN_FILE),
        GA_HintInfo,  GetVString(MSG_DL_HINT_OPEN_FILE),
        TAG_DONE);

    app->dl_gad_btn_open_dir = IIntuition->NewObject(NULL, "button.gadget",
        GA_ID,        GID_DL_BTN_OPEN_DIR,
        GA_RelVerify, TRUE,
        GA_Text,      GetVString(MSG_DL_BTN_OPEN_DIR),
        GA_HintInfo,  GetVString(MSG_DL_HINT_OPEN_DIR),
        TAG_DONE);

    app->dl_gad_btn_cancel = IIntuition->NewObject(NULL, "button.gadget",
        GA_ID,        GID_DL_BTN_CANCEL,
        GA_RelVerify, TRUE,
        GA_Text,      GetVString(MSG_DL_BTN_CANCEL),
        GA_HintInfo,  GetVString(MSG_DL_HINT_CANCEL),
        TAG_DONE);

    app->dl_gad_btn_remove = IIntuition->NewObject(NULL, "button.gadget",
        GA_ID,        GID_DL_BTN_REMOVE,
        GA_RelVerify, TRUE,
        GA_Text,      GetVString(MSG_DL_BTN_REMOVE),
        GA_HintInfo,  GetVString(MSG_DL_HINT_REMOVE),
        TAG_DONE);

    app->dl_gad_btn_clear = IIntuition->NewObject(NULL, "button.gadget",
        GA_ID,        GID_DL_BTN_CLEAR,
        GA_RelVerify, TRUE,
        GA_Text,      GetVString(MSG_DL_BTN_CLEANUP),
        GA_HintInfo,  GetVString(MSG_DL_HINT_CLEANUP),
        TAG_DONE);

    app->dl_gad_btn_close = IIntuition->NewObject(NULL, "button.gadget",
        GA_ID,        GID_DL_BTN_CLOSE,
        GA_RelVerify, TRUE,
        GA_Text,      GetVString(MSG_DL_BTN_CLOSE),
        GA_HintInfo,  GetVString(MSG_DL_HINT_CLOSE),
        TAG_DONE);

    app->dl_gad_chk_autoclose = IIntuition->NewObject(NULL, "checkbox.gadget",
        GA_ID,            GID_DL_CHK_AUTOCLOSE,
        GA_RelVerify,     TRUE,
        GA_Text,          (Tag)GetVString(MSG_DL_CHK_AUTOCLOSE),
        CHECKBOX_Checked, app->prefs.auto_close_download,
        TAG_DONE);

    Object *btn_row = IIntuition->NewObject(NULL, "layout.gadget",
        LAYOUT_Orientation,   LAYOUT_ORIENT_HORIZ,
        LAYOUT_SpaceInner,    TRUE,
        LAYOUT_AddChild,      app->dl_gad_btn_open_file,
        CHILD_WeightedWidth,  17,
        LAYOUT_AddChild,      app->dl_gad_btn_open_dir,
        CHILD_WeightedWidth,  17,
        LAYOUT_AddChild,      app->dl_gad_btn_cancel,
        CHILD_WeightedWidth,  16,
        LAYOUT_AddChild,      app->dl_gad_btn_remove,
        CHILD_WeightedWidth,  17,
        LAYOUT_AddChild,      app->dl_gad_btn_clear,
        CHILD_WeightedWidth,  16,
        LAYOUT_AddChild,      app->dl_gad_btn_close,
        CHILD_WeightedWidth,  17,
        TAG_DONE);

    Object *root_layout = IIntuition->NewObject(NULL, "layout.gadget",
        LAYOUT_Orientation,   LAYOUT_ORIENT_VERT,
        LAYOUT_SpaceOuter,    TRUE,
        LAYOUT_SpaceInner,    TRUE,
        LAYOUT_DeferLayout,   TRUE,
        LAYOUT_AddChild,      app->dl_gad_tabs,
        CHILD_WeightedHeight, 0,
        LAYOUT_AddChild,      app->dl_gad_listbrowser,
        CHILD_WeightedHeight, 85,
        LAYOUT_AddChild,      app->dl_gad_status_txt,
        CHILD_WeightedHeight, 0,
        LAYOUT_AddChild,      app->dl_gad_chk_autoclose,
        CHILD_WeightedHeight, 0,
        LAYOUT_AddChild,      btn_row,
        CHILD_WeightedHeight, 0,
        TAG_DONE);

    if (!root_layout) return;

    /* Window dimensions & position: restore from prefs if saved, else default */
    uint16 scr_w = target_scr ? target_scr->Width : 1024;
    uint16 scr_h = target_scr ? target_scr->Height : 768;
    int16  bar_h = target_scr ? (int16)(target_scr->BarHeight + 1) : 24;

    BOOL has_pos = app->prefs.has_dl_win_pos && (app->prefs.dl_win_w >= 200) && (app->prefs.dl_win_h >= 100);
    int16  win_x = has_pos ? app->prefs.dl_win_x : (int16)((scr_w > 700) ? (scr_w - 700) / 2 : 0);
    int16  win_y = has_pos ? app->prefs.dl_win_y : (int16)((scr_h > 320) ? (scr_h - 320) / 2 : bar_h);
    uint16 win_w = has_pos ? app->prefs.dl_win_w : 700;
    uint16 win_h = has_pos ? app->prefs.dl_win_h : 320;

    if (win_w > scr_w) win_w = scr_w;
    if (win_h > scr_h) win_h = scr_h;
    if (win_x < 0) win_x = 0;
    if (win_y < bar_h) win_y = bar_h;
    if ((int)win_x + (int)win_w > (int)scr_w) win_x = (int16)((int)scr_w - (int)win_w);
    if ((int)win_y + (int)win_h > (int)scr_h) win_y = (int16)((int)scr_h - (int)win_h);
    if (win_x < 0) win_x = 0;
    if (win_y < 0) win_y = 0;

    app->dl_win_obj = IIntuition->NewObject(NULL, "window.class",
        WA_Title,             (Tag)GetVString(MSG_DL_WIN_TITLE),
        WA_ScreenTitle,       (Tag)"VortexRemoteBrowser",
        target_scr ? WA_CustomScreen : TAG_IGNORE, (Tag)target_scr,
        WA_CloseGadget,       TRUE,
        WA_DepthGadget,       TRUE,
        WA_DragBar,           TRUE,
        WA_SizeGadget,        TRUE,
        WA_Activate,          TRUE,
        WA_SmartRefresh,      TRUE,
        WA_Left,              (uint32)win_x,
        WA_Top,               (uint32)win_y,
        WA_InnerWidth,        (uint32)win_w,
        WA_InnerHeight,       (uint32)win_h,
        WA_IDCMP,             IDCMP_CLOSEWINDOW | IDCMP_GADGETUP | IDCMP_NEWSIZE | IDCMP_CHANGEWINDOW,
        WINDOW_Layout,        root_layout,
        TAG_DONE);

    if (!app->dl_win_obj) return;

    app->dl_win = (struct Window *)IIntuition->IDoMethod(app->dl_win_obj, WM_OPEN);
    if (!app->dl_win) {
        IIntuition->DisposeObject(app->dl_win_obj);
        app->dl_win_obj = NULL;
        return;
    }

    IIntuition->WindowToFront(app->dl_win);
    IIntuition->ActivateWindow(app->dl_win);

    app->dl_shown_view = app->dl_view;
    gui_download_manager_update(app);
}

void gui_close_download_manager(VortexApp *app)
{
    if (!app || !app->dl_win_obj) return;

    /* Capture window box before closing and save to prefs */
    prefs_capture_dl_window_box(app);
    prefs_save(app, TRUE);

    if (app->dl_win && app->dl_gad_listbrowser) {
        IIntuition->SetGadgetAttrs((struct Gadget *)app->dl_gad_listbrowser, app->dl_win, NULL,
                                   LISTBROWSER_Labels, (Tag)NULL,
                                   TAG_DONE);
    }

    IIntuition->DisposeObject(app->dl_win_obj);
    app->dl_win_obj           = NULL;
    app->dl_win               = NULL;
    app->dl_gad_listbrowser   = NULL;
    app->dl_gad_tabs          = NULL;
    app->dl_shown_view        = -1;
    app->dl_gad_status_txt    = NULL;
    app->dl_gad_btn_open_file = NULL;
    app->dl_gad_btn_open_dir  = NULL;
    app->dl_gad_btn_cancel    = NULL;
    app->dl_gad_btn_remove    = NULL;
    app->dl_gad_btn_clear     = NULL;
    app->dl_gad_btn_close     = NULL;
    app->dl_gad_chk_autoclose = NULL;
}

void gui_handle_download_manager_events(VortexApp *app)
{
    if (!app || !app->dl_win_obj) return;

    uint32 result = WMHI_LASTMSG;
    int16  code   = 0;

    while ((result = IIntuition->IDoMethod(app->dl_win_obj, WM_HANDLEINPUT, &code)) != WMHI_LASTMSG) {
        switch (result & WMHI_CLASSMASK) {
            case WMHI_CLOSEWINDOW:
                gui_close_download_manager(app);
                return;

            case WMHI_NEWSIZE:
            case WMHI_CHANGEWINDOW:
                prefs_capture_dl_window_box(app);
                break;

            case WMHI_GADGETUP: {
                uint32 gid = result & WMHI_GADGETMASK;

                if (gid == GID_DL_LIST) {
                    uint32 rel_event = 0;
                    IIntuition->GetAttr(LISTBROWSER_RelEvent, app->dl_gad_listbrowser, &rel_event);
                    if (rel_event & LBRE_DOUBLECLICK) {
                        DownloadEntry *e = selected_entry(app);
                        if (e && e->status == DL_STATUS_COMPLETED) open_file(e->dest_path);
                    } else {
                        update_button_states(app);
                    }
                } else if (gid == GID_DL_TABS) {
                    uint32 cur = 0;
                    IIntuition->GetAttr(CLICKTAB_Current, app->dl_gad_tabs, &cur);
                    if (cur < DL_VIEW_COUNT) {
                        app->dl_view = (int)cur;
                        gui_download_manager_update(app);
                    }
                } else if (gid == GID_DL_BTN_OPEN_FILE) {
                    DownloadEntry *e = selected_entry(app);
                    if (e && e->status == DL_STATUS_COMPLETED) open_file(e->dest_path);
                } else if (gid == GID_DL_BTN_OPEN_DIR) {
                    DownloadEntry *e = selected_entry(app);
                    if (e) open_drawer(e->dest_path);
                } else if (gid == GID_DL_BTN_CANCEL) {
                    DownloadEntry *e = selected_entry(app);
                    if (e && e->status == DL_STATUS_DOWNLOADING) download_cancel(app, e->id);
                } else if (gid == GID_DL_BTN_REMOVE) {
                    DownloadEntry *e = selected_entry(app);
                    if (e) download_remove_entry(app, (int)(e - app->download_mgr.entries));
                } else if (gid == GID_DL_BTN_CLEAR) {
                    download_clear_view(app, (DownloadView)app->dl_view);
                } else if (gid == GID_DL_CHK_AUTOCLOSE) {
                    uint32 chk = 0;
                    IIntuition->GetAttr(CHECKBOX_Checked, app->dl_gad_chk_autoclose, &chk);
                    app->prefs.auto_close_download = (chk != 0);
                    prefs_save(app, TRUE);
                } else if (gid == GID_DL_BTN_CLOSE) {
                    gui_close_download_manager(app);
                    return;
                }
                break;
            }

            default:
                break;
        }
    }
}
