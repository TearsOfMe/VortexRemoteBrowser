#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <proto/exec.h>
#include <proto/intuition.h>
#include <proto/dos.h>
#include <proto/asl.h>
#include <proto/bsdsocket.h>
#include <libraries/asl.h>
#include <intuition/pointerclass.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <netdb.h>

#include <sys/select.h>
#include <sys/time.h>
#include <sys/ioctl.h>
#include <sys/errno.h>

#include "net.h"
#include "gui.h"
#include "renderer.h"
#include "download.h"
#include "audio.h"
#include "clipboard.h"
#include "passwords.h"
#include "locale_strings.h"

static BOOL send_all(LONG sock, const void *buf, uint32_t len)
{
    const uint8_t *ptr = (const uint8_t *)buf;
    uint32_t remaining = len;

    while (remaining > 0) {
        LONG sent = ISocket->send(sock, (APTR)ptr, (LONG)remaining, 0);
        if (sent < 0) {
            LONG err = ISocket->Errno();
            if (err == 4 /* EINTR */ || err == 35 /* EAGAIN */ || err == 11) {
                continue;
            }
            return FALSE;
        }
        if (sent == 0) {
            return FALSE;
        }
        ptr       += (uint32_t)sent;
        remaining -= (uint32_t)sent;
    }
    return TRUE;
}

#define VB_NET_RX_BUF_SIZE 65536U
static uint8_t  s_rx_buf[VB_NET_RX_BUF_SIZE] __attribute__((aligned(32)));
static uint32_t s_rx_pos = 0;
static uint32_t s_rx_len = 0;

BOOL net_has_buffered_bytes(void)
{
    return (s_rx_pos < s_rx_len) ? TRUE : FALSE;
}

static BOOL recv_exact(LONG sock, void *buf, uint32_t len)
{
    uint8_t *ptr = (uint8_t *)buf;
    uint32_t remaining = len;

    /* 1. Drain any bytes already prefetched in user-space read-ahead buffer */
    if (s_rx_pos < s_rx_len) {
        uint32_t avail = s_rx_len - s_rx_pos;
        uint32_t take  = (remaining < avail) ? remaining : avail;
        memcpy(ptr, s_rx_buf + s_rx_pos, take);
        ptr       += take;
        remaining -= take;
        s_rx_pos  += take;
        if (s_rx_pos >= s_rx_len) {
            s_rx_pos = 0;
            s_rx_len = 0;
        }
    }

    while (remaining > 0) {
        /* Large frame payloads (>= 32 KB): read directly into destination (zero extra copy) */
        if (remaining >= (VB_NET_RX_BUF_SIZE / 2U)) {
            LONG got = ISocket->recv(sock, (APTR)ptr, (LONG)remaining, 0);
            if (got < 0) {
                LONG err = ISocket->Errno();
                if (err == 4 /* EINTR */ || err == 35 /* EAGAIN */ || err == 11) {
                    continue;
                }
                return FALSE;
            }
            if (got == 0) {
                return FALSE;
            }
            ptr       += (uint32_t)got;
            remaining -= (uint32_t)got;
        } else {
            /* Headers, audio chunks, and dirty-rects: pull up to 64 KB in a single Roadshow syscall */
            LONG got = ISocket->recv(sock, (APTR)s_rx_buf, (LONG)VB_NET_RX_BUF_SIZE, 0);
            if (got < 0) {
                LONG err = ISocket->Errno();
                if (err == 4 /* EINTR */ || err == 35 /* EAGAIN */ || err == 11) {
                    continue;
                }
                return FALSE;
            }
            if (got == 0) {
                return FALSE;
            }
            uint32_t got_u = (uint32_t)got;
            uint32_t take  = (remaining < got_u) ? remaining : got_u;
            memcpy(ptr, s_rx_buf, take);
            ptr       += take;
            remaining -= take;
            if (take < got_u) {
                s_rx_pos = take;
                s_rx_len = got_u;
            } else {
                s_rx_pos = 0;
                s_rx_len = 0;
            }
        }
    }
    return TRUE;
}

BOOL net_connect(VortexApp *app, const char *host, uint16_t port)
{
    net_disconnect(app);

    if (!ISocket) {
        app_set_status("Fehler: bsdsocket.library nicht verfuegbar!");
        return FALSE;
    }

    if (host && host[0] != '\0' && host != app->server_host) {
        strncpy(app->server_host, host, sizeof(app->server_host) - 1);
        app->server_host[sizeof(app->server_host) - 1] = '\0';
    }
    if (port > 0) {
        app->server_port = port;
    }

    if (!app->server_host[0]) {
        app_set_status("Nicht verbunden. Bitte Server konfigurieren (Amiga+1).");
        return FALSE;
    }

    app_set_status("Verbinde mit %s:%u ...", app->server_host, (unsigned)app->server_port);

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port   = htons(app->server_port);

    in_addr_t ip = ISocket->inet_addr((STRPTR)app->server_host);
    if (ip == INADDR_NONE) {
        struct hostent *he = ISocket->gethostbyname((STRPTR)app->server_host);
        if (!he || !he->h_addr_list || !he->h_addr_list[0]) {
            app_set_status("Host konnte nicht aufgeloest werden: %s", app->server_host);
            return FALSE;
        }
        memcpy(&addr.sin_addr, he->h_addr_list[0], sizeof(struct in_addr));
    } else {
        addr.sin_addr.s_addr = ip;
    }

    LONG sock = ISocket->socket(AF_INET, SOCK_STREAM, 0);
    if (sock < 0) {
        app_set_status("Socket-Erstellung fehlgeschlagen!");
        return FALSE;
    }

    int flag = 1;
    ISocket->setsockopt(sock, IPPROTO_TCP, TCP_NODELAY, (APTR)&flag, sizeof(flag));

    int rcvbuf = 1024 * 1024;
    ISocket->setsockopt(sock, SOL_SOCKET, SO_RCVBUF, (APTR)&rcvbuf, sizeof(rcvbuf));

    LONG nonblock = 1;
    ISocket->IoctlSocket(sock, FIONBIO, (APTR)&nonblock);

    BOOL conn_ok = FALSE;
    LONG rc = ISocket->connect(sock, (struct sockaddr *)&addr, sizeof(addr));
    if (rc == 0) {
        conn_ok = TRUE;
    } else {
        LONG err = ISocket->Errno();
        if (err == EINPROGRESS || err == EWOULDBLOCK || err == 36 || err == 35) {
            fd_set wfds;
            FD_ZERO(&wfds);
            FD_SET(sock, &wfds);
            struct timeval tv;
            tv.tv_sec  = 2;
            tv.tv_usec = 0;
            ULONG sigs = SIGBREAKF_CTRL_C;
            LONG sel = ISocket->WaitSelect(sock + 1, NULL, &wfds, NULL, &tv, &sigs);
            if ((sel >= 0 && (sigs & SIGBREAKF_CTRL_C)) ||
                (IExec->SetSignal(0, SIGBREAKF_CTRL_C) & SIGBREAKF_CTRL_C)) {
                app->running = FALSE;
            } else if (sel > 0 && FD_ISSET(sock, &wfds)) {
                int so_err = 0;
                socklen_t so_len = sizeof(so_err);
                if (ISocket->getsockopt(sock, SOL_SOCKET, SO_ERROR, (APTR)&so_err, &so_len) == 0 && so_err == 0) {
                    conn_ok = TRUE;
                }
            }
        }
    }

    nonblock = 0;
    ISocket->IoctlSocket(sock, FIONBIO, (APTR)&nonblock);

    if (!conn_ok) {
        ISocket->CloseSocket(sock);
        app_set_status("Verbindung zu %s:%u fehlgeschlagen!", app->server_host, (unsigned)app->server_port);
        return FALSE;
    }

    app->sock_fd              = sock;
    app->connected            = TRUE;

    /* Optional shared-secret handshake: must be the very first packet on the connection */
    if (app->prefs.auth_token[0] != '\0') {
        char auth_cmd[80];
        snprintf(auth_cmd, sizeof(auth_cmd), "@AUTH:%s", app->prefs.auth_token);
        if (!net_send_input(app, INPUT_GOTO_URL, 0, 0, 0, 0, auth_cmd)) {
            app_set_status("Verbindung zu %s:%u fehlgeschlagen!", app->server_host, (unsigned)app->server_port);
            return FALSE;
        }
    }
    app->renderer.reported_w  = 0;
    app->renderer.reported_h  = 0;
    app->renderer.format_sent = FALSE;
    DBG_LOG("[Net] Connected to server at %s:%u (sock=%ld)\n",
           app->server_host, (unsigned)app->server_port, (long)sock);
    app_set_status("Verbunden mit %s:%u - Synchronisiere Viewport...",
                   app->server_host, (unsigned)app->server_port);

    /* Immediately sync Amiga window's space.gadget size or fixed resolution to server.
     * Note: caller invokes net_sync_tabs() right after net_connect() so saved tabs are
     * sent immediately without triggering a premature startpage/refresh race. */
    prefs_apply(app);
    renderer_sync_viewport_size(app);

    return TRUE;
}

static int s_pause_depth;

void net_disconnect(VortexApp *app)
{
    if (app->sock_fd >= 0 && ISocket) {
        ISocket->CloseSocket(app->sock_fd);
    }
    app->sock_fd   = -1;
    app->connected = FALSE;
    /* Give the menus back right away: a right-button trap from the page would otherwise
     * stay until the next mouse move and block the menu, Amiga+2 included. */
    gui_set_rmb_trap(app, FALSE);
    s_rx_pos       = 0;
    s_rx_len       = 0;
    s_pause_depth  = 0; /* a new connection starts unpaused on the server */
    download_abort_all(app); /* their data can not arrive any more */
}

static const char *format_nav_url_title(const char *raw_url, const char *raw_title, char *clean_title, size_t clean_title_cap)
{
    BOOL is_portal = prefs_is_startpage_url(raw_url);
    const char *clean_url = is_portal ? "" : raw_url;

    if (is_portal) {
        snprintf(clean_title, clean_title_cap, "%s", GetVString(MSG_MENU_HOME));
    } else if (raw_title && raw_title[0] != '\0') {
        vb_utf8_to_local(raw_title, clean_title, clean_title_cap);
        clean_title[clean_title_cap - 1] = '\0';
        if (clean_title[0] == '\0') {
            snprintf(clean_title, clean_title_cap, "%s", GetVString(MSG_MENU_HOME));
        }
    } else {
        const char *p = clean_url;
        if (strncmp(p, "http://", 7) == 0) p += 7;
        else if (strncmp(p, "https://", 8) == 0) p += 8;
        if (strncmp(p, "www.", 4) == 0) p += 4;
        char host[64];
        size_t hi = 0;
        while (*p && *p != '/' && *p != ':' && hi < sizeof(host) - 1) host[hi++] = *p++;
        host[hi] = '\0';
        snprintf(clean_title, clean_title_cap, "%s", host[0] ? host : "Webseite");
    }
    return clean_url;
}

BOOL net_handle_incoming(VortexApp *app)
{
    if (!app->connected || app->sock_fd < 0) {
        return FALSE;
    }

    uint8_t msg_type = 0;
    if (!recv_exact(app->sock_fd, &msg_type, 1)) {
        DBG_LOG("[Net] Server closed connection.\n");
        net_disconnect(app);
        app_set_status("Verbindung getrennt.");
        return FALSE;
    }

    switch (msg_type) {
        case MSG_FRAME: {
            MsgFrame hdr;
            if (!recv_exact(app->sock_fd, &hdr, sizeof(MsgFrame))) {
                net_disconnect(app);
                return FALSE;
            }
            uint32_t payload_len = VB_BE32(hdr.payload_len);
            if (payload_len == 0 || payload_len > (16 * 1024 * 1024)) {
                DBG_LOG("[Net] Invalid MSG_FRAME payload_len=%u\n", (unsigned)payload_len);
                net_disconnect(app);
                return FALSE;
            }

            RendererState *r = &app->renderer;
            if (r->lz4_comp_cap < payload_len) {
                uint8_t *nb = (uint8_t *)realloc(r->lz4_comp_buf, payload_len);
                if (!nb) {
                    net_disconnect(app);
                    return FALSE;
                }
                r->lz4_comp_buf = nb;
                r->lz4_comp_cap = payload_len;
            }

            if (!recv_exact(app->sock_fd, r->lz4_comp_buf, payload_len)) {
                net_disconnect(app);
                return FALSE;
            }

            if (!app->is_iconified && renderer_decode_and_present(app, &hdr, r->lz4_comp_buf, payload_len)) {
                if (r->frames_decoded == 1) {
                    /* Immediately flush first frame to screen RastPort and refresh space gadget */
                    renderer_flush_dirty(app);
                    if (app->win && app->gad_space) {
                        IIntuition->RefreshGList((struct Gadget *)app->gad_space, app->win, NULL, 1);
                    }
                    const char *fmt_name = (hdr.format == FMT_YUV420P)
                        ? (r->src_bm_is_yuv ? "YUV420 HW-GPU 12bpp" : "YUV420 SW 12bpp")
                        : ((hdr.format == FMT_RGB565) ? "RGB565 16bpp" : "ARGB32");
                    const char *codec_name = (hdr.codec == CODEC_H264) ? "H.264 VA-API" :
                                             (hdr.codec == CODEC_JPEG) ? "MJPEG" : "LZ4";
                    app_set_status("Verbunden (%ux%u %s %s) | %s",
                                   (unsigned)VB_BE16(hdr.width),
                                   (unsigned)VB_BE16(hdr.height),
                                   fmt_name,
                                   codec_name,
                                   app->current_url[0] ? app->current_url : "Portal");
                } else if (hdr.codec == CODEC_H264 && !r->is_h264_active) {
                    r->is_h264_active = TRUE;
                    app_set_status("Verbunden (%ux%u H.264 VA-API Hardware) | %s",
                                   (unsigned)VB_BE16(hdr.width),
                                   (unsigned)VB_BE16(hdr.height),
                                   app->current_url[0] ? app->current_url : "Portal");
                } else if (hdr.codec != CODEC_H264 && r->is_h264_active) {
                    r->is_h264_active = FALSE;
                    app_set_status("Verbunden (%ux%u LZ4 2D Dirty-Rect) | %s",
                                   (unsigned)VB_BE16(hdr.width),
                                   (unsigned)VB_BE16(hdr.height),
                                   app->current_url[0] ? app->current_url : "Portal");
                }
            }
            break;
        }

        case MSG_DOWNLOAD_START: {
            MsgDownloadStart dl_start;
            if (!recv_exact(app->sock_fd, &dl_start, sizeof(MsgDownloadStart))) {
                net_disconnect(app);
                return FALSE;
            }
            download_handle_start(app, &dl_start);
            break;
        }

        case MSG_DOWNLOAD_CHUNK: {
            MsgDownloadChunk chunk_hdr;
            if (!recv_exact(app->sock_fd, &chunk_hdr, sizeof(MsgDownloadChunk))) {
                net_disconnect(app);
                return FALSE;
            }
            uint32_t clen = VB_BE32(chunk_hdr.chunk_len);
            if (clen > (4 * 1024 * 1024)) {
                net_disconnect(app);
                return FALSE;
            }
            static uint8_t s_chunk_buf[VORTEXREMOTEBROWSER_DOWNLOAD_CHUNK_SIZE];
            uint8_t *buf = (clen <= sizeof(s_chunk_buf)) ? s_chunk_buf : (uint8_t *)malloc(clen);
            if (!buf) {
                net_disconnect(app);
                return FALSE;
            }
            if (!recv_exact(app->sock_fd, buf, clen)) {
                if (buf != s_chunk_buf) free(buf);
                net_disconnect(app);
                return FALSE;
            }
            download_handle_chunk(app, &chunk_hdr, buf);
            if (buf != s_chunk_buf) {
                free(buf);
            }
            break;
        }

        case MSG_DOWNLOAD_COMPLETE: {
            MsgDownloadComplete dl_comp;
            if (!recv_exact(app->sock_fd, &dl_comp, sizeof(MsgDownloadComplete))) {
                net_disconnect(app);
                return FALSE;
            }
            download_handle_complete(app, &dl_comp);
            break;
        }

        case MSG_AUDIO: {
            MsgAudio audio_hdr;
            if (!recv_exact(app->sock_fd, &audio_hdr, sizeof(MsgAudio))) {
                net_disconnect(app);
                return FALSE;
            }
            uint32_t plen = VB_BE32(audio_hdr.payload_len);
            if (plen == 0 || plen > (256 * 1024)) {
                net_disconnect(app);
                return FALSE;
            }
            static uint8_t s_audio_buf[VB_AUDIO_BUF_SIZE * 2];
            uint8_t *abuf = (plen <= sizeof(s_audio_buf)) ? s_audio_buf : (uint8_t *)malloc(plen);
            if (!abuf) {
                net_disconnect(app);
                return FALSE;
            }
            if (!recv_exact(app->sock_fd, abuf, plen)) {
                if (abuf != s_audio_buf) free(abuf);
                net_disconnect(app);
                return FALSE;
            }
            audio_handle_packet(app, &audio_hdr, abuf, plen);
            if (abuf != s_audio_buf) {
                free(abuf);
            }
            break;
        }

        case MSG_NAV_UPDATE: {
            MsgNavUpdate nav;
            if (!recv_exact(app->sock_fd, &nav, sizeof(MsgNavUpdate))) {
                net_disconnect(app);
                return FALSE;
            }
            uint32_t tidx = VB_BE32(nav.tab_idx);
            nav.url[sizeof(nav.url) - 1] = '\0';
            nav.title[sizeof(nav.title) - 1] = '\0';

            if (strncmp(nav.url, "@EXTPLAY_LAUNCH:", 16) == 0) {
                gui_launch_external_player(app, nav.url + 16);
                break;
            }

            char clean_title[64];
            const char *clean_url = format_nav_url_title(nav.url, nav.title, clean_title, sizeof(clean_title));

            /* While a saved tab is restoring its real URL, ignore any transient startpage/blank
             * update from the server so the startpage never replaces a restored tab. */
            if (tidx < VB_MAX_TABS && (app->restore_tab_mask & (1UL << tidx))) {
                if (clean_url[0] == '\0') {
                    break;
                }
                app->restore_tab_mask &= ~(1UL << tidx);
            }

            /* Update specific tab URL & title so each tab stays completely in sync */
            if (tidx < app->num_tabs) {
                snprintf(app->tabs[tidx].url, sizeof(app->tabs[tidx].url), "%s", clean_url);
                snprintf(app->tabs[tidx].title, sizeof(app->tabs[tidx].title), "%s", clean_title);
            }

            /* If update is for the currently active tab, refresh address bar & status */
            if (tidx == app->active_tab_idx || tidx >= app->num_tabs) {
                snprintf(app->current_url, sizeof(app->current_url), "%s", clean_url);
                gui_update_url_bar(app, clean_url);
                app_set_status("Seite geladen: %s", clean_title);

                /* Standard Browser Auto-Fill:
                 * Check if we have saved credentials for this domain.
                 * If yes, automatically pre-fill them without auto-submitting.
                 */
                if (clean_url[0] != '\0') {
                    const PasswordEntry *pe = passwords_find_by_domain(app, clean_url);
                    if (pe && pe->username[0] != '\0' && pe->password[0] != '\0') {
                        char fill_cmd[384];
                        snprintf(fill_cmd, sizeof(fill_cmd), "@AUTOLOGIN_FILL:%s\t%s", pe->username, pe->password);
                        net_send_url(app, fill_cmd);
                        app_set_status("Zugangsdaten fuer '%s' eingefuellt.", pe->username);
                    }
                }
            }

            /* Rebuild tab bar display so updated title is visible immediately */
            gui_tabs_rebuild(app);
            break;
        }

        case MSG_TAB_SYNC: {
            MsgTabSync ts;
            if (!recv_exact(app->sock_fd, &ts, sizeof(MsgTabSync))) {
                net_disconnect(app);
                return FALSE;
            }
            ts.url[sizeof(ts.url) - 1]     = '\0';
            ts.title[sizeof(ts.title) - 1] = '\0';
            uint16 tidx       = VB_BE16(ts.tab_idx);
            uint16 active_idx = VB_BE16(ts.active_idx);

            char clean_title[64];
            const char *clean_url = format_nav_url_title(ts.url, ts.title, clean_title, sizeof(clean_title));

            if (ts.action == TAB_SYNC_ADD) {
                /* Pass original UTF-8 title (or clean_title fallback if portal/empty) so gui_tab_add_remote converts cleanly */
                const char *title_utf8 = (clean_url[0] == '\0') ? GetVString(MSG_MENU_HOME) : (ts.title[0] ? ts.title : clean_title);
                gui_tab_add_remote(app, title_utf8, clean_url, tidx, ts.make_active != 0);
            } else if (ts.action == TAB_SYNC_CLOSE) {
                gui_tab_close_remote(app, tidx, active_idx);
            } else if (ts.action == TAB_SYNC_SWITCH) {
                gui_tab_switch_remote(app, active_idx);
            }
            break;
        }

        case MSG_CONTEXT_MENU: {
            MsgContextMenu ctx;
            if (!recv_exact(app->sock_fd, &ctx, sizeof(MsgContextMenu))) {
                net_disconnect(app);
                return FALSE;
            }
            ctx.link_url[sizeof(ctx.link_url) - 1]   = '\0';
            ctx.link_text[sizeof(ctx.link_text) - 1] = '\0';
            ctx.media_url[sizeof(ctx.media_url) - 1] = '\0';
            memcpy(&app->ctx_menu, &ctx, sizeof(MsgContextMenu));
            app->ctx_menu_ready = TRUE;
            break;
        }

        case MSG_SERVER_INFO: {
            MsgServerInfo sinfo;
            if (!recv_exact(app->sock_fd, &sinfo, sizeof(MsgServerInfo))) {
                net_disconnect(app);
                return FALSE;
            }
            sinfo.engine_name[sizeof(sinfo.engine_name) - 1] = '\0';
            snprintf(app->server_engine, sizeof(app->server_engine), "%s", sinfo.engine_name);
            break;
        }

        case MSG_PAGE_PROGRESS: {
            MsgProgress prog;
            if (!recv_exact(app->sock_fd, &prog, sizeof(MsgProgress))) {
                net_disconnect(app);
                return FALSE;
            }
            prog.status[sizeof(prog.status) - 1] = '\0';
            app_set_gauge(prog.percent);
            if (prog.status[0] != '\0') {
                if (strncmp(prog.status, "Link: ", 6) == 0) {
                    app->is_hovering_link = TRUE;
                    strncpy(app->hover_url, prog.status + 6, sizeof(app->hover_url) - 1);
                    app->hover_url[sizeof(app->hover_url) - 1] = '\0';
                } else {
                    app->is_hovering_link = FALSE;
                    app->hover_url[0]     = '\0';
                }
                if (app->prefs.show_status_bar) {
                    app_set_status("%s", prog.status);
                }
            }
            break;
        }

        case MSG_CLIPBOARD: {
            MsgClipboard clip_hdr;
            if (!recv_exact(app->sock_fd, &clip_hdr, sizeof(MsgClipboard))) {
                net_disconnect(app);
                return FALSE;
            }
            uint32_t tlen = VB_BE32(clip_hdr.text_len);
            if (tlen > 1024 * 1024) {
                /* Payload cannot be skipped safely; continuing would desync the stream */
                net_disconnect(app);
                return FALSE;
            }
            if (tlen > 0) { /* up to 1MB text */
                char *clip_buf = (char *)malloc(tlen + 1);
                if (!clip_buf) {
                    net_disconnect(app);
                    return FALSE;
                }
                if (!recv_exact(app->sock_fd, clip_buf, tlen)) {
                    free(clip_buf);
                    net_disconnect(app);
                    return FALSE;
                }
                clip_buf[tlen] = '\0';
                char *local_buf = (char *)malloc(tlen + 1);
                if (local_buf) {
                    vb_utf8_to_local(clip_buf, local_buf, tlen + 1);
                    clipboard_write_text(local_buf);
                    app_set_status("Text in Zwischenablage kopiert (%u Zeichen)", (unsigned)strlen(local_buf));
                    free(local_buf);
                } else {
                    clipboard_write_text(clip_buf);
                    app_set_status("Text in Zwischenablage kopiert (%u Zeichen)", (unsigned)tlen);
                }
                free(clip_buf);
            }
            break;
        }

        case MSG_UPLOAD_REQUEST: {
            MsgUploadRequest req;
            if (!recv_exact(app->sock_fd, &req, sizeof(MsgUploadRequest))) {
                net_disconnect(app);
                return FALSE;
            }
            uint32_t up_id = VB_BE32(req.upload_id);

            /* Debounce duplicate upload requests arriving within 3.0 seconds */
            static uint32 s_last_upload_secs = 0;
            static uint32 s_last_upload_micros = 0;
            uint32 now_s = 0, now_us = 0;
            IIntuition->CurrentTime(&now_s, &now_us);
            int32 diff_s = (int32)now_s - (int32)s_last_upload_secs;
            int32 diff_us = diff_s * 1000000 + ((int32)now_us - (int32)s_last_upload_micros);
            if (s_last_upload_secs != 0 && diff_us >= 0 && diff_us < 3000000) {
                DBG_LOG("[Upload] Rejecting duplicate upload request id=%u (diff=%d ms)\n", (unsigned)up_id, (int)(diff_us / 1000));
                uint8_t resp_buf[1 + sizeof(MsgUploadResponse)];
                resp_buf[0] = MSG_UPLOAD_RESPONSE;
                MsgUploadResponse *resp = (MsgUploadResponse *)(resp_buf + 1);
                memset(resp, 0, sizeof(MsgUploadResponse));
                resp->upload_id = VB_BE32(up_id);
                resp->file_size = 0;
                resp->accepted  = 0;
                send_all(app->sock_fd, resp_buf, sizeof(resp_buf));
                break;
            }

            char chosen_path[1024] = {0};
            char chosen_file[256] = {0};
            BOOL chosen = FALSE;

            if (IAsl) {
                net_pause_stream(app);
                const char *init_drawer = (app->prefs.download_dir[0] != '\0') ? app->prefs.download_dir : "RAM:";
                struct FileRequester *freq = (struct FileRequester *)IAsl->AllocAslRequestTags(
                    ASL_FileRequest,
                    ASLFR_Window,        app->win,
                    ASLFR_SleepWindow,   TRUE,
                    ASLFR_TitleText,     (Tag)GetVString(MSG_NET_UPLOAD_TITLE),
                    ASLFR_PositiveText,  (Tag)GetVString(MSG_NET_UPLOAD_POS),
                    ASLFR_NegativeText,  (Tag)GetVString(MSG_GEN_CANCEL),
                    ASLFR_DoSaveMode,    FALSE,
                    ASLFR_RejectIcons,   TRUE,
                    ASLFR_InitialDrawer, (Tag)init_drawer,
                    TAG_DONE);

                if (freq) {
                    if (IAsl->AslRequest(freq, NULL)) {
                        if (freq->fr_File && freq->fr_File[0] != '\0') {
                            snprintf(chosen_path, sizeof(chosen_path), "%s", freq->fr_Drawer ? freq->fr_Drawer : "");
                            IDOS->AddPart(chosen_path, freq->fr_File, sizeof(chosen_path));
                            snprintf(chosen_file, sizeof(chosen_file), "%s", freq->fr_File);
                            chosen = TRUE;
                        }
                    }
                    IAsl->FreeAslRequest(freq);
                }
                net_resume_stream(app);
            }

            IIntuition->CurrentTime(&s_last_upload_secs, &s_last_upload_micros);

            if (!chosen) {
                /* User cancelled upload requester */
                uint8_t resp_buf[1 + sizeof(MsgUploadResponse)];
                resp_buf[0] = MSG_UPLOAD_RESPONSE;
                MsgUploadResponse *resp = (MsgUploadResponse *)(resp_buf + 1);
                memset(resp, 0, sizeof(MsgUploadResponse));
                resp->upload_id = VB_BE32(up_id);
                resp->file_size = 0;
                resp->accepted  = 0;
                send_all(app->sock_fd, resp_buf, sizeof(resp_buf));
                app_set_status("%s", GetVString(MSG_NET_UPLOAD_CANCELLED));
            } else {
                BPTR fh = IDOS->Open(chosen_path, MODE_OLDFILE);
                if (fh) {
                    /* The protocol carries a 32-bit size: reject files it cannot describe */
                    int64 fs_check = IDOS->GetFileSize(fh);
                    if (fs_check < 0 || fs_check > (int64)0xFFFFFFFFLL) {
                        DBG_LOG("[Upload] '%s' too large or size unknown\n", chosen_path);
                        IDOS->Close(fh);
                        fh = ZERO;
                    }
                }
                if (!fh) {
                    DBG_LOG("[Upload] Could not open '%s' for reading!\n", chosen_path);
                    uint8_t resp_buf[1 + sizeof(MsgUploadResponse)];
                    resp_buf[0] = MSG_UPLOAD_RESPONSE;
                    MsgUploadResponse *resp = (MsgUploadResponse *)(resp_buf + 1);
                    memset(resp, 0, sizeof(MsgUploadResponse));
                    resp->upload_id = VB_BE32(up_id);
                    resp->file_size = 0;
                    resp->accepted  = 0;
                    send_all(app->sock_fd, resp_buf, sizeof(resp_buf));
                    app_set_status(GetVString(MSG_NET_UPLOAD_OPEN_ERR), chosen_file);
                } else {
                    int64 fsize64 = IDOS->GetFileSize(fh);
                    uint32_t fsize = (uint32_t)fsize64;

                    /* Send confirmation response */
                    uint8_t resp_buf[1 + sizeof(MsgUploadResponse)];
                    resp_buf[0] = MSG_UPLOAD_RESPONSE;
                    MsgUploadResponse *resp = (MsgUploadResponse *)(resp_buf + 1);
                    memset(resp, 0, sizeof(MsgUploadResponse));
                    resp->upload_id = VB_BE32(up_id);
                    resp->file_size = VB_BE32(fsize);
                    resp->accepted  = 1;
                    snprintf(resp->filename, sizeof(resp->filename), "%s", chosen_file);
                    if (!send_all(app->sock_fd, resp_buf, sizeof(resp_buf))) {
                        IDOS->Close(fh);
                        net_disconnect(app);
                        return FALSE;
                    }

                    app_set_status(GetVString(MSG_NET_UPLOADING), chosen_file, (unsigned)(fsize / 1024));

                    /* Stream chunks to server */
                    const uint32_t chunk_buf_size = 64 * 1024;
                    uint8_t *chunk_buf = (uint8_t *)malloc(1 + sizeof(MsgUploadChunk) + chunk_buf_size);
                    if (!chunk_buf) {
                        IDOS->Close(fh);
                        net_disconnect(app);
                        return FALSE;
                    }

                    chunk_buf[0] = MSG_UPLOAD_CHUNK;
                    MsgUploadChunk *chunk_hdr = (MsgUploadChunk *)(chunk_buf + 1);
                    uint8_t *payload_ptr = chunk_buf + 1 + sizeof(MsgUploadChunk);

                    uint32_t sent_total = 0;
                    while (sent_total < fsize) {
                        uint32_t to_read = fsize - sent_total;
                        if (to_read > chunk_buf_size) to_read = chunk_buf_size;
                        int32 bytes_read = IDOS->Read(fh, payload_ptr, to_read);
                        if (bytes_read <= 0) break;

                        chunk_hdr->upload_id = VB_BE32(up_id);
                        chunk_hdr->chunk_len = VB_BE32((uint32_t)bytes_read);

                        uint32_t packet_size = 1 + sizeof(MsgUploadChunk) + bytes_read;
                        if (!send_all(app->sock_fd, chunk_buf, packet_size)) {
                            free(chunk_buf);
                            IDOS->Close(fh);
                            net_disconnect(app);
                            return FALSE;
                        }
                        sent_total += bytes_read;
                    }

                    free(chunk_buf);
                    IDOS->Close(fh);
                    app_set_status(GetVString(MSG_NET_UPLOADED), chosen_file, (unsigned)(sent_total / 1024));
                }
            }
            break;
        }

        case MSG_PASSWORD_SAVE: {
            MsgPasswordSave pw_save;
            if (!recv_exact(app->sock_fd, &pw_save, sizeof(MsgPasswordSave))) {
                net_disconnect(app);
                return FALSE;
            }
            pw_save.url[sizeof(pw_save.url) - 1] = '\0';
            pw_save.username[sizeof(pw_save.username) - 1] = '\0';
            pw_save.password[sizeof(pw_save.password) - 1] = '\0';

            if (pw_save.url[0] != '\0' && pw_save.username[0] != '\0' && pw_save.password[0] != '\0') {
                /* Check if this exact password is already saved */
                const PasswordEntry *existing = passwords_find_by_domain(app, pw_save.url);
                BOOL is_same = FALSE;
                if (existing && strcmp(existing->username, pw_save.username) == 0 && strcmp(existing->password, pw_save.password) == 0) {
                    is_same = TRUE;
                }

                if (!is_same) {
                    struct EasyStruct es = {
                        sizeof(struct EasyStruct),
                        0,
                        (STRPTR)GetVString(MSG_NET_SAVE_PW_TITLE),
                        (STRPTR)GetVString(MSG_NET_SAVE_PW_BODY),
                        (STRPTR)GetVString(MSG_NET_SAVE_PW_BTNS)
                    };
                    struct Window *target_win = app->win;
                    net_pause_stream(app);
                    LONG res = IIntuition->EasyRequest(target_win, &es, NULL, pw_save.url, pw_save.username);
                    net_resume_stream(app);
                    if (res == 1) {
                        if (passwords_add_or_update(app, pw_save.url, pw_save.username, pw_save.password, NULL)) {
                            app_set_status(GetVString(MSG_NET_PW_SAVED), pw_save.username);
                        }
                    }
                }
            }
            break;
        }

        default:
            /* No generic length field: an unknown message cannot be skipped, so the rest of the
             * stream would be parsed from the wrong offset. Drop the connection instead. */
            DBG_LOG("[Net] Unknown msg_type=0x%02x - disconnecting\n", (unsigned)msg_type);
            net_disconnect(app);
            app_set_status("Verbindung getrennt (unbekanntes Paket 0x%02x).", (unsigned)msg_type);
            return FALSE;
    }

    return TRUE;
}

BOOL net_has_pending_data(VortexApp *app)
{
    if (!app->connected || app->sock_fd < 0 || !ISocket) {
        return FALSE;
    }
    if (s_rx_pos < s_rx_len) {
        return TRUE;
    }
    fd_set rfds;
    FD_ZERO(&rfds);
    FD_SET(app->sock_fd, &rfds);
    struct timeval tv;
    tv.tv_sec  = 0;
    tv.tv_usec = 0;
    LONG r = ISocket->WaitSelect(app->sock_fd + 1, &rfds, NULL, NULL, &tv, NULL);
    return (r > 0 && FD_ISSET(app->sock_fd, &rfds)) ? TRUE : FALSE;
}

BOOL net_send_input(
    VortexApp  *app,
    uint8_t     event_type,
    int16_t     x,
    int16_t     y,
    int16_t     delta_y,
    uint16_t    key_code,
    const char *text_or_url
)
{
    if (!app->connected || app->sock_fd < 0) {
        return FALSE;
    }

    uint8_t buf[1 + sizeof(MsgInput)];
    buf[0] = MSG_INPUT;

    MsgInput *msg = (MsgInput *)(buf + 1);
    memset(msg, 0, sizeof(MsgInput));
    msg->event_type = event_type;
    msg->x          = (int16_t)VB_BE16((uint16_t)x);
    msg->y          = (int16_t)VB_BE16((uint16_t)y);
    msg->delta_y    = (int16_t)VB_BE16((uint16_t)delta_y);
    msg->key_code   = VB_BE16(key_code);

    if (text_or_url) {
        strncpy(msg->text_or_url, text_or_url, sizeof(msg->text_or_url) - 1);
        msg->text_or_url[sizeof(msg->text_or_url) - 1] = '\0';
    }

    if (!send_all(app->sock_fd, buf, sizeof(buf))) {
        net_disconnect(app);
        return FALSE;
    }
    return TRUE;
}

BOOL net_send_url(VortexApp *app, const char *url)
{
    if (!app || !url || url[0] == '\0') {
        return FALSE;
    }
    if (url[0] == '@') {
        if (!app->connected || app->sock_fd < 0) {
            return FALSE;
        }
        return net_send_input(app, INPUT_GOTO_URL, 0, 0, 0, 0, url);
    }
    strncpy(app->current_url, url, sizeof(app->current_url) - 1);
    app->current_url[sizeof(app->current_url) - 1] = '\0';
    if (!app->connected || app->sock_fd < 0) {
        if (!app->server_host[0]) {
            prompt_server_address(app);
            if (!app->connected) return FALSE;
        } else {
            DBG_LOG("[Net] Not connected, auto-connecting to %s:%u before sending URL...\n",
                   app->server_host, (unsigned)app->server_port);
            if (!net_connect(app, app->server_host, app->server_port)) {
                app_set_status("Verbindung zu %s:%u fehlgeschlagen!", app->server_host, (unsigned)app->server_port);
                return FALSE;
            }
        }
    }
    app_set_status("Lade Seite: %s ...", url);
    return net_send_input(app, INPUT_GOTO_URL, 0, 0, 0, 0, url);
}

void net_sync_tabs(VortexApp *app)
{
    if (!app || !app->connected || app->sock_fd < 0) return;

    app->restore_tab_mask = 0;

    if (app->num_tabs == 0) {
        const char *su = !prefs_is_startpage_url(app->current_url) ? app->current_url : "@HOME";
        gui_update_url_bar(app, (su[0] != '@') ? su : "");
        net_send_url(app, su);
        return;
    }

    /* Mark every tab with a real saved URL so stray startpage updates cannot overwrite it */
    for (int i = 0; i < app->num_tabs && i < VB_MAX_TABS; i++) {
        if (!prefs_is_startpage_url(app->tabs[i].url)) {
            app->restore_tab_mask |= (1UL << i);
        }
    }

    /* Tab 0 is the initial tab created on server connect */
    const char *u0 = !prefs_is_startpage_url(app->tabs[0].url) ? app->tabs[0].url : "@HOME";
    net_send_url(app, u0);

    /* Open additional restored tabs on the server */
    for (int i = 1; i < app->num_tabs; i++) {
        const char *ui = !prefs_is_startpage_url(app->tabs[i].url) ? app->tabs[i].url : "@HOME";
        char cmd[VB_MAX_URL_LEN + 16];
        snprintf(cmd, sizeof(cmd), "@NEWTAB:%s", ui);
        net_send_url(app, cmd);
    }

    /* Switch remote server to the active tab (only needed if multiple tabs exist) */
    if (app->active_tab_idx < app->num_tabs) {
        if (app->num_tabs > 1) {
            char cmd[32];
            snprintf(cmd, sizeof(cmd), "@SWITCHTAB:%u", (unsigned)app->active_tab_idx);
            net_send_url(app, cmd);
        }
        const char *act_u = app->tabs[app->active_tab_idx].url;
        gui_update_url_bar(app, !prefs_is_startpage_url(act_u) ? act_u : "");
    }
}

BOOL net_send_click(VortexApp *app, int16_t x, int16_t y, uint16_t button)
{
    return net_send_input(app, INPUT_CLICK, x, y, 0, button, NULL);
}

BOOL net_send_mouse_button(VortexApp *app, int16_t x, int16_t y, uint16_t button, BOOL is_down)
{
    return net_send_input(app, is_down ? INPUT_MOUSE_DOWN : INPUT_MOUSE_UP, x, y, 0, button, NULL);
}

BOOL net_send_move(VortexApp *app, int16_t x, int16_t y)
{
    return net_send_input(app, INPUT_MOUSE_MOVE, x, y, 0, 0, NULL);
}

BOOL net_send_wheel(VortexApp *app, int16_t x, int16_t y, int16_t delta_y)
{
    return net_send_input(app, INPUT_WHEEL, x, y, delta_y, 0, NULL);
}

BOOL net_send_key(VortexApp *app, uint8_t event_type, uint16_t key_code, const char *key_str)
{
    return net_send_input(app, event_type, 0, 0, 0, key_code, key_str);
}

BOOL net_send_clipboard(VortexApp *app, const char *text)
{
    if (!app || !app->connected || app->sock_fd < 0 || !text) {
        return FALSE;
    }
    uint32_t tlen = (uint32_t)strlen(text);
    uint8_t hdr[1 + sizeof(MsgClipboard)];
    hdr[0] = MSG_CLIPBOARD;
    MsgClipboard *clip = (MsgClipboard *)(hdr + 1);
    clip->text_len = VB_BE32(tlen);
    if (!send_all(app->sock_fd, hdr, sizeof(hdr))) {
        net_disconnect(app);
        return FALSE;
    }
    if (tlen > 0) {
        if (!send_all(app->sock_fd, text, tlen)) {
            net_disconnect(app);
            return FALSE;
        }
    }
    return TRUE;
}

BOOL net_send_download_response(VortexApp *app, uint32_t download_id, uint8_t accepted)
{
    if (!app->connected || app->sock_fd < 0) {
        return FALSE;
    }

    uint8_t buf[1 + sizeof(MsgDownloadResponse)];
    buf[0] = MSG_DOWNLOAD_RESPONSE;

    MsgDownloadResponse *resp = (MsgDownloadResponse *)(buf + 1);
    memset(resp, 0, sizeof(MsgDownloadResponse));
    resp->download_id = VB_BE32(download_id);
    resp->accepted    = accepted;

    return send_all(app->sock_fd, buf, sizeof(buf));
}


void net_pause_stream(VortexApp *app)
{
    if (!app) return;
    if (s_pause_depth++ == 0 && app->connected && app->sock_fd >= 0) {
        net_send_input(app, INPUT_GOTO_URL, 0, 0, 0, 0, "@PAUSE");
    }
}

void net_resume_stream(VortexApp *app)
{
    if (!app || s_pause_depth == 0) return;
    if (--s_pause_depth == 0 && app->connected && app->sock_fd >= 0) {
        net_send_input(app, INPUT_GOTO_URL, 0, 0, 0, 0, "@RESUME");
    }
}
