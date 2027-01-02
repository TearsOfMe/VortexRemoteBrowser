#!/usr/bin/env bash
# ==============================================================================
# VortexRemoteBrowser server: one-command installer and updater for Linux
# (Debian, Ubuntu, Raspberry Pi OS, Arch, CachyOS, Fedora and relatives)
#
# On the server itself:
#   curl -fsSL https://raw.githubusercontent.com/TearsOfMe/VortexRemoteBrowser/main/server/install.sh | bash
#
# From another computer over SSH (Linux, macOS, Windows PowerShell):
#   ssh -t USER@SERVER "curl -fsSL https://raw.githubusercontent.com/TearsOfMe/VortexRemoteBrowser/main/server/install.sh | bash"
#
# Options (after "bash -s --"):
#   --version 1.30    install this release instead of the newest one
#   --uninstall       remove the service and the program, keep the browser profile
#
# Running it again updates an existing installation in place. Settings, logins
# and the browser profile in ~/.config/vortexremotebrowser are never touched.
# ==============================================================================
set -euo pipefail

REPO="TearsOfMe/VortexRemoteBrowser"
SERVICE="vortexremotebrowser.service"
UNIT="/etc/systemd/system/$SERVICE"
TMP_DIR=""

say()  { printf '\n\033[1m[+] %s\033[0m\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die()  { printf '\n[!] %s\n' "$*" >&2; exit 1; }

as_root() { if [ "$(id -u)" -eq 0 ]; then "$@"; else sudo "$@"; fi; }

# Runs a command as the user who owns the server, from the server's folder.
as_owner() {
    if [ "$(id -un)" = "$OWNER" ]; then
        (cd "$DIR" && HOME="$OWNER_HOME" "$@")
    else
        as_root runuser -u "$OWNER" -- env HOME="$OWNER_HOME" sh -c 'cd "$1" && shift && exec "$@"' sh "$DIR" "$@"
    fi
}

home_of() { getent passwd "$1" | cut -d: -f6; }

unit_value() { sed -n "s/^$1=//p" "$UNIT" 2>/dev/null | tail -n 1; }

install_packages() {
    say "Installing system packages"
    local distro="" like=""
    if [ -r /etc/os-release ]; then
        distro="$(. /etc/os-release; echo "${ID:-}")"
        like="$(. /etc/os-release; echo "${ID_LIKE:-}")"
    fi
    if command -v apt-get >/dev/null; then
        local pkgs=(curl ca-certificates gcc libc6-dev python3 python3-dev python3-venv libturbojpeg0-dev liblz4-dev
                    libx11-dev libxext-dev libxtst-dev xvfb pulseaudio-utils ffmpeg
                    fonts-liberation fonts-dejavu-core fonts-noto-color-emoji
                    libgl1-mesa-dri libgles2 libegl1 mesa-va-drivers mesa-vulkan-drivers)
        # A desktop with PipeWire brings its own PulseAudio service; do not replace it.
        dpkg -s pipewire-pulse >/dev/null 2>&1 || pkgs+=(pulseaudio)
        # Ubuntu's "chromium" package is only a snap, which a service can not use.
        case "$distro" in debian|raspbian) pkgs+=(chromium) ;; esac
        as_root env DEBIAN_FRONTEND=noninteractive apt-get update -qq </dev/null
        as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-upgrade --no-install-recommends "${pkgs[@]}" </dev/null
    elif command -v pacman >/dev/null; then
        local pkgs=(curl gcc python libjpeg-turbo lz4 libx11 libxext libxtst xorg-server-xvfb libpulse ffmpeg
                    ttf-liberation ttf-dejavu noto-fonts-emoji mesa chromium)
        pacman -Qq pipewire-pulse >/dev/null 2>&1 || pkgs+=(pulseaudio)
        as_root pacman -S --needed --noconfirm "${pkgs[@]}" </dev/null ||
            die "pacman could not install the packages. Update the system with 'sudo pacman -Syu' and run this again."
    elif command -v dnf >/dev/null; then
        # python3-devel: a new Fedora Python may have no ready-made wheels yet, so pip builds them.
        local pkgs=(curl gcc python3 python3-devel libjpeg-turbo-devel zlib-ng-compat-devel turbojpeg-devel lz4-devel libX11-devel libXext-devel libXtst-devel
                    xorg-x11-server-Xvfb pulseaudio-utils liberation-fonts dejavu-sans-fonts
                    google-noto-emoji-color-fonts mesa-dri-drivers mesa-vulkan-drivers chromium)
        rpm -q pulseaudio >/dev/null 2>&1 || pkgs+=(pipewire-pulseaudio)
        as_root dnf install -y "${pkgs[@]}" </dev/null
    else
        die "No supported package manager found (apt, pacman or dnf). System: ${distro:-unknown} ${like}"
    fi
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "Python 3.10 or newer is required."
}

download_release() {
    say "Downloading the server"
    TMP_DIR="$(mktemp -d)"
    chmod 755 "$TMP_DIR"
    trap 'rm -rf "$TMP_DIR"' EXIT

    local api="https://api.github.com/repos/$REPO/releases/latest"
    [ -n "$VERSION" ] && api="https://api.github.com/repos/$REPO/releases/tags/v${VERSION#v}"
    curl -fsSL "$api" -o "$TMP_DIR/release.json" </dev/null || die "GitHub did not answer, or there is no such release."

    python3 - "$TMP_DIR" <<'PY'
import hashlib, json, os, sys, urllib.request, zipfile

tmp = sys.argv[1]
with open(os.path.join(tmp, "release.json"), encoding="utf-8") as fh:
    release = json.load(fh)
asset = next((a for a in release["assets"] if a["name"].endswith("-Server-Linux.zip")), None)
if asset is None:
    sys.exit("[!] This release has no Linux server package.")
path = os.path.join(tmp, "server.zip")
urllib.request.urlretrieve(asset["browser_download_url"], path)
digest = asset.get("digest") or ""
if digest.startswith("sha256:"):
    with open(path, "rb") as fh:
        if hashlib.sha256(fh.read()).hexdigest() != digest[7:]:
            sys.exit("[!] The download is damaged (wrong checksum). Please try again.")
with zipfile.ZipFile(path) as zf:
    zf.extractall(tmp)
with open(os.path.join(tmp, "version"), "w") as fh:
    fh.write(release["tag_name"].lstrip("v"))
PY
    [ -f "$TMP_DIR/Server-Linux/server.py" ] || die "The package has an unexpected layout."
    NEW_VERSION="$(cat "$TMP_DIR/version")"
    info "Version $NEW_VERSION"
    # The package holds a library built on another computer. It is rebuilt here for this CPU.
    rm -f "$TMP_DIR/Server-Linux/fast_pixconv.so"
    chmod -R a+rX "$TMP_DIR/Server-Linux"
}

# Finds the existing installation or decides where a new one goes.
choose_target() {
    UPDATE=0
    if [ -f "$UNIT" ]; then
        UPDATE=1
        DIR="$(unit_value WorkingDirectory)"
        OWNER="$(unit_value User)"
        OWNER="${OWNER:-root}"
        [ -n "$DIR" ] && as_root test -f "$DIR/server.py" || die "$UNIT exists, but its folder '$DIR' holds no server."
        info "Existing installation: $DIR (user $OWNER)"
    else
        if (exec 3<>/dev/tcp/127.0.0.1/7788) 2>/dev/null; then
            die "Port 7788 is already in use, maybe by a Docker container. Stop that server first."
        fi
        if [ "$(id -u)" -ne 0 ]; then
            OWNER="$(id -un)"
        elif [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
            OWNER="$SUDO_USER"
        else
            # Chromium should not run as root, so a root login gets a user for the server.
            OWNER=vortex
            id "$OWNER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$OWNER"
        fi
        DIR="$(home_of "$OWNER")/vortexremotebrowser"
        info "New installation: $DIR (user $OWNER)"
    fi
    OWNER_HOME="$(home_of "$OWNER")"
    OWNER_GROUP="$(id -gn "$OWNER")"
}

copy_files() {
    say "Installing into $DIR"
    if [ "$UPDATE" = 1 ]; then
        as_root systemctl stop "$SERVICE"
        as_root cp -p "$DIR/server.py" "$DIR/server.py.bak"
        info "The old server.py is kept as server.py.bak"
    fi
    as_root install -d -o "$OWNER" -g "$OWNER_GROUP" "$DIR"
    as_root rm -f "$DIR/fast_pixconv.so"
    as_root cp -R "$TMP_DIR/Server-Linux/." "$DIR/"
    # Only the files that were just copied, not everything the user may keep in the folder
    as_root sh -c 'cd "$1" && for f in *; do chown -R "$2" "$3/$f"; done' sh \
        "$TMP_DIR/Server-Linux" "$OWNER:$OWNER_GROUP" "$DIR"
    as_root chmod +x "$DIR/run_server.sh" "$DIR/install_server.sh"
}

setup_python() {
    say "Installing the Python packages (this can take a few minutes)"
    as_root test -x "$DIR/.venv/bin/python" || as_owner python3 -m venv .venv </dev/null
    as_owner .venv/bin/python -m pip install --quiet --upgrade pip </dev/null
    as_owner .venv/bin/python -m pip install --quiet --upgrade -r requirements.txt </dev/null
}

setup_browser() {
    say "Setting up the browser"
    local bin="" b
    bin="$(as_root head -n 1 "$DIR/browser_bin.txt" 2>/dev/null | tr -d '\r\n' || true)"
    if [ -z "$bin" ] || ! as_root test -x "$bin"; then
        bin=""
        for b in /usr/bin/ungoogled-chromium /usr/bin/chromium /usr/bin/chromium-browser /usr/bin/google-chrome-stable /usr/bin/google-chrome; do
            # A snap wrapper does not work in a system service.
            if [ -x "$b" ] && ! readlink -f "$b" | grep -q snap && ! { head -c 2000 "$b" | grep -aq /snap/; }; then
                bin="$b"
                break
            fi
        done
    fi
    if [ -z "$bin" ]; then
        info "No system Chromium found, downloading one (about 180 MB)"
        as_root "$DIR/.venv/bin/python" -m playwright install-deps chromium </dev/null ||
            info "Some browser libraries could not be installed."
        as_owner .venv/bin/python -m playwright install chromium </dev/null
        bin="$(as_owner sh -c 'ls -d "$HOME"/.cache/ms-playwright/chromium-*/chrome-linux*/chrome 2>/dev/null | tail -n 1')"
        [ -n "$bin" ] || die "No usable browser could be installed."
    fi
    as_owner sh -c 'echo "$1" > browser_bin.txt' sh "$bin"
    info "$bin"
}

setup_service() {
    say "Starting the service"
    if [ "$UPDATE" = 0 ]; then
        local uid
        uid="$(id -u "$OWNER")"
        as_root tee "$UNIT" >/dev/null <<UNIT_EOF
[Unit]
Description=VortexRemoteBrowser Universal Server for AmigaOS 4
After=network-online.target sound.target user@$uid.service
Wants=network-online.target user@$uid.service

[Service]
Type=simple
User=$OWNER
WorkingDirectory=$DIR
Environment=PYTHONUNBUFFERED=1
Environment=XDG_RUNTIME_DIR=/run/user/$uid
EnvironmentFile=-/etc/default/vortexremotebrowser
ExecStart=$DIR/run_server.sh
KillMode=mixed
TimeoutStopSec=15
Restart=always
RestartSec=2
Nice=-5

[Install]
WantedBy=multi-user.target
UNIT_EOF
        # Sound needs the user's runtime folder, also when nobody is logged in.
        as_root loginctl enable-linger "$OWNER" || true
    fi
    as_root systemctl daemon-reload
    as_root systemctl enable --quiet "$SERVICE"
    as_root systemctl restart "$SERVICE"

    local i
    for i in $(seq 1 60); do
        if (exec 3<>/dev/tcp/127.0.0.1/7788) 2>/dev/null; then return 0; fi
        sleep 1
    done
    as_root journalctl -u "$SERVICE" -n 30 --no-pager || true
    die "The server did not start. The messages above show why."
}

show_result() {
    local ip
    ip="$(ip -4 route get 192.0.2.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' || true)"
    [ -n "$ip" ] || ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
    [ -n "$ip" ] || ip="<IP address of this computer>"
    cat <<DONE

============================================================================
  VortexRemoteBrowser server $NEW_VERSION is running and starts on every boot.

  Enter this address on the Amiga:   $ip   (port 7788)

  Status:     systemctl status vortexremotebrowser
  Settings:   /etc/default/vortexremotebrowser (for example VORTEX_FPS=30)
  Update:     run the same command again
============================================================================
DONE
    if as_root sh -c 'command -v ufw >/dev/null && ufw status | grep -q "^Status: active"'; then
        info "The firewall ufw is active. Open the ports for your home network only, for example:"
        info "  sudo ufw allow from ${ip%.*}.0/24 to any port 7779,7788,9757 proto tcp"
    elif command -v firewall-cmd >/dev/null && as_root firewall-cmd --state >/dev/null 2>&1; then
        info "The firewall firewalld is active. Open the ports in your home zone, for example:"
        info "  sudo firewall-cmd --permanent --add-port={7779,7788,9757}/tcp && sudo firewall-cmd --reload"
    fi
    info "Use the server in your home network only and do not forward its ports to the internet."
}

uninstall() {
    [ -f "$UNIT" ] || die "VortexRemoteBrowser is not installed as a service here."
    DIR="$(unit_value WorkingDirectory)"
    say "Removing the service and $DIR"
    as_root systemctl disable --now "$SERVICE" || true
    as_root rm -f "$UNIT"
    as_root systemctl daemon-reload
    # Only a folder that really holds the server is deleted.
    if [ -n "$DIR" ] && [ "$DIR" != / ] && as_root test -f "$DIR/server.py" &&
       as_root test -f "$DIR/run_server.sh" && ! as_root test -e "$DIR/.git"; then
        as_root rm -rf -- "$DIR"
    else
        info "The folder was left alone: $DIR"
    fi
    info "The browser profile in ~/.config/vortexremotebrowser was kept."
}

main() {
    VERSION=""
    local action=install
    while [ $# -gt 0 ]; do
        case "$1" in
            --version) [ $# -ge 2 ] || die "--version needs a number, for example 1.30"; VERSION="$2"; shift 2 ;;
            --uninstall) action=uninstall; shift ;;
            *) die "Unknown option: $1" ;;
        esac
    done

    [ "$(uname -s)" = Linux ] || die "This installer is for Linux. Windows: install_windows.ps1, macOS: install_macos.sh."
    case "$(uname -m)" in x86_64|aarch64) ;; *) die "A 64-bit system is required (x86_64 or ARM64)." ;; esac
    [ -d /run/systemd/system ] || die "systemd is required. In a container use the Docker image instead."
    if [ "$(id -u)" -ne 0 ]; then
        command -v sudo >/dev/null || die "Please run this as root, or install sudo."
        if { : </dev/tty; } 2>/dev/null; then
            sudo -v </dev/tty || die "sudo did not accept the password, or this user may not use sudo."
        else
            sudo -n true 2>/dev/null || die "sudo needs a password, but there is no terminal. Over SSH use 'ssh -t'."
        fi
    fi

    if [ "$action" = uninstall ]; then
        uninstall
        return
    fi
    printf 'VortexRemoteBrowser server installer\n'
    choose_target
    install_packages
    download_release
    copy_files
    setup_python
    setup_browser
    setup_service
    show_result
}

# Everything is in functions, so a broken download never runs half a script.
main "$@"
