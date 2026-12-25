# VortexRemoteBrowser Universal Linux Companion Server

Der offizielle, universelle Hochleistungs-Server für den **VortexRemoteBrowser (AmigaOS 4.1)**.

[English guide below / Zur englischen Anleitung](#english-guide)

---

## Deutsch

Dieser Server läuft auf jedem modernen Linux-System (x86_64 und ARM64) oder im **Docker-Container** und streamt moderne Webseiten mit voller Audio- und Videobeschleunigung an Ihren Amiga:
* **CachyOS / Arch Linux** (AMD Ryzen, Intel Core)
* **Debian / Ubuntu / Linux Mint**
* **Raspberry Pi OS** (Raspberry Pi 4 und Raspberry Pi 5 64-Bit)
* **Fedora / RHEL**
* **Docker & Docker Compose** (Multi-Arch: `linux/amd64` und `linux/arm64`)

---

### 🚀 Schnellstart & Installation (Nativ)

1. Wechseln Sie in den Ordner `server/`:
2. Führen Sie das universelle Installationsskript aus:
   ```bash
   ./install_server.sh
   ```
   *Das Skript erkennt automatisch Ihre Hardware (Intel, AMD, Raspberry Pi, ARM64) sowie Ihren Paketmanager und konfiguriert alle Treiber optimal.*

3. Starten Sie den Server:
   ```bash
   ./run_server.sh
   ```

4. Tragen Sie die IP-Adresse des Servers im VortexRemoteBrowser auf Ihrem Amiga ein (Standard-Port: **7788**) und klicken Sie auf **Verbinden**.

---

### 🐳 Docker & Docker Compose (Empfohlen für Server / NAS / Raspberry Pi)

Im Verzeichnis `server/` stehen ein Multi-Arch `Dockerfile` (`linux/amd64` und `linux/arm64`), eine `docker-compose.yml` sowie das Build-Skript `build_docker.sh` bereit.

#### Beide Docker-Images bauen:
```bash
./build_docker.sh
# Optional als .tar.gz nach dist/docker/ exportieren:
./build_docker.sh --export
```

#### Starten auf Linux x86_64 (Intel / AMD mit VA-API Beschleunigung):
```bash
docker compose up -d vortex-server
```
*(Oder direkt via: `docker run -d --name vortexremotebrowser-server --shm-size=2g -p 7788:7788 -p 9757:9757 --device /dev/dri:/dev/dri vortexremotebrowser-server:linux-amd64`)*

#### Starten auf Raspberry Pi 4 / 5 (ARM64):
```bash
docker compose --profile rpi up -d vortex-rpi
```
*(Oder direkt via: `docker run -d --name vortexremotebrowser-rpi --shm-size=1g -p 7788:7788 -p 9757:9757 vortexremotebrowser-server:rpi-arm64`)*

#### Starten auf macOS (Docker Desktop – Apple Silicon & Intel):
```bash
docker compose -f docker-compose.macos.yml up -d
```
*(Oder direkt via: `docker run -d --name vortexremotebrowser-macos --shm-size=2g -e VORTEX_PLATFORM=macos -p 7788:7788 -p 9757:9757 vortexremotebrowser-server:macos-arm64`)*

### 🪟 Schnellstart & Installation (Windows 10/11 Nativ mit NVENC / AMF / QSV & WASAPI)

1. Entpacken Sie `VortexRemoteBrowser-1.2.8-Server-Windows.zip` (oder wechseln Sie in `server/`) und starten Sie den Installer in PowerShell:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install_windows.ps1
   ```
   *Richtet `.venv`, `PyAudioWPatch` (WASAPI-Loopback), `ffmpeg`, Browser sowie die Firewall-Freigabe (TCP 7788/9757) ein und nutzt die vorkompilierten `fast_pixconv_avx2.dll` / `fast_pixconv.dll`.*
2. Starten Sie den Server per Doppelklick auf `run_windows.bat` (Details: [README_WINDOWS.md](README_WINDOWS.md)).

### 🍎 Schnellstart & Installation (macOS Nativ mit Apple VideoToolbox)

1. Wechseln Sie in den Ordner `server/` und installieren Sie die macOS-Abhängigkeiten:
   ```bash
   chmod +x install_macos.sh run_macos.sh
   ./install_macos.sh
   ```
   *Installiert über Homebrew `python@3.11`, `ffmpeg`, `jpeg-turbo`, `lz4`, optional `blackhole-2ch` (für Audio via AVFoundation) und kompiliert `fast_pixconv.dylib` mit Apple Clang (`-mcpu=apple-m1` / `-march=native`).*
2. Starten Sie den Server nativ mit Hardware-Encoding (`h264_videotoolbox`):
   ```bash
   ./run_macos.sh
   ```

---

### ⚙️ Features der Universal-Version

* **Vollautomatische Hardware-Erkennung**:
  * **Intel QuickSync & VA-API** (`iHD` / `i965`) für Intel CPUs
  * **AMD Radeon Vulkan & VA-API** für AMD Ryzen APUs / Grafikkarten
  * **Raspberry Pi V3D EGL** Hardware-Rendering
* **Native C-SIMD Pixel-Pipeline**:
  * Nutzt automatisch **AVX2 / FMA / SSE4.1** auf x86_64 bzw. **ARM NEON** auf 64-Bit ARM
  * Extrem verlustarme 2D Dirty-Rect Erkennung mit Turbokompression (LZ4 & TurboJPEG)
* **Audio-Streaming**:
  * Kristallklares Stereo-Audio (44.1 kHz 16-Bit) über PipeWire / PulseAudio (über dieselbe Verbindung wie das Bild)
* **Werbeblocker & Media-Optimierung**:
  * Integriertes uBlock Origin & h264ify Erweiterungen
  * DarkReader für automatischen Dark Mode

#### Flüssige Videos (ab 1.2.8)
Chromiums eigene Bildaufnahme setzt bei Videos wie Twitch etwa alle 4,5 Sekunden kurz aus. Ab 1.2.8 startet der Server Chromium unter Linux deshalb auch im Headless-Modus unsichtbar auf einem virtuellen Bildschirm, ohne Tab- und Adressleiste. Normale Seiten kommen weiter wie bisher. Nur solange ein Video läuft, greift der Server diesen Bildschirm direkt ab und schickt ihn als H.264. Dafür muss `Xvfb` installiert sein. Fehlt es, oder unter Windows, läuft echtes Headless wie früher.
* Abschalten: `VORTEX_HIDDEN_X11=0`
* Der Server nimmt die Video-Bitrate genau so, wie sie im Client eingestellt ist (Regler 1000 bis 20000 kbps). Auf einem X1000 liefen 16000 kbps bei 1080p und 60 Bildern pro Sekunde flüssig, bei rund 18000 stockte das Bild.
* Optional, für volle 60 Bilder pro Sekunde: Ein virtueller Bildschirm auf der Grafikkarte (getestet mit AMD/amdgpu). Die Vorlagen liegen in `contrib/gpu-display/`. Danach `/etc/X11/vortex-gpu-xorg.conf` anlegen und den Dienst `vortexremotebrowser-gpu-display` aktivieren. Ein angeschlossener Monitor zeigt dann das Chromium-Bild. Ohne diesen Dienst nimmt der Server automatisch `Xvfb`.

#### Hinweis / Troubleshooting (Rustwright-CDP-Timeout)
Falls beim Klicken/Navigieren ein `RUSTWRIGHT TIMEOUT DIAGNOSTIC`-Hänger auftritt, lässt sich Rustwright ohne Code-Änderung deaktivieren (Fallback auf Standard-Playwright):
```bash
VORTEX_DISABLE_RUSTWRIGHT=1 ./run_server.sh
# oder direkt: python server.py --no-rustwright
```
Bei manuellem `docker run` für schwere Seiten (z. B. `cnn.com`) bitte immer `--shm-size=2g` mitgeben.

---
---

<a name="english-guide"></a>
## English Guide

The official universal companion server for **VortexRemoteBrowser (AmigaOS 4.1)**.

Runs on any modern Linux distribution (x86_64 and ARM64) or inside **Docker containers**, streaming modern web pages with audio and hardware video acceleration to your AmigaOS 4 machine.

---

### 🚀 Quickstart & Native Installation

1. Open a terminal in the `server/` directory:
2. Run the universal installer:
   ```bash
   ./install_server.sh
   ```
   *Auto-detects CPU/GPU hardware (Intel, AMD, Raspberry Pi, ARM64) and system package managers, configuring drivers and dependencies automatically.*

3. Start the server:
   ```bash
   ./run_server.sh
   ```

4. Configure the server IP address in the Amiga client (default port: **7788**) and click **Connect**.

---

### 🐳 Docker & Docker Compose Setup

A multi-architecture `Dockerfile` (`linux/amd64` and `linux/arm64`), `docker-compose.yml`, and `build_docker.sh` are provided in `server/`.

#### Build Docker Images:
```bash
./build_docker.sh
# Optionally export compressed image archives to dist/docker/:
./build_docker.sh --export
```

#### Run on Linux x86_64 (Intel / AMD with VA-API GPU pass-through):
```bash
docker compose up -d vortex-server
```
*(Or via docker run: `docker run -d --name vortexremotebrowser-server --shm-size=2g -p 7788:7788 -p 9757:9757 --device /dev/dri:/dev/dri vortexremotebrowser-server:linux-amd64`)*

#### Run on Raspberry Pi 4 / 5 (ARM64):
```bash
docker compose --profile rpi up -d vortex-rpi
```
*(Or via docker run: `docker run -d --name vortexremotebrowser-rpi --shm-size=1g -p 7788:7788 -p 9757:9757 vortexremotebrowser-server:rpi-arm64`)*

#### Run on macOS (Docker Desktop – Apple Silicon & Intel):
```bash
docker compose -f docker-compose.macos.yml up -d
```
*(Or via docker run: `docker run -d --name vortexremotebrowser-macos --shm-size=2g -e VORTEX_PLATFORM=macos -p 7788:7788 -p 9757:9757 vortexremotebrowser-server:macos-arm64`)*

### 🪟 Quickstart & Native Installation (Windows 10/11 with NVENC / AMF / QSV & WASAPI)

1. Unpack `VortexRemoteBrowser-1.2.8-Server-Windows.zip` (or open PowerShell in `server/`) and run the Windows installer:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install_windows.ps1
   ```
   *Sets up `.venv`, `PyAudioWPatch` (WASAPI loopback), `ffmpeg`, Chromium/Chrome/Edge, and TCP 7788/9757 firewall rules using the prebuilt `fast_pixconv_avx2.dll` / `fast_pixconv.dll`.*
2. Launch the server by double-clicking `run_windows.bat` (full guide: [README_WINDOWS.md](README_WINDOWS.md)).

### 🍎 Quickstart & Native Installation (macOS with Apple VideoToolbox)

1. Open a terminal in `server/` and run the macOS installer:
   ```bash
   chmod +x install_macos.sh run_macos.sh
   ./install_macos.sh
   ```
   *Installs `python@3.11`, `ffmpeg`, `jpeg-turbo`, `lz4`, and optionally `blackhole-2ch` via Homebrew, and compiles `fast_pixconv.dylib` with Apple Clang (`-mcpu=apple-m1` / `-march=native`).*
2. Launch the native server with hardware encoding (`h264_videotoolbox`):
   ```bash
   ./run_macos.sh
   ```

---

### ⚙️ Server Highlights

* **Hardware Video Acceleration**:
  * Intel QuickSync & VA-API (`iHD` / `i965`)
  * AMD Radeon Vulkan & VA-API
  * Raspberry Pi V3D EGL acceleration
* **Native C-SIMD Pixel Engine**:
  * Utilizes AVX2, SSE4.1, and ARMv8 NEON
  * 2D dirty-rectangle detection and fast LZ4 / TurboJPEG compression
* **Low-Latency Audio Streaming**:
  * 16-bit 44.1 kHz stereo audio via PulseAudio/PipeWire streamed over the main connection
* **Integrated Ad-Blocking & Content Enhancements**:
  * Built-in uBlock Origin & h264ify extensions
  * DarkReader dark mode engine

#### Smooth video (since 1.2.8)
Chromium's own screen capture briefly stalls about every 4.5 seconds on videos such as Twitch. Since 1.2.8 the server on Linux therefore runs Chromium hidden on a virtual display even in headless mode, without tab and address bar. Normal pages work as before. Only while a video plays, the server captures that display directly and sends it as H.264. This needs `Xvfb`. Without it, or on Windows, real headless is used as before.
* Turn off: `VORTEX_HIDDEN_X11=0`
* The server uses the video bitrate exactly as set in the client (slider 1000 to 20000 kbps). On an X1000, 16000 kbps ran smoothly at 1080p and 60 frames per second, at about 18000 the picture stalled.
* Optional, for a full 60 frames per second: a virtual display on the graphics card (tested with AMD/amdgpu). Templates are in `contrib/gpu-display/`. Install `/etc/X11/vortex-gpu-xorg.conf` and enable the `vortexremotebrowser-gpu-display` service. A connected monitor then shows the Chromium picture. Without the service, the server uses `Xvfb` automatically.

#### Troubleshooting (Rustwright CDP Timeout)
If clicking/navigating triggers a `RUSTWRIGHT TIMEOUT DIAGNOSTIC` freeze on your system, you can disable Rustwright and fall back to standard Playwright without editing any code:
```bash
VORTEX_DISABLE_RUSTWRIGHT=1 ./run_server.sh
# or directly: python server.py --no-rustwright
```
