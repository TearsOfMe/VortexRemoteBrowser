# VortexRemoteBrowser 1.30 – Anleitung

[English version](GUIDE.md)

VortexRemoteBrowser besteht aus zwei Teilen:

* **Server** (Linux, Windows, macOS, Docker oder Raspberry Pi): Er startet Chromium, rendert die Webseiten und streamt das Bild zum Amiga.
* **Client** (AmigaOS 4.1): Er zeigt den Stream an und schickt Maus, Tastatur, Uploads und Downloads an den Server.

Inhalt:

1. [Server installieren](#1-server-installieren)
2. [Client auf dem Amiga installieren](#2-client-auf-dem-amiga-installieren)
3. [Erste Verbindung](#3-erste-verbindung)
4. [Wichtige Einstellungen](#4-wichtige-einstellungen)
5. [Browser-Kern und Headed-Modus](#5-browser-kern-und-headed-modus)
6. [Cloudflare und Bot-Schutz](#6-cloudflare-und-bot-schutz)
7. [Netzwerk absichern (Zugangs-Token)](#7-netzwerk-absichern-zugangs-token)
8. [Passwort-Manager](#8-passwort-manager)
9. [Uploads und Downloads](#9-uploads-und-downloads)
10. [ToolTypes](#10-tooltypes)
11. [Server-Optionen (Umgebungsvariablen)](#11-server-optionen-umgebungsvariablen)
12. [Aktualisieren](#12-aktualisieren)
13. [Fehlerbehebung](#13-fehlerbehebung)

---

## 1. Server installieren

### Linux (PC, Debian/Ubuntu, Arch/CachyOS, Raspberry Pi)

Ein Befehl installiert den Server, richtet den Autostart ein und zeigt die Adresse für den Amiga an. Derselbe Befehl aktualisiert später auf die neueste Version:

```bash
curl -fsSL https://raw.githubusercontent.com/TearsOfMe/VortexRemoteBrowser/main/server/install.sh | bash
```

Von einem anderen Rechner aus über SSH (Linux, macOS, Windows PowerShell):

```bash
ssh -t BENUTZER@SERVER "curl -fsSL https://raw.githubusercontent.com/TearsOfMe/VortexRemoteBrowser/main/server/install.sh | bash"
```

Eine bestimmte Version installierst du mit `| bash -s -- --version 1.30`, entfernen geht mit `| bash -s -- --uninstall`. Das Browser-Profil bleibt dabei erhalten.

Von Hand geht es so:

```bash
unzip VortexRemoteBrowser-1.30-Server-Linux.zip
cd Server-Linux
./install_server.sh     # installiert Abhängigkeiten, Chromium und baut den SIMD-Encoder
./run_server.sh         # startet den Server
```

Als Dienst, der beim Booten startet:

```bash
sudo cp vortexremotebrowser.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now vortexremotebrowser.service
```

Optionen für den Dienst (siehe [Abschnitt 11](#11-server-optionen-umgebungsvariablen)) legst du am besten in einer eigenen Drop-in-Datei ab, damit sie Updates überstehen:

```bash
sudo systemctl edit vortexremotebrowser.service
# im Editor z. B.:
# [Service]
# Environment=VORTEX_AUTH_TOKEN=meingeheimnis
sudo systemctl restart vortexremotebrowser.service
```

### Docker

```bash
cd server
docker compose up -d
```

`docker-compose.yml` enthält auskommentierte Beispiele, etwa für `VORTEX_AUTH_TOKEN`. Bei manuellem `docker run` immer `--shm-size=2g` angeben.

### Windows 10/11

`VortexRemoteBrowser-1.30-Server-Windows.zip` entpacken, `install_windows.ps1` in PowerShell ausführen und danach `run_windows.bat` starten. Details stehen in [server/README_WINDOWS.md](../server/README_WINDOWS.md).

### Ports

| Port | Zweck |
| :--- | :--- |
| 7788 | Hauptport für den Amiga-Client |
| 9757 | Zweiter Port mit demselben Protokoll |
| 7779 | HTTP-Relay für externe Videoplayer |

Diese Ports nur im Heimnetz verwenden und **nie** per Portweiterleitung ins Internet freigeben.

---

## 2. Client auf dem Amiga installieren

1. `VortexRemoteBrowser-1.30-AmigaOS4.lha` entpacken, zum Beispiel nach `Work:Internet/VortexRemoteBrowser`.
2. Das passende Programm wählen:
   * `VortexRemoteBrowser`: Universal-Version für alle AmigaOS-4-Rechner
   * `VortexRemoteBrowser-G4`: für G4-Prozessoren mit AltiVec
   * `VortexRemoteBrowser-X1000`: für die AmigaOne X1000
3. Für H.264-Video wird `va.library` benötigt. Ohne sie läuft der klassische LZ4-Modus.

---

## 3. Erste Verbindung

1. Programm per Doppelklick starten.
2. Beim ersten Start fragt der Client nach der Server-Adresse, zum Beispiel `192.168.178.2:7788`.
3. Auf **Verbinden** klicken. Der Server startet den Browser erst, wenn sich ein Client verbindet. Das dauert beim ersten Mal ein paar Sekunden.

Die Server-Adresse lässt sich jederzeit in den Einstellungen unter **Server & Streaming** ändern.

---

## 4. Wichtige Einstellungen

Das Einstellungsfenster öffnest du über das Menü („Voreinstellungen…“).

**Reiter „Server & Streaming“**

* **Server IP / Host** und **Port**
* **Video-Streaming**:
  * *Auto* nutzt bei Videos H.264, sonst LZ4.
  * *Nur Dirty-Rect / LZ4* ist der klassische Modus.
  * *Nur H.264* streamt dauerhaft als Video.
* **Bitrate** (1000 bis 20000 kbps in 500er-Schritten, Standard 8000) und **FPS**: Bei langsamem Netz oder Rechner die Werte senken. Auf einem X1000 liefen 16000 kbps bei 1080p und 60 FPS flüssig.
* **Browser-Modus**: Headed-Modus an oder aus (siehe Abschnitt 5).
* **Browser-Kern**: Automatisch, Rustwright, Patchright oder Playwright (siehe Abschnitt 5).

**Reiter „Schrift & Zeichensatz“**

* **Browser-Profil (Spoofing)**: Legt fest, welches Betriebssystem der Browser Webseiten meldet (Windows, macOS, Linux, Android). **Standard** meldet das echte System des Servers und ist für Seiten mit Bot-Schutz die beste Wahl.

Mit **Speichern** bleiben die Einstellungen dauerhaft erhalten (ENVARC:). **Benutzen** übernimmt sie nur für die laufende Sitzung.

### Vollbild, Zoom und Twitch-Chat (ab 1.30)

* **F11** zeigt die Seite im Vollbild ohne Titelzeile und Leisten. Nochmal F11 schaltet zurück.
* **Amiga und +, - oder 0** vergrößert, verkleinert oder setzt den Zoom der ganzen Seite zurück.
* **Twitch-Chat**: Ist der Twitch-Player im Vollbild, öffnet sich der Chat, wenn die Maus in die Ecke unten rechts fährt, und schließt sich beim Verlassen. Taste **C** hält ihn offen oder stellt auf Automatik zurück.

---

## 5. Browser-Kern und Headed-Modus

Ab Version 1.2.1 kannst du am Amiga wählen, wie der Server Chromium steuert:

| Browser-Kern | Wofür |
| :--- | :--- |
| **Automatisch (Server-Einstellung)** | Der Server entscheidet anhand seiner Startoptionen. So verhalten sich auch ältere Clients. |
| **Rustwright (schnell)** | Schnellster Kern mit DirectCDP. Gut für den Alltag. |
| **Patchright (Stealth, Cloudflare)** | Verbirgt die typischen Spuren der Fernsteuerung. Zusammen mit dem Headed-Modus am besten gegen Cloudflare. |
| **Playwright (kompatibel)** | Klassischer Kern, falls die anderen Probleme machen. |

**Browser-Modus „Headed“**: Chromium läuft auf dem Server in einem unsichtbaren virtuellen Bildschirm (Xvfb) statt headless. Webseiten erkennen den Browser dadurch schwerer als automatisiert. Das braucht etwas mehr CPU und RAM.

Wichtig:

* Beide Einstellungen gelten **ab der nächsten Verbindung**. Nach dem Ändern einmal trennen und neu verbinden.
* Der Client schickt Kern, Headed-Modus und Browser-Profil bei jeder Verbindung an den Server. Die Auswahl am Amiga hat Vorrang vor der Server-Einstellung. Nur bei **Automatisch** gilt die Server-Einstellung.
* Patchright muss auf dem Server installiert sein (`pip install patchright`, im venv des Servers). Fehlt es, fällt der Server automatisch auf Rustwright oder Playwright zurück und schreibt eine Warnung ins Log.
* Für ein ToolType oder die Prefs-Datei: `CORE=auto|rustwright|patchright|playwright`.
* Am besten bleibst du bei einem Kern. Das Cloudflare-Cookie `cf_clearance` passt nur zu dem Browser, mit dem es erworben wurde. Wechselst du Kern, Headed-Modus oder Browser-Profil, verwirft der Server dieses Cookie automatisch. Auf Seiten mit Cloudflare kommt die Prüfung dann einmal neu.

---

## 6. Cloudflare und Bot-Schutz

Manche Seiten (zum Beispiel ko-fi.com oder rumble.com) zeigen „Nur einen Moment…“ und laden nicht weiter. So kommst du durch:

1. **Browser-Kern** auf **Patchright (Stealth, Cloudflare)** stellen.
2. **Browser-Modus** auf **Headed** stellen.
3. **Browser-Profil (Spoofing)** auf **Standard** stellen. Ein vorgetäuschtes Betriebssystem macht Cloudflare eher misstrauisch.
4. Speichern, trennen und neu verbinden.
5. Erscheint ein Kästchen „Bestätigen Sie, dass Sie ein Mensch sind“, klickst du es am Amiga an. Das Cookie bleibt danach im Browser-Profil des Servers gespeichert.

Hilft das nicht:

* **Altes Browser-Profil**: Ein über lange Zeit gewachsenes Profil, zum Beispiel aus anderen Browsern oder alten Installationen, kann Cloudflare dauerhaft misstrauisch machen. Dann hilft ein frisches Profil. Dienst stoppen, `~/.config/vortexremotebrowser/chromium_profile` umbenennen und den Dienst wieder starten. Achtung: Danach musst du dich auf Webseiten im Server-Browser neu anmelden. Die Passwörter im Amiga-Passwort-Manager bleiben erhalten.
* **Camoufox** (Firefox mit angepasstem Fingerprint) als Alternative: Auf dem Server `pip install camoufox && python -m camoufox fetch` ausführen (etwa 1,3 GB) und dann mit `VORTEX_ENGINE=camoufox` und `VORTEX_HEADED=1` starten. Camoufox ist langsamer als Chromium und hat kein Tab-Audio über die Chromium-Erweiterung.

---

## 7. Netzwerk absichern (Zugangs-Token)

Ohne Token kann jedes Gerät im Heimnetz den Server-Browser samt eingeloggter Sitzungen steuern. Empfohlen ist ein gemeinsames Geheimnis:

* **Server**: mit `--auth-token <geheim>` oder `VORTEX_AUTH_TOKEN=<geheim>` starten.
* **Amiga**: dasselbe Geheimnis als ToolType `AUTHTOKEN=<geheim>` eintragen. Alternativ geht `auth_token=` in der Prefs-Datei oder `ENV:VortexRemoteBrowser/auth_token`.

Ohne Token verhält sich alles wie bisher. Der Server schreibt dann eine Warnung ins Log, wenn er auf allen Schnittstellen lauscht.

Weitere Schutzmaßnahmen sind automatisch aktiv:

* `file:`-, `chrome:`-, `devtools:`- und `javascript:`-Adressen sind vom Client aus gesperrt.
* Die DevTools-Schnittstelle von Chromium ist nur vom Server selbst erreichbar.

---

## 8. Passwort-Manager

* Beim Absenden eines Login-Formulars fragt der Client, ob er das Passwort speichern soll.
* Gespeicherte Logins werden auf passenden Seiten automatisch eingetragen, aber nur auf derselben Domain und ihren Subdomains.
* Den Passwort-Manager öffnest du über das Menü oder per Klick auf das Favicon der Seite.
* Lege ein **Master-Passwort** fest. Ohne Master-Passwort ist der Tresor nur mit einem eingebauten Schlüssel verschlüsselt.
* Ab Version 1.2 nutzt der Tresor ein stärkeres Format (v2). Alte Tresore werden weiterhin gelesen und beim nächsten Speichern umgestellt.

---

## 9. Uploads und Downloads

* **Upload**: Klickst du auf einer Webseite auf „Datei auswählen“, öffnet sich ein Amiga-Dateirequester. Währenddessen pausiert der Stream. Dateien über 4 GB werden abgelehnt.
* **Download**: Downloads landen im eingestellten Download-Ordner (Standard `RAM:`). Wahlweise fragt der Client jedes Mal nach dem Ziel. Der Download-Manager (Amiga+D) zeigt laufende, abgeschlossene und abgebrochene Downloads in getrennten Ansichten. Der Verlauf bleibt nach einem Neustart erhalten, *Liste leeren* löscht die Einträge der gewählten Ansicht, nicht die Dateien. Unvollständige Downloads und Schreibfehler werden als Fehler gemeldet.
* **Ikonifizieren**: Ist das Fenster ikonifiziert oder verborgen, pausiert das Video, der Ton läuft weiter.

---

## 10. ToolTypes

Alle Einstellungen lassen sich auch als ToolTypes im Programm-Icon setzen (Icon anklicken, dann Amiga+I).

| ToolType | Beispiel | Bedeutung |
| :--- | :--- | :--- |
| `SERVER` | `SERVER=192.168.178.2` | Server-Adresse |
| `PORT` | `PORT=7788` | Server-Port |
| `AUTHTOKEN` | `AUTHTOKEN=geheim` | Zugangs-Token (Abschnitt 7) |
| `CORE` | `CORE=patchright` | Browser-Kern: `auto`, `rustwright`, `patchright`, `playwright` |
| `SPOOF` | `SPOOF=default` | Browser-Profil: `default`, `windows`, `macos`, `linux`, `android` |
| `URL` | `URL=https://www.amiga-news.de` | Startseite |
| `STREAMMODE` | `STREAMMODE=AUTO` | `AUTO`, `H264` oder `LZ4` |
| `BITRATE` | `BITRATE=8000` | H.264-Bitrate in kbps (1000 bis 20000) |
| `FPS` | `FPS=25` | Bildrate (15, 25, 30, 50, 60) |
| `DARKMODE` | `DARKMODE=1` | Dunkles Design |
| `DOWNLOADDIR` | `DOWNLOADDIR=Work:Downloads` | Download-Ordner |

---

## 11. Server-Optionen (Umgebungsvariablen)

| Variable | Bedeutung |
| :--- | :--- |
| `VORTEX_AUTH_TOKEN` | Zugangs-Token (wie `--auth-token`) |
| `VORTEX_HEADED=1` | Headed-Modus als Server-Standard (wie `--headed`) |
| `VORTEX_USE_PATCHRIGHT=1` | Patchright als Server-Standard für „Automatisch“ (wie `--patchright`) |
| `VORTEX_DISABLE_RUSTWRIGHT=1` | Rustwright für „Automatisch“ abschalten (wie `--no-rustwright`) |
| `VORTEX_ENGINE` | `chromium` (Standard), `brave`, `firefox`, `camoufox`, `webkit` |
| `VORTEX_ALLOW_FILE_URLS=1` | `file:`-Adressen wieder erlauben (nur für vertrauenswürdige Einzelplatz-Setups) |
| `VORTEX_CHROMIUM_SANDBOX=1` | Chromium-Sandbox nutzen (nur als normaler Benutzer, nicht als root) |
| `VORTEX_HIDDEN_X11=0` | Unsichtbaren virtuellen Bildschirm im Headless-Modus abschalten (Linux, ab 1.2.8) |
| `VORTEX_FULLHD_JPEG_CAP=85` | JPEG-Qualität in Full HD begrenzen, spart Bandbreite (Standard: 100, keine Grenze) |
| `VORTEX_CDP_ALLOW_ORIGINS` | Erlaubte Herkunft für die DevTools-Schnittstelle (Standard: nur localhost) |

Die Auswahl vom Amiga speichert der Server in `~/.config/vortexremotebrowser/` (`core_mode.txt`, `headed_mode.txt`, `spoof_profile.txt`). In `last_fingerprint.txt` merkt er sich die zuletzt genutzte Kombination, um Cloudflare-Cookies nach einem Wechsel zu verwerfen.

---

## 12. Aktualisieren

* **Server (Linux)**: Neues Server-Archiv entpacken, die Dateien über die alte Installation kopieren und `./install_server.sh` erneut ausführen (baut den Encoder neu). Danach `sudo systemctl restart vortexremotebrowser.service`. Mit `server/deploy_remote.sh` aus dem Repository geht das auch per SSH auf einen anderen Rechner.
* **Docker**: `docker compose pull && docker compose up -d`.
* **Amiga**: Die Programmdateien im Programmordner ersetzen. Einstellungen und Passwort-Tresor bleiben erhalten.

---

## 13. Fehlerbehebung

* **Verbindung wird sofort getrennt**: Stimmt das Zugangs-Token auf Server und Amiga überein? Im Server-Log steht dann „invalid authentication token“.
* **Hänger beim Klicken oder Navigieren**: Browser-Kern auf **Playwright** stellen und neu verbinden.
* **Grafiktreiber friert ein (Linux)**: Server mit `--disable-gpu` starten.
* **Schwere Seiten stürzen ab (Docker)**: Container mit `--shm-size=2g` starten.
* **Externer Player startet nicht, „Requested format is not available“**: yt-dlp braucht eine JavaScript-Laufzeit (Deno ab 2.3, Bun ab 1.2.11 oder Node.js ab 22). Auf dem Server `python -m pip install -U -r requirements.txt` ausführen, das installiert auch Deno. Das Server-Log nennt die verwendete Laufzeit.
* **Kein Ton**: Prüfen, ob auf dem Server PulseAudio oder PipeWire läuft.
* **Server-Log ansehen**: `journalctl -u vortexremotebrowser.service -f`.
