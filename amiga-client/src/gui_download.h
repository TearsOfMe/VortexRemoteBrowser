#ifndef VORTEXREMOTEBROWSER_GUI_DOWNLOAD_H
#define VORTEXREMOTEBROWSER_GUI_DOWNLOAD_H

#include "app.h"

void gui_open_download_manager(VortexApp *app);
void gui_close_download_manager(VortexApp *app);
void gui_handle_download_manager_events(VortexApp *app);
void gui_download_manager_update(VortexApp *app);
void gui_download_manager_free_node(VortexApp *app, DownloadEntry *e);

#endif /* VORTEXREMOTEBROWSER_GUI_DOWNLOAD_H */
