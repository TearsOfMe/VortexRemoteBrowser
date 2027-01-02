# VortexRemoteBrowser 1.30 – User Guide

[Deutsche Version](ANLEITUNG.md)

VortexRemoteBrowser has two parts:

* **Server** (Linux, Windows, macOS, Docker or Raspberry Pi): it runs Chromium, renders web pages and streams the picture to the Amiga.
* **Client** (AmigaOS 4.1): it shows the stream and sends mouse, keyboard, uploads and downloads to the server.

Contents:

1. [Installing the server](#1-installing-the-server)
2. [Installing the client on the Amiga](#2-installing-the-client-on-the-amiga)
3. [First connection](#3-first-connection)
4. [Important settings](#4-important-settings)
5. [Browser core and headed mode](#5-browser-core-and-headed-mode)
6. [Cloudflare and bot protection](#6-cloudflare-and-bot-protection)
7. [Securing the network (access token)](#7-securing-the-network-access-token)
8. [Password manager](#8-password-manager)
9. [Uploads and downloads](#9-uploads-and-downloads)
10. [ToolTypes](#10-tooltypes)
11. [Server options (environment variables)](#11-server-options-environment-variables)
12. [Updating](#12-updating)
13. [Troubleshooting](#13-troubleshooting)

---

## 1. Installing the server

### Linux (PC, Debian/Ubuntu, Arch/CachyOS, Raspberry Pi)

One command installs the server, makes it start at boot and shows the address for the Amiga. The same command later updates to the newest version:

```bash
curl -fsSL https://raw.githubusercontent.com/TearsOfMe/VortexRemoteBrowser/main/server/install.sh | bash
```

From another computer over SSH (Linux, macOS, Windows PowerShell):

```bash
ssh -t USER@SERVER "curl -fsSL https://raw.githubusercontent.com/TearsOfMe/VortexRemoteBrowser/main/server/install.sh | bash"
```

A specific version is installed with `| bash -s -- --version 1.30`, and `| bash -s -- --uninstall` removes it. The browser profile is kept.

By hand:

```bash
unzip VortexRemoteBrowser-1.30-Server-Linux.zip
cd Server-Linux
./install_server.sh     # installs dependencies and Chromium, builds the SIMD encoder
./run_server.sh         # starts the server
```

As a service that starts at boot:

```bash
sudo cp vortexremotebrowser.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now vortexremotebrowser.service
```

Put service options (see [section 11](#11-server-options-environment-variables)) into a drop-in file so they survive updates:

```bash
sudo systemctl edit vortexremotebrowser.service
# in the editor, for example:
# [Service]
# Environment=VORTEX_AUTH_TOKEN=mysecret
sudo systemctl restart vortexremotebrowser.service
```

### Docker

```bash
cd server
docker compose up -d
```

`docker-compose.yml` contains commented examples, for instance for `VORTEX_AUTH_TOKEN`. When using `docker run` manually, always pass `--shm-size=2g`.

### Windows 10/11

Unpack `VortexRemoteBrowser-1.30-Server-Windows.zip`, run `install_windows.ps1` in PowerShell, then start `run_windows.bat`. Details are in [server/README_WINDOWS.md](../server/README_WINDOWS.md).

### Ports

| Port | Purpose |
| :--- | :--- |
| 7788 | Main port for the Amiga client |
| 9757 | Second port, same protocol |
| 7779 | HTTP relay for external video players |

Use these ports only on your home network and **never** forward them to the internet.

---

## 2. Installing the client on the Amiga

1. Unpack `VortexRemoteBrowser-1.30-AmigaOS4.lha`, for example to `Work:Internet/VortexRemoteBrowser`.
2. Pick the right program:
   * `VortexRemoteBrowser`: universal build for all AmigaOS 4 machines
   * `VortexRemoteBrowser-G4`: for G4 CPUs with AltiVec
   * `VortexRemoteBrowser-X1000`: for the AmigaOne X1000
3. H.264 video needs `va.library`. Without it, the classic LZ4 mode is used.

---

## 3. First connection

1. Double-click the program.
2. On first start, the client asks for the server address, for example `192.168.178.2:7788`.
3. Click **Connect**. The server only starts the browser when a client connects, so the first connection takes a few seconds.

You can change the server address at any time in the settings under **Server & Streaming**.

---

## 4. Important settings

Open the settings window from the menu ("Preferences…").

**"Server & Streaming" tab**

* **Server IP / Host** and **Port**
* **Video streaming**:
  * *Auto* uses H.264 for videos and LZ4 otherwise.
  * *Dirty-Rect / LZ4 only* is the classic mode.
  * *H.264 only* streams continuously as video.
* **Bitrate** (1000 to 20000 kbps in steps of 500, default 8000) and **FPS**: lower them on a slow network or machine. On an X1000, 16000 kbps ran smoothly at 1080p and 60 FPS.
* **Browser Mode**: headed mode on or off (see section 5).
* **Browser Core**: Automatic, Rustwright, Patchright or Playwright (see section 5).

**"Font & Charset" tab**

* **Browser Profile (Spoofing)**: which operating system the browser reports to websites (Windows, macOS, Linux, Android). **Standard** reports the server's real system and is the best choice for sites with bot protection.

**Save** keeps the settings permanently (ENVARC:). **Use** applies them to the current session only.

### Fullscreen, zoom and Twitch chat (since 1.30)

* **F11** shows the page in fullscreen without title or bars. Press F11 again to go back.
* **Amiga and +, - or 0** enlarges, shrinks or resets the zoom of the whole page.
* **Twitch chat**: with the Twitch player in fullscreen, the chat opens when the mouse moves into the lower right corner and closes when it leaves. Key **C** keeps it open or returns to automatic.

---

## 5. Browser core and headed mode

Since version 1.2.1 you can choose on the Amiga how the server drives Chromium:

| Browser core | Use it for |
| :--- | :--- |
| **Automatic (server setting)** | The server decides based on its start options. Older clients behave like this. |
| **Rustwright (fast)** | Fastest core, using DirectCDP. Good for everyday use. |
| **Patchright (stealth, Cloudflare)** | Hides the typical traces of remote control. Best against Cloudflare together with headed mode. |
| **Playwright (compatible)** | Classic core, in case the others cause trouble. |

**Browser mode "headed"**: Chromium runs on the server in an invisible virtual screen (Xvfb) instead of headless. Websites find it harder to detect it as automated. It needs a bit more CPU and RAM.

Important:

* Both settings apply **from the next connection**. After changing them, disconnect and connect again.
* The client sends the core, headed mode and browser profile to the server on every connection. The Amiga's choice wins over the server's setting. Only **Automatic** uses the server's setting.
* Patchright has to be installed on the server (`pip install patchright`, in the server's venv). If it is missing, the server falls back to Rustwright or Playwright and logs a warning.
* As a ToolType or in the prefs file: `CORE=auto|rustwright|patchright|playwright`.
* Ideally stick with one core. The Cloudflare cookie `cf_clearance` only matches the browser it was earned with. When you switch core, headed mode or browser profile, the server drops that cookie automatically, so Cloudflare sites run their check once more.

---

## 6. Cloudflare and bot protection

Some sites (for example ko-fi.com or rumble.com) show "Just a moment…" and never load. To get through:

1. Set **Browser Core** to **Patchright (stealth, Cloudflare)**.
2. Set **Browser Mode** to **headed**.
3. Set **Browser Profile (Spoofing)** to **Standard**. A faked operating system makes Cloudflare more suspicious.
4. Save, disconnect and connect again.
5. If a "Verify you are human" checkbox appears, click it on the Amiga. The cookie then stays in the server's browser profile.

If that does not help:

* **Old browser profile**: a profile that has grown over a long time, for example with data from other browsers or old installations, can make Cloudflare permanently suspicious. A fresh profile helps: stop the service, rename `~/.config/vortexremotebrowser/chromium_profile` and start the service again. Note that you then have to log in again on websites in the server browser. Passwords in the Amiga password manager are kept.
* **Camoufox** (Firefox with an adjusted fingerprint) as an alternative: run `pip install camoufox && python -m camoufox fetch` on the server (about 1.3 GB), then start with `VORTEX_ENGINE=camoufox` and `VORTEX_HEADED=1`. Camoufox is slower than Chromium and has no tab audio via the Chromium extension.

---

## 7. Securing the network (access token)

Without a token, any device on your home network can control the server browser, including logged-in sessions. A shared secret is recommended:

* **Server**: start with `--auth-token <secret>` or `VORTEX_AUTH_TOKEN=<secret>`.
* **Amiga**: enter the same secret as ToolType `AUTHTOKEN=<secret>`. Alternatively use `auth_token=` in the prefs file or `ENV:VortexRemoteBrowser/auth_token`.

Without a token, everything works as before. The server then logs a warning when it listens on all interfaces.

More protections are active automatically:

* `file:`, `chrome:`, `devtools:` and `javascript:` addresses are blocked from the client.
* Chromium's DevTools interface can only be reached from the server itself.

---

## 8. Password manager

* When you submit a login form, the client asks whether to save the password.
* Saved logins are filled in automatically on matching pages, but only on the same domain and its subdomains.
* Open the password manager from the menu or by clicking the page's favicon.
* Set a **master password**. Without one, the vault is only encrypted with a built-in key.
* Since version 1.2 the vault uses a stronger format (v2). Old vaults can still be read and are converted the next time they are saved.

---

## 9. Uploads and downloads

* **Upload**: when you click "Choose file" on a web page, an Amiga file requester opens. The stream pauses meanwhile. Files over 4 GB are rejected.
* **Download**: downloads go to the configured download folder (default `RAM:`). Optionally the client asks for the destination every time. The download manager (Amiga+D) shows running, completed and cancelled downloads in separate views. The history survives a restart; *Clear List* removes the entries of the selected view, not the files. Incomplete downloads and write errors are reported as errors.
* **Iconify**: while the window is iconified or hidden, video pauses and sound keeps playing.

---

## 10. ToolTypes

All settings can also be set as ToolTypes in the program icon (select the icon, then Amiga+I).

| ToolType | Example | Meaning |
| :--- | :--- | :--- |
| `SERVER` | `SERVER=192.168.178.2` | Server address |
| `PORT` | `PORT=7788` | Server port |
| `AUTHTOKEN` | `AUTHTOKEN=secret` | Access token (section 7) |
| `CORE` | `CORE=patchright` | Browser core: `auto`, `rustwright`, `patchright`, `playwright` |
| `SPOOF` | `SPOOF=default` | Browser profile: `default`, `windows`, `macos`, `linux`, `android` |
| `URL` | `URL=https://www.amiga-news.de` | Start page |
| `STREAMMODE` | `STREAMMODE=AUTO` | `AUTO`, `H264` or `LZ4` |
| `BITRATE` | `BITRATE=8000` | H.264 bitrate in kbps (1000 to 20000) |
| `FPS` | `FPS=25` | Frame rate (15, 25, 30, 50, 60) |
| `DARKMODE` | `DARKMODE=1` | Dark theme |
| `DOWNLOADDIR` | `DOWNLOADDIR=Work:Downloads` | Download folder |

---

## 11. Server options (environment variables)

| Variable | Meaning |
| :--- | :--- |
| `VORTEX_AUTH_TOKEN` | Access token (same as `--auth-token`) |
| `VORTEX_HEADED=1` | Headed mode as server default (same as `--headed`) |
| `VORTEX_USE_PATCHRIGHT=1` | Patchright as server default for "Automatic" (same as `--patchright`) |
| `VORTEX_DISABLE_RUSTWRIGHT=1` | Disable Rustwright for "Automatic" (same as `--no-rustwright`) |
| `VORTEX_ENGINE` | `chromium` (default), `brave`, `firefox`, `camoufox`, `webkit` |
| `VORTEX_ALLOW_FILE_URLS=1` | Allow `file:` addresses again (trusted single-user setups only) |
| `VORTEX_CHROMIUM_SANDBOX=1` | Use the Chromium sandbox (only as a normal user, not as root) |
| `VORTEX_HIDDEN_X11=0` | Turn off the hidden virtual display in headless mode (Linux, since 1.2.8) |
| `VORTEX_FULLHD_JPEG_CAP=85` | Cap the JPEG quality in Full HD to save bandwidth (default: 100, no cap) |
| `VORTEX_CDP_ALLOW_ORIGINS` | Allowed origins for the DevTools interface (default: localhost only) |

The server stores the Amiga's choices in `~/.config/vortexremotebrowser/` (`core_mode.txt`, `headed_mode.txt`, `spoof_profile.txt`). `last_fingerprint.txt` remembers the last combination so Cloudflare cookies can be dropped after a switch.

---

## 12. Updating

* **Server (Linux)**: unpack the new server archive, copy the files over the old installation and run `./install_server.sh` again (it rebuilds the encoder). Then `sudo systemctl restart vortexremotebrowser.service`. `server/deploy_remote.sh` from the repository does the same over SSH on another machine.
* **Docker**: `docker compose pull && docker compose up -d`.
* **Amiga**: replace the program files in the program folder. Settings and the password vault are kept.

---

## 13. Troubleshooting

* **Connection drops immediately**: does the access token match on server and Amiga? The server log then says "invalid authentication token".
* **Hangs when clicking or navigating**: set the browser core to **Playwright** and reconnect.
* **Graphics driver freezes (Linux)**: start the server with `--disable-gpu`.
* **Heavy pages crash (Docker)**: start the container with `--shm-size=2g`.
* **External player does not start, "Requested format is not available"**: yt-dlp needs a JavaScript runtime (Deno 2.3+, Bun 1.2.11+ or Node.js 22+). Run `python -m pip install -U -r requirements.txt` on the server; it installs Deno as well. The server log names the runtime in use.
* **No sound**: check that PulseAudio or PipeWire is running on the server.
* **Show the server log**: `journalctl -u vortexremotebrowser.service -f`.
