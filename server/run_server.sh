#!/usr/bin/env bash
# ==============================================================================
# VortexRemoteBrowser Universal Linux Companion Server - Startup Script
# Automatically adapts to the host hardware (Intel, AMD, Raspberry Pi, ARM64)
# ==============================================================================
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# If running interactively and a systemd service is active, stop it first to prevent port conflicts
if [ -z "${INVOCATION_ID:-}" ]; then
    for svc in vortexremotebrowser.service vortexremotebrowser-cachyos.service vortexremotebrowser.service; do
        if systemctl --user is-active --quiet "$svc" 2>/dev/null; then
            echo "[VortexServer] Stopping background user service $svc..."
            systemctl --user stop "$svc" 2>/dev/null || true
        fi
        if systemctl is-active --quiet "$svc" 2>/dev/null; then
            echo "[VortexServer] Stopping background system service $svc..."
            sudo -n systemctl stop "$svc" 2>/dev/null || systemctl stop "$svc" 2>/dev/null || true
        fi
    done
fi

if [ ! -d ".venv" ]; then
    echo "[VortexServer] Python virtual environment not found!"
    echo "[VortexServer] Please run ./install_server.sh first."
    exit 1
fi

# Ensure native SIMD pixel converter is built
if [ ! -f "fast_pixconv.so" ] || [ "fast_pixconv.c" -nt "fast_pixconv.so" ]; then
    echo "[VortexServer] Compiling native SIMD pixel converter..."
    gcc -O3 -march=native -mtune=native -fopenmp -DHAVE_TURBOJPEG_LZ4 -DHAVE_X11_CAPTURE -shared -fPIC \
        fast_pixconv.c -lturbojpeg -llz4 -lX11 -lXext -lXtst -o fast_pixconv.so 2>/dev/null || \
    gcc -O3 -march=native -mtune=native -fopenmp -DHAVE_TURBOJPEG_LZ4 -shared -fPIC \
        fast_pixconv.c -lturbojpeg -llz4 -o fast_pixconv.so 2>/dev/null || \
    gcc -O3 -march=native -shared -fPIC fast_pixconv.c -o fast_pixconv.so 2>/dev/null || true
fi

export OMP_NUM_THREADS="${OMP_NUM_THREADS:-4}"
ENGINE="${VORTEX_ENGINE:-chromium}"

BROWSER_ARGS=()
SAVED_BIN=""
if [ -f "browser_bin.txt" ]; then
    SAVED_BIN="$(head -n 1 browser_bin.txt | tr -d '\r\n')"
    if [ -n "$SAVED_BIN" ] && [ -x "$SAVED_BIN" ]; then
        BROWSER_ARGS=("--browser-bin" "$SAVED_BIN")
    fi
fi

# Detect if low-power system (Intel Atom, Celeron, Raspberry Pi) to set sensible default resolution
IS_LOW_POWER=false
if [ -f "/sys/firmware/devicetree/base/model" ] && grep -qi "raspberry" /sys/firmware/devicetree/base/model 2>/dev/null; then
    IS_LOW_POWER=true
elif grep -qi "atom\|x5-\|x7-\|celeron\|pentium\|bcm2711" /proc/cpuinfo 2>/dev/null; then
    IS_LOW_POWER=true
fi

if [ "$IS_LOW_POWER" = true ]; then
    DEFAULT_W=1280
    DEFAULT_H=720
    DEFAULT_BITRATE=4000
else
    DEFAULT_W=1920
    DEFAULT_H=1080
    DEFAULT_BITRATE=8000
fi

WIDTH="${VORTEX_WIDTH:-$DEFAULT_W}"
HEIGHT="${VORTEX_HEIGHT:-$DEFAULT_H}"
FPS="${VORTEX_FPS:-60}"
VIDEO_BITRATE="${VORTEX_VIDEO_BITRATE:-$DEFAULT_BITRATE}"
LOG_LEVEL="${VORTEX_LOG_LEVEL:-CRITICAL}"

DISPLAY_ENGINE="$ENGINE"
prev_arg=""
for arg in "$@"; do
    if [ "$prev_arg" = "--engine" ]; then
        DISPLAY_ENGINE="$arg"
        prev_arg=""
    elif [[ "$arg" == --engine=* ]]; then
        DISPLAY_ENGINE="${arg#--engine=}"
    else
        prev_arg="$arg"
    fi
done

if [ "$DISPLAY_ENGINE" != "chromium" ]; then
    BROWSER_ARGS=()
fi

echo "============================================================================"
echo " Starting VortexRemoteBrowser Universal Server"
echo " Resolution: ${WIDTH}x${HEIGHT} @ ${FPS} FPS | Format: YUV420P + 2D Dirty-Rect"
if [ "$DISPLAY_ENGINE" = "firefox" ]; then
    echo " Engine: firefox | Browser: Playwright Firefox"
elif [ "$DISPLAY_ENGINE" = "camoufox" ]; then
    echo " Engine: camoufox | Browser: Camoufox (Stealth Firefox)"
elif [ "$DISPLAY_ENGINE" = "webkit" ]; then
    echo " Engine: webkit | Browser: Playwright WebKit"
elif [ "$DISPLAY_ENGINE" = "brave" ]; then
    echo " Engine: brave | Browser: Brave Browser (CDP)"
else
    echo " Engine: ${DISPLAY_ENGINE} | Browser: ${SAVED_BIN:-System-Default}"
fi
echo " C-Native SIMD + TurboJPEG + LZ4 Pipeline Active"
echo "============================================================================"

exec .venv/bin/python server.py \
    --host 0.0.0.0 \
    --port 7788 \
    --width "$WIDTH" \
    --height "$HEIGHT" \
    --fps "$FPS" \
    --format yuv420p \
    --video-bitrate "$VIDEO_BITRATE" \
    --log-level "$LOG_LEVEL" \
    --jpeg-quality 82 \
    --codec auto \
    --engine "$ENGINE" \
    "${BROWSER_ARGS[@]}" \
    "$@"
