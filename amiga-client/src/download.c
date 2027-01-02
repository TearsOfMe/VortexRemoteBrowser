#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <proto/exec.h>
#include <proto/dos.h>
#include <proto/asl.h>
#include <proto/intuition.h>
#include <proto/listbrowser.h>
#include <libraries/asl.h>

#include "download.h"
#include "locale_strings.h"
#include "gui_download.h"
#include "net.h"

extern struct ListBrowserIFace *IListBrowser;

#define DL_HISTORY_DIR  "ENVARC:VortexRemoteBrowser"
#define DL_HISTORY_FILE DL_HISTORY_DIR "/downloads.history"

DownloadView download_view_of(const DownloadEntry *e)
{
    if (e->status == DL_STATUS_DOWNLOADING) return DL_VIEW_ACTIVE;
    return (e->status == DL_STATUS_COMPLETED) ? DL_VIEW_COMPLETED : DL_VIEW_CANCELLED;
}

/* One line per ended download: status|finished|received|total|speed|filename|path */
static void history_save(const VortexApp *app)
{
    if (app->autotest) return;

    BPTR lock = IDOS->Lock(DL_HISTORY_DIR, SHARED_LOCK);
    if (!lock) lock = IDOS->CreateDir(DL_HISTORY_DIR);
    if (lock) IDOS->UnLock(lock);

    FILE *fp = fopen(DL_HISTORY_FILE, "w");
    if (!fp) return;
    fprintf(fp, "# VortexRemoteBrowser download history\n");
    for (int i = 0; i < app->download_mgr.count; i++) {
        const DownloadEntry *e = &app->download_mgr.entries[i];
        if (e->status == DL_STATUS_DOWNLOADING) continue;
        fprintf(fp, "%d|%lu|%llu|%llu|%lu|%s|%s\n", (int)e->status, (unsigned long)e->finish_seconds,
                (unsigned long long)e->received_size, (unsigned long long)e->total_size,
                (unsigned long)e->speed_bps, e->filename, e->dest_path);
    }
    fclose(fp);
}

static void history_load(VortexApp *app)
{
    FILE *fp = fopen(DL_HISTORY_FILE, "r");
    if (!fp) return;

    char line[1024];
    while (fgets(line, sizeof(line), fp) && app->download_mgr.count < VB_MAX_DOWNLOADS) {
        line[strcspn(line, "\r\n")] = '\0';
        if (line[0] == '#') continue;

        char *field[7];
        int   n = 0;
        field[n++] = line;
        for (char *p = line; *p && n < 7; p++) {
            if (*p == '|') {
                *p = '\0';
                field[n++] = p + 1;
            }
        }
        if (n < 7 || field[5][0] == '\0') continue;

        int status = atoi(field[0]);
        if (status != DL_STATUS_COMPLETED && status != DL_STATUS_CANCELLED && status != DL_STATUS_ERROR) continue;

        DownloadEntry *e = &app->download_mgr.entries[app->download_mgr.count++];
        memset(e, 0, sizeof(DownloadEntry));
        e->status         = (DownloadStatus)status;
        e->finish_seconds = (uint32_t)strtoul(field[1], NULL, 10);
        e->received_size  = (uint64_t)strtoull(field[2], NULL, 10);
        e->total_size     = (uint64_t)strtoull(field[3], NULL, 10);
        e->speed_bps      = (uint32_t)strtoul(field[4], NULL, 10);
        snprintf(e->filename, sizeof(e->filename), "%s", field[5]);
        snprintf(e->dest_path, sizeof(e->dest_path), "%s", field[6]);
    }
    fclose(fp);
}

static BOOL any_running(const VortexApp *app)
{
    for (int i = 0; i < app->download_mgr.count; i++) {
        if (app->download_mgr.entries[i].status == DL_STATUS_DOWNLOADING) return TRUE;
    }
    return FALSE;
}

/* Ends a download: closes the file, moves the entry to the matching view and saves the history. */
static void finish_entry(VortexApp *app, DownloadEntry *e, DownloadStatus status)
{
    if (e->file_handle) {
        IDOS->Close(e->file_handle);
        e->file_handle = ZERO;
    }
    e->status         = status;
    e->finish_seconds = (uint32_t)time(NULL);
    e->lb_dirty       = TRUE;

    if (app->download.download_id == e->id) {
        app->download.active      = FALSE;
        app->download.file_handle = ZERO;
    }
    /* Keep showing the remaining running downloads, otherwise show where this one went */
    if (!any_running(app)) app->dl_view = (int)download_view_of(e);
    history_save(app);
}

void download_init(VortexApp *app)
{
    if (!app) return;
    memset(&app->download, 0, sizeof(DownloadState));
    memset(&app->download_mgr, 0, sizeof(DownloadManager));
    IExec->NewList(&app->dl_node_list);
    IExec->NewList(&app->dl_hidden_list);
    app->dl_col_info      = NULL;
    app->dl_col_info_hist = NULL;
    app->dl_view          = DL_VIEW_ACTIVE;
    app->dl_shown_view    = -1;
    history_load(app);
}

void download_cleanup(VortexApp *app)
{
    if (!app) return;

    gui_close_download_manager(app);

    download_abort_all(app);

    if (IListBrowser) {
        IListBrowser->FreeListBrowserList(&app->dl_node_list);
        IListBrowser->FreeListBrowserList(&app->dl_hidden_list);
        if (app->dl_col_info) {
            IListBrowser->FreeLBColumnInfo(app->dl_col_info);
            app->dl_col_info = NULL;
        }
        if (app->dl_col_info_hist) {
            IListBrowser->FreeLBColumnInfo(app->dl_col_info_hist);
            app->dl_col_info_hist = NULL;
        }
    }
    app->download_mgr.count = 0;
}

/* The connection is gone: running downloads can not continue. */
void download_abort_all(VortexApp *app)
{
    if (!app) return;

    BOOL changed = FALSE;
    for (int i = 0; i < app->download_mgr.count; i++) {
        DownloadEntry *e = &app->download_mgr.entries[i];
        if (e->status == DL_STATUS_DOWNLOADING) {
            finish_entry(app, e, DL_STATUS_ERROR);
            changed = TRUE;
        }
    }
    if (changed) gui_download_manager_update(app);
}

/* Finds a RUNNING download. The server counts its ids from 1 again on every connection, so an
 * ended entry with the same id must never receive the data of a new download. */
DownloadEntry *download_find_by_id(VortexApp *app, uint32_t id)
{
    if (!app) return NULL;
    for (int i = 0; i < app->download_mgr.count; i++) {
        if (app->download_mgr.entries[i].id == id &&
            app->download_mgr.entries[i].status == DL_STATUS_DOWNLOADING) {
            return &app->download_mgr.entries[i];
        }
    }
    return NULL;
}

static void sanitize_filename(const char *in, char *out, size_t max_len)
{
    size_t j = 0;
    for (size_t i = 0; in[i] != '\0' && j + 1 < max_len; i++) {
        unsigned char c = (unsigned char)in[i];

        /* Convert UTF-8 multi-byte characters to clean ASCII representations */
        if (c == 0xC3 && in[i + 1] != '\0') {
            unsigned char c2 = (unsigned char)in[++i];
            if (c2 == 0x84) { /* Ä */
                if (j + 2 < max_len) { out[j++] = 'A'; out[j++] = 'e'; }
                continue;
            } else if (c2 == 0x96) { /* Ö */
                if (j + 2 < max_len) { out[j++] = 'O'; out[j++] = 'e'; }
                continue;
            } else if (c2 == 0x9C) { /* Ü */
                if (j + 2 < max_len) { out[j++] = 'U'; out[j++] = 'e'; }
                continue;
            } else if (c2 == 0xA4) { /* ä */
                if (j + 2 < max_len) { out[j++] = 'a'; out[j++] = 'e'; }
                continue;
            } else if (c2 == 0xB6) { /* ö */
                if (j + 2 < max_len) { out[j++] = 'o'; out[j++] = 'e'; }
                continue;
            } else if (c2 == 0xBC) { /* ü */
                if (j + 2 < max_len) { out[j++] = 'u'; out[j++] = 'e'; }
                continue;
            } else if (c2 == 0x9F) { /* ß */
                if (j + 2 < max_len) { out[j++] = 's'; out[j++] = 's'; }
                continue;
            } else if (c2 >= 0x80 && c2 <= 0xBF) {
                /* Other accented Latin-1 letters: map to basic letter or replace */
                c = (unsigned char)(c2 + 0x40);
                if (c >= 192 && c <= 197) c = 'A';
                else if (c == 199) c = 'C';
                else if (c >= 200 && c <= 203) c = 'E';
                else if (c >= 204 && c <= 207) c = 'I';
                else if (c >= 210 && c <= 214) c = 'O';
                else if (c >= 217 && c <= 220) c = 'U';
                else if (c >= 224 && c <= 229) c = 'a';
                else if (c == 231) c = 'c';
                else if (c >= 232 && c <= 235) c = 'e';
                else if (c >= 236 && c <= 239) c = 'i';
                else if (c >= 242 && c <= 246) c = 'o';
                else if (c >= 249 && c <= 252) c = 'u';
                else c = '_';
            }
        } else if (c == 0xC2 && in[i + 1] != '\0') {
            i++; /* Skip U+0080..U+00BF punctuation/symbols */
            c = '_';
        }

        if (c == '/' || c == '\\' || c == ':' || c == '*' || c == '?' || c == '"' || c == '<' || c == '>' || c == '|' || c < 32 || c > 126) {
            c = '_';
        }
        out[j++] = (char)c;
    }
    out[j] = '\0';
    if (j == 0) {
        snprintf(out, max_len, "download.bin");
    }
}

void download_handle_start(VortexApp *app, const MsgDownloadStart *msg)
{
    if (!app || !msg) return;

    uint32_t dl_id    = VB_BE32(msg->download_id);
    uint64_t dl_total = VB_BE64(msg->total_size);

    char raw_name[256];
    memcpy(raw_name, msg->suggested_filename, 255);
    raw_name[255] = '\0';

    char safe_name[256];
    sanitize_filename(raw_name, safe_name, sizeof(safe_name));

    DBG_LOG("[Download] Incoming download id=%u: '%s' (%llu bytes)\n",
           (unsigned)dl_id, safe_name, (unsigned long long)dl_total);

    char chosen_path[512];
    chosen_path[0] = '\0';
    BOOL accepted = FALSE;

    if (app->autotest) {
        const char *base_dir = (app->autotest_dl_dir[0] != '\0') ? app->autotest_dl_dir : "RAM:";
        snprintf(chosen_path, sizeof(chosen_path), "%s", base_dir);
        IDOS->AddPart(chosen_path, safe_name, sizeof(chosen_path));
        accepted = TRUE;
    } else if (!app->prefs.always_ask_download && app->prefs.download_dir[0] != '\0') {
        /* Direct download to configured directory without requester */
        snprintf(chosen_path, sizeof(chosen_path), "%s", app->prefs.download_dir);
        IDOS->AddPart(chosen_path, safe_name, sizeof(chosen_path));
        accepted = TRUE;
    } else {
        const char *init_drawer = (app->prefs.download_dir[0] != '\0') ? app->prefs.download_dir : "RAM:";
        struct FileRequester *freq = (struct FileRequester *)IAsl->AllocAslRequestTags(
            ASL_FileRequest,
            ASLFR_Window,        app->win,
            ASLFR_SleepWindow,   TRUE,
            ASLFR_TitleText,     (Tag)GetVString(MSG_DL_SAVE_TITLE),
            ASLFR_PositiveText,  (Tag)GetVString(MSG_DL_SAVE_POS),
            ASLFR_NegativeText,  (Tag)GetVString(MSG_GEN_CANCEL),
            ASLFR_DoSaveMode,    TRUE,
            ASLFR_RejectIcons,   TRUE,
            ASLFR_InitialDrawer, (Tag)init_drawer,
            ASLFR_InitialFile,   (Tag)safe_name,
            TAG_DONE);

        if (freq) {
            /* Server already waits for MSG_DOWNLOAD_RESPONSE, but audio may still be streaming */
            net_pause_stream(app);
            if (IAsl->AslRequest(freq, NULL)) {
                if (freq->fr_File && freq->fr_File[0] != '\0') {
                    snprintf(chosen_path, sizeof(chosen_path), "%s", freq->fr_Drawer ? freq->fr_Drawer : "");
                    IDOS->AddPart(chosen_path, freq->fr_File, sizeof(chosen_path));
                    accepted = TRUE;
                }
            }
            IAsl->FreeAslRequest(freq);
            net_resume_stream(app);
        }
    }

    /* Add entry to DownloadManager */
    int idx = app->download_mgr.count;
    if (idx >= VB_MAX_DOWNLOADS) {
        /* Drop oldest completed/cancelled entry if full */
        int drop_idx = -1;
        for (int i = 0; i < app->download_mgr.count; i++) {
            if (app->download_mgr.entries[i].status != DL_STATUS_DOWNLOADING) {
                drop_idx = i;
                break;
            }
        }
        if (drop_idx >= 0) {
            download_remove_entry(app, drop_idx);
            idx = app->download_mgr.count;
        } else {
            /* All slots hold running downloads: overwriting one would leak its file handle and
             * leave a dangling ListBrowser node, so reject the new download instead. */
            DBG_LOG("[Download] Download list full, rejecting id=%u\n", (unsigned)dl_id);
            net_send_download_response(app, dl_id, 0);
            return;
        }
    }

    DownloadEntry *e = &app->download_mgr.entries[idx];
    memset(e, 0, sizeof(DownloadEntry));
    e->id             = dl_id;
    e->total_size     = dl_total;
    e->start_seconds  = (uint32_t)time(NULL);
    e->last_calc_secs = e->start_seconds;
    e->lb_dirty       = TRUE;
    snprintf(e->filename, sizeof(e->filename), "%s", safe_name);
    snprintf(e->dest_path, sizeof(e->dest_path), "%s", chosen_path);
    snprintf(e->eta_str, sizeof(e->eta_str), "--:--");
    app->download_mgr.count++;

    if (!accepted || chosen_path[0] == '\0') {
        DBG_LOG("[Download] Download id=%u cancelled by user.\n", (unsigned)dl_id);
        finish_entry(app, e, DL_STATUS_CANCELLED);
        net_send_download_response(app, dl_id, 0);
    } else {
        BPTR fh = IDOS->Open(chosen_path, MODE_NEWFILE);
        if (!fh) {
            DBG_LOG("[Download] ERROR: Could not open '%s' for writing!\n", chosen_path);
            finish_entry(app, e, DL_STATUS_ERROR);
            net_send_download_response(app, dl_id, 0);
        } else {
            e->file_handle    = fh;
            e->status         = DL_STATUS_DOWNLOADING;
            app->dl_view      = DL_VIEW_ACTIVE;
            app->dl_select_id = dl_id;

            /* Update legacy app->download state */
            app->download.active        = TRUE;
            app->download.download_id   = dl_id;
            app->download.total_size    = dl_total;
            app->download.received_size = 0;
            app->download.file_handle   = fh;
            snprintf(app->download.filename, sizeof(app->download.filename), "%s", safe_name);
            snprintf(app->download.dest_path, sizeof(app->download.dest_path), "%s", chosen_path);

            if (!net_send_download_response(app, dl_id, 1)) {
                /* Connection lost while the file requester was open */
                download_abort_all(app);
            }
        }
    }

    /* Open Download Manager so user has full visibility and control */
    gui_open_download_manager(app);
}

void download_handle_chunk(VortexApp *app, const MsgDownloadChunk *hdr, const uint8_t *data)
{
    if (!app || !hdr || !data) return;

    uint32_t id  = VB_BE32(hdr->download_id);
    uint32_t len = VB_BE32(hdr->chunk_len);

    DownloadEntry *e = download_find_by_id(app, id);
    if (!e || e->status != DL_STATUS_DOWNLOADING || !e->file_handle) {
        return;
    }

    int32 written = IDOS->Write(e->file_handle, (APTR)data, (int32)len);
    if (written > 0) {
        e->received_size += (uint64_t)written;
    }
    if (written != (int32)len) {
        /* Disk full / write-protected: stop instead of silently producing a truncated file */
        DBG_LOG("[Download] Write error on '%s' (%ld of %lu bytes)\n", e->dest_path, (long)written, (unsigned long)len);
        finish_entry(app, e, DL_STATUS_ERROR);
        net_send_download_response(app, id, 0); /* server treats accepted=0 mid-transfer as cancel */
        gui_download_manager_update(app);
        return;
    }

    uint32_t now = (uint32_t)time(NULL);
    uint32_t elapsed = (now >= e->start_seconds) ? (now - e->start_seconds) : 0;
    if (elapsed > 0) {
        e->speed_bps = (uint32_t)(e->received_size / (uint64_t)elapsed);
    }

    int pct = 0;
    if (e->total_size > 0) {
        pct = (int)((e->received_size * 100ULL) / e->total_size);
        if (pct > 100) pct = 100;
    }

    if (e->total_size > e->received_size && e->speed_bps > 0) {
        uint64_t rem_bytes = e->total_size - e->received_size;
        uint32_t eta_secs  = (uint32_t)(rem_bytes / (uint64_t)e->speed_bps);
        if (eta_secs >= 3600) {
            snprintf(e->eta_str, sizeof(e->eta_str), "%02u:%02u:%02u",
                     eta_secs / 3600, (eta_secs % 3600) / 60, eta_secs % 60);
        } else {
            snprintf(e->eta_str, sizeof(e->eta_str), "%02u:%02u",
                     eta_secs / 60, eta_secs % 60);
        }
    } else {
        snprintf(e->eta_str, sizeof(e->eta_str), "--:--");
    }

    if (app->download.download_id == id) {
        app->download.received_size = e->received_size;
    }

    /* Rate-limit listbrowser GUI updates to at most once per second while receiving chunks */
    if (now != e->last_calc_secs) {
        e->last_calc_secs = now;
        gui_download_manager_update(app);
    }
}

void download_handle_complete(VortexApp *app, const MsgDownloadComplete *msg)
{
    if (!app || !msg) return;

    uint32_t id = VB_BE32(msg->download_id);
    DownloadEntry *e = download_find_by_id(app, id);
    if (!e) return;

    /* Connection or server ended the transfer early: do not report a truncated file as done */
    BOOL truncated = (e->total_size > 0 && e->received_size < e->total_size);
    finish_entry(app, e, truncated ? DL_STATUS_ERROR : DL_STATUS_COMPLETED);

    if (e->dest_path[0]) {
        char comment[160];
        snprintf(comment, sizeof(comment), "Downloaded via VortexRemoteBrowser from %.100s", app->current_url);
        IDOS->SetComment(e->dest_path, comment);
    }

    DBG_LOG("[Download] Completed id=%u -> '%s' (%llu bytes)\n",
           (unsigned)id, e->dest_path, (unsigned long long)e->received_size);

    gui_download_manager_update(app);

    if (app->prefs.auto_close_download && app->dl_win_obj) {
        if (!any_running(app)) {
            gui_close_download_manager(app);
        }
    }
}

void download_cancel(VortexApp *app, uint32_t download_id)
{
    if (!app) return;

    DownloadEntry *e = download_find_by_id(app, download_id);
    if (!e) return;

    finish_entry(app, e, DL_STATUS_CANCELLED);
    net_send_download_response(app, download_id, 0);
    gui_download_manager_update(app);
}

void download_remove_entry(VortexApp *app, int index)
{
    if (!app || index < 0 || index >= app->download_mgr.count) return;

    if (app->download_mgr.entries[index].status == DL_STATUS_DOWNLOADING) {
        download_cancel(app, app->download_mgr.entries[index].id);
    }

    gui_download_manager_free_node(app, &app->download_mgr.entries[index]);
    for (int i = index; i < app->download_mgr.count - 1; i++) {
        app->download_mgr.entries[i] = app->download_mgr.entries[i + 1];
    }
    app->download_mgr.count--;

    history_save(app);
    gui_download_manager_update(app);
}

/* Empties the list of ended downloads that the given view shows. The files stay on disk. */
void download_clear_view(VortexApp *app, DownloadView view)
{
    if (!app || view == DL_VIEW_ACTIVE) return;

    int write_idx = 0;
    for (int i = 0; i < app->download_mgr.count; i++) {
        DownloadEntry *e = &app->download_mgr.entries[i];
        if (download_view_of(e) == view) {
            gui_download_manager_free_node(app, e);
        } else {
            if (write_idx != i) app->download_mgr.entries[write_idx] = *e;
            write_idx++;
        }
    }
    app->download_mgr.count = write_idx;

    history_save(app);
    gui_download_manager_update(app);
}
