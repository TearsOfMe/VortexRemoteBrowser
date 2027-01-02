# VortexRemoteBrowser 1.30 – High-Performance Headless Web Browser Streaming System
**(Universeller Linux / Windows / macOS Server [AMD/Intel/NVIDIA/Apple Silicon/Raspberry Pi/Docker] $\rightarrow$ AmigaOS 4.1 PowerPC Client)**

[English version below / Zur englischen Version wechseln](#english-version)

---

## Deutsch

📖 **Ausführliche Anleitung:** [docs/ANLEITUNG.md](docs/ANLEITUNG.md) · **User guide:** [docs/GUIDE.md](docs/GUIDE.md)

VortexRemoteBrowser rendert moderne Webseiten über einen Headless Chromium (Playwright / Rustwright + DirectCDP WebSocket) auf einem **universellen Linux-, Windows- oder macOS-Server sowie im Docker-Container** (automatische Hardware-Erkennung für AMD Ryzen Vulkan/AMF, Intel QuickSync VA-API/QSV, NVIDIA NVENC, **Apple VideoToolbox**, Windows D3D11 und Raspberry Pi 3/4/5 V3D) und streamt die Bilddaten hocheffizient komprimiert per **Planar YUV420P + 2D Dirty-Rect + LZ4** bzw. **H.264** an einen nativen **AmigaOS 4.1 PowerPC ReAction-Client**.

---

### Neu in Version 1.30 (Januar 2027)

* **Neue Zählung:** Ab jetzt gilt das auf dem Amiga übliche Schema *Version.Revision*. Auf 1.2.8 folgt daher 1.30, danach 1.31 und so weiter.
* **Downloads starten sofort:** Nach der Dateiauswahl läuft die Übertragung gleich los. Vorher lud der Server erst die ganze Datei. Mit dem Browser-Kern *Patchright* gilt das nur für „Ziel speichern unter“ im Kontextmenü.
* **Download-Manager mit Verlauf:** Laufende, abgeschlossene und abgebrochene Downloads stehen in getrennten Ansichten. Der Verlauf bleibt nach einem Neustart erhalten. Nach einer neuen Verbindung zum Server blieben Downloads manchmal bei 0 % stehen, das ist behoben.
* **Anmeldungen bleiben erhalten:** Auf dem Server abgelegte Anmeldungen für Twitch und Discord überschreiben keine neuere Anmeldung im Browser mehr.
* **Scharfe Schrift in jeder Fenstergröße (Server unter Linux oder Docker):** Das unsichtbare Chromium-Fenster auf dem Server hat jetzt immer genau die Größe des Amiga-Fensters. Die Seite wird 1:1 gezeichnet und nicht mehr vom Client herunterskaliert, auch wenn das Fenster kleiner als Full HD ist. Kein unscharfer Text mehr, ohne das Fenster in der Größe ändern zu müssen.
* **Schärfere Seiten in Full HD:** Bei 1920×1080 fällt die frühere 85-%-Grenze für die JPEG-Qualität normaler Seiten weg.
* **F11-Vollbild:** Taste F11 schaltet in ein echtes Vollbild ohne Fenstertitel, Titelleiste und Bildschirmleiste. Videos laufen darin 1:1 in voller Auflösung.
* **Twitch-Chat im Vollbild:** Im Player-Vollbild erscheint der Chat des Kanals halbdurchsichtig unten rechts über dem Video, sobald die Maus in die Ecke unten rechts fährt, und verschwindet wieder, wenn sie den Chat verlässt. Taste C hält ihn dauerhaft offen, noch einmal C schaltet zurück auf automatisch.
* **Video-Bitrate bis 20.000 kbps:** Der Regler rastet in 500er-Schritten ein, der Server übernimmt den Wert unverändert. Für Full HD auf dem X1000 haben sich 16.000 kbps bewährt.
* **Aufgeräumte Einstellungen:** Der Schalter *Video-Boost* ist entfallen, die Beschriftung des Modus *Automatisch* stimmt wieder.
* **Absturz behoben (X1000/Radeon):** Beim Umschalten in den Vollbildmodus und zurück stürzte der Client im Videodecoder ab. Der Decoder wird jetzt vor dem Neuaufbau des Fensters sauber beendet.
* **Sicherheit:** Downloads über `file://` und `ftp://` sind gesperrt, Download-Cookies gelten nur noch für die jeweilige Seite, der Passwort-Manager füllt nicht mehr aus, wenn die Seite inzwischen auf eine andere Adresse gewechselt ist, und externe Player starten nur noch mit unbedenklichen Adressen.
* **Deutsches Menü:** „Schrift vergrößern/verkleinern“ heißt jetzt „Zoom vergrößern/verkleinern“, weil die ganze Seite gezoomt wird.

### Neu in Version 1.2 bis 1.2.8 (Dezember 2026)

* **Browser-Kern am Amiga wählbar:** In den Einstellungen unter *Server & Streaming* lässt sich zwischen *Automatisch*, *Rustwright (schnell)*, *Patchright (Stealth, Cloudflare)* und *Playwright (kompatibel)* wählen (ToolType `CORE=`). Gilt ab der nächsten Verbindung.
* **Cloudflare:** Patchright-Stealth ohne eigene Fingerprint-Patches und Camoufox als zusätzliche Engine. Seiten wie Ko-fi und Rumble laden mit Patchright + Headed-Modus + Profil *Standard*.
* **Sicherheit:** Optionales Zugangs-Token (`VORTEX_AUTH_TOKEN` / ToolType `AUTHTOKEN`), gesperrte `file:`/`chrome:`/`javascript:`-Adressen, DevTools nur lokal, Passwort-Tresor v2.
* **1.2.8:** Videos (z. B. Twitch) laufen flüssig ohne Mikroruckler, unter Linux und Docker auch im Headless-Modus (braucht `Xvfb`, abschaltbar mit `VORTEX_HIDDEN_X11=0`).
* **1.2.7:** Strg+Klick auf einen Link öffnet ihn in einem neuen Tab (abschaltbar in den Einstellungen).
* **1.2.6:** „Mit Server verbinden“ funktioniert auch nach einem Neustart des Servers wieder (Menüs blieben gesperrt).
* **1.2.5:** Fenster springt beim Start nicht mehr, Seiten nutzen die volle Breite, Headed-Modus und Browser-Kern greifen schon beim ersten Verbinden, und das Android-Profil wird nicht mehr gestaucht.
* **1.2.4:** Kein unscharfes Bild mehr nach dem Laden einer Seite. Der Server hält die Seitengröße jetzt selbst passend zum Amiga-Fenster, man muss das Fenster nicht mehr kurz in der Größe ändern.
* **Fehlerbehebungen** bei Uploads, Downloads, Iconify (Video pausiert, Ton läuft weiter) und im JPEG-Renderer.

### Updates & Fixes (November 2026)

* **WebGL 1 & WebGL 2 Stabilität unter Linux (GPU-Crash-Fix):** Behebt Abstürze des Headless-Chromium-`gpu-process` durch `VaapiVideoDecoder` / `--enable-zero-copy` bei H.264-Webvideos (die zuvor nach 3 Abstürzen in `--use-gl=disabled` führten und WebGL 1 & 2 abschalteten). Hardware-ANGLE-Vulkan (AMD RADV) / GLES-EGL (Intel/RPi) für WebGL 1/2 sowie FFmpeg-`h264_vaapi`-Encoding bleiben dauerhaft aktiv.
* **Multi-Tab-Navigations-Lockup (`net::ERR_ABORTED`) behoben:** Automatisches Akzeptieren von `beforeunload`-Dialogen über Rustwright & DirectCDP, sauberes Abbrechen laufender Navigationen bei Tab-Wechsel/Schließen, automatischer Ersatz feststeckender/geschlossener Tabs (`context.new_page()` + CDP-Re-Attach nach zweimaligem `net::ERR_ABORTED`) sowie vollständiger Tab-Reset beim Client-Reconnect.
* **Nativer Windows 10/11 (x64) Companion-Server:** Eigenständige, vorkompilierte SIMD-DLLs (`fast_pixconv.dll` SSE2 & `fast_pixconv_avx2.dll` AVX2+FMA inkl. statischem `libjpeg-turbo` & `liblz4`, ohne Compiler/VM/WSL), automatisches GPU-H.264 (`h264_nvenc`, `h264_amf`, `h264_qsv`, `h264_mf`, `libx264`), D3D11-ANGLE-Rendering (`--headless=new`), Audio-Streaming via nativem Windows-WASAPI-Loopback (`PyAudioWPatch`) oder VB-Cable DirectShow sowie 1-Klick-Installer (`install_windows.ps1` + `run_windows.bat`). Siehe [server/README_WINDOWS.md](server/README_WINDOWS.md).
* **Zuverlässiges Copy/Paste & Editor-Tastenkürzel auf AmigaOS 4:** Umstellung auf reines `IDCMP_RAWKEY` mit live `WINDOW_InputEvent`/`WINDOW_Qualifier` + `MapRawKey` für zuverlässige `RAmiga`/`LAmiga`/`Ctrl`-Kürzel (`A`/`C`/`X`/`V`/`Z`/`Y`), Maus-Drag-Markierung in `<textarea>`- und TinyMCE-Iframe-Foreneditoren, UTF-8/Latin-1-Clipboard-Sync sowie Fokus-Wiederherstellung bei Rechtsklick-Kontextmenüs.
* **Foren-Login & Cookie-Deduplizierung (z. B. `os4welt.de` / phpBB):** Automatische Bereinigung doppelter Host- und Dot-Domain-Cookies verhindert ungültige Formular-Tokens beim Anmelden.
* **Scrollbar-Drag, Popups & `target="_blank"`-Tabs:** Flüssiges Greifen/Ziehen der Browser-Scrollbar, korrektes Übernehmen von JS-Popups (`window.opener`, `window.close()`) und `target="_blank"`-Links als eigene Tabs.

---

### Systemanforderungen

#### AmigaOS 4.1 Client
* **Betriebssystem:** **AmigaOS 4.1 Final Edition** (Update 1 oder Update 2 empfohlen)
* **Prozessor & Binary-Variante:**
  * **`VortexRemoteBrowser` (Universal PowerPC):** Läuft auf **jedem** AmigaOS-4-System (AmigaOne X5000, A1222/A1222+ Tabor, Sam440ep/Flex, Sam460ex/cr, Pegasos II, AmigaOne XE/SE/µA1, Classic PPC sowie QEMU `pegasos2`/`sam460ex`), inklusive dynamischer AltiVec-Erkennung im Pixel-Renderer.
  * **`VortexRemoteBrowser-AltiVec`:** Optimierte Recompile-Version für **PowerPC-CPUs mit AltiVec** (AmigaOne X1000, PowerMac G4/G5, AmigaOne XE G4).
* **Arbeitsspeicher:** Mindestens **256 MB RAM** (**512 MB+ RAM** für HD-Streams empfohlen).
* **Grafik:** RTG-Grafikkarte (`Picasso96`) mit **24/32-Bit TrueColor** (`Radeon HD` oder `Radeon RX` empfohlen für GPU-Scaling via `CompositeTags()`).
* **Hardware-Videodekodierung (optional):** **`va.library`** (aus *Enhancer Software*) für Hardware-H.264-Dekodierung auf Radeon HD/RX (`UVD`/`VCN`). Ohne `va.library` schaltet der Client automatisch auf den schnellen YUV420p/LZ4-Pfad um.
* **Netzwerk:** Konfiguriertes **Roadshow TCP/IP** (`bsdsocket.library` v4+), LAN (100 Mbit/Gigabit empfohlen) mit Verbindung zum Server (TCP-Port **7788** für Video, Steuerung und Audio; **9757** ist ein optionaler zweiter Port für dasselbe Protokoll).
* **Audio:** Konfiguriertes **AHI** (`ahi.device`, Unit 0) für synchrone 16-Bit-Stereo-Ausgabe.
* **System-Bibliotheken:** Standard AmigaOS 4.1 ReAction-Klassen (`window.class`, `layout.gadget`, `clicktab.gadget`, `listbrowser.gadget`, `chooser.gadget`, `popupmenu.class`, `locale.library`, `icon.library`); optional `codesets.library` (v5/6) für erweiterte Zeichensatzkonvertierung. Alle Codecs (`libavcodec`, `liblz4`, `libjpeg`) sind statisch einkompiliert – keine externen `.so`-Bibliotheken nötig.

#### Rendering-Server (Backend)
* **Hardware:** Beliebiger x86_64/ARM64 Linux-PC, **Windows 10/11 PC (x64)**, Mac (Apple Silicon / Intel) oder **Raspberry Pi 3 / 4 / 5** (min. **1 GB RAM** mit ZRAM auf Pi 3; **2–8 GB RAM** auf Pi 4/5 oder Desktop optimal).
* **Software:** Linux/Windows/macOS mit Python 3.11+, **Rustwright** + Playwright, **Ungoogled-Chromium** / Chrome / Edge (Standard) oder **Firefox**, `pulseaudio`/`pipewire-pulse` (Linux) bzw. `PyAudioWPatch`/VB-Cable (Windows) – oder fertig geflashtes [Raspberry-Pi-SD-Image](server/README_RASPI_IMAGE.md).

---

### Highlights & Features

1. **Hardware-beschleunigtes H.264 Video-Streaming & Dekodierung (va.library + VA-API):**
   - **Eingebettetes FFmpeg (`libavcodec`) auf AmigaOS 4:** Dekodiert H.264 Annex-B Bitstreams direkt in Hardware auf Radeon HD/RX Grafikkarten via `va.library` (`vaPutSurface`) – analog zu Maijestros MPlayer-Architektur.
   - **Hardware-Encoding auf dem Server:** H.264 GPU-Encoding in Echtzeit via `h264_vaapi` (AMD VCN auf Ryzen PRO bzw. Intel QuickSync) bei minimaler Server-CPU-Last (< 3%).
   - **Einstellbare Video-Qualität:**
     - Schieberegler in den Amiga-Einstellungen (`Amiga+1`): **Video-Bitrate von 1.000 bis 20.000 kbps (20 Mbit/s)** in 500er-Schritten.
     - Server-Kommandozeilenoption: `--video-bitrate <kbps>` bzw. Umgebungsvariable `VORTEX_VIDEO_BITRATE`.
   - **Zero-Latency:** Exaktes 1-Sekunden-Keyframe-Intervall (`-g 25`) für sofortigen Sync bei Video-Start und 0 B-Frames (`-bf 0`) für latenzfreie Echtzeitübertragung.
   - **Planar YUV420p (12-Bit) & High-Speed JPEG:** Direkte hardwarenahe Übertragung ohne RGB-Overhead.
   - **Wählbare Framerate (15 / 25 / 30 / 50 / 60 FPS):** Vom Amiga aus flexibel einstellbar via Menü oder Einstellungen.
   - **2D Dirty-Rectangles (`CODEC_LZ4_RECT`):** Für sparsamen Datentransfer bei normalem Web-Browsing.
   - **AVX2 / ARM NEON SIMD-Mikroprädiktor:** Verdoppelt die LZ4-Kompressionsrate bei vollen 8-Bit Farbtiefe ohne CPU-Last auf dem Amiga.
   - **DirectCDP WebSocket Core:** Direkte WebSocket-Screencast-Anbindung ohne Treiber-Overhead.

2. **Native AmigaOS 4 ReAction Benutzeroberfläche:**
   - **Klassisches AmigaOS 4 Look-and-Feel (`VortexRemoteBrowser` & `VortexRemoteBrowser-AltiVec`):** Nahtlose Integration mit Tabs (`clicktab.gadget`), Seiten-Zoom, F11-Vollbild, Screen-Cloning und GPU-Composite-Skalierung.
   - **Mehrsprachige Benutzeroberfläche (Locale):** Vollständige Lokalisierung über `locale.library` (entsprechend der AmigaOS-4-Systemeinstellung in `Prefs/Locale` inklusive automatischem Land-Fallback bei leerer Sprachenliste) mit nativen AmigaOS-Katalogen für Deutsch (`german`/`deutsch`), Englisch (`english`), Französisch (`french`/`francais`), Italienisch (`italian`/`italiano`) und Spanisch (`spanish`/`espanol`) in `catalogs/` (mit optionalem Fallback über `ENV:VortexRemoteBrowser/language`).
   - **Dynamische Breitenanpassung der Schnellwahl-Buttons:** Die Schnellwahl-Leiste nutzt automatisch die gesamte verfügbare Fensterbreite.
   - **Favoriten:** In den Einstellungen (`Amiga+E`) können Lesezeichen und Schnellwahl-Seiten gepflegt werden.

3. **Multi-Tab-Browsing, Media-Kontrolle & Sitzungswiederherstellung:**
   - Echte Tabs über `clicktab.gadget` mit AmigaOS 4 Standard-Bedienung (`Amiga+T` für neuen Tab, `Amiga+W` zum Schließen).
   - **Tab-Persistenz:** Sämtliche geöffneten Tabs, Titel und der aktive Tab werden beim Beenden automatisch in `ENVARC:` gespeichert und beim nächsten Start nahtlos wiederhergestellt.
   - **Video / Audio beim Tab-Wechsel pausieren:** Optionale Einstellung in den Prefs (`Amiga+E`, Standard: Aus), die beim Tab-Wechsel HTML5-`<audio>`/`<video>`, freistehende `new Audio()`-Webradio-Player, Shadow-DOM-Media sowie Web-Audio (`AudioContext`) im Hintergrund-Tab pausiert und beim Zurückwechseln per Klick/Taste fortsetzt.

4. **Download-Manager:**
   - Vollständiger nativer Download-Manager (`Amiga+D`) mit Live-Geschwindigkeitsanzeige, Fortschritt in Prozent, Restzeitschätzung (ETA), Datei- und Ordneröffner.
   - Getrennte Ansichten für laufende, abgeschlossene und abgebrochene Downloads mit Datum; der Verlauf (bis zu 100 Einträge) liegt in `ENVARC:VortexRemoteBrowser/downloads.history`.
   - Fensterposition und -größe des Download-Managers werden dauerhaft in `ENVARC:` gesichert.
   - Saubere Umlaut- und Zeichensatz-Behandlung für Dateinamen.

5. **Passwort-Manager:**
   - Integrierter Passwort-Tresor (`Amiga+K`), verschlüsselt mit ChaCha20 und HMAC-SHA256 (Schlüssel per PBKDF2-SHA256 aus dem Master-Passwort).
   - **Wichtig:** Ohne eigenes Master-Passwort wird nur mit einem im Programm eingebauten Schlüssel verschlüsselt. Das ist lediglich eine Verschleierung; für echten Schutz ein Master-Passwort setzen.
   - Zugangsdaten werden nur auf exakt derselben Domain bzw. deren Subdomains eingefüllt, und nur in Frames gleicher Herkunft (keine fremden Iframes).
   - Benutzername und Passwort per Knopfdruck ins Amiga-Clipboard kopieren.
   - Speicherort in `ENVARC:VortexRemoteBrowser/passwords.enc`.
   - **Twitch-Unterstützung:** Session-Token-Login (`twitch_token.txt`), um Bot-Schranken auf dem Amiga zu umgehen.

6. **Audio-Streaming:**
   - Synchroner 16-Bit Stereo-Audiostream (über dieselbe Verbindung) direkt an AmigaOS 4 AHI (`ahi.device`).

---

### Workbench Icon-ToolTypes & Konfiguration

VortexRemoteBrowser unterstützt die vollständige Konfiguration über standardmäßige AmigaOS 4 **ToolTypes** in den `.info`-Dateien (`VortexRemoteBrowser.info`, `VortexRemoteBrowser-AltiVec.info`).

Um die ToolTypes zu bearbeiten:
1. Klicken Sie das Programm-Icon auf der Workbench an.
2. Wählen Sie im Workbench-Menü **Icons $\rightarrow$ Information...** (oder Tastenkombination **`Rechte Amiga + I`**).
3. Aktivieren Sie die gewünschten ToolTypes durch Entfernen der runden Klammern `(...)` und tragen Sie Ihre Werte ein.

| ToolType | Standard | Beschreibung |
| :--- | :--- | :--- |
| `SERVER=<IP/Host>` | `(SERVER=192.168.178.2)` | IP-Adresse oder Rechnername des Rendering-Servers. |
| `PORT=<Port>` | `(PORT=7788)` | TCP-Port des Rendering-Servers (Standard: `7788`). |
| `AUTHTOKEN=<Token>` | `(AUTHTOKEN=geheim)` | Gemeinsames Geheimnis, wenn der Server mit `--auth-token` / `VORTEX_AUTH_TOKEN` läuft (auch als `auth_token=` in der Prefs-Datei oder `ENV:VortexRemoteBrowser/auth_token`). |
| `CORE=<Kern>` | `(CORE=auto)` | Browser-Kern auf dem Server: `auto`, `rustwright`, `patchright` oder `playwright` (gilt ab der nächsten Verbindung). |
| `SPOOF=<Profil>` | `(SPOOF=default)` | Browser-Profil: `default`, `windows`, `macos`, `linux` oder `android`. |
| `URL=<URL>` | `(URL=https://www.amiga-news.de)` | Startseite beim Starten über das Icon. |
| `STREAMMODE=<Modus>` | `(STREAMMODE=AUTO)` | Streaming-System: `AUTO`, `H264` oder `LZ4` / `DIRTYRECT`. |
| `BITRATE=<kbps>` | `(BITRATE=8000)` | Video-Bitrate für H.264 in kbps (`1000` bis `20000`). |
| `FPS=<Zahl>` | `(FPS=25)` | Ziel-Bildwiederholrate (`15`, `25`, `30`, `50`, `60`). |
| `DARKMODE=<0\|1>` | `(DARKMODE=0)` | Dunkles Erscheinungsbild beim Start erzwingen (`1`=Dark, `0`=Hell). |
| `DOWNLOADDIR=<Pfad>` | `(DOWNLOADDIR=RAM:)` | Standard-Download-Verzeichnis. |

---

### Sicherheit im Netzwerk

Der Server lauscht standardmäßig auf allen Netzwerkschnittstellen (`0.0.0.0`). Ohne Token kann jedes Gerät im LAN den Browser samt eingeloggter Sitzungen steuern. Empfohlen:

* Server mit `--auth-token <geheim>` bzw. `VORTEX_AUTH_TOKEN=<geheim>` starten und denselben Wert im Amiga-Client als ToolType `AUTHTOKEN=` setzen. Ohne Token verhält sich alles wie bisher (alte Clients funktionieren weiter).
* Die Ports 7788, 9757 und 7779 niemals per Portweiterleitung ins Internet freigeben; bei Bedarf mit `--host <LAN-IP>` an eine bestimmte Schnittstelle binden.
* `file://`-URLs sind für Clients gesperrt (nur die eingebaute Startseite ist erlaubt). Für vertrauenswürdige Einzelplatz-Setups lässt sich das mit `VORTEX_ALLOW_FILE_URLS=1` wieder erlauben.
* Chromium läuft standardmäßig ohne Sandbox (Docker/root). Auf Hosts mit funktionierender Sandbox als normaler Benutzer: `VORTEX_CHROMIUM_SANDBOX=1`.

---

### Cloudflare & Bot-Schutz (z. B. Ko-fi, Rumble)

Seiten mit Cloudflare-Challenge erkennen den Standard-Headless-Modus. **Am einfachsten direkt am Amiga:** In den Einstellungen *Browser-Kern* = *Patchright (Stealth, Cloudflare)*, *Browser-Modus* = *Headed* und *Browser-Profil* = *Standard* wählen, speichern und neu verbinden (Schritt für Schritt in [docs/ANLEITUNG.md](docs/ANLEITUNG.md#6-cloudflare-und-bot-schutz)). Hängt eine Seite trotzdem dauerhaft bei „Nur einen Moment…“, hilft oft ein frisches Browser-Profil auf dem Server.

Als Server-Standard (gilt, wenn am Amiga *Automatisch* gewählt ist), jeweils am besten mit `VORTEX_HEADED=1` (Xvfb, echte X11-Maus/Tastatur):

* **Patchright (Chromium):** `pip install patchright`, dann `VORTEX_USE_PATCHRIGHT=1` und `VORTEX_HEADED=1`. Im Stealth-Modus verzichtet der Server auf eigene JS-/CDP-Fingerprint-Patches (User-Agent, Plugins, `navigator.webdriver`) und injiziert auf Challenge-Seiten (HTTP 403/503) sowie im Turnstile-iframe keine Hilfsskripte.
* **Camoufox (Firefox):** `pip install camoufox && python -m camoufox fetch` (ca. 1,3 GB Download), dann `VORTEX_ENGINE=camoufox` und `VORTEX_HEADED=1`. Der Fingerprint wird einmalig erzeugt und in `~/.config/vortexremotebrowser/camoufox_fingerprint.json` gespeichert, damit das `cf_clearance`-Cookie im Profil gültig bleibt (Datei löschen = neue Identität). Optional: `VORTEX_CAMOUFOX_BIN=/pfad/zu/camoufox-bin`. Kein Tab-Audio über die Chromium-Erweiterung; Audio läuft über PulseAudio/PipeWire.

Eine erscheinende Turnstile-Checkbox einfach am Amiga anklicken; das Cookie bleibt danach im persistenten Profil.

### Hinweis / Troubleshooting

* **Rustwright-CDP-Timeout (`RUSTWRIGHT TIMEOUT DIAGNOSTIC`):** Falls beim Klicken oder Navigieren ein Hänger auftritt, lässt sich Rustwright ohne Code-Änderung deaktivieren und auf Standard-Playwright umschalten:
  ```bash
  VORTEX_DISABLE_RUSTWRIGHT=1 ./run_server.sh
  # oder direkt: python server.py --no-rustwright
  ```
* **GPU-Treiber-Freeze unter Linux:** Sollte der Browser bei bestimmten Grafiktreibern einfrieren, hilft ein Start mit `--disable-gpu`.
* **Schwere Webseiten (z. B. `cnn.com`) / Docker-SHM:** Seit Server 1.1 ist das V8-Heap-Limit auf 1536 MB (512 MB auf Low-Power/Pi) angehoben und eine automatische Tab-Crash-Wiederherstellung aktiv. Bei manuellem `docker run` immer `--shm-size=2g` übergeben.

---

### Build & Ausführung

#### 1. Nativ auf Linux-Host (PC, CachyOS, Debian/Ubuntu, Raspberry Pi)
Ein Befehl installiert den Server, richtet den Autostart ein und zeigt die Adresse für den Amiga an. Derselbe Befehl aktualisiert später auf die neueste Version:

```bash
curl -fsSL https://raw.githubusercontent.com/TearsOfMe/VortexRemoteBrowser/main/server/install.sh | bash
```

Von einem anderen Rechner aus über SSH (Linux, macOS, Windows PowerShell):

```bash
ssh -t BENUTZER@SERVER "curl -fsSL https://raw.githubusercontent.com/TearsOfMe/VortexRemoteBrowser/main/server/install.sh | bash"
```

Oder von Hand aus dem Projektordner:
```bash
cd server
./install_server.sh           # Automatische Einrichtung (Treiber & Dependencies)
./run_server.sh               # Server starten (oder ./run_linux.sh im Hauptverzeichnis)
```

#### 2. Nativ auf Windows 10 / 11 (x64 mit NVENC / AMF / QSV / WASAPI & vorkompilierter SIMD-DLL)
```powershell
cd server
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1   # Einrichtung (Python-venv, FFmpeg, Browser, Firewall)
.\run_windows.bat                                                # Oder per Doppelklick starten
```
*(Ausführliche Anleitung: [server/README_WINDOWS.md](server/README_WINDOWS.md))*

#### 3. Nativ auf macOS (Apple Silicon M1–M4 & Intel mit Apple VideoToolbox)
```bash
cd server
chmod +x install_macos.sh run_macos.sh
./install_macos.sh            # Installiert Python 3.11, FFmpeg, TurboJPEG/LZ4 & baut fast_pixconv.dylib
./run_macos.sh                # Startet mit h264_videotoolbox Hardware-Encoding
```

#### 4. Mit Docker oder Docker Compose (Linux x86_64, Raspberry Pi 4/5 & macOS Docker Desktop)
```bash
cd server

# Multi-Arch Docker-Images bauen (inkl. macOS-Images):
./build_docker.sh

# Starten auf Linux x86_64:
docker compose up -d vortex-server

# Starten auf Raspberry Pi 4/5 (ARM64):
docker compose --profile rpi up -d vortex-rpi

# Starten auf macOS (Docker Desktop – Apple Silicon & Intel):
docker compose -f docker-compose.macos.yml up -d
```

#### 5. Client auf AmigaOS 4.1 starten
1. Archiv `VortexRemoteBrowser-1.30-AmigaOS4.lha` (oder das Komplettpaket `VortexRemoteBrowser-1.30-Complete.zip`) auf dem Amiga entpacken (z. B. nach `Work:Internet/VortexRemoteBrowser`).
2. Doppelklick auf `VortexRemoteBrowser` (Universal für alle AmigaOS-4-Systeme) bzw. `VortexRemoteBrowser-AltiVec` (für G4 / G5 / AmigaOne X1000).
3. Server-IP eintragen (oder `Amiga+1` drücken) und auf **Verbinden** klicken.


### Lizenz
VortexRemoteBrowser ist freie Software unter der **GNU General Public License Version 3** (siehe [LICENSE](LICENSE)). Jeder darf das Projekt forken, verändern und weitergeben und ist eingeladen mitzumachen. Veränderte Versionen müssen ebenfalls unter der GPL mit Quellcode weitergegeben werden. Die Lizenzen der enthaltenen Bibliotheken stehen in [amiga-client/LICENSES.txt](amiga-client/LICENSES.txt).

---
---

<a name="english-version"></a>
## English Version

📖 **Full user guide:** [docs/GUIDE.md](docs/GUIDE.md) · **Deutsche Anleitung:** [docs/ANLEITUNG.md](docs/ANLEITUNG.md)

VortexRemoteBrowser 1.30 renders modern websites via headless Chromium (Playwright / Rustwright + DirectCDP WebSocket) on a **universal Linux, Windows, or macOS server or Docker container** (with automatic hardware acceleration for AMD Ryzen Vulkan/AMF, Intel QuickSync VA-API/QSV, NVIDIA NVENC, **Apple VideoToolbox**, Windows D3D11, and Raspberry Pi 3/4/5 V3D) and streams compressed video data using **Planar YUV420P + 2D Dirty-Rect + LZ4** or **H.264** to a native **AmigaOS 4.1 PowerPC ReAction client**.

---

### New in version 1.30 (January 2027)

* **New numbering:** versions now follow the usual Amiga scheme *version.revision*. 1.2.8 is therefore followed by 1.30, then 1.31 and so on.
* **Downloads start right away:** the transfer begins directly after you choose the file name. Before, the server loaded the whole file first. With the *Patchright* core this only applies to "save target as" in the context menu.
* **Download manager with history:** running, completed and cancelled downloads have their own views. The history survives a restart. After a new connection to the server, downloads sometimes stayed at 0 %; this is fixed.
* **Logins are kept:** Twitch and Discord logins stored on the server no longer overwrite a newer login made in the browser.
* **Sharp text at any window size (server on Linux or Docker):** The hidden Chromium window on the server now always has exactly the size of the Amiga window. The page is drawn 1:1 instead of being scaled down by the client, also when the window is smaller than Full HD. No more blurry text, without having to resize the window.
* **Sharper pages at Full HD:** At 1920×1080 the former 85 % JPEG quality cap for normal pages is gone.
* **F11 fullscreen:** F11 switches to a real fullscreen without window title, title bar and screen bar. Videos play 1:1 at full resolution.
* **Twitch chat in fullscreen:** In player fullscreen the channel's chat appears semi-transparently in the lower right corner of the video when the mouse moves into that corner, and disappears again when the mouse leaves the chat. Key C keeps it open; C again switches back to automatic.
* **Video bitrate up to 20,000 kbps:** The slider snaps to 500 kbps steps and the server uses the value as is. 16,000 kbps works well for Full HD on the X1000.
* **Tidier preferences:** The *Video Boost* switch is gone and the *Auto* mode label is correct again.
* **Crash fixed (X1000/Radeon):** Switching to fullscreen and back crashed the client in the video decoder. The decoder is now shut down cleanly before the window is rebuilt.
* **Security:** Downloads via `file://` and `ftp://` are blocked, download cookies only apply to their own site, the password manager no longer fills in when the page has moved to another address, and external players only start with safe addresses.
* **German menu:** the entries now say "Zoom" instead of "Schrift" (font), because the whole page is zoomed.

### New in Version 1.2 to 1.2.8 (December 2026)

* **Browser core selectable on the Amiga:** in the settings under *Server & Streaming* choose *Automatic*, *Rustwright (fast)*, *Patchright (stealth, Cloudflare)* or *Playwright (compatible)* (ToolType `CORE=`). Applies from the next connection.
* **Cloudflare:** Patchright stealth without the server's own fingerprint patches, and Camoufox as an additional engine. Sites such as Ko-fi and Rumble load with Patchright + headed mode + profile *Standard*.
* **Security:** optional access token (`VORTEX_AUTH_TOKEN` / ToolType `AUTHTOKEN`), blocked `file:`/`chrome:`/`javascript:` addresses, DevTools local only, password vault v2.
* **1.2.8:** Videos (e.g. Twitch) play smoothly without micro-stutter, on Linux and Docker also in headless mode (needs `Xvfb`, turn off with `VORTEX_HIDDEN_X11=0`).
* **1.2.7:** Ctrl+click on a link opens it in a new tab (can be switched off in Preferences).
* **1.2.6:** "Connect to server" works again after a server restart (menus stayed locked).
* **1.2.5:** The window no longer jumps at start, pages use the full width, headed mode and browser core apply on the first connect, and the Android profile is no longer squeezed.
* **1.2.4:** No more blurry picture after loading a page. The server now keeps the page size matched to the Amiga window, so there is no need to resize the window anymore.
* **Fixes** for uploads, downloads, iconify (video pauses, sound keeps playing) and the JPEG renderer.

### Updates & Fixes (November 2026)

* **Linux Headless WebGL 1 & WebGL 2 Stability (GPU Crash Fix):** Fixes headless Chromium `gpu-process` crashes triggered by `VaapiVideoDecoder` / `--enable-zero-copy` during H.264 web video playback (which previously caused Chromium to fall back to `--use-gl=disabled` after 3 crashes, disabling WebGL 1 & 2). Hardware ANGLE Vulkan (AMD RADV) / GLES-EGL (Intel/RPi) WebGL 1 & 2 and FFmpeg `h264_vaapi` stream encoding now stay permanently active.
* **Multi-Tab Navigation Lockup (`net::ERR_ABORTED`) Fixed:** Automatically accepts `beforeunload` dialogs via Rustwright & DirectCDP, cancels in-flight navigations on tab switch/close, automatically replaces wedged or closed `Page` instances (`context.new_page()` + CDP screencast re-attach after repeated `net::ERR_ABORTED`), and resets/replaces stuck tabs cleanly on client disconnect/reconnect.
* **Native Windows 10/11 (x64) Companion Server:** Ships prebuilt standalone SIMD DLLs (`fast_pixconv.dll` SSE2 & `fast_pixconv_avx2.dll` AVX2+FMA with statically linked `libjpeg-turbo` & `liblz4`, requiring no compiler/VM/WSL), automatic Windows GPU H.264 encoding (`h264_nvenc`, `h264_amf`, `h264_qsv`, `h264_mf`, `libx264`), D3D11 ANGLE rendering (`--headless=new`), native Windows WASAPI loopback audio (`PyAudioWPatch`) or VB-Cable DirectShow capture, plus 1-click setup (`install_windows.ps1` + `run_windows.bat`). See [server/README_WINDOWS.md](server/README_WINDOWS.md).
* **Reliable AmigaOS 4 Copy/Paste & Forum Editor Shortcuts:** Switched Amiga keyboard input to pure `IDCMP_RAWKEY` with live `WINDOW_InputEvent`/`WINDOW_Qualifier` + `MapRawKey` for reliable `RAmiga`/`LAmiga`/`Ctrl` editing shortcuts (`A`/`C`/`X`/`V`/`Z`/`Y`), mouse-drag selection copy in `<textarea>` and TinyMCE iframe editors, UTF-8/Latin-1 clipboard sync, and caret focus restoration for right-click context menus.
* **Forum Login & Cookie Deduplication (e.g. `os4welt.de` / phpBB):** Automatically deduplicates conflicting host-only vs. dot-domain cookies to prevent invalid form-token errors during login.
* **Scrollbar Drag, Popups & `target="_blank"` Tabs:** Smooth scrollbar thumb grabbing/dragging, proper JS popup adoption (`window.opener`, `window.close()`), and `target="_blank"` links opening as dedicated tabs.

---

### System Requirements

#### AmigaOS 4.1 Client
* **Operating System:** **AmigaOS 4.1 Final Edition** (Update 1 or Update 2 recommended)
* **CPU & Executable Selection:**
  * **`VortexRemoteBrowser` (Universal PowerPC):** Runs on **every** AmigaOS 4 system (AmigaOne X5000, A1222/A1222+ Tabor, Sam440ep/Flex, Sam460ex/cr, Pegasos II, AmigaOne XE/SE/µA1, Classic PPC, and QEMU `pegasos2`/`sam460ex`), with runtime AltiVec detection for the pixel renderer.
  * **`VortexRemoteBrowser-AltiVec`:** Dedicated AltiVec build for **G4 / G5 / AmigaOne X1000** systems.
* **Memory:** Minimum **256 MB RAM** (**512 MB+ RAM** recommended for HD streams).
* **Graphics:** RTG graphics card (`Picasso96`) with **24/32-bit TrueColor** (**Radeon HD** or **Radeon RX** recommended for hardware scaling via `CompositeTags()`).
* **Hardware Video Decoding (optional):** **`va.library`** (*Enhancer Software*) for hardware H.264 decoding on Radeon HD/RX (`UVD`/`VCN`). Without `va.library`, the client automatically uses the fast YUV420p/LZ4 path.
* **Network:** Configured **Roadshow TCP/IP** (`bsdsocket.library` v4+), Ethernet LAN recommended, reachable on TCP port **7788** (video, control and audio; **9757** is an optional second port for the same protocol).
* **Audio:** Configured **AHI** (`ahi.device`, Unit 0) for synchronized 16-bit stereo audio.
* **System Libraries:** Standard AmigaOS 4.1 ReAction classes (`window.class`, `layout.gadget`, `clicktab.gadget`, `listbrowser.gadget`, `chooser.gadget`, `popupmenu.class`, `locale.library`, `icon.library`); optional `codesets.library` (v5/6) for extended charset conversion. All codecs (`libavcodec`, `liblz4`, `libjpeg`) are statically linked — no external `.so` files required.

#### Rendering Server (Backend)
* **Hardware:** Any x86_64/ARM64 Linux PC, **Windows 10/11 PC (x64)**, Mac (Apple Silicon / Intel), or **Raspberry Pi 3 / 4 / 5** (1 GB RAM minimum with ZRAM on Pi 3; 2–8 GB RAM optimal).
* **Software:** Linux/Windows/macOS with Python 3.11+, **Rustwright** + Playwright, **Ungoogled-Chromium** / Chrome / Edge (default) or **Firefox**, `pulseaudio`/`pipewire-pulse` (Linux) or `PyAudioWPatch`/VB-Cable (Windows) — or ready-to-flash [Raspberry Pi SD images](server/README_RASPI_IMAGE.md).

---

### Highlights & Features

1. **Hardware-Accelerated H.264 Video Streaming & Decoding (va.library + VA-API):**
   - **Embedded FFmpeg (`libavcodec`) on AmigaOS 4:** Decodes H.264 Annex-B bitstreams directly in hardware on Radeon HD/RX graphics cards using `va.library` (`vaPutSurface`).
   - **Server-Side Hardware Encoding:** Real-time GPU encoding via `h264_vaapi` (AMD VCN on Ryzen PRO or Intel QuickSync) with low CPU usage (< 3%).
   - **Adjustable Video Quality:**
     - Bitrate slider in Amiga settings (`Amiga+1`): **1,000 to 20,000 kbps (20 Mbit/s)** in 500 kbps steps.
     - Server CLI parameter: `--video-bitrate <kbps>` or environment variable `VORTEX_VIDEO_BITRATE`.
   - **Zero-Latency:** 1-second keyframe interval (`-g 25`) for quick video start and 0 B-frames (`-bf 0`) for real-time delivery.
   - **Planar YUV420p (12-bit) & High-Speed JPEG:** Direct transmission without RGB conversion overhead.
   - **Selectable Frame Rates (15 / 25 / 30 / 50 / 60 FPS):** Configurable from the Amiga menu or settings window.
   - **2D Dirty-Rectangles (`CODEC_LZ4_RECT`):** Efficient bandwidth usage during general web browsing.
   - **AVX2 / ARM NEON SIMD Predictor:** Improves LZ4 compression ratio at full 8-bit depth without extra Amiga CPU load.
   - **DirectCDP WebSocket Core:** Low-overhead direct screencast connection.

2. **Native AmigaOS 4 ReAction GUI:**
   - **Classic AmigaOS 4 Look-and-Feel (`VortexRemoteBrowser` & `VortexRemoteBrowser-AltiVec`):** ReAction tabs (`clicktab.gadget`), page zoom, F11 fullscreen, screen cloning, and GPU composite scaling.
   - **Multilingual Support (Locale):** Complete localization via `locale.library` (following the AmigaOS 4 `Prefs/Locale` system setting, including automatic country fallback when the preferred languages list is empty) with native AmigaOS catalogs for English (`english`), German (`german`/`deutsch`), French (`french`/`francais`), Italian (`italian`/`italiano`), and Spanish (`spanish`/`espanol`) in `catalogs/` (with optional fallback via `ENV:VortexRemoteBrowser/language`).
   - **Dynamic Quick Link Layout:** Toolbar buttons scale to use available window width.
   - **Bookmarks & Quick Links:** Managed in preferences (`Amiga+E`).

3. **Multi-Tab Browsing, Media Control & Session Persistence:**
   - Tabs via `clicktab.gadget` using standard shortcuts (`Amiga+T` for new tab, `Amiga+W` to close).
   - **Session Restore:** Open tabs, URLs, and active index are stored in `ENVARC:` on exit and restored upon restart.
   - **Pause Video / Audio on Tab Switch:** Optional preference (`Amiga+E`, default: Off) that pauses background `<audio>`/`<video>`, detached `new Audio()` web radio players, Shadow DOM media, and Web Audio (`AudioContext`), resuming on click/keypress when switching back.

4. **Download Manager:**
   - Native Download Manager (`Amiga+D`) displaying download speed, progress percentage, ETA, and buttons to open files or folders.
   - Separate views for running, completed and cancelled downloads with date; the history (up to 100 entries) is stored in `ENVARC:VortexRemoteBrowser/downloads.history`.
   - Window position and size are remembered across sessions in `ENVARC:`.
   - Proper character set / umlaut conversion for filenames.

5. **Password Manager:**
   - Credential vault (`Amiga+K`) encrypted with ChaCha20 + HMAC-SHA256 (key derived via PBKDF2-SHA256 from the master password).
   - **Important:** without a custom master password the vault only uses a key built into the program, which is obfuscation, not protection. Set a master password.
   - Credentials are filled only on the exact saved domain or its subdomains, and only into same-origin frames.
   - Copy username and password to Amiga clipboard.
   - Saved securely in `ENVARC:VortexRemoteBrowser/passwords.enc`.
   - **Twitch Support:** Login token import (`twitch_token.txt`) to bypass bot verification challenges.

6. **Audio Streaming:**
   - Low-latency 16-bit 44.1 kHz stereo audio streamed over the same connection directly to AmigaOS 4 AHI (`ahi.device`).

---

### Workbench Icon ToolTypes & Configuration

VortexRemoteBrowser supports configuration via standard AmigaOS 4 **ToolTypes** in `.info` files (`VortexRemoteBrowser.info`, `VortexRemoteBrowser-AltiVec.info`):

1. Click the application icon on Workbench.
2. Select **Icons $\rightarrow$ Information...** from Workbench menu (or press **`Right Amiga + I`**).
3. Remove parentheses `(...)` to activate a ToolType and save.

| ToolType | Default | Description |
| :--- | :--- | :--- |
| `SERVER=<IP/Host>` | `(SERVER=192.168.178.2)` | Server IP address or hostname. |
| `PORT=<Port>` | `(PORT=7788)` | Server TCP port (default: `7788`). |
| `AUTHTOKEN=<token>` | `(AUTHTOKEN=secret)` | Shared secret when the server runs with `--auth-token` / `VORTEX_AUTH_TOKEN` (also `auth_token=` in the prefs file or `ENV:VortexRemoteBrowser/auth_token`). |
| `CORE=<core>` | `(CORE=auto)` | Browser core on the server: `auto`, `rustwright`, `patchright` or `playwright` (applies from the next connection). |
| `SPOOF=<profile>` | `(SPOOF=default)` | Browser profile: `default`, `windows`, `macos`, `linux` or `android`. |
| `URL=<URL>` | `(URL=https://www.amiga-news.de)` | Default homepage on startup. |
| `STREAMMODE=<Mode>` | `(STREAMMODE=AUTO)` | Stream format: `AUTO`, `H264`, or `LZ4` / `DIRTYRECT`. |
| `BITRATE=<kbps>` | `(BITRATE=8000)` | Video bitrate for H.264 in kbps (`1000` to `20000`). |
| `FPS=<Number>` | `(FPS=25)` | Target frame rate (`15`, `25`, `30`, `50`, `60`). |
| `DARKMODE=<0\|1>` | `(DARKMODE=0)` | Force dark appearance (`1`=Dark, `0`=Light). |
| `DOWNLOADDIR=<Path>` | `(DOWNLOADDIR=RAM:)` | Default download path. |

---

### Network Security

The server listens on all interfaces (`0.0.0.0`) by default. Without a token, any device on the LAN can control the browser including its logged-in sessions. Recommended:

* Start the server with `--auth-token <secret>` / `VORTEX_AUTH_TOKEN=<secret>` and set the same value as ToolType `AUTHTOKEN=` in the Amiga client. Without a token everything behaves as before (old clients keep working).
* Never forward ports 7788, 9757 or 7779 to the internet; bind to one interface with `--host <LAN IP>` if needed.
* `file://` URLs are blocked for clients (only the built-in start page is allowed). Re-enable for trusted single-user setups with `VORTEX_ALLOW_FILE_URLS=1`.
* Chromium runs without its sandbox by default (Docker/root). On hosts where the sandbox works for a normal user, set `VORTEX_CHROMIUM_SANDBOX=1`.

---

### Cloudflare & Bot Protection (e.g. Ko-fi, Rumble)

Sites behind a Cloudflare challenge detect the default headless mode. **Easiest on the Amiga:** in the settings choose *Browser Core* = *Patchright (stealth, Cloudflare)*, *Browser Mode* = *headed* and *Browser Profile* = *Standard*, save and reconnect (step by step in [docs/GUIDE.md](docs/GUIDE.md#6-cloudflare-and-bot-protection)). If a site still hangs at "Just a moment…", a fresh browser profile on the server often helps.

As a server default (used when the Amiga is set to *Automatic*), each best combined with `VORTEX_HEADED=1` (Xvfb, real X11 mouse/keyboard input):

* **Patchright (Chromium):** `pip install patchright`, then `VORTEX_USE_PATCHRIGHT=1` and `VORTEX_HEADED=1`. In stealth mode the server skips its own JS/CDP fingerprint patches (User-Agent, plugins, `navigator.webdriver`) and injects no helper scripts into challenge pages (HTTP 403/503) or the Turnstile iframe.
* **Camoufox (Firefox):** `pip install camoufox && python -m camoufox fetch` (about 1.3 GB), then `VORTEX_ENGINE=camoufox` and `VORTEX_HEADED=1`. The fingerprint is generated once and stored in `~/.config/vortexremotebrowser/camoufox_fingerprint.json` so the `cf_clearance` cookie in the profile stays valid (delete the file for a new identity). Optional: `VORTEX_CAMOUFOX_BIN=/path/to/camoufox-bin`. No Chromium tab-audio extension; audio goes through PulseAudio/PipeWire.

If a Turnstile checkbox appears, just click it on the Amiga; the cookie then stays in the persistent profile.

### Troubleshooting

* **Rustwright CDP Timeout (`RUSTWRIGHT TIMEOUT DIAGNOSTIC`):** If clicking or navigating triggers a freeze on your system, disable Rustwright and fall back to standard Playwright without editing any code:
  ```bash
  VORTEX_DISABLE_RUSTWRIGHT=1 ./run_server.sh
  # or directly: python server.py --no-rustwright
  ```
* **Linux GPU Driver Freeze:** If Chromium freezes on certain GPU drivers, try launching with `--disable-gpu`.
* **Heavy Websites (e.g. `cnn.com`) / Docker SHM:** Since 1.1 the server raises the V8 JS heap limit to 1536 MB (512 MB on low-power/Pi) and automatically recovers crashed tabs without dropping the Amiga session. When using `docker run` manually, always pass `--shm-size=2g`.

---

### Build & Run Instructions

#### 1. Native on Linux Host (PC, CachyOS, Debian/Ubuntu, Raspberry Pi)
One command installs the server, makes it start at boot and shows the address for the Amiga. The same command later updates to the newest version:

```bash
curl -fsSL https://raw.githubusercontent.com/TearsOfMe/VortexRemoteBrowser/main/server/install.sh | bash
```

From another computer over SSH (Linux, macOS, Windows PowerShell):

```bash
ssh -t USER@SERVER "curl -fsSL https://raw.githubusercontent.com/TearsOfMe/VortexRemoteBrowser/main/server/install.sh | bash"
```

Or by hand from the project folder:
```bash
cd server
./install_server.sh           # Run once: detects hardware & installs drivers
./run_server.sh               # Starts the server (or ./run_linux.sh from repo root)
```

#### 2. Native on Windows 10 / 11 (x64 with NVENC / AMF / QSV / WASAPI & prebuilt SIMD DLL)
```powershell
cd server
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1   # Installs venv, FFmpeg, browser, firewall rule
.\run_windows.bat                                                # Or double-click run_windows.bat
```
*(Full Windows guide: [server/README_WINDOWS.md](server/README_WINDOWS.md))*

#### 3. Native on macOS (Apple Silicon M1–M4 & Intel with Apple VideoToolbox)
```bash
cd server
chmod +x install_macos.sh run_macos.sh
./install_macos.sh            # Installs Python 3.11, FFmpeg, TurboJPEG/LZ4 & compiles fast_pixconv.dylib
./run_macos.sh                # Launches with h264_videotoolbox hardware encoding
```

#### 4. Using Docker or Docker Compose (Linux x86_64, Raspberry Pi 4/5 & macOS Docker Desktop)
```bash
cd server

# Build multi-architecture Docker images (incl. macOS targets):
./build_docker.sh

# Run on Linux x86_64 (Intel / AMD):
docker compose up -d vortex-server

# Run on Raspberry Pi 4/5 (ARM64):
docker compose --profile rpi up -d vortex-rpi

# Run on macOS (Docker Desktop – Apple Silicon & Intel):
docker compose -f docker-compose.macos.yml up -d
```

#### 5. Starting the Client on AmigaOS 4.1
1. Unpack `VortexRemoteBrowser-1.30-AmigaOS4.lha` (or the full package `VortexRemoteBrowser-1.30-Complete.zip`) on your Amiga (e.g. into `Work:Internet/VortexRemoteBrowser`).
2. Double-click `VortexRemoteBrowser` (universal for all AmigaOS 4 machines) or `VortexRemoteBrowser-AltiVec` (for G4 / G5 / AmigaOne X1000).
3. Enter your Linux/Docker server IP (or press `Amiga+1`) and click **Connect**.

### License
VortexRemoteBrowser is free software under the **GNU General Public License version 3** (see [LICENSE](LICENSE)). Anyone may fork, change and share it, and contributions are welcome. Changed versions must also be shared under the GPL with their source code. The licenses of the included libraries are listed in [amiga-client/LICENSES.txt](amiga-client/LICENSES.txt).
