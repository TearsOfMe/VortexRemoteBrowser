#!/usr/bin/env python3
"""
VortexRemoteBrowser - CachyOS HP EliteDesk 805 G6 (AMD Ryzen PRO / Radeon Vega) Edition
- Specially tuned for Full HD (1920x1080) @ 25 FPS streaming to AmigaOS 4.1 PowerPC
- Uses C-native AVX2 + OpenMP + libturbojpeg + liblz4 pipeline (encode_jpeg_to_frame_packet)
- Streams 12-bpp Planar YUV420P with 2D Dirty-Rect (CODEC_LZ4_RECT) & full-frame LZ4
- Captures real browser audio via PipeWire/PulseAudio virtual sink (full Chromium + ozone-headless)
  and streams 44100Hz S16BE Stereo PCM to AmigaOS 4 AHI (ahi.device)
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import atexit
import base64
import concurrent.futures
import ctypes
try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore
import gc
import hmac
import importlib.util
import getpass
import glob
import hashlib
import html
import inspect
import io
import logging
import os
import platform
import queue
import re
import select
import shutil
import signal
import stat
import socket
import subprocess
import struct
import sys
import tempfile
import threading
import time
import urllib.request

_IS_WINDOWS: bool = (platform.system() == "Windows")
_SUBPROC_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if _IS_WINDOWS else 0
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set, Tuple, Union
from urllib.parse import parse_qs, quote_plus, unquote, urlencode, urljoin, urlparse

import json
import lz4.block
from PIL import Image

try:
    import websockets
    _HAS_WEBSOCKETS = True
except ImportError:
    websockets = None  # type: ignore
    _HAS_WEBSOCKETS = False

from playwright.async_api import (
    async_playwright as _playwright_async,
    Browser,
    BrowserContext,
    Page,
    Download,
    CDPSession,
    Frame,
)

if TYPE_CHECKING:  # annotation-only import (module uses `from __future__ import annotations`)
    from playwright.async_api import FileChooser

_PERSISTENT_CONTEXT_TYPES_LIST: List[Any] = [BrowserContext]
try:
    from rustwright.async_api import (
        async_playwright as _rustwright_async,
        BrowserContext as _RustwrightBrowserContext,
    )
    _HAS_RUSTWRIGHT = True
    _PERSISTENT_CONTEXT_TYPES_LIST.append(_RustwrightBrowserContext)
except ImportError:
    _rustwright_async = None
    _HAS_RUSTWRIGHT = False

try:
    from patchright.async_api import (
        async_playwright as _patchright_async,
        BrowserContext as _PatchrightBrowserContext,
    )
    _HAS_PATCHRIGHT = True
    _PERSISTENT_CONTEXT_TYPES_LIST.append(_PatchrightBrowserContext)
except ImportError:
    _patchright_async = None
    _HAS_PATCHRIGHT = False

_PERSISTENT_CONTEXT_TYPES = tuple(_PERSISTENT_CONTEXT_TYPES_LIST)

try:
    # Camoufox: Firefox build with C++-level fingerprint spoofing (pip install camoufox[geoip]; python -m camoufox fetch)
    from camoufox.async_api import AsyncNewBrowser as _camoufox_new_browser
    from camoufox.fingerprints import generate_fingerprint as _camoufox_generate_fingerprint
    _HAS_CAMOUFOX = True
except Exception:
    _camoufox_new_browser = None
    _camoufox_generate_fingerprint = None
    _HAS_CAMOUFOX = False

# ============================================================================
# Protocol Constants (matching common/protocol.h with #pragma pack(push, 2))
# ============================================================================
MSG_FRAME             = 0x01
MSG_INPUT             = 0x02
MSG_DOWNLOAD_START    = 0x03
MSG_DOWNLOAD_RESPONSE = 0x04
MSG_DOWNLOAD_CHUNK    = 0x05
MSG_DOWNLOAD_COMPLETE = 0x06
MSG_AUDIO             = 0x07
MSG_NAV_UPDATE        = 0x08
MSG_CONTEXT_MENU      = 0x09
MSG_PAGE_PROGRESS     = 0x0A
MSG_CLIPBOARD         = 0x0B
MSG_UPLOAD_REQUEST    = 0x0C
MSG_UPLOAD_RESPONSE   = 0x0D
MSG_UPLOAD_CHUNK      = 0x0E
MSG_PASSWORD_SAVE     = 0x0F
MSG_SERVER_INFO       = 0x10
MSG_TAB_SYNC          = 0x11

TAB_SYNC_ADD          = 1
TAB_SYNC_CLOSE        = 2
TAB_SYNC_SWITCH       = 3
VB_MAX_TABS           = 16

FMT_ARGB32 = 1
FMT_RGB565 = 2

FMT_YUV420P = 3


def _fullhd_jpeg_cap() -> int:
    """Upper JPEG quality for the Chromium screencast at Full HD (>= 1.5 MP).
    Used to be a hard 85; now 100 (no cap) unless VORTEX_FULLHD_JPEG_CAP says otherwise."""
    try:
        return max(20, min(100, int(os.environ.get("VORTEX_FULLHD_JPEG_CAP", "100"))))
    except ValueError:
        return 100


CODEC_RAW       = 0
CODEC_LZ4       = 1
CODEC_LZ4_SLICE = 2
CODEC_JPEG      = 3
CODEC_LZ4_RECT       = 4
CODEC_H264           = 5
CODEC_LZ4_MULTI_RECT = 6

STREAM_VIDEO_AUTO      = 0
STREAM_VIDEO_DIRTYRECT = 1
STREAM_VIDEO_H264      = 2

INPUT_CLICK      = 1
INPUT_MOUSE_MOVE = 2
INPUT_WHEEL      = 3
INPUT_KEY_DOWN   = 4
INPUT_KEY_UP     = 5
INPUT_GOTO_URL   = 6
INPUT_MOUSE_DOWN = 7
INPUT_MOUSE_UP   = 8

STRUCT_MSG_FRAME        = struct.Struct(">BHHBBI")
STRUCT_SLICE_HDR        = struct.Struct(">HH")
STRUCT_RECT_HDR         = struct.Struct(">HHHH")
STRUCT_MSG_INPUT_BODY   = struct.Struct(">BxhhhH512s")
STRUCT_MSG_DL_START     = struct.Struct(">BIQ256s")
STRUCT_MSG_DL_RESP_BODY = struct.Struct(">IBx")
STRUCT_MSG_DL_CHUNK     = struct.Struct(">BII")
STRUCT_MSG_DL_COMPLETE  = struct.Struct(">BI")
STRUCT_MSG_AUDIO        = struct.Struct(">BHBBII")
STRUCT_MSG_NAV_UPDATE   = struct.Struct(">BI512s128s")
STRUCT_MSG_CTX_MENU     = struct.Struct(">B512s128s512s")
STRUCT_MSG_PROGRESS     = struct.Struct(">BBx64s")
STRUCT_MSG_UPLOAD_REQ   = struct.Struct(">BII256s")
STRUCT_MSG_UPLOAD_RESP  = struct.Struct(">IIBB256s")
STRUCT_MSG_UPLOAD_CHUNK = struct.Struct(">BII")
STRUCT_MSG_PASSWORD_SAVE = struct.Struct(">B256s128s128s")
STRUCT_MSG_SERVER_INFO   = struct.Struct(">B64s")
STRUCT_MSG_TAB_SYNC      = struct.Struct(">BBBHHH512s128s")

DOWNLOAD_CHUNK_SIZE = 64 * 1024
AUDIO_SAMPLE_RATE   = 44100
AUDIO_CHANNELS      = 2
AUDIO_CHUNK_BYTES   = 8192  # ~46ms of 44100Hz 16-bit stereo PCM (CD quality)
AUDIO_SINK_NAME     = "vortexremotebrowser_sink"

_LOG_LEVEL_STR = os.environ.get("VORTEX_LOG_LEVEL", "CRITICAL").upper()
_LOG_LEVEL = getattr(logging, _LOG_LEVEL_STR, logging.CRITICAL)
logging.basicConfig(
    level=_LOG_LEVEL,
    format="[%(asctime)s] [VortexServer] %(levelname)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("VortexServer")
logger.setLevel(_LOG_LEVEL)

AMIGA_RAWKEY_MAP = {
    0x40: "Space",
    0x41: "Backspace",
    0x42: "Tab",
    0x43: "Enter",
    0x44: "Enter",
    0x45: "Escape",
    0x46: "Delete",
    0x48: "PageUp",
    0x49: "PageDown",
    0x4C: "ArrowUp",
    0x4D: "ArrowDown",
    0x4E: "ArrowRight",
    0x4F: "ArrowLeft",
    0x50: "F1",
    0x51: "F2",
    0x52: "F3",
    0x53: "F4",
    0x54: "F5",
    0x55: "F6",
    0x56: "F7",
    0x57: "F8",
    0x58: "F9",
    0x59: "F10",
    0x70: "Home",
    0x71: "End",
}


# ============================================================================
# Dynamic Power Profile Management via powerprofilesctl (Performance on Activity)
# ============================================================================
class CPUGovernorManager:
    """Manages CPU power scaling profile via 'powerprofilesctl' (NOT cpufreq).
    Switches the system power profile to 'performance' when an Amiga client connects,
    and restores the previous profile (e.g. 'balanced' or 'power-saver') when clients
    disconnect or on shutdown.
    """
    def __init__(self, enabled: bool = True):
        self.enabled = enabled and (platform.system() == "Linux")
        self.prev_profile: Optional[str] = None
        self.active_count = 0
        self.is_performance = False
        self._lock = asyncio.Lock()

        if self.enabled:
            cur = self.read_current_profile()
            if not cur:
                self.enabled = False
                logger.debug("[CPU Power] powerprofilesctl not available or inactive.")

    @staticmethod
    def read_current_profile() -> Optional[str]:
        try:
            res = subprocess.run(
                ["powerprofilesctl", "get"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except Exception:
            pass
        return None

    def set_profile(self, profile_name: str) -> bool:
        if not self.enabled:
            return False
        try:
            res = subprocess.run(
                ["powerprofilesctl", "set", profile_name],
                check=False,
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            return res.returncode == 0
        except Exception:
            return False

    async def client_connected(self) -> None:
        if not self.enabled:
            return
        async with self._lock:
            self.active_count += 1
            if self.active_count == 1 and not self.is_performance:
                cur = self.read_current_profile()
                if cur and not self.prev_profile:
                    self.prev_profile = cur
                if self.set_profile("performance"):
                    self.is_performance = True
                    logger.info("[CPU Power] Amiga client active -> powerprofilesctl switched to 'performance' (was '%s')", self.prev_profile or "default")
                else:
                    logger.debug("[CPU Power] Could not set powerprofilesctl to performance")

    async def client_disconnected(self) -> None:
        if not self.enabled:
            return
        async with self._lock:
            self.active_count = max(0, self.active_count - 1)
            if self.active_count == 0 and self.is_performance:
                restored_to = self.prev_profile or "balanced"
                self.restore()
                logger.info("[CPU Power] No active clients -> powerprofilesctl restored to '%s'", restored_to)

    def restore(self) -> None:
        if self.is_performance:
            target = self.prev_profile if (self.prev_profile and self.prev_profile != "performance") else "balanced"
            try:
                subprocess.run(
                    ["powerprofilesctl", "set", target],
                    check=False,
                    capture_output=True,
                    timeout=2.0,
                )
            except Exception:
                pass
            self.is_performance = False
            self.prev_profile = None


cpu_gov_global: Optional[CPUGovernorManager] = None


def _cleanup_cpu_gov() -> None:
    if cpu_gov_global:
        cpu_gov_global.restore()


atexit.register(_cleanup_cpu_gov)

_xvfb_proc_global: Optional[subprocess.Popen] = None
_xvfb_display_global: Optional[str] = None
_server_headed_override: Optional[bool] = None
# Automation core chosen by the client (@CORE:auto|rustwright|patchright|playwright), applies on next connect
_server_core_override: Optional[str] = None
_VALID_CORES = ("auto", "rustwright", "patchright", "playwright")


def _cleanup_managed_xvfb() -> None:
    global _xvfb_proc_global, _xvfb_display_global
    if _FAST_PIXCONV is not None and _HAS_X11_CAPTURE:
        try:
            _FAST_PIXCONV.x11_close_displays()
        except Exception:
            pass
    proc = _xvfb_proc_global
    _xvfb_proc_global = None
    _xvfb_display_global = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


atexit.register(_cleanup_managed_xvfb)


def _find_gpu_x_display(min_w: int, min_h: int) -> Optional[str]:
    """Returns VORTEX_GPU_DISPLAY (default ':7') if an X server with DRI3 runs there and its
    screen is large enough for the browser window, else None (the caller falls back to Xvfb)."""
    disp = os.environ.get("VORTEX_GPU_DISPLAY", ":7").strip()
    if not disp or disp.lower() in ("0", "off", "no", "none"):
        return None
    num = disp.lstrip(":").split(".")[0]
    if not num.isdigit() or not os.path.exists(f"/tmp/.X11-unix/X{num}"):
        return None
    try:
        xlib = ctypes.CDLL("libX11.so.6")
        xlib.XOpenDisplay.restype = ctypes.c_void_p
        xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        xlib.XDefaultScreen.argtypes = [ctypes.c_void_p]
        xlib.XDisplayWidth.argtypes = [ctypes.c_void_p, ctypes.c_int]
        xlib.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]
        xlib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        xlib.XQueryExtension.argtypes = [ctypes.c_void_p, ctypes.c_char_p] + [ctypes.POINTER(ctypes.c_int)] * 3
        dpy = xlib.XOpenDisplay(disp.encode())
        if not dpy:
            return None
        try:
            scr = xlib.XDefaultScreen(dpy)
            w, h = xlib.XDisplayWidth(dpy, scr), xlib.XDisplayHeight(dpy, scr)
            a, b, c = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
            has_dri3 = bool(xlib.XQueryExtension(dpy, b"DRI3", ctypes.byref(a), ctypes.byref(b), ctypes.byref(c)))
        finally:
            xlib.XCloseDisplay(dpy)
    except Exception:
        return None
    if not has_dri3 or w < min_w or h < min_h:
        logger.info("GPU X display %s not used (DRI3=%s, %dx%d < %dx%d); using Xvfb", disp, has_dri3, w, h, min_w, min_h)
        return None
    logger.info("Using GPU-backed X display %s (%dx%d) for the hidden browser window", disp, w, h)
    return disp


def _start_managed_xvfb(width: int = 1920, height: int = 1080, exact: bool = False) -> Optional[str]:
    """Starts a managed Xvfb virtual X11 display on Linux and returns e.g. ':99'."""
    global _xvfb_proc_global, _xvfb_display_global
    if platform.system() != "Linux":
        return None
    if _xvfb_proc_global is not None and _xvfb_proc_global.poll() is None and _xvfb_display_global:
        return _xvfb_display_global
    xvfb_bin = shutil.which("Xvfb")
    if not xvfb_bin:
        logger.warning(
            "Headed mode requested (--headed / VORTEX_HEADED=1) without DISPLAY, "
            "but 'Xvfb' was not found. Install 'xorg-server-xvfb' (Arch/CachyOS) or 'xvfb' (Debian/Ubuntu). "
            "Falling back to headless mode."
        )
        return None

    r_fd, w_fd = os.pipe()
    try:
        os.set_inheritable(w_fd, True)
        # Allocate a generous 2560x1600 virtual framebuffer so any Amiga window size fits 1:1
        # exact: the hidden kiosk window fills the whole screen, so keep it no larger than needed
        w = int(width) if exact else max(int(width), 2560)
        h = int(height) if exact else max(int(height), 1600)
        cmd = [
            xvfb_bin,
            "-displayfd", str(w_fd),
            "-screen", "0", f"{w}x{h}x24",
            "+extension", "MIT-SHM",
            "+extension", "XTEST",
            "-nolisten", "tcp",
            "-ac",
        ]
        proc = subprocess.Popen(
            cmd,
            pass_fds=(w_fd,),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        os.close(w_fd)
        w_fd = -1

        buf = b""
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            rem = max(0.05, deadline - time.monotonic())
            ready, _, _ = select.select([r_fd], [], [], rem)
            if ready:
                chunk = os.read(r_fd, 64)
                if not chunk:
                    break
                buf += chunk
                if b"\n" in buf:
                    break
            if proc.poll() is not None:
                break

        disp_str = buf.decode("ascii", errors="ignore").strip()
        if disp_str.isdigit() and proc.poll() is None:
            _xvfb_proc_global = proc
            display_val = f":{disp_str}"
            _xvfb_display_global = display_val
            logger.info("Started managed Xvfb virtual X11 display %s (%dx%dx24, PID=%d)", display_val, w, h, proc.pid)
            return display_val

        try:
            proc.terminate()
        except Exception:
            pass
        logger.warning("Managed Xvfb failed to report a display number; falling back to headless mode.")
        return None
    except Exception as exc:
        logger.warning("Failed to start managed Xvfb: %s; falling back to headless mode.", exc)
        return None
    finally:
        if r_fd >= 0:
            try:
                os.close(r_fd)
            except OSError:
                pass
        if w_fd >= 0:
            try:
                os.close(w_fd)
            except OSError:
                pass


# ============================================================================
# PipeWire / PulseAudio Virtual Sink & Full Chromium Binary Discovery
# ============================================================================
def _ensure_private_dir(path: str, prefix: str) -> str:
    """Creates path (0700) if needed and verifies it belongs to us; on shared /tmp a directory
    pre-created by another user would otherwise be silently reused. Falls back to mkdtemp()."""
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        if hasattr(os, "getuid"):
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid():
                raise PermissionError(f"{path} is not owned by the current user")
            if st.st_mode & 0o077:
                os.chmod(path, 0o700)
        return path
    except Exception as exc:
        logger.warning("Unsafe or unusable directory %s (%s); using a fresh private temp dir", path, exc)
        return tempfile.mkdtemp(prefix=prefix)


def setup_audio_environment() -> None:
    """Ensures XDG_RUNTIME_DIR and PulseAudio socket directory exist (crucial on DietPi/headless)."""
    if _IS_WINDOWS or not hasattr(os, "getuid"):
        return
    if "XDG_RUNTIME_DIR" not in os.environ or not os.path.isdir(os.environ["XDG_RUNTIME_DIR"]):
        uid = os.getuid()
        candidate = f"/run/user/{uid}"
        if os.path.isdir(candidate):
            os.environ["XDG_RUNTIME_DIR"] = candidate
        else:
            tmp_xdg = f"/tmp/xdg_runtime_{uid}"
            try:
                os.environ["XDG_RUNTIME_DIR"] = _ensure_private_dir(tmp_xdg, "xdg_runtime_")
            except Exception:
                pass


def _find_windows_dshow_audio_device(explicit_device: str = "") -> Optional[str]:
    """Finds a DirectShow loopback/virtual audio device on Windows (VB-Cable, Stereo Mix, etc.)."""
    explicit = (explicit_device or os.environ.get("VORTEX_AUDIO_DEVICE", "")).strip()
    if explicit and explicit.lower() != "wasapi":
        return explicit
    try:
        res = subprocess.run(
            ["ffmpeg", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=_SUBPROC_NO_WINDOW,
        )
        output = (res.stderr or "") + "\n" + (res.stdout or "")
        devices: List[str] = []
        in_audio = False
        for line in output.splitlines():
            if "DirectShow audio devices" in line:
                in_audio = True
                continue
            if "DirectShow video devices" in line:
                in_audio = False
                continue
            m = re.search(r'"([^"]+)"', line)
            if m and (in_audio or "(audio)" in line.lower()):
                name = m.group(1).strip()
                if name and not name.startswith("@device_"):
                    devices.append(name)
        preferred = (
            "cable output (vb-audio virtual cable)",
            "vb-audio virtual cable",
            "vb-audio",
            "stereo mix",
            "stereomix",
            "what u hear",
            "wave out mix",
        )
        for pat in preferred:
            for dev in devices:
                if pat in dev.lower():
                    return dev
    except Exception:
        pass
    return None


def _has_windows_wasapi_loopback() -> bool:
    """Checks whether PyAudioWPatch native WASAPI loopback capture is available on Windows."""
    if not _IS_WINDOWS:
        return False
    try:
        import pyaudiowpatch as pyaudio  # type: ignore
        pa = pyaudio.PyAudio()
        try:
            dev = pa.get_default_wasapi_loopback()
            return bool(dev)
        finally:
            pa.terminate()
    except Exception:
        return False


def _select_windows_audio_backend(explicit_device: str = "") -> Tuple[str, Optional[str]]:
    """Returns ('dshow', device_name), ('wasapi', None), or ('none', None)."""
    explicit = (explicit_device or os.environ.get("VORTEX_AUDIO_DEVICE", "")).strip()
    if explicit.lower() == "wasapi":
        return ("wasapi", None) if _has_windows_wasapi_loopback() else ("none", None)
    if explicit:
        return ("dshow", explicit)
    dshow_dev = _find_windows_dshow_audio_device()
    if dshow_dev and "vb-audio" in dshow_dev.lower():
        return ("dshow", dshow_dev)
    if _has_windows_wasapi_loopback():
        return ("wasapi", None)
    if dshow_dev:
        return ("dshow", dshow_dev)
    return ("none", None)


def _find_macos_audio_device() -> Optional[str]:
    """Finds a virtual loopback audio device on macOS (BlackHole 2ch, Soundflower, etc.)."""
    try:
        res = subprocess.run(
            ["ffmpeg", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True, text=True, timeout=4
        )
        output = (res.stderr or "") + "\n" + (res.stdout or "")
        in_audio = False
        for line in output.splitlines():
            if "AVFoundation audio devices:" in line:
                in_audio = True
                continue
            if in_audio:
                for cand in ("BlackHole 2ch", "BlackHole 16ch", "BlackHole", "Soundflower (2ch)", "VB-Cable"):
                    if cand.lower() in line.lower():
                        return cand
    except Exception:
        pass
    return None


_VORTEX_AUDIO_EXT_ID = "iodkfnmlbdjplhjddnpdpffogmgpceme"
_VORTEX_AUDIO_EXT_PUBKEY_B64 = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAp/aoCc4i+knAUyBbQ1wuNQ2BBw8Io1eiAHg+ssZv23/9JV8JVfqIO3Wb225ffx9Apy8+"
    "blICGrCTqMnL/gmDiXIQh6f7dTfE4FM6txx2petVjPNvjUuOK7d3VUFiTrDkiHaaSLUOWCVgIBO1ys0Jf+Zyhn7nqeUeo9+f3poSPWKqT2DyblW/"
    "f4hjOQAmM63yKHElL7pNKYSxSrMwOWR9VrBVVcb+uqZx5XRC18Krh444ydWqJfPlO3aD+DT4ERTaNdsiULVc7B/SGc8oo8rT88GBgb66fabsM0yr"
    "yJ6+8/xvoTD7dkAKKNNtifCD7FYERvmwF9XlNqIddyQHtkwhLQIDAQAB"
)


def _is_chromium_engine(engine: str) -> bool:
    return (engine or "").strip().lower() in ("chromium", "brave")


def _is_firefox_engine(engine: str) -> bool:
    return (engine or "").strip().lower() in ("firefox", "camoufox")


def _should_use_tabcapture_audio(engine: str, audio_device: str = "", no_audio: bool = False) -> bool:
    """Determines whether silent browser-internal MV3 TabCapture audio should be used."""
    if no_audio or not _is_chromium_engine(engine) or not _HAS_WEBSOCKETS or websockets is None:
        return False
    explicit = (audio_device or os.environ.get("VORTEX_AUDIO_DEVICE", "")).strip().lower()
    if explicit in ("tabcapture", "silent", "browser"):
        return True
    if explicit:
        # User explicitly requested 'wasapi' or a specific DirectShow/system audio device
        return False
    if _IS_WINDOWS:
        return True
    if platform.system() == "Darwin":
        # Zero-driver silent fallback on macOS when no BlackHole virtual cable is installed
        return _find_macos_audio_device() is None
    return False


class SilentTabAudioBridge:
    """
    Browser-internal MV3 chrome.tabCapture + Offscreen Document audio bridge.
    Captures 44100Hz 16-bit Big-Endian Stereo PCM directly from Chromium tabs over
    localhost WebSocket while automatically muting captured tabs on the host machine's
    speakers (zero virtual audio driver required, zero double-audio on Windows/macOS).
    """

    def __init__(self) -> None:
        self.ext_dir: Optional[str] = None
        self.ws_port: int = 0
        self._ws_server: Any = None
        self._consumer_queue: Optional[asyncio.Queue] = None
        self.connected_event: asyncio.Event = asyncio.Event()
        self.has_connected: bool = False
        self._active_ws_count: int = 0

    @property
    def allowlist_flag(self) -> str:
        return f"--allowlisted-extension-id={_VORTEX_AUDIO_EXT_ID}"

    def attach_consumer(self, maxsize: int = 24) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self._consumer_queue = q
        return q

    def detach_consumer(self, q: Optional[asyncio.Queue]) -> None:
        if q is None or self._consumer_queue is q:
            self._consumer_queue = None

    async def _ws_handler(self, websocket: Any, *_args: Any) -> None:
        self._active_ws_count += 1
        self.has_connected = True
        self.connected_event.set()
        logger.info("SilentTabAudioBridge: MV3 TabCapture extension connected (ws://127.0.0.1:%d)", self.ws_port)
        buf = bytearray()
        try:
            async for msg in websocket:
                if isinstance(msg, (bytes, bytearray)):
                    q = self._consumer_queue
                    if q is None:
                        buf.clear()
                        continue
                    if len(msg) == AUDIO_CHUNK_BYTES and not buf:
                        pkt = bytes(msg)
                        if q.full():
                            try:
                                q.get_nowait()
                            except asyncio.QueueEmpty:
                                pass
                        try:
                            q.put_nowait(pkt)
                        except asyncio.QueueFull:
                            pass
                    else:
                        buf.extend(msg)
                        while len(buf) >= AUDIO_CHUNK_BYTES:
                            pkt = bytes(buf[:AUDIO_CHUNK_BYTES])
                            del buf[:AUDIO_CHUNK_BYTES]
                            if q.full():
                                try:
                                    q.get_nowait()
                                except asyncio.QueueEmpty:
                                    pass
                            try:
                                q.put_nowait(pkt)
                            except asyncio.QueueFull:
                                pass
                elif isinstance(msg, str):
                    if msg == "vortex-audio-ready":
                        self.has_connected = True
                        self.connected_event.set()
        except Exception as exc:
            logger.debug("SilentTabAudioBridge WebSocket client disconnected: %s", exc)
        finally:
            self._active_ws_count = max(0, self._active_ws_count - 1)

    def _write_extension_files(self, ext_dir: str, ws_port: int) -> None:
        manifest = {
            "manifest_version": 3,
            "name": "VortexRemoteBrowser Silent Audio Bridge",
            "version": "1.2.9",
            "key": _VORTEX_AUDIO_EXT_PUBKEY_B64,
            "permissions": ["tabCapture", "offscreen", "tabs"],
            "background": {"service_worker": "sw.js"},
        }
        sw_js = """
const capturedTabs = new Set();
const capturingTabs = new Set();
let creatingOffscreen = null;

function isCapturableUrl(url) {
  return typeof url === 'string' && /^(https?|file):/i.test(url);
}

async function hasOffscreenDoc() {
  if (chrome.runtime && typeof chrome.runtime.getContexts === 'function') {
    try {
      const ctxs = await chrome.runtime.getContexts({ contextTypes: ['OFFSCREEN_DOCUMENT'] });
      if (ctxs && ctxs.length > 0) return true;
    } catch (_) {}
  }
  if (chrome.offscreen && typeof chrome.offscreen.hasDocument === 'function') {
    try {
      return await chrome.offscreen.hasDocument();
    } catch (_) {}
  }
  return false;
}

async function ensureOffscreen() {
  if (await hasOffscreenDoc()) return;
  if (creatingOffscreen) {
    await creatingOffscreen;
    return;
  }
  creatingOffscreen = chrome.offscreen.createDocument({
    url: 'offscreen.html',
    reasons: ['USER_MEDIA'],
    justification: 'Stream browser tab audio silently to AmigaOS 4 AHI without host speaker playback'
  }).catch(() => {}).finally(() => {
    creatingOffscreen = null;
  });
  await creatingOffscreen;
}

async function captureTab(tabId, url) {
  if (typeof tabId !== 'number' || tabId < 0) return;
  if (!isCapturableUrl(url)) return;
  if (capturedTabs.has(tabId) || capturingTabs.has(tabId)) return;
  capturingTabs.add(tabId);
  try {
    await ensureOffscreen();
    const streamId = await new Promise((resolve) => {
      try {
        chrome.tabCapture.getMediaStreamId({ targetTabId: tabId }, (sid) => {
          const err = chrome.runtime.lastError;
          if (err) {
            if (err.message && /active stream/i.test(err.message)) {
              capturedTabs.add(tabId);
            }
            resolve(null);
            return;
          }
          resolve(sid || null);
        });
      } catch (_) {
        resolve(null);
      }
    });
    if (!streamId) return;
    const resp = await new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ type: 'capture', tabId, streamId }, (r) => {
          void chrome.runtime.lastError;
          resolve(r || null);
        });
      } catch (_) {
        resolve(null);
      }
    });
    if (resp && resp.ok) {
      capturedTabs.add(tabId);
    }
  } finally {
    capturingTabs.delete(tabId);
  }
}

function captureAllTabs() {
  chrome.tabs.query({}, (tabs) => {
    void chrome.runtime.lastError;
    if (!Array.isArray(tabs)) return;
    for (const t of tabs) {
      if (t && typeof t.id === 'number' && isCapturableUrl(t.url)) {
        captureTab(t.id, t.url);
      }
    }
  });
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || typeof msg !== 'object') return false;
  if (msg.type === 'offscreen-ready') {
    capturedTabs.clear();
    captureAllTabs();
    sendResponse({ ok: true });
    return false;
  }
  if (msg.type === 'track-ended' && typeof msg.tabId === 'number') {
    capturedTabs.delete(msg.tabId);
    sendResponse({ ok: true });
    return false;
  }
  if (msg.type === 'ping') {
    sendResponse({ ok: true });
    return false;
  }
  return false;
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  const url = (changeInfo && changeInfo.url) || (tab && tab.url) || '';
  if (isCapturableUrl(url) && (changeInfo.audible || changeInfo.status === 'loading' || changeInfo.status === 'complete' || changeInfo.url)) {
    captureTab(tabId, url);
  }
});

chrome.tabs.onActivated.addListener(({ tabId }) => {
  chrome.tabs.get(tabId, (tab) => {
    void chrome.runtime.lastError;
    if (tab && isCapturableUrl(tab.url)) {
      captureTab(tabId, tab.url);
    }
  });
});

chrome.tabs.onRemoved.addListener((tabId) => {
  capturedTabs.delete(tabId);
  capturingTabs.delete(tabId);
  try {
    chrome.runtime.sendMessage({ type: 'release', tabId }, () => { void chrome.runtime.lastError; });
  } catch (_) {}
});

ensureOffscreen().then(() => captureAllTabs()).catch(() => {});
""".lstrip()

        offscreen_html = "<!doctype html><html><head><meta charset='utf-8'></head><body><script src='offscreen.js'></script></body></html>\n"

        offscreen_js = f"""
const WS_URL = "ws://127.0.0.1:{int(ws_port)}";
const SAMPLE_RATE = {AUDIO_SAMPLE_RATE};
const BUF_FRAMES = 2048; // 2048 stereo S16BE frames = 8192 bytes (AUDIO_CHUNK_BYTES)

let ws = null;
let ac = null;
let mixGain = null;
let procNode = null;
let silentGain = null;
const tabStreams = new Map();

function connectWs() {{
  try {{
    const s = new WebSocket(WS_URL);
    s.binaryType = 'arraybuffer';
    s.onopen = () => {{
      ws = s;
      try {{ s.send('vortex-audio-ready'); }} catch (_) {{}}
    }};
    s.onclose = () => {{
      if (ws === s) ws = null;
      setTimeout(connectWs, 1000);
    }};
    s.onerror = () => {{
      try {{ s.close(); }} catch (_) {{}}
    }};
  }} catch (_) {{
    setTimeout(connectWs, 1000);
  }}
}}

function ensureAudioGraph() {{
  if (ac) return;
  ac = new AudioContext({{ sampleRate: SAMPLE_RATE }});
  mixGain = ac.createGain();
  mixGain.gain.value = 1.0;

  procNode = ac.createScriptProcessor(BUF_FRAMES, 2, 2);
  // Zero-gain sink: guarantees Chromium executes onaudioprocess while outputting 0.0 to host speakers
  silentGain = ac.createGain();
  silentGain.gain.value = 0.0;

  const pcmBuf = new ArrayBuffer(BUF_FRAMES * 4);
  const pcmView = new DataView(pcmBuf);

  procNode.onaudioprocess = (ev) => {{
    if (!ws || ws.readyState !== 1 || ws.bufferedAmount > 65536) return;
    const inBuf = ev.inputBuffer;
    const chL = inBuf.getChannelData(0);
    const chR = inBuf.numberOfChannels > 1 ? inBuf.getChannelData(1) : chL;
    let peak = 0.0;
    for (let i = 0; i < BUF_FRAMES; i++) {{
      const al = Math.abs(chL[i]);
      const ar = Math.abs(chR[i]);
      if (al > peak) peak = al;
      if (ar > peak) peak = ar;
    }}
    if (peak < 0.0003) return;
    for (let i = 0; i < BUF_FRAMES; i++) {{
      const sl = Math.max(-1, Math.min(1, chL[i]));
      const sr = Math.max(-1, Math.min(1, chR[i]));
      const il = sl < 0 ? Math.round(sl * 32768) : Math.round(sl * 32767);
      const ir = sr < 0 ? Math.round(sr * 32768) : Math.round(sr * 32767);
      pcmView.setInt16(i * 4, il, false);
      pcmView.setInt16(i * 4 + 2, ir, false);
    }}
    try {{
      ws.send(pcmBuf.slice(0));
    }} catch (_) {{}}
  }};

  mixGain.connect(procNode);
  procNode.connect(silentGain);
  silentGain.connect(ac.destination);
  if (ac.state === 'suspended') {{
    ac.resume().catch(() => {{}});
  }}
}}

function releaseTab(tabId) {{
  const entry = tabStreams.get(tabId);
  if (!entry) return;
  tabStreams.delete(tabId);
  try {{ entry.src.disconnect(); }} catch (_) {{}}
  try {{
    for (const tr of entry.stream.getTracks()) {{
      tr.onended = null;
      tr.stop();
    }}
  }} catch (_) {{}}
}}

async function captureTabStream(tabId, streamId) {{
  releaseTab(tabId);
  ensureAudioGraph();
  const stream = await navigator.mediaDevices.getUserMedia({{
    audio: {{
      mandatory: {{
        chromeMediaSource: 'tab',
        chromeMediaSourceId: streamId
      }}
    }},
    video: false
  }});
  if (ac && ac.state === 'suspended') {{
    await ac.resume().catch(() => {{}});
  }}
  const src = ac.createMediaStreamSource(stream);
  src.connect(mixGain);
  tabStreams.set(tabId, {{ stream, src }});
  for (const tr of stream.getAudioTracks()) {{
    tr.onended = () => {{
      releaseTab(tabId);
      try {{
        chrome.runtime.sendMessage({{ type: 'track-ended', tabId }}, () => {{ void chrome.runtime.lastError; }});
      }} catch (_) {{}}
    }};
  }}
}}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {{
  if (!msg || typeof msg !== 'object') return false;
  if (msg.type === 'capture' && typeof msg.tabId === 'number' && msg.streamId) {{
    captureTabStream(msg.tabId, msg.streamId)
      .then(() => sendResponse({{ ok: true }}))
      .catch((err) => sendResponse({{ ok: false, error: String(err) }}));
    return true;
  }}
  if (msg.type === 'release' && typeof msg.tabId === 'number') {{
    releaseTab(msg.tabId);
    sendResponse({{ ok: true }});
    return false;
  }}
  return false;
}});

connectWs();
ensureAudioGraph();
try {{
  chrome.runtime.sendMessage({{ type: 'offscreen-ready' }}, () => {{ void chrome.runtime.lastError; }});
}} catch (_) {{}}
setInterval(() => {{
  try {{
    chrome.runtime.sendMessage({{ type: 'ping' }}, () => {{ void chrome.runtime.lastError; }});
  }} catch (_) {{}}
}}, 20000);
""".lstrip()

        with open(os.path.join(ext_dir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
        with open(os.path.join(ext_dir, "sw.js"), "w", encoding="utf-8") as f:
            f.write(sw_js)
        with open(os.path.join(ext_dir, "offscreen.html"), "w", encoding="utf-8") as f:
            f.write(offscreen_html)
        with open(os.path.join(ext_dir, "offscreen.js"), "w", encoding="utf-8") as f:
            f.write(offscreen_js)

    async def start(self) -> bool:
        if not _HAS_WEBSOCKETS or websockets is None:
            return False
        try:
            self._ws_server = await websockets.serve(
                self._ws_handler,
                "127.0.0.1",
                0,
                max_size=262144,
                ping_interval=20,
                ping_timeout=20,
            )
            socks = getattr(self._ws_server, "sockets", None) or []
            if not socks:
                await self.stop()
                return False
            self.ws_port = int(socks[0].getsockname()[1])
            self.ext_dir = tempfile.mkdtemp(prefix="vortex_audio_ext_")
            self._write_extension_files(self.ext_dir, self.ws_port)
            logger.info(
                "SilentTabAudioBridge ready (MV3 TabCapture -> ws://127.0.0.1:%d, host speakers muted)",
                self.ws_port,
            )
            return True
        except Exception as exc:
            logger.warning("Failed to start SilentTabAudioBridge: %s", exc)
            await self.stop()
            return False

    async def stop(self) -> None:
        self._consumer_queue = None
        if self._ws_server is not None:
            try:
                self._ws_server.close()
                await self._ws_server.wait_closed()
            except Exception:
                pass
            self._ws_server = None
        if self.ext_dir and os.path.isdir(self.ext_dir):
            try:
                shutil.rmtree(self.ext_dir, ignore_errors=True)
            except Exception:
                pass
            self.ext_dir = None


def ensure_audio_sink(audio_device: str = "", tabcapture_active: bool = False) -> bool:
    """Creates/checks audio capture backend on Linux (PipeWire/PulseAudio), macOS (BlackHole/TabCapture), or Windows (Silent TabCapture / WASAPI / DirectShow)."""
    if tabcapture_active:
        logger.info("Silent Browser TabCapture audio ready for AHI streaming (host speakers muted, no virtual driver required).")
        return True

    if _IS_WINDOWS:
        backend, dev = _select_windows_audio_backend(audio_device)
        if backend == "wasapi":
            logger.info("Windows WASAPI loopback (PyAudioWPatch) ready for AHI streaming (no virtual driver required).")
            return True
        if backend == "dshow" and dev:
            logger.info("Windows DirectShow audio device '%s' detected for AHI streaming.", dev)
            return True
        logger.warning("No Windows audio loopback backend found. Audio streaming disabled.")
        logger.info("Tip for Windows audio: install 'PyAudioWPatch' (pip install PyAudioWPatch) or VB-Cable.")
        return False

    if platform.system() == "Darwin":
        dev = _find_macos_audio_device()
        if dev:
            logger.info("macOS virtual audio device '%s' detected for AHI streaming.", dev)
            return True
        logger.warning("Kein macOS Virtual Audio Device (z. B. BlackHole 2ch) gefunden. Audio-Streaming deaktiviert.")
        logger.info("Hinweis fuer macOS Audio: 'brew install blackhole-2ch' und als Standard-Ausgabe waehlen.")
        return False

    setup_audio_environment()

    # 1. Test if sound server is reachable; if not, try to start PulseAudio daemon
    try:
        subprocess.check_call(["pactl", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
    except Exception:
        logger.info("PulseAudio / PipeWire sound daemon not running. Attempting to start pulseaudio...")
        try:
            subprocess.call(
                ["pulseaudio", "--start", "--exit-idle-time=-1", "--disallow-exit"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4,
            )
            time.sleep(1.2)
        except Exception as _pe:
            logger.debug("Failed starting pulseaudio daemon: %s", _pe)

    try:
        out = subprocess.check_output(["pactl", "list", "short", "sinks"], text=True, timeout=3)
        if AUDIO_SINK_NAME not in out:
            subprocess.check_call(
                [
                    "pactl",
                    "load-module",
                    "module-null-sink",
                    f"sink_name={AUDIO_SINK_NAME}",
                    "sink_properties=device.description=VortexRemoteBrowser_Amiga_Audio",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            logger.info("Created PipeWire/PulseAudio virtual sink '%s'.", AUDIO_SINK_NAME)
        subprocess.call(["pactl", "set-sink-mute", AUDIO_SINK_NAME, "0"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.call(["pactl", "set-sink-volume", AUDIO_SINK_NAME, "100%"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        logger.info("Audio sink '%s' ready for AHI streaming.", AUDIO_SINK_NAME)
        return True
    except Exception as exc:
        logger.warning("Could not configure PipeWire/PulseAudio virtual sink: %s", exc)
        logger.info("Hinweis: Installiere PulseAudio mit 'sudo apt-get install -y pulseaudio && pulseaudio --start'")
        return False


def unmute_all_browser_sink_inputs() -> None:
    """Ensures browser sink-inputs are routed exclusively to AUDIO_SINK_NAME (never host speakers)
    and never left muted at 0% by PipeWire/PulseAudio module-stream-restore."""
    if platform.system() in ("Darwin", "Windows"):
        return
    try:
        out = subprocess.check_output(["pactl", "list", "sink-inputs"], text=True, timeout=2)
    except Exception:
        return

    cur_id: Optional[str] = None
    cur_is_browser = False
    browser_tokens = (
        "chromium",
        "chrome",
        "brave",
        "firefox",
        "camoufox",
        "webkit",
        "playwright",
        "vortex",
        "alsa plug-in",
    )

    def _apply_for_stream(sid: Optional[str], is_browser: bool) -> None:
        if not sid or not is_browser:
            return
        subprocess.call(
            ["pactl", "move-sink-input", sid, AUDIO_SINK_NAME],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.call(
            ["pactl", "set-sink-input-mute", sid, "0"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.call(
            ["pactl", "set-sink-input-volume", sid, "100%"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Sink Input #"):
            _apply_for_stream(cur_id, cur_is_browser)
            cur_id = s.split("#", 1)[1].strip()
            cur_is_browser = False
        elif cur_id is not None:
            low = s.lower()
            if (
                "application.name" in low
                or "application.process.binary" in low
                or "media.name" in low
            ):
                if any(tok in low for tok in browser_tokens):
                    cur_is_browser = True
    _apply_for_stream(cur_id, cur_is_browser)


def is_snap_binary(path: str) -> bool:
    """Returns True if the given browser binary is an Ubuntu Snap wrapper."""
    if not path or not os.path.exists(path):
        return False
    if "/snap/" in path or path.startswith("/snap/"):
        return True
    try:
        real = os.path.realpath(path)
        if "/snap/" in real or real.startswith("/snap/"):
            return True
        if os.path.isfile(path) and not os.path.islink(path):
            with open(path, "rb") as f:
                header = f.read(512)
                if b"/snap" in header or b"snap run" in header:
                    return True
    except Exception:
        pass
    return False


def find_brave_executable(custom_bin: Optional[str] = None) -> Optional[str]:
    """Finds a native Brave Browser binary on Linux, macOS, or Windows."""
    if custom_bin and os.path.isfile(custom_bin) and os.access(custom_bin, os.X_OK):
        return custom_bin

    if _IS_WINDOWS:
        local_app = os.environ.get("LOCALAPPDATA", os.path.expanduser("~\\AppData\\Local"))
        prog_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        prog_files_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        for p in (
            os.path.join(prog_files, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
            os.path.join(prog_files_x86, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
            os.path.join(local_app, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
        ):
            if os.path.isfile(p):
                return p
        return None

    if platform.system() == "Darwin":
        mac_p = "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"
        if os.path.isfile(mac_p) and os.access(mac_p, os.X_OK):
            return mac_p

    for name in ("brave", "brave-browser", "brave-browser-stable", "brave-bin"):
        found = shutil.which(name)
        if found and os.path.isfile(found) and os.access(found, os.X_OK):
            return found

    for p in (
        "/usr/bin/brave",
        "/usr/bin/brave-browser",
        "/usr/bin/brave-browser-stable",
        "/opt/brave.com/brave/brave",
        "/usr/lib/brave-bin/brave",
        "/usr/lib/brave/brave",
    ):
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def find_full_chromium_executable(custom_bin: Optional[str] = None) -> Optional[str]:
    """
    Finds the full Chromium / Ungoogled-Chromium binary on Linux (x86_64, aarch64, Raspberry Pi 4).
    Prefers native (non-snap) binaries and Playwright's native Chromium over Ubuntu Snap wrappers
    to avoid AppArmor confinement and permission issues.
    """
    if custom_bin and os.path.isfile(custom_bin) and os.access(custom_bin, os.X_OK):
        return custom_bin

    # Check for configured browser from installer in browser_bin.txt
    cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser_bin.txt")
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                saved = f.readline().strip()
            if saved and os.path.isfile(saved) and os.access(saved, os.X_OK):
                return saved
        except Exception:
            pass

    # Tier 1: Real native installed browsers (.deb / native packages / macOS .app / Windows .exe)
    if _IS_WINDOWS:
        local_app = os.environ.get("LOCALAPPDATA", os.path.expanduser("~\\AppData\\Local"))
        prog_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        prog_files_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        # On Windows, prioritize Ungoogled-Chromium and Playwright Chromium ("Chrome for Testing")
        # BEFORE branded Google Chrome / Edge because Chrome 137+ disables --load-extension in
        # branded builds (which would block Silent TabCapture Audio and uBlock Origin).
        unbranded_cands = [
            os.path.join(local_app, "Chromium", "Application", "chrome.exe"),
            os.path.join(prog_files, "Chromium", "Application", "chrome.exe"),
        ]
        for p in unbranded_cands:
            if os.path.isfile(p):
                return p
        pw_win_cands: List[str] = []
        for pat in (
            os.path.join(local_app, "ms-playwright", "chromium-*", "chrome-win64", "chrome.exe"),
            os.path.join(local_app, "ms-playwright", "chromium-*", "chrome-win", "chrome.exe"),
        ):
            pw_win_cands.extend(glob.glob(pat))
        pw_win_cands.sort(reverse=True)
        for c in pw_win_cands:
            if os.path.isfile(c):
                return c
        native_patterns = [
            os.path.join(prog_files, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
            os.path.join(local_app, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
            os.path.join(prog_files, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(prog_files_x86, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(local_app, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(prog_files_x86, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(prog_files, "Microsoft", "Edge", "Application", "msedge.exe"),
        ]
    elif platform.system() == "Darwin":
        native_patterns = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/opt/homebrew/bin/chromium",
            "/usr/local/bin/chromium",
            os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            os.path.expanduser("~/Applications/Chromium.app/Contents/MacOS/Chromium"),
        ]
    else:
        native_patterns = [
            os.path.expanduser("~/.local/opt/ungoogled-chromium/usr/lib/chromium/chromium"),
            os.path.expanduser("~/.local/bin/ungoogled-chromium"),
            "/usr/bin/ungoogled-chromium",
            "/usr/lib/ungoogled-chromium/ungoogled-chromium",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/google-chrome",
            "/usr/bin/brave-browser",
            "/usr/bin/brave",
            "/usr/bin/chromium-browser",
            "/usr/bin/chromium",
            "/usr/lib/chromium-browser/chromium-browser",
            "/usr/lib/chromium/chromium",
        ]
    for p in native_patterns:
        if os.path.isfile(p) and (_IS_WINDOWS or (os.access(p, os.X_OK) and not is_snap_binary(p))):
            return p

    # Tier 2: Playwright native Chromium (clean, standalone, no snap confinement, has audio!)
    if _IS_WINDOWS:
        local_app = os.environ.get("LOCALAPPDATA", os.path.expanduser("~\\AppData\\Local"))
        pw_patterns = [
            os.path.join(local_app, "ms-playwright", "chromium-*", "chrome-win64", "chrome.exe"),
            os.path.join(local_app, "ms-playwright", "chromium-*", "chrome-win", "chrome.exe"),
        ]
    elif platform.system() == "Darwin":
        pw_patterns = [
            os.path.expanduser("~/Library/Caches/ms-playwright/chromium-*/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"),
            os.path.expanduser("~/Library/Caches/ms-playwright/chromium-*/chrome-mac-x64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"),
            os.path.expanduser("~/Library/Caches/ms-playwright/chromium-*/chrome-mac/Chromium.app/Contents/MacOS/Chromium"),
        ]
    else:
        pw_patterns = [
            os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux64/chrome"),
            os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux/chrome"),
        ]
    candidates = []
    for pat in pw_patterns:
        candidates.extend(glob.glob(pat))
    candidates.sort(reverse=True)
    for c in candidates:
        if os.path.isfile(c) and (_IS_WINDOWS or os.access(c, os.X_OK)):
            return c

    # Tier 3: Ubuntu Snap Chromium as last fallback (Linux only)
    if platform.system() == "Linux":
        snap_patterns = [
            "/usr/bin/chromium-browser",
            "/usr/bin/chromium",
            "/snap/bin/chromium",
        ]
        for p in snap_patterns:
            if os.path.isfile(p) and os.access(p, os.X_OK):
                logger.warning("Using Ubuntu Snap Chromium (%s) as fallback. Snap may enforce strict AppArmor restrictions.", p)
                return p

    return None


def find_all_extension_paths() -> List[str]:
    """Finds all bundled or system unpacked Chrome extensions (uBlock Origin, h264ify, etc.)."""
    found: List[str] = []
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(base_dir, "extensions", "ublock", "uBlock0.chromium"),
        os.path.join(base_dir, "extensions", "ublock"),
        os.path.join(base_dir, "extensions", "h264ify"),
        "/usr/share/chromium/extensions/ublock",
        "/usr/share/chromium/extensions/h264ify",
    ]
    for c in candidates:
        if os.path.isdir(c) and os.path.exists(os.path.join(c, "manifest.json")):
            if c not in found:
                found.append(c)
    ext_root = os.path.join(base_dir, "extensions")
    if os.path.isdir(ext_root):
        for name in sorted(os.listdir(ext_root)):
            p = os.path.join(ext_root, name)
            if os.path.isdir(p) and os.path.exists(os.path.join(p, "manifest.json")):
                if p not in found:
                    found.append(p)
    return found


def find_ublock_extension_path() -> Optional[str]:
    """Finds bundled or system uBlock Origin unpacked extension directory."""
    exts = find_all_extension_paths()
    for e in exts:
        if "ublock" in e.lower():
            return e
    return exts[0] if exts else None


DARKREADER_JS: str = ""
try:
    dr_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "darkreader.js")
    if os.path.exists(dr_path):
        with open(dr_path, "r", encoding="utf-8") as f:
            DARKREADER_JS = f.read()
        logger.info("Loaded DarkReader engine (%d bytes)", len(DARKREADER_JS))
    else:
        logger.warning("darkreader.js not found at %s", dr_path)
except Exception as exc:
    logger.warning("Could not read darkreader.js: %s", exc)


# ============================================================================
# Built-in Local Portal & Test HTTP Server
# ============================================================================
DEFAULT_STARTPAGE_HTML = """<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<title>VortexRemoteBrowser - Startseite</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: 'DejaVu Sans', Arial, sans-serif; background: #e6eaf0; color: #1e293b; padding: 20px; }
  .box { max-width: 760px; margin: 24px auto; background: #fff; border: 1px solid #94a3b8; border-radius: 8px; padding: 20px; }
  h1 { font-size: 20px; margin-bottom: 12px; color: #1e3a8a; }
  form { display: flex; gap: 8px; margin-bottom: 16px; }
  input { flex: 1; padding: 8px 10px; border: 1px solid #94a3b8; border-radius: 4px; font-size: 14px; }
  button { padding: 8px 16px; border: 1px solid #475569; border-radius: 4px; background: #e2e8f0; font-weight: bold; cursor: pointer; }
  .links { display: flex; flex-wrap: wrap; gap: 8px; }
  .links a { padding: 6px 12px; border: 1px solid #94a3b8; border-radius: 4px; text-decoration: none; color: #1e3a8a; background: #f8fafc; font-weight: bold; font-size: 13px; }
  @media (prefers-color-scheme: dark) {
    body { background: #18181b; color: #f4f4f5; }
    .box { background: #27272a; border-color: #3f3f46; }
    h1 { color: #60a5fa; }
    input { background: #18181b; color: #fafafa; border-color: #3f3f46; }
    button, .links a { background: #3f3f46; color: #f4f4f5; border-color: #52525b; }
  }
</style>
<script>
function doSearch() {
  var q = document.getElementById('q').value.trim();
  if (!q) return false;
  window.location.href = (q.startsWith('http://') || q.startsWith('https://'))
    ? q : 'https://duckduckgo.com/?q=' + encodeURIComponent(q);
  return false;
}
</script>
</head>
<body>
  <div class="box">
    <h1>VortexRemoteBrowser &bull; Startseite</h1>
    <form onsubmit="return doSearch();">
      <input id="q" type="text" autofocus placeholder="Suchbegriff oder URL eingeben..." />
      <button type="submit">Suche</button>
    </form>
    <div class="links">
      <a href="https://os4depot.net">OS4Depot</a>
      <a href="https://aminet.net">Aminet</a>
      <a href="https://www.amiga-news.de">Amiga-News.de</a>
      <a href="https://os4welt.de">OS4Welt.de</a>
      <a href="https://www.amigans.net">Amigans.net</a>
      <a href="https://amigaworld.net">AmigaWorld.net</a>
    </div>
  </div>
</body>
</html>
"""


def resolve_startpage_url() -> str:
    """Returns a file:// URI pointing to the static startpage.html (no local HTTP server)."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    bundled = os.path.join(script_dir, "startpage.html")
    if os.path.isfile(bundled):
        uri = Path(bundled).resolve().as_uri()
        logger.info("Using static start page: %s", uri)
        return uri
    cfg_path = os.path.join(get_vortex_config_dir(), "startpage.html")
    if not os.path.isfile(cfg_path):
        try:
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write(DEFAULT_STARTPAGE_HTML)
        except Exception as exc:
            logger.warning("Could not write fallback startpage.html: %s", exc)
            return "about:blank"
    uri = Path(cfg_path).resolve().as_uri()
    logger.info("Using fallback static start page: %s", uri)
    return uri


DIRECT_CDP_SEND_TIMEOUT = 30.0
UPLOAD_TEMP_KEEP_SECONDS = 1800.0  # keep uploaded files until the form is likely submitted
CLIENT_ADMIT_TIMEOUT = 10.0  # seconds a new connection gets to send its first packet
_MAX_UPLOAD_CHUNK_LEN = 1024 * 1024  # Amiga client sends 64 KB chunks; anything far larger is bogus

_ALLOW_FILE_URLS = os.environ.get("VORTEX_ALLOW_FILE_URLS", "").strip().lower() in ("1", "true", "yes")
_BLOCKED_CLIENT_URL_SCHEMES = ("file:", "chrome:", "chrome-extension:", "devtools:", "view-source:", "javascript:", "data:")


def _chromium_security_flags(cdp_port: int) -> List[str]:
    """DevTools origin allow-list and sandbox flags for the managed Chromium.

    Previously --remote-allow-origins=* let any web origin talk to the DevTools port. Local
    clients (Python websockets, Rustwright) send no Origin header and are unaffected. The
    sandbox stays disabled by default (Docker/root and AppArmor-restricted user namespaces
    cannot start it); VORTEX_CHROMIUM_SANDBOX=1 enables it on hosts that support it.
    """
    origins = os.environ.get("VORTEX_CDP_ALLOW_ORIGINS", "").strip() or (
        f"http://127.0.0.1:{cdp_port},http://localhost:{cdp_port}"
    )
    flags = [f"--remote-allow-origins={origins}"]
    want_sandbox = os.environ.get("VORTEX_CHROMIUM_SANDBOX", "").strip().lower() in ("1", "true", "yes")
    is_root = hasattr(os, "getuid") and os.getuid() == 0
    if not want_sandbox or is_root:
        flags.append("--no-sandbox")
    return flags


def is_blocked_client_url(url: str) -> bool:
    """Returns True for URL schemes a (possibly unauthenticated) network client must not open.

    file:// would let any client read arbitrary files of the server host as rendered pages;
    chrome://, devtools:// etc. expose browser internals. The bundled start page is matched by
    is_startpage_url() before this check, so it keeps working. Set VORTEX_ALLOW_FILE_URLS=1 to
    re-enable file:// for trusted single-user setups.
    """
    low = (url or "").strip().lower()
    if not low:
        return False
    if _ALLOW_FILE_URLS and low.startswith("file:"):
        return False
    return low.startswith(_BLOCKED_CLIENT_URL_SCHEMES)


def is_startpage_url(url: str, portal_url: str = "") -> bool:
    """Returns True if url refers to the local static start page or legacy local portal."""
    if not url:
        return True
    low = url.strip().lower()
    if not low or low.startswith("about:") or low == "@home":
        return True
    if portal_url and low == portal_url.strip().lower():
        return True
    if low.startswith("file://") and low.endswith("/startpage.html"):
        return True
    if low.startswith("http://127.0.0.1:") or low.startswith("http://localhost:"):
        return True
    return False


_BARE_LOCALE_MAP: Dict[str, str] = {
    "de": "de-DE", "deutsch": "de-DE", "german": "de-DE",
    "fr": "fr-FR", "francais": "fr-FR", "french": "fr-FR",
    "it": "it-IT", "italiano": "it-IT", "italian": "it-IT",
    "es": "es-ES", "espanol": "es-ES", "spanish": "es-ES",
    "en": "en-US", "english": "en-US",
    "nl": "nl-NL", "dutch": "nl-NL", "nederlands": "nl-NL",
    "pl": "pl-PL", "polish": "pl-PL", "polski": "pl-PL",
    "pt": "pt-PT", "portuguese": "pt-PT", "portugues": "pt-PT",
    "sv": "sv-SE", "swedish": "sv-SE", "svenska": "sv-SE",
    "da": "da-DK", "danish": "da-DK", "dansk": "da-DK",
    "fi": "fi-FI", "finnish": "fi-FI", "suomi": "fi-FI",
    "no": "nb-NO", "nb": "nb-NO", "norwegian": "nb-NO", "norsk": "nb-NO",
    "cs": "cs-CZ", "czech": "cs-CZ", "cestina": "cs-CZ",
    "hu": "hu-HU", "hungarian": "hu-HU", "magyar": "hu-HU",
    "el": "el-GR", "greek": "el-GR",
    "tr": "tr-TR", "turkish": "tr-TR", "turkce": "tr-TR",
    "ru": "ru-RU", "russian": "ru-RU",
    "ja": "ja-JP", "japanese": "ja-JP",
    "ko": "ko-KR", "korean": "ko-KR",
    "zh": "zh-CN", "chinese": "zh-CN",
}
_LOCALE_TAG_RE = re.compile(r"^[a-z]{2,3}(?:-[A-Z0-9]{2,4})?$")


def normalize_bcp47_locale(raw: Optional[str]) -> Optional[str]:
    """Normalizes POSIX/OS locale strings (e.g. 'fr_FR.UTF-8', 'francais') to strict BCP-47 tags."""
    if not raw:
        return None
    s = str(raw).strip().strip('"').strip("'")
    if not s:
        return None
    s = s.split("@", 1)[0].split(".", 1)[0].strip()
    if not s:
        return None
    low = s.lower()
    if low in ("c", "posix"):
        return None
    if low in _BARE_LOCALE_MAP:
        return _BARE_LOCALE_MAP[low]
    parts = [p for p in re.split(r"[-_]", s) if p]
    if not parts:
        return None
    lang = parts[0].lower()
    if len(parts) == 1:
        return _BARE_LOCALE_MAP.get(lang, lang if re.fullmatch(r"[a-z]{2,3}", lang) else None)
    # Take primary language + region (skip intermediate script subtag like zh_Hans_CN -> zh-CN)
    region = parts[-1].upper()
    candidate = f"{lang}-{region}"
    if _LOCALE_TAG_RE.fullmatch(candidate):
        return candidate
    return None


def detect_system_locale(explicit_locale: str = "") -> Tuple[str, bool]:
    """Detects host OS locale unless explicitly overridden. Returns (bcp47_tag, is_explicit)."""
    explicit_raw = (explicit_locale or "").strip() or os.environ.get("VORTEX_LOCALE", "").strip()
    if explicit_raw:
        norm = normalize_bcp47_locale(explicit_raw)
        if norm:
            return norm, True

    for env_key in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        val = os.environ.get(env_key, "").strip()
        if not val:
            continue
        if env_key == "LANGUAGE":
            val = val.split(":", 1)[0]
        norm = normalize_bcp47_locale(val)
        if norm:
            return norm, False

    for cfg_path in ("/etc/locale.conf", "/etc/default/locale"):
        if os.path.isfile(cfg_path):
            try:
                with open(cfg_path, "r", encoding="utf-8", errors="ignore") as f:
                    vals: Dict[str, str] = {}
                    for line in f:
                        line = line.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        k, v = line.split("=", 1)
                        vals[k.strip()] = v.strip().strip('"').strip("'")
                for k in ("LC_ALL", "LC_MESSAGES", "LANG"):
                    norm = normalize_bcp47_locale(vals.get(k, ""))
                    if norm:
                        return norm, False
            except Exception:
                pass

    if _IS_WINDOWS:
        try:
            buf = ctypes.create_unicode_buffer(85)
            if ctypes.windll.kernel32.GetUserDefaultLocaleName(buf, len(buf)):
                norm = normalize_bcp47_locale(buf.value)
                if norm:
                    return norm, False
        except Exception:
            pass

    if platform.system() == "Darwin":
        try:
            res = subprocess.run(
                ["defaults", "read", "-g", "AppleLocale"],
                capture_output=True, text=True, timeout=2.0,
            )
            if res.returncode == 0:
                norm = normalize_bcp47_locale(res.stdout.strip())
                if norm:
                    return norm, False
        except Exception:
            pass

    return "en-US", False


def build_accept_language(bcp47: str) -> str:
    norm = normalize_bcp47_locale(bcp47) or "en-US"
    base = norm.split("-", 1)[0].lower()
    if norm == "en-US":
        return "en-US,en;q=0.9"
    if base == "en":
        return f"{norm},en;q=0.9,en-US;q=0.8"
    if "-" in norm:
        return f"{norm},{base};q=0.9,en-US;q=0.8,en;q=0.7"
    return f"{norm},en-US;q=0.8,en;q=0.7"


def build_navigator_languages(bcp47: str) -> List[str]:
    norm = normalize_bcp47_locale(bcp47) or "en-US"
    base = norm.split("-", 1)[0].lower()
    out: List[str] = [norm]
    if base not in out:
        out.append(base)
    if base != "en":
        out.extend(["en-US", "en"])
    elif norm != "en-US":
        out.append("en-US")
    return out


_SERVER_LOCALE, _LOCALE_EXPLICIT = detect_system_locale()


def detect_system_timezone() -> str:
    tz_env = os.environ.get("TZ", "").strip()
    if tz_env and "/" in tz_env and not tz_env.startswith(":"):
        return tz_env
    if os.path.islink("/etc/localtime"):
        try:
            target = os.path.realpath("/etc/localtime")
            if "/zoneinfo/" in target:
                return target.split("/zoneinfo/", 1)[1]
        except Exception:
            pass
    for tz_file in ("/etc/timezone",):
        if os.path.isfile(tz_file):
            try:
                with open(tz_file, "r", encoding="utf-8", errors="ignore") as f:
                    val = f.read().strip()
                if val and "/" in val:
                    return val
            except Exception:
                pass
    return "Europe/Berlin"


_SERVER_TIMEZONE: str = detect_system_timezone()

# Locale -> representative IANA Timezone mapping for consistent browser spoofing
_LOCALE_DEFAULT_TIMEZONE: Dict[str, str] = {
    "de-DE": "Europe/Berlin",
    "de-AT": "Europe/Vienna",
    "de-CH": "Europe/Zurich",
    "en-US": "America/New_York",
    "en-GB": "Europe/London",
    "fr-FR": "Europe/Paris",
    "it-IT": "Europe/Rome",
    "es-ES": "Europe/Madrid",
    "nl-NL": "Europe/Amsterdam",
    "pl-PL": "Europe/Warsaw",
    "cs-CZ": "Europe/Prague",
}


def resolve_timezone_for_locale(bcp47: str) -> str:
    norm = normalize_bcp47_locale(bcp47) or _SERVER_LOCALE
    if norm in _LOCALE_DEFAULT_TIMEZONE:
        return _LOCALE_DEFAULT_TIMEZONE[norm]
    base = norm.split("-", 1)[0].lower()
    base_map = {
        "de": "Europe/Berlin",
        "fr": "Europe/Paris",
        "it": "Europe/Rome",
        "es": "Europe/Madrid",
        "nl": "Europe/Amsterdam",
        "pl": "Europe/Warsaw",
        "cs": "Europe/Prague",
    }
    return base_map.get(base, _SERVER_TIMEZONE)


# ============================================================================
# Reusable Browser Compatibility & Spoofing Profiles (Windows/macOS/Linux/Android)
# ============================================================================
SPOOF_PROFILE_ALIASES: Dict[str, str] = {
    "0": "default",
    "default": "default",
    "auto": "default",
    "standard": "default",
    "native": "default",
    "1": "windows",
    "win": "windows",
    "windows": "windows",
    "win11": "windows",
    "2": "macos",
    "mac": "macos",
    "macos": "macos",
    "osx": "macos",
    "3": "linux",
    "linux": "linux",
    "x11": "linux",
    "4": "android",
    "android": "android",
    "mobile": "android",
    "pixel": "android",
}


def normalize_spoof_profile(raw: str) -> str:
    key = (raw or "").strip().lower()
    return SPOOF_PROFILE_ALIASES.get(key, "default")


def build_spoof_profile_spec(
    profile_id: str,
    chrome_major: str = "134",
    locale: str = "",
    default_ua: str = "",
) -> Dict[str, Any]:
    """Builds a complete Playwright/CDP spoofing descriptor (User-Agent, Sec-CH-UA metadata,
    navigator.platform, touch/mobile emulation, locale & timezone) while keeping the full Amiga viewport."""
    pid = normalize_spoof_profile(profile_id)
    major = str(chrome_major or "134").split(".", 1)[0].strip()
    if not major.isdigit():
        major = "134"
    full_ver = f"{major}.0.0.0"
    loc = normalize_bcp47_locale(locale) or _SERVER_LOCALE
    tz = resolve_timezone_for_locale(loc)

    brands = [
        {"brand": "Not:A-Brand", "version": "24"},
        {"brand": "Chromium", "version": major},
        {"brand": "Google Chrome", "version": major},
    ]
    full_version_list = [
        {"brand": "Not:A-Brand", "version": "24.0.0.0"},
        {"brand": "Chromium", "version": full_ver},
        {"brand": "Google Chrome", "version": full_ver},
    ]

    if pid == "windows":
        ua = (
            f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{full_ver} Safari/537.36"
        )
        return {
            "id": "windows",
            "label": "Windows 11 (Chrome Desktop)",
            "user_agent": ua,
            "firefox_ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:134.0) Gecko/20100101 Firefox/134.0",
            "webkit_ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Safari/605.1.15",
            "navigator_platform": "Win32",
            "oscpu": "Windows NT 10.0; Win64; x64",
            "vendor": "Google Inc.",
            "is_mobile": False,
            "has_touch": False,
            "max_touch_points": 0,
            "locale": loc,
            "timezone_id": tz,
            "ua_metadata": {
                "brands": brands,
                "fullVersionList": full_version_list,
                "fullVersion": full_ver,
                "platform": "Windows",
                "platformVersion": "15.0.0",
                "architecture": "x86",
                "model": "",
                "mobile": False,
                "bitness": "64",
                "wow64": False,
            },
        }

    if pid == "macos":
        ua = (
            f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{full_ver} Safari/537.36"
        )
        return {
            "id": "macos",
            "label": "macOS (Chrome Desktop)",
            "user_agent": ua,
            "firefox_ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.7; rv:134.0) Gecko/20100101 Firefox/134.0",
            "webkit_ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Safari/605.1.15",
            "navigator_platform": "MacIntel",
            "oscpu": "Intel Mac OS X 10.15",
            "vendor": "Google Inc.",
            "is_mobile": False,
            "has_touch": False,
            "max_touch_points": 0,
            "locale": loc,
            "timezone_id": tz,
            "ua_metadata": {
                "brands": brands,
                "fullVersionList": full_version_list,
                "fullVersion": full_ver,
                "platform": "macOS",
                "platformVersion": "14.7.0",
                "architecture": "arm",
                "model": "",
                "mobile": False,
                "bitness": "64",
                "wow64": False,
            },
        }

    if pid == "linux":
        ua = (
            f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{full_ver} Safari/537.36"
        )
        return {
            "id": "linux",
            "label": "Linux x86_64 (Chrome Desktop)",
            "user_agent": ua,
            "firefox_ua": "Mozilla/5.0 (X11; Linux x86_64; rv:134.0) Gecko/20100101 Firefox/134.0",
            "webkit_ua": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Safari/605.1.15",
            "navigator_platform": "Linux x86_64",
            "oscpu": "Linux x86_64",
            "vendor": "Google Inc.",
            "is_mobile": False,
            "has_touch": False,
            "max_touch_points": 0,
            "locale": loc,
            "timezone_id": tz,
            "ua_metadata": {
                "brands": brands,
                "fullVersionList": full_version_list,
                "fullVersion": full_ver,
                "platform": "Linux",
                "platformVersion": "6.12.0",
                "architecture": "x86",
                "model": "",
                "mobile": False,
                "bitness": "64",
                "wow64": False,
            },
        }

    if pid == "android":
        # Playwright Pixel 7 Android device profile settings adapted to full Amiga window size
        ua = (
            f"Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{full_ver} Mobile Safari/537.36"
        )
        return {
            "id": "android",
            "label": "Android 14 (Pixel 7 Mobile)",
            "user_agent": ua,
            "firefox_ua": "Mozilla/5.0 (Android 14; Mobile; rv:134.0) Gecko/134.0 Firefox/134.0",
            "webkit_ua": ua,
            "navigator_platform": "Linux armv81",
            "oscpu": "Linux armv81",
            "vendor": "Google Inc.",
            "is_mobile": True,
            "has_touch": True,
            "max_touch_points": 5,
            "locale": loc,
            "timezone_id": tz,
            "ua_metadata": {
                "brands": brands,
                "fullVersionList": full_version_list,
                "fullVersion": full_ver,
                "platform": "Android",
                "platformVersion": "14.0.0",
                "architecture": "",
                "model": "Pixel 7",
                "mobile": True,
                "bitness": "64",
                "wow64": False,
            },
        }

    # "default" -> host server OS defaults (restores native browser identity)
    sys_name = platform.system()
    if sys_name == "Windows":
        def_plat = "Win32"
        def_ch_plat = "Windows"
        def_ch_ver = "15.0.0"
        def_arch = "x86"
        fallback_ua = f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{full_ver} Safari/537.36"
    elif sys_name == "Darwin":
        def_plat = "MacIntel"
        def_ch_plat = "macOS"
        def_ch_ver = "14.7.0"
        def_arch = "arm"
        fallback_ua = f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{full_ver} Safari/537.36"
    else:
        def_plat = "Linux x86_64"
        def_ch_plat = "Linux"
        def_ch_ver = "6.12.0"
        def_arch = "x86"
        fallback_ua = f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{full_ver} Safari/537.36"

    return {
        "id": "default",
        "label": f"Standard ({def_ch_plat})",
        "user_agent": default_ua or fallback_ua,
        "firefox_ua": "Mozilla/5.0 (X11; Linux x86_64; rv:134.0) Gecko/20100101 Firefox/134.0",
        "webkit_ua": fallback_ua,
        "navigator_platform": def_plat,
        "oscpu": def_plat,
        "vendor": "Google Inc.",
        "is_mobile": False,
        "has_touch": False,
        "max_touch_points": 0,
        "locale": loc,
        "timezone_id": _SERVER_TIMEZONE,
        "ua_metadata": {
            "brands": brands,
            "fullVersionList": full_version_list,
            "fullVersion": full_ver,
            "platform": def_ch_plat,
            "platformVersion": def_ch_ver,
            "architecture": def_arch,
            "model": "",
            "mobile": False,
            "bitness": "64",
            "wow64": False,
        },
    }


# ============================================================================
# Native SIMD Pixel Converter & Dirty-Slice Detector (x86_64 & ARM64/RPi4)
# ============================================================================
_FAST_PIXCONV = None
_HAS_NATIVE_PACKET_ENCODER = False
_HAS_B64_PACKET_ENCODER = False
_HAS_NATIVE_YUV_DECODER = False
_HAS_X11_CAPTURE = False
_HAS_X11_YUV_CAPTURE = False
_HAS_WIN32_CAPTURE = False

def _bind_fast_pixconv_symbols(_lib) -> bool:
    global _HAS_NATIVE_PACKET_ENCODER, _HAS_B64_PACKET_ENCODER, _HAS_NATIVE_YUV_DECODER, _HAS_X11_CAPTURE, _HAS_WIN32_CAPTURE, _HAS_X11_YUV_CAPTURE
    _lib.rgb24_to_be_argb32.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
    _lib.rgb24_to_be_argb32.restype = None
    _lib.rgb24_to_be_rgb565.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
    _lib.rgb24_to_be_rgb565.restype = None
    _lib.rgb24_to_yuv420p.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    _lib.rgb24_to_yuv420p.restype = None
    _lib.find_and_update_dirty_slice.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
    ]
    _lib.find_and_update_dirty_slice.restype = ctypes.c_int
    _lib.find_and_update_dirty_rect.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
    ]
    _lib.find_and_update_dirty_rect.restype = ctypes.c_int
    _lib.pack_sub_rect.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    _lib.pack_sub_rect.restype = None
    if hasattr(_lib, "pack_sub_rect_yuv420p"):
        _lib.pack_sub_rect_yuv420p.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        _lib.pack_sub_rect_yuv420p.restype = None
    _lib.pcm_s16be_is_silent.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
    _lib.pcm_s16be_is_silent.restype = ctypes.c_int
    if hasattr(_lib, "fast_pixconv_release_tls"):
        _lib.fast_pixconv_release_tls.argtypes = []
        _lib.fast_pixconv_release_tls.restype = None
    if hasattr(_lib, "decode_jpeg_to_yuv420p"):
        _lib.decode_jpeg_to_yuv420p.argtypes = [
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_char_p,
        ]
        _lib.decode_jpeg_to_yuv420p.restype = ctypes.c_int
        _HAS_NATIVE_YUV_DECODER = True
    else:
        _HAS_NATIVE_YUV_DECODER = False
    if hasattr(_lib, "encode_jpeg_to_frame_packet"):
        _lib.encode_jpeg_to_frame_packet.argtypes = [
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        _lib.encode_jpeg_to_frame_packet.restype = ctypes.c_int
        _HAS_NATIVE_PACKET_ENCODER = True
        if hasattr(_lib, "encode_b64_jpeg_to_frame_packet"):
            _lib.encode_b64_jpeg_to_frame_packet.argtypes = [
                ctypes.c_char_p,
                ctypes.c_size_t,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_int,
            ]
            _lib.encode_b64_jpeg_to_frame_packet.restype = ctypes.c_int
            _HAS_B64_PACKET_ENCODER = True
        else:
            _HAS_B64_PACKET_ENCODER = False
        if (
            hasattr(_lib, "x11_capture_to_frame_packet")
            and hasattr(_lib, "x11_resize_main_window")
            and hasattr(_lib, "x11_send_mouse")
            and hasattr(_lib, "x11_send_keysym")
            and hasattr(_lib, "x11_close_displays")
        ):
            _lib.x11_close_displays.argtypes = []
            _lib.x11_close_displays.restype = None
            _lib.x11_resize_main_window.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
            _lib.x11_resize_main_window.restype = ctypes.c_int
            _lib.x11_send_mouse.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
            _lib.x11_send_mouse.restype = ctypes.c_int
            _lib.x11_send_keysym.argtypes = [ctypes.c_char_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_int, ctypes.c_int]
            _lib.x11_send_keysym.restype = ctypes.c_int
            _lib.x11_capture_to_frame_packet.argtypes = [
                ctypes.c_char_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_int,
            ]
            _lib.x11_capture_to_frame_packet.restype = ctypes.c_int
            _HAS_X11_CAPTURE = True
            if hasattr(_lib, "x11_capture_yuv420p"):
                _lib.x11_capture_yuv420p.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_char_p]
                _lib.x11_capture_yuv420p.restype = ctypes.c_int
                _HAS_X11_YUV_CAPTURE = True
        else:
            _HAS_X11_CAPTURE = False
        if (
            hasattr(_lib, "win32_capture_to_frame_packet")
            and hasattr(_lib, "win32_resize_main_window")
            and hasattr(_lib, "win32_send_mouse")
            and hasattr(_lib, "win32_send_keysym")
            and hasattr(_lib, "win32_close_handles")
        ):
            _lib.win32_close_handles.argtypes = []
            _lib.win32_close_handles.restype = None
            _lib.win32_resize_main_window.argtypes = [ctypes.c_uint64, ctypes.c_int, ctypes.c_int, ctypes.c_int]
            _lib.win32_resize_main_window.restype = ctypes.c_int
            _lib.win32_send_mouse.argtypes = [ctypes.c_uint64, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
            _lib.win32_send_mouse.restype = ctypes.c_int
            _lib.win32_send_keysym.argtypes = [ctypes.c_uint64, ctypes.c_int, ctypes.c_uint32, ctypes.c_int, ctypes.c_int, ctypes.c_int]
            _lib.win32_send_keysym.restype = ctypes.c_int
            _lib.win32_capture_to_frame_packet.argtypes = [
                ctypes.c_uint64,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_int,
            ]
            _lib.win32_capture_to_frame_packet.restype = ctypes.c_int
            _HAS_WIN32_CAPTURE = True
        else:
            _HAS_WIN32_CAPTURE = False
        return True
    _HAS_NATIVE_PACKET_ENCODER = False
    _HAS_B64_PACKET_ENCODER = False
    _HAS_X11_CAPTURE = False
    _HAS_WIN32_CAPTURE = False
    return False

try:
    _base_dir = os.path.dirname(os.path.abspath(__file__))
    _is_macos = (platform.system() == "Darwin")
    _is_arm = platform.machine().lower().startswith(("aarch64", "arm"))
    if _IS_WINDOWS:
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(_base_dir)
            except Exception:
                pass
        _has_win_avx2 = False
        try:
            # PF_AVX2_INSTRUCTIONS_AVAILABLE == 40 on Windows 10/11
            _has_win_avx2 = bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(40))
        except Exception:
            _has_win_avx2 = False
        _candidates = ["fast_pixconv_avx2.dll", "fast_pixconv.dll"] if _has_win_avx2 else ["fast_pixconv.dll"]
    elif _is_macos:
        _candidates = ["fast_pixconv.dylib", "fast_pixconv_arm64.dylib", "fast_pixconv.so"]
    elif _is_arm:
        _candidates = ["fast_pixconv_aarch64.so", "fast_pixconv.so"]
    else:
        _has_linux_avx2 = False
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8", errors="ignore") as _cf:
                for _line in _cf:
                    if _line.startswith("flags"):
                        _flags = _line.split()
                        _has_linux_avx2 = "avx2" in _flags and "fma" in _flags
                        break
        except Exception:
            _has_linux_avx2 = False
        # fast_pixconv_avx2.so is built next to the SSE4.1 baseline (e.g. in the Docker image);
        # the AVX2 code paths are compile-time only, so the baseline build never uses them.
        _candidates = (["fast_pixconv_avx2.so"] if _has_linux_avx2 else []) + ["fast_pixconv.so", "fast_pixconv_aarch64.so"]
    _loaded_path = None
    for _so_name in _candidates:
        _candidate_path = os.path.join(_base_dir, _so_name)
        if os.path.exists(_candidate_path):
            try:
                _lib = ctypes.CDLL(_candidate_path)
                _bind_fast_pixconv_symbols(_lib)
                _FAST_PIXCONV = _lib
                _loaded_path = _candidate_path
                break
            except Exception as _cdll_err:
                logger.debug("Could not load candidate %s: %s", _candidate_path, _cdll_err)

    # If not found or missing C-native TurboJPEG+LZ4 packet encoder, attempt auto-compilation
    if _FAST_PIXCONV is None or not _HAS_NATIVE_PACKET_ENCODER:
        _c_src = os.path.join(_base_dir, "fast_pixconv.c")
        if os.path.exists(_c_src):
            if _IS_WINDOWS:
                _target_so_name = "fast_pixconv.dll"
            elif _is_macos:
                _target_so_name = "fast_pixconv.dylib"
            else:
                _target_so_name = "fast_pixconv_aarch64.so" if _is_arm else "fast_pixconv.so"
            _target_so_path = os.path.join(_base_dir, _target_so_name)
            try:
                logger.info("Attempting auto-compilation of native SIMD + TurboJPEG + LZ4 helper (%s)...", _target_so_name)
                if _IS_WINDOWS:
                    _compile_cmds = [
                        ["gcc", "-O3", "-march=native", "-DHAVE_TURBOJPEG_LZ4", "-shared", "-o", _target_so_path, _c_src, "-lturbojpeg", "-llz4", "-lgdi32", "-luser32"],
                        ["gcc", "-O3", "-msse2", "-shared", "-o", _target_so_path, _c_src, "-lgdi32", "-luser32"],
                    ]
                elif _is_macos:
                    _hb_prefix = "/opt/homebrew" if os.path.isdir("/opt/homebrew") else "/usr/local"
                    _hb_tj = f"{_hb_prefix}/opt/jpeg-turbo"
                    _hb_lz4 = f"{_hb_prefix}/opt/lz4"
                    _inc_flags = [f"-I{_hb_prefix}/include", f"-I{_hb_tj}/include", f"-I{_hb_lz4}/include"]
                    _lib_flags = [f"-L{_hb_prefix}/lib", f"-L{_hb_tj}/lib", f"-L{_hb_lz4}/lib"]
                    _arch_flags = ["-mcpu=apple-m1"] if _is_arm else ["-march=native"]
                    _compile_cmds = [
                        ["clang", "-O3", *_arch_flags, *_inc_flags, *_lib_flags, "-DHAVE_TURBOJPEG_LZ4", "-dynamiclib", "-fPIC", "-o", _target_so_path, _c_src, "-lturbojpeg", "-llz4"],
                        ["clang", "-O3", *_arch_flags, "-dynamiclib", "-fPIC", "-o", _target_so_path, _c_src],
                    ]
                elif _is_arm:
                    _compile_cmds = [
                        ["gcc", "-O3", "-march=armv8-a+crc", "-mtune=cortex-a72", "-fopenmp", "-DHAVE_TURBOJPEG_LZ4", "-DHAVE_X11_CAPTURE", "-shared", "-fPIC", "-o", _target_so_path, _c_src, "-lturbojpeg", "-llz4", "-lX11", "-lXext", "-lXtst"],
                        ["gcc", "-O3", "-march=armv8-a+crc", "-mtune=cortex-a72", "-fopenmp", "-DHAVE_TURBOJPEG_LZ4", "-shared", "-fPIC", "-o", _target_so_path, _c_src, "-lturbojpeg", "-llz4"],
                        ["gcc", "-O3", "-march=armv8-a+crc", "-mtune=cortex-a72", "-shared", "-fPIC", "-o", _target_so_path, _c_src],
                    ]
                else:
                    _compile_cmds = [
                        ["gcc", "-O3", "-march=native", "-mavx2", "-mfma", "-fopenmp", "-DHAVE_TURBOJPEG_LZ4", "-DHAVE_X11_CAPTURE", "-shared", "-fPIC", "-o", _target_so_path, _c_src, "-lturbojpeg", "-llz4", "-lX11", "-lXext", "-lXtst"],
                        ["gcc", "-O3", "-march=native", "-fopenmp", "-DHAVE_TURBOJPEG_LZ4", "-DHAVE_X11_CAPTURE", "-shared", "-fPIC", "-o", _target_so_path, _c_src, "-lturbojpeg", "-llz4", "-lX11", "-lXext", "-lXtst"],
                        ["gcc", "-O3", "-march=native", "-mavx2", "-mfma", "-fopenmp", "-DHAVE_TURBOJPEG_LZ4", "-shared", "-fPIC", "-o", _target_so_path, _c_src, "-lturbojpeg", "-llz4"],
                        ["gcc", "-O3", "-march=native", "-fopenmp", "-DHAVE_TURBOJPEG_LZ4", "-shared", "-fPIC", "-o", _target_so_path, _c_src, "-lturbojpeg", "-llz4"],
                        ["gcc", "-O3", "-march=native", "-shared", "-fPIC", "-o", _target_so_path, _c_src],
                    ]
                for _cmd in _compile_cmds:
                    _ret = subprocess.run(_cmd, capture_output=True, timeout=15, creationflags=_SUBPROC_NO_WINDOW)
                    if _ret.returncode == 0 and os.path.exists(_target_so_path):
                        _lib = ctypes.CDLL(_target_so_path)
                        _bind_fast_pixconv_symbols(_lib)
                        _FAST_PIXCONV = _lib
                        _loaded_path = _target_so_path
                        break
            except Exception as _comp_err:
                logger.debug("Auto-compilation failed: %s", _comp_err)

    if _FAST_PIXCONV is not None:
        logger.info(
            "Loaded native SIMD pixel & audio helper: %s (arch=%s, C-TurboJPEG+LZ4=%s)",
            os.path.basename(_loaded_path),
            platform.machine(),
            "YES" if _HAS_NATIVE_PACKET_ENCODER else "NO",
        )
    else:
        logger.warning("No native fast_pixconv found, falling back to pure Python/Pillow")
except Exception as _exc:
    logger.warning("Could not initialize native fast_pixconv helper: %s", _exc)

_TURBO_JPEG = None
try:
    from turbojpeg import TurboJPEG, TJPF_RGB, TJSAMP_420
    _win_tj_dll = os.path.join(os.path.dirname(os.path.abspath(__file__)), "turbojpeg.dll")
    if _IS_WINDOWS and os.path.isfile(_win_tj_dll):
        _TURBO_JPEG = TurboJPEG(_win_tj_dll)
    else:
        _TURBO_JPEG = TurboJPEG()
    logger.info("Loaded native libjpeg-turbo SIMD decoder (ultra-fast direct JPEG/YUV pipeline)")
except Exception as _tj_init_err:
    logger.debug("TurboJPEG initialization skipped (%s), using Pillow fallback", _tj_init_err)
    _TURBO_JPEG = None



def _jpeg_size_from_b64(data: Any) -> Optional[Tuple[int, int]]:
    """Width and height of a base64 JPEG, read from its SOF header only (no decode)."""
    if not data or not isinstance(data, str):
        return None
    try:
        head = base64.b64decode(data[:4096])
    except Exception:
        return None
    i, n = 2, len(head)
    if n < 4 or head[0] != 0xFF or head[1] != 0xD8:
        return None
    while i + 9 < n:
        if head[i] != 0xFF:
            return None
        marker = head[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        seg_len = (head[i + 2] << 8) | head[i + 3]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h = (head[i + 5] << 8) | head[i + 6]
            w = (head[i + 7] << 8) | head[i + 8]
            return (w, h) if w and h else None
        if marker == 0xDA:  # start of scan: no frame header before it
            return None
        i += 2 + seg_len
    return None


def image_to_big_endian_pixels(
    img: Image.Image,
    width: int,
    height: int,
    fmt: int,
    argb_buf: Optional[ctypes.Array] = None,
    rgb565_buf: Optional[ctypes.Array] = None,
    yuv_buf: Optional[ctypes.Array] = None,
) -> bytes:
    """Convert an image to Big-Endian pixel bytes.

    When pre-allocated buffers are passed, they are reused across frames instead of
    allocating new ctypes buffers on every frame (major allocation-churn win).
    """
    if img.size != (width, height):
        img = img.resize((width, height), Image.Resampling.NEAREST)

    rgb_img = img.convert("RGB") if img.mode != "RGB" else img
    num_pixels = width * height

    if _FAST_PIXCONV is not None:
        raw_rgb = rgb_img.tobytes()
        if fmt == FMT_ARGB32:
            if argb_buf is None or len(argb_buf) != num_pixels * 4:
                argb_buf = ctypes.create_string_buffer(num_pixels * 4)
            _FAST_PIXCONV.rgb24_to_be_argb32(raw_rgb, argb_buf, num_pixels)
            return argb_buf.raw
        elif fmt == FMT_RGB565:
            if rgb565_buf is None or len(rgb565_buf) != num_pixels * 2:
                rgb565_buf = ctypes.create_string_buffer(num_pixels * 2)
            _FAST_PIXCONV.rgb24_to_be_rgb565(raw_rgb, rgb565_buf, num_pixels)
            return rgb565_buf.raw
        elif fmt == FMT_YUV420P:
            if yuv_buf is None or len(yuv_buf) != (num_pixels * 3) // 2:
                yuv_buf = ctypes.create_string_buffer((num_pixels * 3) // 2)
            _FAST_PIXCONV.rgb24_to_yuv420p(raw_rgb, yuv_buf, width, height)
            return yuv_buf.raw

    if fmt == FMT_ARGB32:
        r, g, b = rgb_img.split()
        a = Image.new("L", (width, height), 255)
        argb_img = Image.merge("RGBA", (a, r, g, b))
        return argb_img.tobytes()
    elif fmt == FMT_RGB565:
        raw_rgb = rgb_img.tobytes()
        out = bytearray(num_pixels * 2)
        idx_out = 0
        for idx_in in range(0, len(raw_rgb), 3):
            r = raw_rgb[idx_in]
            g = raw_rgb[idx_in + 1]
            b = raw_rgb[idx_in + 2]
            val = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
            out[idx_out] = (val >> 8) & 0xFF
            out[idx_out + 1] = val & 0xFF
            idx_out += 2
        return bytes(out)
    elif fmt == FMT_YUV420P:
        ycbcr = rgb_img.convert("YCbCr")
        y, cb, cr = ycbcr.split()
        half_w, half_h = width // 2, height // 2
        cb_sub = cb.resize((half_w, half_h), Image.Resampling.BILINEAR)
        cr_sub = cr.resize((half_w, half_h), Image.Resampling.BILINEAR)
        return y.tobytes() + cb_sub.tobytes() + cr_sub.tobytes()
    else:
        raise ValueError(f"Unsupported pixel format: {fmt}")


# ============================================================================
# Memory Reclamation & Safe CDP Helpers
# ============================================================================
def _reclaim_python_memory() -> None:
    if _FAST_PIXCONV is not None and hasattr(_FAST_PIXCONV, "fast_pixconv_release_tls"):
        try:
            _FAST_PIXCONV.fast_pixconv_release_tls()
        except Exception:
            pass
    gc.collect()
    gc.collect()
    if platform.system() == "Linux":
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass
    elif _IS_WINDOWS:
        try:
            k32 = ctypes.windll.kernel32
            k32.SetProcessWorkingSetSize(ctypes.c_void_p(-1), ctypes.c_size_t(-1), ctypes.c_size_t(-1))
        except Exception:
            pass


async def _safe_detach_cdp_session(cdp_obj: Any) -> None:
    if cdp_obj is None:
        return
    detach_fn = getattr(cdp_obj, "detach", None)
    if not callable(detach_fn):
        return
    try:
        res = detach_fn()
        if inspect.isawaitable(res):
            await asyncio.wait_for(res, timeout=1.0)
    except Exception:
        pass


_VIDEO_PLATFORM_URL_TOKENS = (
    "youtube.com/watch",
    "youtu.be/",
    "twitch.tv/",
    "/watch?v=",
    "vimeo.com/",
    "dailymotion.com/",
    "ardmediathek.de",
    "zdf.de",
    "kick.com/",
    "netflix.com/watch",
    "primevideo.com",
    "disneyplus.com",
)


def _is_video_platform_url(url: str) -> bool:
    """Returns True when URL matches a known video-streaming platform path."""
    lower = (url or "").lower()
    return bool(lower) and any(tok in lower for tok in _VIDEO_PLATFORM_URL_TOKENS)


# ============================================================================
# DirectCDP Session (Direct WebSocket to Chromium DevTools Protocol)
# ============================================================================
class DirectCDPSession:
    """Direct async WebSocket client for Chromium DevTools Protocol (DirectCDP).
    Bypasses Playwright / Driver IPC completely for zero-overhead Page.screencastFrame
    push streaming, Page.captureScreenshot, and low-latency CDP commands.
    """

    def __init__(self, ws_url: str, fallback_cdp: Optional[CDPSession] = None):
        self.ws_url = ws_url
        self.fallback_cdp = fallback_cdp
        self.ws = None
        self._msg_id = 0
        self._pending: Dict[int, asyncio.Future] = {}
        self._listeners: Dict[str, List] = {}
        self._reader_task: Optional[asyncio.Task] = None
        self.connected = False

    async def connect(self) -> bool:
        if not _HAS_WEBSOCKETS or not self.ws_url:
            return False
        try:
            self.ws = await asyncio.wait_for(
                websockets.connect(
                    self.ws_url,
                    max_size=32 * 1024 * 1024,
                    ping_interval=None,
                    compression=None,
                ),
                timeout=2.0,
            )
            self.connected = True
            self._reader_task = asyncio.create_task(self._read_loop())
            logger.info("DirectCDP WebSocket connected: %s", self.ws_url)
            return True
        except Exception as exc:
            logger.debug("DirectCDP connect fallback (%s): %s", self.ws_url, exc)
            self.connected = False
            return False

    async def _read_loop(self) -> None:
        try:
            async for raw_msg in self.ws:
                try:
                    data = json.loads(raw_msg)
                except Exception:
                    continue
                msg_id = data.get("id")
                if msg_id is not None:
                    fut = self._pending.pop(msg_id, None)
                    if fut and not fut.done():
                        if "error" in data:
                            fut.set_exception(RuntimeError(str(data["error"])))
                        else:
                            fut.set_result(data.get("result", {}))
                else:
                    method = data.get("method")
                    if method and method in self._listeners:
                        params = data.get("params", {})
                        for cb in list(self._listeners.get(method, [])):
                            try:
                                cb(params)
                            except Exception:
                                pass
        except Exception:
            pass
        finally:
            self.connected = False
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(RuntimeError("DirectCDP WebSocket closed"))
            self._pending.clear()
            for cb in list(self._listeners.get("_disconnected", [])):
                try:
                    cb({})
                except Exception:
                    pass

    def on(self, event: str, callback) -> None:
        self._listeners.setdefault(event, []).append(callback)
        if not self.connected and self.fallback_cdp:
            try:
                self.fallback_cdp.on(event, callback)
            except Exception:
                pass

    def remove_listener(self, event: str, callback) -> None:
        if event in self._listeners:
            try:
                self._listeners[event].remove(callback)
            except ValueError:
                pass
        if self.fallback_cdp:
            try:
                self.fallback_cdp.remove_listener(event, callback)
            except Exception:
                pass

    async def send(self, method: str, params: Optional[ dict ] = None) -> dict:
        if self.connected and self.ws is not None:
            self._msg_id += 1
            mid = self._msg_id
            loop = asyncio.get_running_loop()
            fut = loop.create_future()
            self._pending[mid] = fut
            payload = json.dumps({"id": mid, "method": method, "params": params or {}})
            try:
                await self.ws.send(payload)
                # Never wait forever: a hung renderer would otherwise block the caller indefinitely.
                return await asyncio.wait_for(fut, timeout=DIRECT_CDP_SEND_TIMEOUT)
            except asyncio.TimeoutError:
                self._pending.pop(mid, None)
                raise RuntimeError(f"DirectCDP {method} timed out after {DIRECT_CDP_SEND_TIMEOUT:.0f}s")
            except Exception:
                self._pending.pop(mid, None)
                if self.fallback_cdp is not None:
                    return await self.fallback_cdp.send(method, params or {})
                raise
            except BaseException:
                self._pending.pop(mid, None)
                raise
        if self.fallback_cdp is not None:
            return await self.fallback_cdp.send(method, params or {})
        raise RuntimeError("DirectCDP not connected and no fallback CDP session")

    async def close(self) -> None:
        self.connected = False
        if self._reader_task is not None:
            if not self._reader_task.done():
                self._reader_task.cancel()
                try:
                    await self._reader_task
                except (asyncio.CancelledError, Exception):
                    pass
            self._reader_task = None
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass
            self.ws = None
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(RuntimeError("DirectCDP WebSocket closed"))
        self._pending.clear()
        self._listeners.clear()
        if self.fallback_cdp is not None:
            fb = self.fallback_cdp
            self.fallback_cdp = None
            await _safe_detach_cdp_session(fb)


# ============================================================================
# H.264 Live Stream Hardware/Software Encoder Pipe (va.library / VA-API)
# ============================================================================
class H264LiveStreamEncoder:
    """Ultra-low latency H.264 live stream encoder using an asynchronous ffmpeg pipe.
    Probes hardware VA-API render nodes (all /dev/dri/renderD* devices) or VideoToolbox
    once per process and cleanly falls back to libx264 / libopenh264 without crash loops.
    """
    _cached_backend: Optional[Tuple[str, Optional[str]]] = None

    @classmethod
    def _test_ffmpeg_cmd(cls, cmd: List[str], frame_bytes: bytes) -> bool:
        try:
            res = subprocess.run(
                cmd,
                input=frame_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=5,
                creationflags=_SUBPROC_NO_WINDOW,
            )
            return res.returncode == 0 and len(res.stdout) > 0
        except Exception:
            return False

    @classmethod
    def _probe_backend(cls) -> Tuple[str, Optional[str]]:
        if cls._cached_backend is not None:
            return cls._cached_backend

        test_w, test_h = 128, 128
        test_yuv = b"\x80" * (test_w * test_h * 3 // 2)

        if _IS_WINDOWS:
            win_probes = [
                ("nvenc", "NVIDIA NVENC hardware", [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{test_w}x{test_h}", "-r", "25", "-i", "-",
                    "-frames:v", "1", "-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ull", "-zerolatency", "1", "-f", "h264", "-"
                ]),
                ("amf", "AMD AMF hardware", [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{test_w}x{test_h}", "-r", "25", "-i", "-",
                    "-frames:v", "1", "-c:v", "h264_amf", "-usage", "ultralowlatency", "-quality", "speed", "-f", "h264", "-"
                ]),
                ("qsv", "Intel QuickSync hardware", [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{test_w}x{test_h}", "-r", "25", "-i", "-",
                    "-frames:v", "1", "-c:v", "h264_qsv", "-preset", "veryfast", "-f", "h264", "-"
                ]),
                ("mf", "Windows Media Foundation hardware", [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{test_w}x{test_h}", "-r", "25", "-i", "-",
                    "-frames:v", "1", "-c:v", "h264_mf", "-rate_control", "cbr", "-f", "h264", "-"
                ]),
            ]
            for bname, label, pcmd in win_probes:
                if cls._test_ffmpeg_cmd(pcmd, test_yuv):
                    cls._cached_backend = (bname, None)
                    logger.info("H.264 Encoder Backend: h264_%s (%s)", bname, label)
                    return cls._cached_backend
        elif platform.system() == "Darwin":
            if cls._test_ffmpeg_cmd([
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{test_w}x{test_h}", "-r", "25", "-i", "-",
                "-frames:v", "1", "-c:v", "h264_videotoolbox", "-realtime", "true", "-allow_sw", "1", "-f", "h264", "-"
            ], test_yuv):
                cls._cached_backend = ("videotoolbox", None)
                logger.info("H.264 Encoder Backend: h264_videotoolbox (Apple hardware)")
                return cls._cached_backend
        else:
            for node in sorted(glob.glob("/dev/dri/renderD*")):
                if cls._test_ffmpeg_cmd([
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-init_hw_device", f"vaapi=va:{node}", "-filter_hw_device", "va",
                    "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{test_w}x{test_h}", "-r", "25", "-i", "-",
                    "-frames:v", "1", "-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-f", "h264", "-"
                ], test_yuv):
                    cls._cached_backend = ("vaapi", node)
                    logger.info("H.264 Encoder Backend: h264_vaapi (%s)", node)
                    return cls._cached_backend

        if cls._test_ffmpeg_cmd([
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{test_w}x{test_h}", "-r", "25", "-i", "-",
            "-frames:v", "1", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-f", "h264", "-"
        ], test_yuv):
            cls._cached_backend = ("libx264", None)
            logger.info("H.264 Encoder Backend: libx264 (CPU ultrafast zerolatency)")
            return cls._cached_backend

        if cls._test_ffmpeg_cmd([
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{test_w}x{test_h}", "-r", "25", "-i", "-",
            "-frames:v", "1", "-c:v", "libopenh264", "-f", "h264", "-"
        ], test_yuv):
            cls._cached_backend = ("libopenh264", None)
            logger.info("H.264 Encoder Backend: libopenh264 (software fallback)")
            return cls._cached_backend

        cls._cached_backend = ("none", None)
        logger.warning("No working H.264 encoder found in ffmpeg; using LZ4+DirtySlice.")
        return cls._cached_backend

    def __init__(self, width: int, height: int, fps: int = 25, bitrate_k: int = 8000):
        self.width = width
        self.height = height
        self.fps = max(1, min(60, fps))
        self.bitrate_k = bitrate_k
        self.proc: Optional[subprocess.Popen] = None
        self._fd: Optional[int] = None
        self._use_reader_thread: bool = (_IS_WINDOWS or fcntl is None)
        self._out_queue: "queue.Queue[bytes]" = queue.Queue(maxsize=64)
        self._reader_thread: Optional[threading.Thread] = None
        self._backend: str = "none"
        self._device: Optional[str] = None
        self._consecutive_failures: int = 0
        self._start_encoder()

    def _build_cmd(self, backend: str, device: Optional[str]) -> Optional[List[str]]:
        if backend == "nvenc":
            return [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "yuv420p",
                "-s", f"{self.width}x{self.height}",
                "-r", str(self.fps),
                "-i", "-",
                "-c:v", "h264_nvenc",
                "-preset", "p1",
                "-tune", "ull",
                "-rc", "cbr",
                "-zerolatency", "1",
                "-b:v", f"{self.bitrate_k}k",
                "-maxrate", f"{self.bitrate_k * 3 // 2}k",
                "-bufsize", f"{self.bitrate_k // 2}k",
                "-g", str(self.fps),
                "-bf", "0",
                "-f", "h264", "-"
            ]
        if backend == "amf":
            return [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "yuv420p",
                "-s", f"{self.width}x{self.height}",
                "-r", str(self.fps),
                "-i", "-",
                "-c:v", "h264_amf",
                "-usage", "ultralowlatency",
                "-quality", "speed",
                "-b:v", f"{self.bitrate_k}k",
                "-maxrate", f"{self.bitrate_k * 3 // 2}k",
                "-bufsize", f"{self.bitrate_k // 2}k",
                "-g", str(self.fps),
                "-bf", "0",
                "-f", "h264", "-"
            ]
        if backend == "qsv":
            return [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "yuv420p",
                "-s", f"{self.width}x{self.height}",
                "-r", str(self.fps),
                "-i", "-",
                "-c:v", "h264_qsv",
                "-preset", "veryfast",
                "-b:v", f"{self.bitrate_k}k",
                "-maxrate", f"{self.bitrate_k * 3 // 2}k",
                "-bufsize", f"{self.bitrate_k // 2}k",
                "-g", str(self.fps),
                "-bf", "0",
                "-f", "h264", "-"
            ]
        if backend == "mf":
            return [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "yuv420p",
                "-s", f"{self.width}x{self.height}",
                "-r", str(self.fps),
                "-i", "-",
                "-c:v", "h264_mf",
                "-rate_control", "cbr",
                "-scenario", "live_streaming",
                "-b:v", f"{self.bitrate_k}k",
                "-g", str(self.fps),
                "-f", "h264", "-"
            ]
        if backend == "videotoolbox":
            return [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "yuv420p",
                "-s", f"{self.width}x{self.height}",
                "-r", str(self.fps),
                "-i", "-",
                "-c:v", "h264_videotoolbox",
                "-realtime", "true",
                "-allow_sw", "1",
                "-b:v", f"{self.bitrate_k}k",
                "-maxrate", f"{self.bitrate_k * 3 // 2}k",
                "-bufsize", f"{self.bitrate_k // 2}k",
                "-g", str(self.fps),
                "-bf", "0",
                "-f", "h264", "-"
            ]
        if backend == "vaapi" and device:
            return [
                "ffmpeg", "-y", "-loglevel", "error",
                "-init_hw_device", f"vaapi=va:{device}",
                "-filter_hw_device", "va",
                "-f", "rawvideo", "-pix_fmt", "yuv420p",
                "-s", f"{self.width}x{self.height}",
                "-r", str(self.fps),
                "-i", "-",
                "-vf", "format=nv12,hwupload",
                "-c:v", "h264_vaapi",
                "-b:v", f"{self.bitrate_k}k",
                "-maxrate", f"{self.bitrate_k * 3 // 2}k",
                "-bufsize", f"{self.bitrate_k // 2}k",
                "-g", str(self.fps),
                "-bf", "0",
                "-f", "h264", "-"
            ]
        if backend == "libx264":
            return [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "yuv420p",
                "-s", f"{self.width}x{self.height}",
                "-r", str(self.fps),
                "-i", "-",
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-tune", "zerolatency",
                "-threads", "4",
                "-pix_fmt", "yuv420p",
                "-g", str(self.fps),
                "-bf", "0",
                "-x264-params", f"keyint={self.fps}:min-keyint={self.fps}:scenecut=0:repeat-headers=1",
                "-b:v", f"{self.bitrate_k}k",
                "-maxrate", f"{self.bitrate_k * 3 // 2}k",
                "-bufsize", f"{self.bitrate_k // 2}k",
                "-f", "h264", "-"
            ]
        if backend == "libopenh264":
            return [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "yuv420p",
                "-s", f"{self.width}x{self.height}",
                "-r", str(self.fps),
                "-i", "-",
                "-c:v", "libopenh264",
                "-b:v", f"{self.bitrate_k}k",
                "-g", str(self.fps),
                "-f", "h264", "-"
            ]
        return None

    def _pipe_reader_worker(self, stdout_pipe: Any, q: "queue.Queue[bytes]") -> None:
        try:
            while True:
                data = stdout_pipe.read1(65536) if hasattr(stdout_pipe, "read1") else os.read(stdout_pipe.fileno(), 65536)
                if not data:
                    break
                try:
                    q.put_nowait(data)
                except queue.Full:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        q.put_nowait(data)
                    except queue.Full:
                        pass
        except Exception:
            pass

    def _start_encoder(self) -> None:
        self.stop()
        backend, device = self._probe_backend()
        if backend == "none":
            self._backend = "none"
            return

        cmd = self._build_cmd(backend, device)
        if not cmd:
            return
        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
                creationflags=_SUBPROC_NO_WINDOW,
            )
            self._backend = backend
            self._device = device
        except Exception as e:
            logger.warning("Could not launch ffmpeg (%s): %s", backend, e)
            self.proc = None
            return

        if self.proc and self.proc.stdout:
            self._fd = self.proc.stdout.fileno()
            if self._use_reader_thread:
                self._out_queue = queue.Queue(maxsize=64)
                self._reader_thread = threading.Thread(
                    target=self._pipe_reader_worker,
                    args=(self.proc.stdout, self._out_queue),
                    daemon=True,
                    name="vb_h264_reader",
                )
                self._reader_thread.start()
            elif fcntl is not None:
                fl = fcntl.fcntl(self._fd, fcntl.F_GETFL)
                fcntl.fcntl(self._fd, fcntl.F_SETFL, fl | os.O_NONBLOCK)

    def _handle_proc_failure(self) -> None:
        self._consecutive_failures += 1
        if self._backend in ("vaapi", "nvenc", "amf", "qsv", "mf", "videotoolbox"):
            logger.warning("Hardware H.264 encoder (%s) failed at runtime; permanently switching to libx264.", self._backend)
            H264LiveStreamEncoder._cached_backend = ("libx264", None)
            self._consecutive_failures = 0
            self._start_encoder()
        elif self._consecutive_failures >= 3:
            logger.warning("H.264 encoder (%s) failed repeatedly; disabling H.264 pipe for session.", self._backend)
            H264LiveStreamEncoder._cached_backend = ("none", None)
            self.stop()
            self._backend = "none"
        else:
            self._start_encoder()

    def encode_frame(self, yuv_bytes: Union[bytes, bytearray, memoryview]) -> Optional[bytes]:
        if self._backend == "none":
            return None
        if not self.proc or not self.proc.stdin or self._fd is None:
            return None
        if self.proc.poll() is not None:
            self._handle_proc_failure()
            if not self.proc or not self.proc.stdin or self._fd is None:
                return None
        try:
            self.proc.stdin.write(yuv_bytes)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            self._handle_proc_failure()
            return None

        # Wait up to 40ms for ffmpeg to output the encoded NAL frame
        chunks: List[bytes] = []
        if self._use_reader_thread:
            try:
                first = self._out_queue.get(timeout=0.04)
                chunks.append(first)
                for _ in range(30):
                    try:
                        chunks.append(self._out_queue.get_nowait())
                    except queue.Empty:
                        break
            except queue.Empty:
                pass
        else:
            r, _, _ = select.select([self._fd], [], [], 0.04)
            if r:
                for _ in range(30):
                    try:
                        chunk = os.read(self._fd, 65536)
                        if not chunk:
                            break
                        chunks.append(chunk)
                    except (BlockingIOError, OSError):
                        break
        if chunks:
            self._consecutive_failures = 0
            return b"".join(chunks)
        return None

    def stop(self) -> None:
        proc = self.proc
        self.proc = None
        self._fd = None
        if proc:
            try:
                if proc.stdin:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=0.5)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                        try:
                            proc.wait(timeout=1.0)
                        except Exception:
                            pass
                else:
                    try:
                        proc.wait(timeout=0.1)
                    except Exception:
                        pass
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            if proc.stdout:
                try:
                    proc.stdout.close()
                except Exception:
                    pass
        rt = self._reader_thread
        self._reader_thread = None
        if rt is not None and rt.is_alive():
            try:
                rt.join(timeout=0.3)
            except Exception:
                pass
        if self._out_queue is not None:
            while True:
                try:
                    self._out_queue.get_nowait()
                except queue.Empty:
                    break


# ============================================================================
# Persistent Profile, Session Storage & Security Helpers
# ============================================================================
def get_vortex_config_dir() -> str:
    """Returns the user config/profile directory (~/.config/vortexremotebrowser, %APPDATA%\\VortexRemoteBrowser, or $VORTEX_PROFILE_DIR)."""
    env_dir = os.environ.get("VORTEX_PROFILE_DIR", "").strip()
    if env_dir:
        cfg_dir = os.path.expanduser(env_dir)
    elif _IS_WINDOWS:
        base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        cfg_dir = os.path.join(base, "VortexRemoteBrowser")
    else:
        cfg_dir = os.path.expanduser("~/.config/vortexremotebrowser")
    os.makedirs(cfg_dir, mode=0o700, exist_ok=True)
    return cfg_dir


def get_vortex_profile_dir(engine: str) -> str:
    eng = (engine or "chromium").lower()
    if eng == "firefox":
        subdir = "firefox_profile"
    elif eng == "camoufox":
        subdir = "camoufox_profile"
    elif eng == "webkit":
        subdir = "webkit_profile"
    elif eng == "brave":
        subdir = "brave_profile"
    else:
        subdir = "chromium_profile"
    return os.path.join(get_vortex_config_dir(), subdir)


def get_vortex_storage_state_path(engine: str) -> str:
    return os.path.join(get_vortex_config_dir(), f"{engine}_storage_state.json")


def _load_or_create_camoufox_fingerprint(width: int, height: int) -> Optional[Dict[str, Any]]:
    """Returns a stable Camoufox fingerprint stored in the config dir.

    Cloudflare binds cf_clearance cookies to the browser identity, so the persistent profile must
    keep presenting the same fingerprint across restarts instead of a new random one per launch.
    Delete camoufox_fingerprint.json to roll a new identity.
    """
    if _camoufox_generate_fingerprint is None:
        return None
    fp_path = os.path.join(get_vortex_config_dir(), "camoufox_fingerprint.json")
    try:
        if os.path.isfile(fp_path):
            with open(fp_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data:
                return data
    except Exception as exc:
        logger.warning("Could not read %s (%s); generating a new Camoufox fingerprint", fp_path, exc)
    host_os = "windows" if _IS_WINDOWS else ("macos" if platform.system() == "Darwin" else "linux")
    try:
        fp = _camoufox_generate_fingerprint(os=host_os, window=(int(width), int(height)))
    except Exception as exc:
        logger.warning("Camoufox fingerprint generation failed (%s); using a per-launch identity", exc)
        return None
    try:
        tmp_path = fp_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(fp, f)
        os.replace(tmp_path, fp_path)
        try:
            os.chmod(fp_path, 0o600)
        except Exception:
            pass
        logger.info("Generated persistent Camoufox fingerprint (%s) at %s", host_os, fp_path)
    except Exception as exc:
        logger.warning("Could not save Camoufox fingerprint to %s: %s", fp_path, exc)
    return fp


def _load_saved_headed_override() -> Optional[bool]:
    p = os.path.join(get_vortex_config_dir(), "headed_mode.txt")
    if not os.path.isfile(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            v = f.read().strip().lower()
        if v in ("1", "true", "on", "yes"):
            return True
        if v in ("0", "false", "off", "no"):
            return False
    except Exception:
        pass
    return None


def _save_headed_override(val: bool) -> None:
    try:
        p = os.path.join(get_vortex_config_dir(), "headed_mode.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write("1\n" if val else "0\n")
    except Exception:
        pass


def _load_saved_core_override() -> Optional[str]:
    p = os.path.join(get_vortex_config_dir(), "core_mode.txt")
    if not os.path.isfile(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            v = f.read().strip().lower()
        if v in _VALID_CORES:
            return v
    except Exception:
        pass
    return None


def _save_core_override(val: str) -> None:
    try:
        p = os.path.join(get_vortex_config_dir(), "core_mode.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write(val + "\n")
    except Exception:
        pass


def _load_saved_spoof_profile() -> str:
    env_p = os.environ.get("VORTEX_SPOOF_PROFILE", "").strip()
    if env_p:
        return normalize_spoof_profile(env_p)
    p = os.path.join(get_vortex_config_dir(), "spoof_profile.txt")
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                return normalize_spoof_profile(f.read().strip())
        except Exception:
            pass
    return "default"


def _save_spoof_profile_override(profile_id: str) -> None:
    try:
        p = os.path.join(get_vortex_config_dir(), "spoof_profile.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write(f"{normalize_spoof_profile(profile_id)}\n")
    except Exception:
        pass


def _extract_chrome_major(ua: Optional[str]) -> str:
    if ua:
        m = re.search(r"Chrome/(\d+)\.", ua)
        if m:
            return m.group(1)
    return "134"


def _list_win32_browser_hwnds() -> set:
    """Returns set of currently visible top-level Chromium/Firefox HWNDs on Windows."""
    if not _IS_WINDOWS:
        return set()
    found: set = set()
    try:
        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
        cls_buf = ctypes.create_unicode_buffer(128)

        def _cb(hwnd, _lparam):
            if hwnd and user32.IsWindowVisible(hwnd):
                user32.GetClassNameW(hwnd, cls_buf, 127)
                cname = cls_buf.value
                if cname in ("Chrome_WidgetWin_1", "MozillaWindowClass"):
                    found.add(int(hwnd))
            return 1

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    return found


class _Win32DesktopBridge:
    """Full-window GDI/DWM capture + Win32 SendInput bridge for Windows Headed Mode."""

    _VK_MAP: Dict[str, int] = {
        "Enter": 0x0D,
        "Return": 0x0D,
        "Backspace": 0x08,
        "Tab": 0x09,
        "Escape": 0x1B,
        "Delete": 0x2E,
        "Space": 0x20,
        " ": 0x20,
        "PageUp": 0x21,
        "PageDown": 0x22,
        "End": 0x23,
        "Home": 0x24,
        "ArrowLeft": 0x25,
        "ArrowUp": 0x26,
        "ArrowRight": 0x27,
        "ArrowDown": 0x28,
        "F1": 0x70,
        "F2": 0x71,
        "F3": 0x72,
        "F4": 0x73,
        "F5": 0x74,
        "F6": 0x75,
        "F7": 0x76,
        "F8": 0x77,
        "F9": 0x78,
        "F10": 0x79,
    }

    def __init__(self, pre_hwnds: Optional[set] = None) -> None:
        self.pre_hwnds: set = set(pre_hwnds or set())
        self.hwnd: int = 0
        self.pid: int = 0
        self._lock = threading.Lock()
        self._dib_w: int = 0
        self._dib_h: int = 0
        self._mem_dc: int = 0
        self._hbmp: int = 0
        self._old_bmp: int = 0
        self._bits_ptr = ctypes.c_void_p(0)
        self._init_dpi_awareness()
        self._setup_win32_types()

    @staticmethod
    def _init_dpi_awareness() -> None:
        if not _IS_WINDOWS:
            return
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
            return
        except Exception:
            pass
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

    def _setup_win32_types(self) -> None:
        if not _IS_WINDOWS:
            return

        class _RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class _BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", ctypes.c_uint32),
                ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32),
                ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16),
                ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32),
                ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32),
                ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32),
            ]

        class _MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", ctypes.c_long),
                ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_uint32),
                ("dwFlags", ctypes.c_uint32),
                ("time", ctypes.c_uint32),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", ctypes.c_uint16),
                ("wScan", ctypes.c_uint16),
                ("dwFlags", ctypes.c_uint32),
                ("time", ctypes.c_uint32),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]

        class _INPUT(ctypes.Structure):
            _fields_ = [("type", ctypes.c_uint32), ("u", _INPUT_UNION)]

        self._RECT = _RECT
        self._BITMAPINFOHEADER = _BITMAPINFOHEADER
        self._INPUT = _INPUT

    def close(self) -> None:
        if not _IS_WINDOWS:
            return
        if _FAST_PIXCONV is not None and _HAS_WIN32_CAPTURE:
            try:
                _FAST_PIXCONV.win32_close_handles()
            except Exception:
                pass
        with self._lock:
            self._destroy_dib_locked()

    def _destroy_dib_locked(self) -> None:
        gdi32 = ctypes.windll.gdi32
        if self._mem_dc and self._old_bmp:
            gdi32.SelectObject(ctypes.c_void_p(self._mem_dc), ctypes.c_void_p(self._old_bmp))
            self._old_bmp = 0
        if self._hbmp:
            gdi32.DeleteObject(ctypes.c_void_p(self._hbmp))
            self._hbmp = 0
        if self._mem_dc:
            gdi32.DeleteDC(ctypes.c_void_p(self._mem_dc))
            self._mem_dc = 0
        self._bits_ptr = ctypes.c_void_p(0)
        self._dib_w = 0
        self._dib_h = 0

    def _find_browser_hwnd(self) -> int:
        user32 = ctypes.windll.user32
        if self.hwnd and user32.IsWindow(ctypes.c_void_p(self.hwnd)) and user32.IsWindowVisible(ctypes.c_void_p(self.hwnd)):
            return self.hwnd

        candidates: List[Tuple[int, int, int]] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
        cls_buf = ctypes.create_unicode_buffer(128)
        rc = self._RECT()
        pid_out = ctypes.c_uint32(0)

        def _cb(hwnd, _lp):
            if not hwnd or not user32.IsWindowVisible(hwnd):
                return 1
            h_int = int(hwnd)
            user32.GetClassNameW(hwnd, cls_buf, 127)
            if cls_buf.value not in ("Chrome_WidgetWin_1", "MozillaWindowClass"):
                return 1
            user32.GetWindowRect(hwnd, ctypes.byref(rc))
            w = rc.right - rc.left
            h = rc.bottom - rc.top
            if w < 240 or h < 160:
                return 1
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_out))
            is_new = 1 if h_int not in self.pre_hwnds else 0
            candidates.append((is_new, w * h, h_int))
            return 1

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        if not candidates:
            return 0
        candidates.sort(reverse=True)
        chosen = candidates[0][2]
        user32.GetWindowThreadProcessId(ctypes.c_void_p(chosen), ctypes.byref(pid_out))
        self.hwnd = chosen
        self.pid = int(pid_out.value)
        return chosen

    def _get_visible_origin(self, hwnd: int) -> Tuple[int, int]:
        if not hwnd:
            return 0, 0
        rc = self._RECT()
        try:
            hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
                ctypes.c_void_p(hwnd),
                9,  # DWMWA_EXTENDED_FRAME_BOUNDS
                ctypes.byref(rc),
                ctypes.sizeof(rc),
            )
            if hr == 0 and rc.right > rc.left and rc.bottom > rc.top:
                return int(rc.left), int(rc.top)
        except Exception:
            pass
        try:
            ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rc))
            return int(rc.left), int(rc.top)
        except Exception:
            return 0, 0

    def resize_window(self, width: int, height: int) -> None:
        if not _IS_WINDOWS:
            return
        hwnd = self._find_browser_hwnd()
        if not hwnd:
            return
        if _FAST_PIXCONV is not None and _HAS_WIN32_CAPTURE:
            try:
                _FAST_PIXCONV.win32_resize_main_window(int(hwnd), int(self.pid), int(width), int(height))
                return
            except Exception:
                pass
        user32 = ctypes.windll.user32
        try:
            # Restore if maximized/minimized so SetWindowPos sets exact pixel size
            if user32.IsZoomed(ctypes.c_void_p(hwnd)) or user32.IsIconic(ctypes.c_void_p(hwnd)):
                user32.ShowWindow(ctypes.c_void_p(hwnd), 9)  # SW_RESTORE
            win_rc = self._RECT()
            ext_rc = self._RECT()
            user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(win_rc))
            pad_l = pad_t = pad_r = pad_b = 0
            try:
                hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
                    ctypes.c_void_p(hwnd),
                    9,  # DWMWA_EXTENDED_FRAME_BOUNDS
                    ctypes.byref(ext_rc),
                    ctypes.sizeof(ext_rc),
                )
                if hr == 0:
                    pad_l = max(0, ext_rc.left - win_rc.left)
                    pad_t = max(0, ext_rc.top - win_rc.top)
                    pad_r = max(0, win_rc.right - ext_rc.right)
                    pad_b = max(0, win_rc.bottom - ext_rc.bottom)
            except Exception:
                pass
            tx = -pad_l
            ty = -pad_t
            tw = width + pad_l + pad_r
            th = height + pad_t + pad_b
            if win_rc.left != tx or win_rc.top != ty or (win_rc.right - win_rc.left) != tw or (win_rc.bottom - win_rc.top) != th:
                user32.SetWindowPos(ctypes.c_void_p(hwnd), 0, tx, ty, tw, th, 0x0014)  # SWP_NOZORDER | SWP_NOACTIVATE
        except Exception:
            pass

    def _ensure_foreground(self) -> None:
        user32 = ctypes.windll.user32
        hwnd = self._find_browser_hwnd()
        if not hwnd:
            return
        fg = user32.GetForegroundWindow()
        if fg:
            fg_pid = ctypes.c_uint32(0)
            user32.GetWindowThreadProcessId(ctypes.c_void_p(fg), ctypes.byref(fg_pid))
            if int(fg_pid.value) == self.pid and self.pid != 0:
                return
        try:
            user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
        except Exception:
            pass

    def send_mouse(self, event_kind: int, x: int, y: int, button_or_delta: int) -> None:
        if not _IS_WINDOWS:
            return
        hwnd = self._find_browser_hwnd()
        if _FAST_PIXCONV is not None and _HAS_WIN32_CAPTURE:
            try:
                _FAST_PIXCONV.win32_send_mouse(int(hwnd), int(self.pid), int(event_kind), int(x), int(y), int(button_or_delta))
                return
            except Exception:
                pass
        user32 = ctypes.windll.user32
        if event_kind in (1, 3):
            self._ensure_foreground()
        ox, oy = self._get_visible_origin(hwnd)
        user32.SetCursorPos(int(ox + x), int(oy + y))
        if event_kind in (1, 2, 3):
            if button_or_delta == 2:
                dn_f, up_f = 0x0020, 0x0040
            elif button_or_delta == 3:
                dn_f, up_f = 0x0008, 0x0010
            else:
                dn_f, up_f = 0x0002, 0x0004
            if event_kind == 1:
                user32.mouse_event(dn_f, 0, 0, 0, 0)
            elif event_kind == 2:
                user32.mouse_event(up_f, 0, 0, 0, 0)
            else:
                user32.mouse_event(dn_f, 0, 0, 0, 0)
                user32.mouse_event(up_f, 0, 0, 0, 0)
        elif event_kind == 4 and button_or_delta != 0:
            # Win32 positive wheel delta scrolls UP; protocol negative delta_y scrolls UP
            wdelta = int(-button_or_delta)
            user32.mouse_event(0x0800, 0, 0, ctypes.c_uint32(wdelta & 0xFFFFFFFF).value, 0)

    def _send_vk(self, vk: int, shift: bool = False, ctrl: bool = False) -> None:
        user32 = ctypes.windll.user32
        events = []
        if ctrl:
            events.append((0x11, 0, 0))
        if shift:
            events.append((0x10, 0, 0))
        events.append((vk, 0, 0))
        events.append((vk, 0, 0x0002))
        if shift:
            events.append((0x10, 0, 0x0002))
        if ctrl:
            events.append((0x11, 0, 0x0002))
        arr = (self._INPUT * len(events))()
        for i, (v_k, scan, flg) in enumerate(events):
            arr[i].type = 1  # INPUT_KEYBOARD
            arr[i].u.ki.wVk = v_k
            arr[i].u.ki.wScan = scan
            arr[i].u.ki.dwFlags = flg
        user32.SendInput(len(events), ctypes.byref(arr), ctypes.sizeof(self._INPUT))

    def _send_unicode_text(self, text: str) -> None:
        user32 = ctypes.windll.user32
        u16 = text.encode("utf-16-le")
        codes = [int.from_bytes(u16[i : i + 2], "little") for i in range(0, len(u16), 2)]
        if not codes:
            return
        arr = (self._INPUT * (len(codes) * 2))()
        idx = 0
        for code in codes:
            arr[idx].type = 1
            arr[idx].u.ki.wVk = 0
            arr[idx].u.ki.wScan = code
            arr[idx].u.ki.dwFlags = 0x0004  # KEYEVENTF_UNICODE
            idx += 1
            arr[idx].type = 1
            arr[idx].u.ki.wVk = 0
            arr[idx].u.ki.wScan = code
            arr[idx].u.ki.dwFlags = 0x0004 | 0x0002  # KEYEVENTF_UNICODE | KEYEVENTF_KEYUP
            idx += 1
        user32.SendInput(idx, ctypes.byref(arr), ctypes.sizeof(self._INPUT))

    def send_key(self, key_code: int, text_or_url: str, amiga_clipboard: str = "") -> None:
        if not _IS_WINDOWS:
            return
        self._ensure_foreground()
        t = text_or_url or ""
        if t in ("Paste", "Control+v", "Control+V") or key_code == 22:
            if amiga_clipboard:
                for part_i, line in enumerate(amiga_clipboard.splitlines()):
                    if part_i > 0:
                        self._send_vk(0x0D)
                    if line:
                        self._send_unicode_text(line)
            else:
                self._send_vk(ord("V"), ctrl=True)
        elif t in ("Copy", "Control+c", "Control+C") or key_code == 3:
            self._send_vk(ord("C"), ctrl=True)
        elif t in ("Cut", "Control+x", "Control+X") or key_code == 24:
            self._send_vk(ord("X"), ctrl=True)
        elif t in ("SelectAll", "Control+a", "Control+A") or key_code == 1:
            self._send_vk(ord("A"), ctrl=True)
        elif t in ("Undo", "Control+z", "Control+Z") or key_code == 26:
            self._send_vk(ord("Z"), ctrl=True)
        elif t in ("Redo", "Control+y", "Control+Y") or key_code == 25:
            self._send_vk(ord("Y"), ctrl=True)
        elif t.startswith("Shift+"):
            sub = t.split("+", 1)[1]
            vk = self._VK_MAP.get(sub, 0)
            if vk:
                self._send_vk(vk, shift=True)
        elif t in self._VK_MAP:
            self._send_vk(self._VK_MAP[t])
        elif len(t) >= 1:
            self._send_unicode_text(t)
        elif 0x20 <= key_code <= 0x7E:
            self._send_unicode_text(chr(key_code))

    def capture_rgb24(self, width: int, height: int) -> Optional[bytes]:
        """Captures (0, 0, width, height) of the Windows headed browser (incl. extension popups) as RGB24 bytes."""
        if not _IS_WINDOWS or width < 2 or height < 2:
            return None
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        hwnd = self._find_browser_hwnd()
        if not hwnd:
            return None

        with self._lock:
            scr_dc = user32.GetDC(0)
            if not scr_dc:
                return None
            try:
                if not self._mem_dc or self._dib_w != width or self._dib_h != height:
                    self._destroy_dib_locked()
                    mem_dc = gdi32.CreateCompatibleDC(ctypes.c_void_p(scr_dc))
                    if not mem_dc:
                        return None
                    bmi = self._BITMAPINFOHEADER()
                    bmi.biSize = ctypes.sizeof(self._BITMAPINFOHEADER)
                    bmi.biWidth = width
                    bmi.biHeight = -height  # top-down DIB
                    bmi.biPlanes = 1
                    bmi.biBitCount = 32
                    bmi.biCompression = 0  # BI_RGB (BGRX)
                    bmi.biSizeImage = width * height * 4
                    bits = ctypes.c_void_p(0)
                    hbmp = gdi32.CreateDIBSection(
                        ctypes.c_void_p(mem_dc),
                        ctypes.byref(bmi),
                        0,
                        ctypes.byref(bits),
                        None,
                        0,
                    )
                    if not hbmp or not bits.value:
                        gdi32.DeleteDC(ctypes.c_void_p(mem_dc))
                        return None
                    old = gdi32.SelectObject(ctypes.c_void_p(mem_dc), ctypes.c_void_p(hbmp))
                    self._mem_dc = int(mem_dc)
                    self._hbmp = int(hbmp)
                    self._old_bmp = int(old) if old else 0
                    self._bits_ptr = bits
                    self._dib_w = width
                    self._dib_h = height

                # Use fast screen BitBlt when browser (or its extension popup) is foreground; PrintWindow fallback if occluded
                fg = user32.GetForegroundWindow()
                fg_pid = ctypes.c_uint32(0)
                if fg:
                    user32.GetWindowThreadProcessId(ctypes.c_void_p(fg), ctypes.byref(fg_pid))
                is_fg = (self.pid != 0 and int(fg_pid.value) == self.pid)
                ox, oy = self._get_visible_origin(hwnd)
                ok = False
                if is_fg:
                    ok = bool(gdi32.BitBlt(ctypes.c_void_p(self._mem_dc), 0, 0, width, height, ctypes.c_void_p(scr_dc), ox, oy, 0x00CC0020))
                if not ok:
                    ok = bool(user32.PrintWindow(ctypes.c_void_p(hwnd), ctypes.c_void_p(self._mem_dc), 2))
                if not ok:
                    return None

                raw_bgrx = ctypes.string_at(self._bits_ptr, width * height * 4)
                return Image.frombuffer("RGB", (width, height), raw_bgrx, "raw", "BGRX", 0, 1).tobytes()
            finally:
                user32.ReleaseDC(0, ctypes.c_void_p(scr_dc))


def check_profile_needs_recovery(profile_dir: str, state_file: str, engine: str, is_fallback: bool) -> bool:
    """Checks whether backup storage_state recovery is needed (crash, missing DB, or temp fallback)."""
    if not os.path.isfile(state_file):
        return False
    if is_fallback:
        return True
    try:
        state_mtime = os.path.getmtime(state_file)
        if _is_firefox_engine(engine):
            cookies_db = os.path.join(profile_dir, "cookies.sqlite")
            if not os.path.isfile(cookies_db) or os.path.getsize(cookies_db) < 4096:
                return True
            return state_mtime > (os.path.getmtime(cookies_db) + 2.0)
        if engine == "webkit":
            cookies_db = os.path.join(profile_dir, "cookies.sqlite")
            if not os.path.isfile(cookies_db) or os.path.getsize(cookies_db) < 512:
                return True
            return state_mtime > (os.path.getmtime(cookies_db) + 2.0)

        cookies_db = os.path.join(profile_dir, "Default", "Cookies")
        if not os.path.isfile(cookies_db) or os.path.getsize(cookies_db) < 4096:
            return True
        prefs_file = os.path.join(profile_dir, "Default", "Preferences")
        if os.path.isfile(prefs_file):
            try:
                with open(prefs_file, "r", encoding="utf-8", errors="ignore") as f:
                    prefs = json.load(f)
                exit_type = (prefs.get("profile") or {}).get("exit_type")
                if exit_type and exit_type != "Normal":
                    return True
            except Exception:
                return True
        return state_mtime > (os.path.getmtime(cookies_db) + 2.0)
    except Exception:
        return False


def _collect_open_origins(context: BrowserContext) -> set[str]:
    origins: set[str] = set()
    try:
        pages = list(getattr(context, "pages", []) or [])
    except Exception:
        pages = []
    for p in pages:
        try:
            if p.is_closed():
                continue
            parsed = urlparse((p.url or "").strip())
            if parsed.scheme in ("http", "https") and parsed.netloc:
                origins.add(f"{parsed.scheme}://{parsed.netloc}")
        except Exception:
            pass
    return origins


def _sanitize_origin_storage(item: Any) -> Optional[Tuple[str, List[Dict[str, str]]]]:
    if not isinstance(item, dict):
        return None
    orig = item.get("origin")
    if not isinstance(orig, str) or not orig:
        return None
    ls_out: List[Dict[str, str]] = []
    origin_bytes = 0
    for entry in item.get("localStorage") or []:
        if not isinstance(entry, dict):
            continue
        k = entry.get("name")
        v = entry.get("value")
        if not isinstance(k, str) or not isinstance(v, str):
            continue
        item_bytes = len(k) + len(v)
        if item_bytes > 65536:
            continue
        if origin_bytes + item_bytes > 131072:
            break
        ls_out.append({"name": k, "value": v})
        origin_bytes += item_bytes
    return orig, ls_out


def _cookie_dedup_key(cookie: Dict[str, Any]) -> Optional[Tuple[str, str, str]]:
    """Returns canonical (name, bare_domain, path) key for host-vs-dot cookie collision detection."""
    if not isinstance(cookie, dict):
        return None
    name = cookie.get("name")
    dom = cookie.get("domain")
    path = cookie.get("path") or "/"
    if not name or not dom:
        return None
    return (str(name), str(dom).lstrip(".").lower(), str(path))


def _pick_winning_cookie(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Selects the surviving cookie when host-only and wildcard-dot variants collide."""
    all_positive = all(
        isinstance(it.get("expires"), (int, float)) and float(it.get("expires", -1)) > 0
        for it in items
    )
    if all_positive:
        return max(
            items,
            key=lambda it: (
                float(it.get("expires", 0)),
                1 if str(it.get("domain", "")).startswith(".") else 0,
            ),
        )
    return max(
        items,
        key=lambda it: (
            1 if str(it.get("domain", "")).startswith(".") else 0,
            float(it.get("expires", -1) or -1),
        ),
    )


def _deduplicate_cookie_list(cookies: Any) -> List[Dict[str, Any]]:
    """Removes colliding host-only vs .domain duplicates while leaving unrelated cookies untouched."""
    if not isinstance(cookies, list):
        return []
    grouped: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    for c in cookies:
        key = _cookie_dedup_key(c)
        if key is not None:
            grouped.setdefault(key, []).append(c)

    winners: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for key, items in grouped.items():
        if len(items) < 2:
            continue
        base_dom = key[1]
        has_bare = any(str(it.get("domain", "")).lower() == base_dom for it in items)
        has_dot = any(str(it.get("domain", "")).startswith(".") for it in items)
        if has_bare and has_dot:
            winners[key] = _pick_winning_cookie(items)

    if not winners:
        return [c for c in cookies if isinstance(c, dict)]

    emitted_keys: Set[Tuple[str, str, str]] = set()
    cleaned: List[Dict[str, Any]] = []
    for c in cookies:
        key = _cookie_dedup_key(c)
        if key is None:
            continue
        if key in winners:
            if key not in emitted_keys:
                cleaned.append(winners[key])
                emitted_keys.add(key)
        else:
            cleaned.append(c)
    return cleaned


def _build_cdp_cookie_param(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Builds a CDP Storage.setCookies payload preserving leading-dot domains and partitionKey."""
    name = raw.get("name")
    value = raw.get("value")
    domain = raw.get("domain")
    if not name or value is None or not domain:
        return None
    param: Dict[str, Any] = {
        "name": str(name),
        "value": str(value),
        "domain": str(domain),
        "path": str(raw.get("path") or "/"),
        "secure": bool(raw.get("secure", False)),
        "httpOnly": bool(raw.get("httpOnly", False)),
    }
    exp = raw.get("expires")
    if isinstance(exp, (int, float)) and float(exp) > 0:
        param["expires"] = float(exp)
    same_site = raw.get("sameSite")
    if same_site in ("Strict", "Lax", "None"):
        param["sameSite"] = same_site
    if isinstance(raw.get("partitionKey"), dict):
        param["partitionKey"] = raw["partitionKey"]
    return param


async def _cdp_set_cookies(context: BrowserContext, cookies: List[Dict[str, Any]]) -> bool:
    """Restores cookies via CDP Storage.setCookies so wildcard leading dots stay intact."""
    params = [p for c in cookies if (p := _build_cdp_cookie_param(c)) is not None]
    if not params:
        return True
    page = None
    created_temp = False
    cdp = None
    try:
        existing_pages = list(getattr(context, "pages", []) or [])
        page = existing_pages[0] if existing_pages else await context.new_page()
        created_temp = len(existing_pages) == 0
        cdp = await context.new_cdp_session(page)
        await cdp.send("Storage.setCookies", {"cookies": params})
        return True
    except Exception:
        try:
            fallback = []
            for p in params:
                ck = dict(p)
                ck.pop("partitionKey", None)
                fallback.append(ck)
            await context.add_cookies(fallback)
            return True
        except Exception:
            return False
    finally:
        await _safe_detach_cdp_session(cdp)
        if created_temp and page is not None:
            try:
                await page.close()
            except Exception:
                pass


async def export_merged_storage_state(context: BrowserContext, state_file: str) -> bool:
    """Exports cookies and sanitized localStorage cleanly without bloating IPC/disk via IndexedDB."""
    if not context:
        return False
    try:
        new_state = await asyncio.wait_for(context.storage_state(), timeout=5.0)
        if not isinstance(new_state, dict):
            return False

        prev_state: dict = {}
        if os.path.isfile(state_file):
            try:
                with open(state_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    prev_state = loaded
            except Exception:
                prev_state = {}

        open_origins = _collect_open_origins(context)
        prev_closed: dict[str, dict] = {}
        for item in prev_state.get("origins") or []:
            san = _sanitize_origin_storage(item)
            if san is None:
                continue
            orig, ls_out = san
            if orig not in open_origins and ls_out:
                prev_closed[orig] = {"origin": orig, "localStorage": ls_out}

        active_new: dict[str, dict] = {}
        other_new: dict[str, dict] = {}
        for item in new_state.get("origins") or []:
            san = _sanitize_origin_storage(item)
            if san is None:
                continue
            orig, ls_out = san
            prev_closed.pop(orig, None)
            if ls_out:
                entry = {"origin": orig, "localStorage": ls_out}
                if orig in open_origins:
                    active_new[orig] = entry
                else:
                    other_new[orig] = entry

        # Cap total retained origins at 64, preferring currently open origins and newest additions
        retained: dict[str, dict] = {}
        for d in (active_new, other_new):
            for k, v in d.items():
                if len(retained) >= 64:
                    break
                retained[k] = v
        if len(retained) < 64 and prev_closed:
            for k, v in reversed(list(prev_closed.items())):
                if len(retained) >= 64:
                    break
                if k not in retained:
                    retained[k] = v

        raw_cookies = new_state.get("cookies") if isinstance(new_state.get("cookies"), list) else (prev_state.get("cookies") or [])
        payload = {
            "cookies": _deduplicate_cookie_list(raw_cookies),
            "origins": list(retained.values()),
        }

        parent_dir = os.path.dirname(state_file)
        os.makedirs(parent_dir, mode=0o700, exist_ok=True)
        tmp_path = f"{state_file}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        try:
            os.chmod(tmp_path, 0o600)
        except Exception:
            pass
        os.replace(tmp_path, state_file)
        return True
    except Exception as exc:
        logger.debug("export_merged_storage_state warning: %s", exc)
        return False


def _build_local_storage_recovery_script(origins: list) -> str:
    """Builds an origin-scoped init script to recover missing localStorage keys after crashes."""
    origin_map: Dict[str, Dict[str, str]] = {}
    total_bytes = 0
    for item in origins:
        if not isinstance(item, dict):
            continue
        origin = item.get("origin")
        ls_items = item.get("localStorage") or []
        if not isinstance(origin, str) or not (origin.startswith("http://") or origin.startswith("https://")):
            continue
        if origin.startswith("http://127.0.0.1") or origin.startswith("http://localhost"):
            continue
        kv: Dict[str, str] = {}
        for entry in ls_items:
            if not isinstance(entry, dict):
                continue
            k = entry.get("name")
            v = entry.get("value")
            if isinstance(k, str) and isinstance(v, str):
                pair_bytes = len(k) + len(v)
                if total_bytes + pair_bytes > 262144:
                    continue
                kv[k] = v
                total_bytes += pair_bytes
        if kv:
            origin_map[origin] = kv
            if len(origin_map) >= 64:
                break
    if not origin_map:
        return ""
    encoded_map = json.dumps(origin_map)
    return f"""(() => {{
        if (window.__vortexLsRecovered) return;
        window.__vortexLsRecovered = true;
        try {{
            if (window.sessionStorage && window.sessionStorage.getItem('__vortex_ls_rec_done') === '1') return;
        }} catch (e) {{}}
        try {{
            const recoveryMap = {encoded_map};
            const entries = recoveryMap[window.location.origin];
            if (!entries) return;
            for (const [k, v] of Object.entries(entries)) {{
                try {{
                    if (window.localStorage.getItem(k) === null) {{
                        window.localStorage.setItem(k, v);
                    }}
                }} catch (e) {{}}
            }}
            try {{
                if (window.sessionStorage) window.sessionStorage.setItem('__vortex_ls_rec_done', '1');
            }} catch (e) {{}}
        }} catch (e) {{}}
    }})();"""


async def recover_profile_storage_state(context: BrowserContext, state_file: str) -> None:
    """Restores missing non-expired cookies and backup localStorage after crash or temp fallback."""
    if not context or not os.path.isfile(state_file):
        return
    try:
        with open(state_file, "r", encoding="utf-8") as f:
            payload = json.load(f)
        if not isinstance(payload, dict):
            return
    except Exception as exc:
        logger.debug("recover_profile_storage_state read warning: %s", exc)
        return

    try:
        existing_cookies = await context.cookies()
        existing_keys = {
            key
            for c in existing_cookies
            if (key := _cookie_dedup_key(c)) is not None
        }
    except Exception:
        existing_keys = set()

    now_ts = time.time()
    grouped_missing: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    for raw in payload.get("cookies") or []:
        norm_key = _cookie_dedup_key(raw)
        if norm_key is None or norm_key in existing_keys:
            continue
        if raw.get("value") is None:
            continue
        exp = raw.get("expires")
        if isinstance(exp, (int, float)) and exp > 0 and exp <= now_ts:
            continue
        grouped_missing.setdefault(norm_key, []).append(raw)

    to_restore: List[Dict[str, Any]] = [
        param
        for items in grouped_missing.values()
        if (param := _build_cdp_cookie_param(_pick_winning_cookie(items))) is not None
    ]

    if to_restore:
        try:
            if await _cdp_set_cookies(context, to_restore):
                logger.info("Recovered %d missing persistent cookie(s) from %s", len(to_restore), state_file)
        except Exception as exc:
            logger.debug("recover_profile_storage_state restore warning: %s", exc)

    recovery_js = _build_local_storage_recovery_script(payload.get("origins") or [])
    if recovery_js:
        try:
            await context.add_init_script(recovery_js)
            logger.info("Installed localStorage crash-recovery fallback from %s", state_file)
        except Exception as exc:
            logger.debug("recover_profile_storage_state init script warning: %s", exc)


async def deduplicate_context_cookies(context: BrowserContext) -> None:
    """Remove stale host-only vs dot-domain duplicate cookies (e.g. phpBB sid mismatch causing invalid form tokens)."""
    if not context:
        return
    try:
        cookies = await context.cookies()
    except Exception:
        return
    grouped: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    for c in cookies:
        key = _cookie_dedup_key(c)
        if key is not None:
            grouped.setdefault(key, []).append(c)

    conflicts: List[Tuple[str, str, str, Dict[str, Any]]] = []
    for (name, base_dom, path), items in grouped.items():
        if len(items) < 2:
            continue
        if not any(str(it.get("domain", "")).lower() == base_dom for it in items):
            continue
        if not any(str(it.get("domain", "")).startswith(".") for it in items):
            continue
        winner = _pick_winning_cookie(items)
        param = _build_cdp_cookie_param(winner)
        if param is not None:
            conflicts.append((name, base_dom, path, param))

    if not conflicts:
        return

    page = None
    created_temp = False
    cdp = None
    try:
        existing_pages = list(getattr(context, "pages", []) or [])
        page = existing_pages[0] if existing_pages else await context.new_page()
        created_temp = len(existing_pages) == 0
        cdp = await context.new_cdp_session(page)
        for name, base_dom, path, _param in conflicts:
            await cdp.send("Network.deleteCookies", {"name": name, "domain": base_dom, "path": path})
        await cdp.send("Storage.setCookies", {"cookies": [param for _, _, _, param in conflicts]})
        logger.info("Deduplicated %d conflicting host/domain cookie(s)", len(conflicts))
    except Exception as exc:
        logger.debug("deduplicate_context_cookies warning: %s", exc)
    finally:
        await _safe_detach_cdp_session(cdp)
        if created_temp and page is not None:
            try:
                await page.close()
            except Exception:
                pass


_CF_CLEARANCE_COOKIES = ("cf_clearance", "__cf_bm")


async def drop_cloudflare_clearance_cookies(context: BrowserContext) -> int:
    """Deletes Cloudflare clearance cookies from the profile.

    cf_clearance is bound to the browser fingerprint it was earned with. After switching the
    automation core, headed mode or spoof profile, a stale cookie makes Cloudflare loop on its
    challenge page, so it is dropped and earned again with the new fingerprint.
    """
    if not context:
        return 0
    try:
        cookies = await context.cookies()
    except Exception:
        return 0
    stale = [c for c in cookies if str(c.get("name", "")) in _CF_CLEARANCE_COOKIES]
    if not stale:
        return 0
    # Playwright >= 1.43 / Patchright: filtered clear_cookies (also works for Firefox engines)
    try:
        for name in _CF_CLEARANCE_COOKIES:
            await context.clear_cookies(name=name)
        return len(stale)
    except Exception:
        pass
    page = None
    created_temp = False
    cdp = None
    try:
        existing_pages = list(getattr(context, "pages", []) or [])
        page = existing_pages[0] if existing_pages else await context.new_page()
        created_temp = len(existing_pages) == 0
        cdp = await context.new_cdp_session(page)
        for c in stale:
            await cdp.send("Network.deleteCookies", {
                "name": str(c.get("name", "")),
                "domain": str(c.get("domain", "")),
                "path": str(c.get("path", "/") or "/"),
            })
        return len(stale)
    except Exception as exc:
        logger.debug("drop_cloudflare_clearance_cookies warning: %s", exc)
        return 0
    finally:
        await _safe_detach_cdp_session(cdp)
        if created_temp and page is not None:
            try:
                await page.close()
            except Exception:
                pass


def _exported_login_version(path: str) -> str:
    st = os.stat(path)
    return f"{st.st_mtime_ns}-{st.st_size}"


def _load_imported_logins() -> Dict[str, str]:
    try:
        with open(os.path.join(get_vortex_config_dir(), "imported_logins.json"), "r", encoding="utf-8") as f:
            data = json.load(f)
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def _mark_login_imported(path: str) -> None:
    """Remembers that an exported login file (twitch_cookies.json, discord_token.txt, ...) is in the profile."""
    try:
        done = _load_imported_logins()
        done[os.path.basename(path)] = _exported_login_version(path)
        target = os.path.join(get_vortex_config_dir(), "imported_logins.json")
        tmp = f"{target}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(done, f)
        os.replace(tmp, target)
    except Exception as exc:
        logger.debug("Could not record imported login %s: %s", os.path.basename(path), exc)


def _exported_login_pending(path: str, already_logged_in: bool) -> bool:
    """True if an exported login file still has to be taken over into the browser profile.

    The files used to be loaded on every connect. Once the exported session had expired, that
    overwrote each new login and the user had to sign in again every time. Now each version of a
    file is taken over once. Files from before this record existed count as done if the profile
    already has a login and the file is older than a day.
    """
    try:
        recorded = _load_imported_logins().get(os.path.basename(path))
        if recorded is not None:
            return recorded != _exported_login_version(path)
        if already_logged_in and (time.time() - os.path.getmtime(path)) > 86400.0:
            _mark_login_imported(path)
            return False
        return True
    except Exception:
        return False


def _storage_state_has_key(state_file: str, origin: str, key: str) -> bool:
    try:
        with open(state_file, "r", encoding="utf-8") as f:
            state = json.load(f)
        for item in state.get("origins") or []:
            if item.get("origin") == origin:
                return any(e.get("name") == key for e in item.get("localStorage") or [])
    except Exception:
        pass
    return False


def _exported_cookie_expiry(cookie: Dict[str, Any]) -> float:
    """Without an expiry Chromium drops the cookie on exit, and the file is not loaded again."""
    for key in ("expires", "expirationDate"):
        exp = cookie.get(key)
        if isinstance(exp, (int, float)) and exp > 0:
            return float(exp)
    return time.time() + 180 * 86400.0


def _load_last_fingerprint_key() -> str:
    try:
        with open(os.path.join(get_vortex_config_dir(), "last_fingerprint.txt"), "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def _save_last_fingerprint_key(key: str) -> None:
    try:
        with open(os.path.join(get_vortex_config_dir(), "last_fingerprint.txt"), "w", encoding="utf-8") as f:
            f.write(key + "\n")
    except Exception:
        pass


def _detect_chromium_ua(executable_path: Optional[str]) -> Optional[str]:
    """Detects installed Chromium major version for a consistent Desktop User-Agent."""
    if not executable_path:
        return None
    major: Optional[str] = None
    if _IS_WINDOWS:
        # On Windows, chrome.exe is a GUI subsystem binary (--version prints nothing to stdout).
        # Inspect sibling version directories (e.g. Application\134.0.6998.89) or parent path first.
        try:
            exe_dir = os.path.dirname(os.path.abspath(executable_path))
            ver_candidates: List[Tuple[int, str]] = []
            if os.path.isdir(exe_dir):
                for entry in os.listdir(exe_dir):
                    m = re.match(r"^(\d+)\.\d+\.\d+\.\d+$", entry)
                    if m:
                        ver_candidates.append((int(m.group(1)), m.group(1)))
            if ver_candidates:
                ver_candidates.sort(reverse=True)
                major = ver_candidates[0][1]
        except Exception:
            pass
        if not major:
            try:
                ps_cmd = f"(Get-Item '{executable_path.replace(chr(39), chr(39)*2)}').VersionInfo.ProductVersion"
                out = subprocess.check_output(
                    ["powershell", "-NoProfile", "-Command", ps_cmd],
                    text=True,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    creationflags=_SUBPROC_NO_WINDOW,
                )
                m = re.search(r"\b(\d+)\.\d+\.\d+\.\d+\b", out)
                if m:
                    major = m.group(1)
            except Exception:
                pass
        if major:
            return (
                f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
            )
        return None
    try:
        out = subprocess.check_output(
            [executable_path, "--version"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        m = re.search(r"\b(\d+)\.\d+\.\d+\.\d+\b", out)
        if m:
            major = m.group(1)
            if platform.system() == "Darwin":
                return (
                    f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                    f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
                )
            return (
                f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
            )
    except Exception:
        pass
    return None


def _merge_chromium_feature_flags(args_list: List[str]) -> List[str]:
    """Merges repeated --enable-features / --disable-features flags so none overwrite earlier ones."""
    enable_vals: List[str] = []
    disable_vals: List[str] = []
    other_args: List[str] = []
    for arg in args_list:
        if arg.startswith("--enable-features="):
            for feat in arg.split("=", 1)[1].split(","):
                feat = feat.strip()
                if feat and feat not in enable_vals:
                    enable_vals.append(feat)
        elif arg.startswith("--disable-features="):
            for feat in arg.split("=", 1)[1].split(","):
                feat = feat.strip()
                if feat and feat not in disable_vals:
                    disable_vals.append(feat)
        else:
            other_args.append(arg)
    if enable_vals:
        other_args.append(f"--enable-features={','.join(enable_vals)}")
    if disable_vals:
        other_args.append(f"--disable-features={','.join(disable_vals)}")
    return other_args


# ============================================================================
# External Video Player HTTP Stream Relay (Single-Upstream Local Cache Proxy)
# ============================================================================
# YouTube in 2026 enforces JS challenges, mandatory site sleep intervals, and
# `&range=` URL chunking, and immediately responds with HTTP 403/429 if a player
# (like Amiga V-MPlayer / MPlayer) opens multiple Range=none / Range=bytes=0-
# probe connections directly against googlevideo.com.
#
# Solution: `_ExtCachedStream` runs ONE single background `yt-dlp` download
# (authenticated with the browser's cookies + Playwright's bundled `node` JS
# runtime) into a local growing temp file, parses exact MP4 faststart `Content-Length`
# from `ftyp`+`moov`+`mdat` headers as soon as the first ~256 KB lands on disk,
# and serves ALL V-MPlayer HTTP Range probes from local disk with ZERO extra
# upstream requests to YouTube!
_EXT_STREAM_REGISTRY: Dict[str, "_ExtCachedStream"] = {}
_EXT_STREAM_COUNTER: int = 0
_YTDLP_HAS_JS_RUNTIMES: Optional[bool] = None


# Minimum runtime versions yt-dlp's EJS challenge solver accepts (yt_dlp/utils/_jsruntime.py)
_YTDLP_JS_MIN_VERSIONS: Dict[str, Tuple[int, ...]] = {"deno": (2, 3, 0), "bun": (1, 2, 11), "node": (22, 0, 0)}
_JS_RUNTIME_VERSION_CACHE: Dict[str, Optional[Tuple[int, ...]]] = {}
_JS_RUNTIME_WARNED: Set[str] = set()


def _js_runtime_version(path: str) -> Optional[Tuple[int, ...]]:
    """Returns the version tuple of a JS runtime binary (`<bin> --version`), cached per path."""
    if path in _JS_RUNTIME_VERSION_CACHE:
        return _JS_RUNTIME_VERSION_CACHE[path]
    ver: Optional[Tuple[int, ...]] = None
    try:
        res = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=15.0,
            creationflags=_SUBPROC_NO_WINDOW,
        )
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", (res.stdout or "") + " " + (res.stderr or ""))
        if m:
            ver = tuple(int(x) for x in m.groups())
    except Exception as exc:
        logger.debug("JS runtime version check failed for %s: %s", path, exc)
    _JS_RUNTIME_VERSION_CACHE[path] = ver
    return ver


def _python_scripts_dirs() -> List[str]:
    dirs: List[str] = []
    try:
        import sysconfig as _sysconfig
        sp = _sysconfig.get_path("scripts")
        if sp:
            dirs.append(sp)
    except Exception:
        pass
    py_dir = os.path.dirname(sys.executable)
    dirs.append(py_dir)
    dirs.append(os.path.join(py_dir, "Scripts"))
    out: List[str] = []
    for d in dirs:
        if d and d not in out and os.path.isdir(d):
            out.append(d)
    return out


def _find_in_dirs(dirs: List[str], name: str) -> Optional[str]:
    for d in dirs:
        for cand in ((name + ".exe", name) if _IS_WINDOWS else (name,)):
            path = os.path.join(d, cand)
            if os.path.isfile(path):
                return path
    return None


def _resolve_ytdlp_cmd_and_env() -> Tuple[List[str], List[str], Dict[str, str]]:
    """Returns (ytdlp_cmd, extra_js_flags, subproc_env) with a supported JS runtime for YouTube.

    Prefers yt-dlp from the server's own Python (python -m yt_dlp), so the yt-dlp-ejs solver and the
    pip 'deno' package from requirements.txt match. Runtimes are only used when yt-dlp supports their
    version (Node.js < 22 fails YouTube's n/signature challenge).
    """
    scripts_dirs = _python_scripts_dirs()
    ytdlp_cmd: List[str]
    if importlib.util.find_spec("yt_dlp") is not None:
        ytdlp_cmd = [sys.executable, "-m", "yt_dlp"]
    else:
        local = _find_in_dirs(scripts_dirs, "yt-dlp")
        sys_ytdlp = local or shutil.which("yt-dlp")
        ytdlp_cmd = [sys_ytdlp] if sys_ytdlp else [sys.executable, "-m", "yt_dlp"]
        if "ytdlp-missing" not in _JS_RUNTIME_WARNED:
            _JS_RUNTIME_WARNED.add("ytdlp-missing")
            logger.warning(
                "yt-dlp is not installed in the server's Python (%s); using %s. Run "
                "'%s -m pip install -r requirements.txt' so yt-dlp, its EJS solver and Deno match.",
                sys.executable, ytdlp_cmd[0], sys.executable,
            )

    env = dict(os.environ)
    js_runtime_spec = ""

    candidates: List[Tuple[str, Optional[str]]] = []
    # 1. Deno: pip package 'deno' (requirements.txt), then PATH and ~/.deno
    candidates.append(("deno", _find_in_dirs(scripts_dirs, "deno")))
    candidates.append(("deno", shutil.which("deno")))
    candidates.append(("deno", os.path.expanduser("~/.deno/bin/deno.exe" if _IS_WINDOWS else "~/.deno/bin/deno")))
    # 2. Bun
    candidates.append(("bun", shutil.which("bun")))
    candidates.append(("bun", os.path.expanduser("~/.bun/bin/bun.exe" if _IS_WINDOWS else "~/.bun/bin/bun")))
    # 3. Node.js: system node, then Playwright's bundled node
    candidates.append(("node", shutil.which("node") or shutil.which("nodejs")))
    try:
        import playwright as _pw_mod
        pw_driver_dir = os.path.join(os.path.dirname(_pw_mod.__file__), "driver")
        candidates.append(("node", os.path.join(pw_driver_dir, "node.exe" if _IS_WINDOWS else "node")))
    except Exception:
        pass
    # 4. QuickJS (slow, last resort)
    candidates.append(("quickjs", shutil.which("qjs")))

    rejected: List[str] = []
    for rt_name, rt_path in candidates:
        if not rt_path or not os.path.isfile(rt_path):
            continue
        min_ver = _YTDLP_JS_MIN_VERSIONS.get(rt_name)
        if min_ver is not None:
            ver = _js_runtime_version(rt_path)
            if ver is None or ver < min_ver:
                rejected.append(f"{rt_name} {'.'.join(map(str, ver)) if ver else '?'} ({rt_path})")
                continue
        js_runtime_spec = f"{rt_name}:{rt_path}"
        rt_dir = os.path.dirname(rt_path)
        if rt_dir and rt_dir not in env.get("PATH", ""):
            env["PATH"] = rt_dir + os.pathsep + env.get("PATH", "")
        break

    extra_flags: List[str] = []
    if js_runtime_spec:
        caps = _ytdlp_option_caps(ytdlp_cmd)
        if caps.get("--js-runtimes", True):
            extra_flags = ["--js-runtimes", js_runtime_spec]
            if caps.get("--remote-components", True):
                extra_flags.extend(["--remote-components", "ejs:github"])
        if rejected and "rejected" not in _JS_RUNTIME_WARNED:
            _JS_RUNTIME_WARNED.add("rejected")
            logger.info("yt-dlp JS runtime: using %s (skipped unsupported: %s)", js_runtime_spec, "; ".join(rejected))
    elif "no-runtime" not in _JS_RUNTIME_WARNED:
        _JS_RUNTIME_WARNED.add("no-runtime")
        logger.warning(
            "No supported JavaScript runtime for yt-dlp (needs Deno >= 2.3, Bun >= 1.2.11 or Node.js >= 22)%s: "
            "YouTube will report 'Requested format is not available' and the external player cannot start. "
            "Fix: '%s -m pip install deno' (or winget install DenoLand.Deno on Windows).",
            (" - skipped: " + "; ".join(rejected)) if rejected else "",
            sys.executable,
        )
    return ytdlp_cmd, extra_flags, env


_YTDLP_OPTION_CAPS: Optional[Dict[str, bool]] = None


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


# Seconds to wait for the silent MV3 TabCapture extension before falling back to OS audio capture.
# Slow Windows machines often need more than the old 4.5s; the fallback can double the audio.
_TABCAPTURE_CONNECT_TIMEOUT: float = max(2.0, _env_float("VORTEX_TABCAPTURE_TIMEOUT", 15.0))


def _log_ytdlp_stderr(stage: str, sid: str, err_txt: str) -> None:
    """Logs every yt-dlp WARNING/ERROR line (not just the last one), so causes such as a missing JS
    runtime, an unsolved 'n challenge' or 'Only images are available' show up in the server log."""
    lines = [ln.strip() for ln in (err_txt or "").splitlines() if ln.strip()]
    important = [ln for ln in lines if ln.startswith(("WARNING", "ERROR"))] or lines[-1:]
    for ln in important[-12:]:
        logger.info("yt-dlp %s stage [%s]: %s", stage, sid, ln[:300])


def _ytdlp_option_caps(ytdlp_cmd: List[str]) -> Dict[str, bool]:
    """Detects whether yt-dlp supports --js-runtimes / --remote-components (both since 2025.11).

    Reads the installed version via importlib.metadata (no subprocess: `yt-dlp --help` took 30 s on
    some Windows PCs and delayed every external-player launch). Unknown versions are assumed current,
    because requirements.txt pins a newer yt-dlp. The result is cached for the server's lifetime.
    """
    global _YTDLP_OPTION_CAPS, _YTDLP_HAS_JS_RUNTIMES
    if _YTDLP_OPTION_CAPS is not None:
        return _YTDLP_OPTION_CAPS
    supported = True
    try:
        from importlib import metadata as _ilm
        ver_txt = _ilm.version("yt-dlp")
        m = re.match(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", ver_txt or "")
        if m:
            supported = tuple(int(x) for x in m.groups()) >= (2025, 11, 12)
            if not supported:
                logger.warning(
                    "yt-dlp %s is too old for YouTube (needs >= 2025.11.12 with --js-runtimes). Run: %s -m pip install -U \"yt-dlp[default,deno]\"",
                    ver_txt, sys.executable,
                )
    except Exception:
        pass
    caps = {"--js-runtimes": supported, "--remote-components": supported}
    _YTDLP_OPTION_CAPS = caps
    _YTDLP_HAS_JS_RUNTIMES = supported
    return caps


def _write_netscape_cookies_file(cookies: List[Dict[str, Any]], dest_path: str) -> bool:
    """Exports Playwright context cookies to a 0600 Netscape cookies.txt file for yt-dlp."""
    if not cookies:
        return False
    try:
        fd = os.open(dest_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("# Netscape HTTP Cookie File\n")
            for c in cookies:
                domain = str(c.get("domain") or "").strip()
                name = str(c.get("name") or "").strip()
                value = str(c.get("value") or "").replace("\n", "").replace("\r", "").replace("\t", "")
                if not domain or not name:
                    continue
                sub = "TRUE" if domain.startswith(".") else "FALSE"
                path = str(c.get("path") or "/").strip() or "/"
                sec = "TRUE" if c.get("secure") else "FALSE"
                exp_raw = c.get("expires", 0)
                try:
                    exp = int(float(exp_raw)) if exp_raw and float(exp_raw) > 0 else 0
                except Exception:
                    exp = 0
                f.write(f"{domain}\t{sub}\t{path}\t{sec}\t{exp}\t{name}\t{value}\n")
        return True
    except Exception:
        return False


def _parse_mp4_faststart_info(file_path: str) -> Tuple[Optional[int], int]:
    """If file_path begins with faststart MP4 boxes (ftyp ... moov ... mdat), returns (exact_total_size, mdat_offset)."""
    try:
        cur_sz = os.path.getsize(file_path)
        if cur_sz < 64:
            return None, 0
        saw_moov = False
        with open(file_path, "rb") as f:
            off = 0
            for _ in range(16):
                if off + 8 > cur_sz:
                    break
                f.seek(off)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                sz = struct.unpack(">I", hdr[:4])[0]
                typ = hdr[4:8]
                hdr_len = 8
                if sz == 1:
                    if len(hdr) < 16:
                        break
                    sz = struct.unpack(">Q", hdr[8:16])[0]
                    hdr_len = 16
                if sz < hdr_len:
                    break
                if typ == b"moov":
                    if off + sz > cur_sz:
                        # Wait until full moov atom is flushed to disk
                        return None, 0
                    saw_moov = True
                elif typ == b"mdat":
                    if saw_moov:
                        return int(off + sz), int(off)
                    return None, int(off)
                off += sz
    except Exception:
        pass
    return None, 0


class _ExtCachedStream:
    """Single-upstream progressive file cache for one external video playback session."""

    def __init__(self, sid: str, source_url: str, cookies: Optional[List[Dict[str, Any]]] = None) -> None:
        self.sid = sid
        self.source_url = source_url
        self.created_at = time.monotonic()
        self.cache_dir = tempfile.mkdtemp(prefix=f"vortex_ext_{os.getpid()}_{sid}_")
        try:
            os.chmod(self.cache_dir, 0o700)
        except Exception:
            pass
        self.cookie_path = os.path.join(self.cache_dir, "cookies.txt")
        self.has_cookies = _write_netscape_cookies_file(cookies or [], self.cookie_path)
        self.file_path = os.path.join(self.cache_dir, "stream.mp4")
        self.ext = "mp4"
        self.content_type = "video/mp4"
        self.total_size: Optional[int] = None
        self.mdat_offset: int = 0
        self.done: bool = False
        self.failed: bool = False
        self.error_msg: str = ""
        self._closed: bool = False
        self._procs: List[Any] = []
        self._task: Optional[asyncio.Task] = None

    def current_disk_bytes(self) -> int:
        try:
            return os.path.getsize(self.file_path)
        except Exception:
            return 0

    def is_ready_to_launch(self) -> bool:
        sz = self.current_disk_bytes()
        if self.done and sz > 0:
            return True
        if self.ext == "mp4":
            if self.total_size is None and sz >= 64:
                tot, mdat_off = _parse_mp4_faststart_info(self.file_path)
                if tot is not None and tot > 0:
                    self.total_size = tot
                    self.mdat_offset = mdat_off
            if self.total_size is not None:
                # Ready as soon as full moov + first 128 KB of mdat media frames are on disk!
                needed = min(self.total_size, self.mdat_offset + 131072)
                if sz >= needed:
                    return True
            if sz >= 1048576:
                return True
        else:
            # MPEG-TS stream is headerless and playable once 256 KB is buffered
            if sz >= 262144:
                return True
        return False

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._produce())

    def cleanup(self) -> None:
        self._closed = True
        if self._task is not None and not self._task.done():
            self._task.cancel()
        for p in list(self._procs):
            try:
                p.kill()
            except Exception:
                pass
        self._procs.clear()
        shutil.rmtree(self.cache_dir, ignore_errors=True)

    async def _run_direct_http_download(self) -> bool:
        """Single-connection HTTP download for direct .mp4/.webm/.mkv URLs."""
        loop = asyncio.get_running_loop()

        def _dl() -> bool:
            req = urllib.request.Request(
                self.source_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36",
                    "Accept": "*/*",
                },
            )
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                clen = resp.headers.get("Content-Length")
                if clen and clen.isdigit():
                    self.total_size = int(clen)
                ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype.startswith("text/html"):
                    return False
                if ctype.startswith("video/"):
                    self.content_type = ctype
                with open(self.file_path, "wb") as out_f:
                    while not self._closed:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        out_f.flush()
            return self.current_disk_bytes() > 0

        try:
            return await loop.run_in_executor(None, _dl)
        except Exception as exc:
            self.error_msg = str(exc)
            return False

    async def _produce(self) -> None:
        try:
            url_low = self.source_url.lower()
            is_direct_file = (
                re.search(r"\.(?:mp4|m4v|mov|webm|mkv)(?:\?|$)", url_low) is not None
                and "youtube.com" not in url_low
                and "youtu.be" not in url_low
                and "googlevideo.com" not in url_low
            )
            if is_direct_file and ".m3u8" not in url_low:
                ok = await self._run_direct_http_download()
                if ok:
                    self.total_size = self.current_disk_bytes()
                    self.done = True
                    return

            ytdlp_cmd, js_flags, env = _resolve_ytdlp_cmd_and_env()
            cookie_args = ["--cookies", self.cookie_path] if (self.has_cookies and os.path.isfile(self.cookie_path)) else []
            is_youtube = ("youtube.com" in url_low or "youtu.be" in url_low)
            # Cookieless retry with yt-dlp's own default player clients. Forcing a client list
            # (android_vr/tv_embedded/ios/web) is counterproductive with current yt-dlp: tv_embedded is
            # gone and android_vr/ios/web HTTPS/DASH formats need a GVS PO token, so they get skipped.
            yt_fallback_client_args: List[str] = []

            # Stage 1: Single-connection progressive MP4 via yt-dlp (respects YouTube JS challenges,
            # mandatory site sleep, cookies, and `&range=` chunking — zero 403/429 errors!)
            if ".m3u8" not in url_low:
                stage1_attempts = [(cookie_args, [])]
                if is_youtube and cookie_args:
                    # YouTube often hides all formats from the cookie-authenticated 'web' client
                    # without a PO token; a cookieless retry with yt-dlp's default clients resolves it.
                    stage1_attempts.append(([], yt_fallback_client_args))
                for att_cookies, att_extra in stage1_attempts:
                    if self._closed:
                        return
                    mp4_cmd = [
                        *ytdlp_cmd,
                        "--no-playlist",
                        "--no-part",
                        "--no-continue",
                        "--newline",
                        *js_flags,
                        *att_cookies,
                        *att_extra,
                        "-f", "best[ext=mp4][height<=720][vcodec^=avc1][acodec!=none]/18/best[ext=mp4][acodec!=none]/best[height<=720][acodec!=none]/best",
                        "-o", self.file_path,
                        self.source_url,
                    ]
                    proc = await asyncio.create_subprocess_exec(
                        *mp4_cmd,
                        env=env,
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE,
                        creationflags=_SUBPROC_NO_WINDOW,
                    )
                    self._procs.append(proc)
                    stderr_bytes = b""
                    while proc.returncode is None and not self._closed:
                        if self.total_size is None and self.current_disk_bytes() >= 64:
                            tot, mdat_off = _parse_mp4_faststart_info(self.file_path)
                            if tot is not None and tot > 0:
                                self.total_size = tot
                                self.mdat_offset = mdat_off
                        try:
                            await asyncio.wait_for(proc.wait(), timeout=0.1)
                        except asyncio.TimeoutError:
                            pass
                    if proc.stderr is not None:
                        try:
                            stderr_bytes = await proc.stderr.read()
                        except Exception:
                            pass
                    if not self._closed and proc.returncode == 0 and self.current_disk_bytes() > 0:
                        self.total_size = self.current_disk_bytes()
                        self.done = True
                        logger.info("External video cache [%s] completed progressive MP4 (%d bytes)", self.sid, self.total_size)
                        return
                    err_txt = stderr_bytes.decode("utf-8", errors="replace").strip()
                    if err_txt:
                        _log_ytdlp_stderr("progressive MP4", self.sid, err_txt)
                        self.error_msg = err_txt.splitlines()[-1][:200]

            if self._closed:
                return

            # Stage 1B: DASH-only YouTube videos (no progressive MP4 / format 18 available):
            # Merge bestvideo+bestaudio directly into local MP4 using ffmpeg (yt-dlp cannot pipe merged DASH to stdout).
            ffmpeg_bin = shutil.which("ffmpeg")
            if ".m3u8" not in url_low and ffmpeg_bin:
                stage1b_attempts = [([], yt_fallback_client_args)] if is_youtube else [(cookie_args, [])]
                if is_youtube and cookie_args:
                    stage1b_attempts.append((cookie_args, []))
                for att_cookies, att_extra in stage1b_attempts:
                    if self._closed:
                        return
                    try:
                        if os.path.exists(self.file_path):
                            os.remove(self.file_path)
                    except Exception:
                        pass
                    self.ext = "mp4"
                    self.content_type = "video/mp4"
                    self.total_size = None
                    self.file_path = os.path.join(self.cache_dir, "stream.mp4")
                    dash_cmd = [
                        *ytdlp_cmd,
                        "--no-playlist",
                        "--no-part",
                        "--no-continue",
                        "--newline",
                        "--merge-output-format", "mp4",
                        "--postprocessor-args", "Merger+ffmpeg_o:-movflags +faststart",
                        *js_flags,
                        *att_cookies,
                        *att_extra,
                        "-f", "bestvideo[height<=720][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[height<=720][vcodec^=avc1]+bestaudio/bestvideo[height<=720]+bestaudio/bestvideo+bestaudio/best",
                        "-o", self.file_path,
                        self.source_url,
                    ]
                    d_proc = await asyncio.create_subprocess_exec(
                        *dash_cmd,
                        env=env,
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE,
                        creationflags=_SUBPROC_NO_WINDOW,
                    )
                    self._procs.append(d_proc)
                    d_err = b""
                    if d_proc.stderr is not None:
                        try:
                            d_err = await d_proc.stderr.read()
                        except Exception:
                            pass
                    await d_proc.wait()
                    if not self._closed and d_proc.returncode == 0 and self.current_disk_bytes() > 0:
                        self.total_size = self.current_disk_bytes()
                        self.done = True
                        logger.info("External video cache [%s] completed DASH-merged MP4 (%d bytes)", self.sid, self.total_size)
                        return
                    d_err_txt = d_err.decode("utf-8", errors="replace").strip()
                    if d_err_txt:
                        _log_ytdlp_stderr("DASH MP4", self.sid, d_err_txt)
                        self.error_msg = d_err_txt.splitlines()[-1][:200]

            if self._closed:
                return

            # Stage 2 Fallback (Livestreams, HLS .m3u8, or single-stream URLs):
            # Pipe `yt-dlp -o -` once into `ffmpeg -c:v copy -c:a aac -f mpegts` -> local stream.ts
            if ffmpeg_bin:
                try:
                    if os.path.exists(self.file_path):
                        os.remove(self.file_path)
                except Exception:
                    pass
                self.ext = "ts"
                self.content_type = "video/mp2t"
                self.total_size = None
                self.file_path = os.path.join(self.cache_dir, "stream.ts")

                if ".m3u8" in url_low and "youtube.com" not in url_low and "twitch.tv" not in url_low:
                    ff_proc = await asyncio.create_subprocess_exec(
                        ffmpeg_bin,
                        "-hide_banner", "-loglevel", "error",
                        "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "4",
                        "-i", self.source_url,
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
                        "-f", "mpegts", self.file_path,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE,
                        creationflags=_SUBPROC_NO_WINDOW,
                    )
                    self._procs.append(ff_proc)
                    _, ff_err = await ff_proc.communicate()
                    if ff_proc.returncode == 0 and self.current_disk_bytes() > 0:
                        self.total_size = self.current_disk_bytes()
                        self.done = True
                        return
                    if ff_err:
                        self.error_msg = ff_err.decode("utf-8", errors="replace").strip()[:200]
                else:
                    yt_proc = await asyncio.create_subprocess_exec(
                        *ytdlp_cmd,
                        "--no-playlist",
                        *js_flags,
                        *cookie_args,
                        "-f", "best[height<=720][vcodec^=avc1]/best[height<=720]/bestvideo[height<=720]+bestaudio/best",
                        "-o", "-",
                        self.source_url,
                        env=env,
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        creationflags=_SUBPROC_NO_WINDOW,
                    )
                    ff_proc = await asyncio.create_subprocess_exec(
                        ffmpeg_bin,
                        "-hide_banner", "-loglevel", "error",
                        "-i", "pipe:0",
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
                        "-f", "mpegts", self.file_path,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                        creationflags=_SUBPROC_NO_WINDOW,
                    )
                    self._procs.extend([yt_proc, ff_proc])

                    async def _pump_yt_to_ff() -> None:
                        try:
                            assert yt_proc.stdout is not None and ff_proc.stdin is not None
                            while not self._closed:
                                chunk = await yt_proc.stdout.read(65536)
                                if not chunk:
                                    break
                                ff_proc.stdin.write(chunk)
                                await ff_proc.stdin.drain()
                        except Exception:
                            pass
                        finally:
                            if ff_proc.stdin is not None:
                                try:
                                    ff_proc.stdin.close()
                                except Exception:
                                    pass

                    pump_task = asyncio.create_task(_pump_yt_to_ff())
                    yt_err = b""
                    if yt_proc.stderr is not None:
                        try:
                            yt_err = await yt_proc.stderr.read()
                        except Exception:
                            pass
                    await yt_proc.wait()
                    await pump_task
                    await ff_proc.wait()
                    if self.current_disk_bytes() > 0:
                        self.total_size = self.current_disk_bytes()
                        self.done = True
                        return
                    if yt_err:
                        yt_err_txt = yt_err.decode("utf-8", errors="replace").strip()
                        _log_ytdlp_stderr("MPEG-TS pipe", self.sid, yt_err_txt)
                        if yt_err_txt:
                            self.error_msg = yt_err_txt.splitlines()[-1][:200]

            if self.current_disk_bytes() == 0:
                self.failed = True
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.error_msg = str(exc)
            if self.current_disk_bytes() == 0:
                self.failed = True
        finally:
            self.done = True
            if self.has_cookies and os.path.exists(self.cookie_path):
                try:
                    os.remove(self.cookie_path)
                except Exception:
                    pass


def _cleanup_all_ext_video_streams() -> None:
    for sid in list(_EXT_STREAM_REGISTRY.keys()):
        ent = _EXT_STREAM_REGISTRY.pop(sid, None)
        if ent is not None:
            try:
                ent.cleanup()
            except Exception:
                pass


atexit.register(_cleanup_all_ext_video_streams)


def register_ext_video_stream(source_url: str, cookies: Optional[List[Dict[str, Any]]] = None) -> _ExtCachedStream:
    global _EXT_STREAM_COUNTER
    _EXT_STREAM_COUNTER += 1
    sid = str(_EXT_STREAM_COUNTER)
    # Keep at most 2 previous cached streams so /tmp never accumulates disk usage
    while len(_EXT_STREAM_REGISTRY) >= 2:
        oldest_key = next(iter(_EXT_STREAM_REGISTRY))
        old_ent = _EXT_STREAM_REGISTRY.pop(oldest_key, None)
        if old_ent is not None:
            old_ent.cleanup()
    entry = _ExtCachedStream(sid=sid, source_url=source_url, cookies=cookies)
    _EXT_STREAM_REGISTRY[sid] = entry
    entry.start()
    return entry


async def _handle_ext_video_stream_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Serves locally cached/growing YouTube & media streams over plain HTTP IPv4 to Amiga V-MPlayer / Emotion."""
    try:
        req_line_bytes = await asyncio.wait_for(reader.readline(), timeout=10.0)
        if not req_line_bytes:
            return
        req_line = req_line_bytes.decode("latin-1", errors="replace").strip()
        parts = req_line.split()
        if len(parts) < 2:
            return
        method = parts[0].upper()
        path = parts[1]

        headers: Dict[str, str] = {}
        for _hdr_count in range(100):  # bounded: no unlimited header flood
            hline = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not hline or hline in (b"\r\n", b"\n"):
                break
            hstr = hline.decode("latin-1", errors="replace").strip()
            if ":" in hstr:
                hk, hv = hstr.split(":", 1)
                headers[hk.strip().lower()] = hv.strip()

        # Extract stream ID strictly from /video/<id>.<video_ext> so player sidecar
        # probes (.ifo, .idx, .sub, .srt, .vtt, etc.) get an immediate 404 Not Found.
        m = re.match(r"^/video/(\d+)\.(?:mp4|m3u8|ts|mkv|webm)(?:\?.*)?$", path, re.I)
        sid = m.group(1) if m else ""
        entry = _EXT_STREAM_REGISTRY.get(sid) if sid else None

        if entry is None:
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return

        # Wait briefly if the client connected right as the file was opening
        for _ in range(200):
            if entry.current_disk_bytes() > 0 or entry.failed or entry.done:
                break
            await asyncio.sleep(0.05)

        if entry.failed and entry.current_disk_bytes() == 0:
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return

        range_hdr = (headers.get("range") or "").strip()
        if entry.total_size is None and entry.ext == "mp4":
            tot, mdat_off = _parse_mp4_faststart_info(entry.file_path)
            if tot is not None and tot > 0:
                entry.total_size = tot
                entry.mdat_offset = mdat_off

        total_sz = entry.total_size
        logger.info(
            "External Player Local Cache %s %s (Range=%s, cached=%d/%s)",
            method, path, range_hdr or "none", entry.current_disk_bytes(), total_sz or "live",
        )

        if total_sz is not None and total_sz > 0:
            req_start = 0
            req_end = total_sz - 1
            is_partial = False
            if range_hdr:
                rm = re.match(r"^bytes=(\d*)-(\d*)$", range_hdr, re.I)
                if rm:
                    s_part, e_part = rm.group(1), rm.group(2)
                    if s_part == "" and e_part != "":
                        suffix = int(e_part)
                        req_start = max(0, total_sz - suffix)
                        req_end = total_sz - 1
                        is_partial = True
                    elif s_part != "":
                        req_start = int(s_part)
                        req_end = min(total_sz - 1, int(e_part)) if e_part != "" else (total_sz - 1)
                        is_partial = True

            if req_start >= total_sz or req_start > req_end:
                writer.write(
                    f"HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{total_sz}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode("latin-1")
                )
                await writer.drain()
                return

            content_len = req_end - req_start + 1
            if is_partial:
                hdr_lines = [
                    "HTTP/1.1 206 Partial Content",
                    f"Content-Type: {entry.content_type}",
                    "Accept-Ranges: bytes",
                    f"Content-Range: bytes {req_start}-{req_end}/{total_sz}",
                    f"Content-Length: {content_len}",
                    "Connection: close",
                ]
            else:
                hdr_lines = [
                    "HTTP/1.1 200 OK",
                    f"Content-Type: {entry.content_type}",
                    "Accept-Ranges: bytes",
                    f"Content-Length: {content_len}",
                    "Connection: close",
                ]
            writer.write(("\r\n".join(hdr_lines) + "\r\n\r\n").encode("latin-1"))
            await writer.drain()
            if method == "HEAD":
                return

            pos = req_start
            stall_since: Optional[float] = None
            with open(entry.file_path, "rb") as f:
                while pos <= req_end:
                    avail = entry.current_disk_bytes()
                    if pos < avail:
                        stall_since = None
                        f.seek(pos)
                        to_read = min(65536, req_end - pos + 1, avail - pos)
                        chunk = f.read(to_read)
                        if chunk:
                            writer.write(chunk)
                            await writer.drain()
                            pos += len(chunk)
                            continue
                    if entry.done:
                        break
                    now = time.monotonic()
                    if stall_since is None:
                        stall_since = now
                    elif (now - stall_since) > 25.0:
                        break
                    await asyncio.sleep(0.02)
        else:
            # Live / growing MPEG-TS stream without fixed Content-Length
            writer.write(
                f"HTTP/1.1 200 OK\r\nContent-Type: {entry.content_type}\r\nConnection: close\r\n\r\n".encode("latin-1")
            )
            await writer.drain()
            if method == "HEAD":
                return
            pos = 0
            stall_since = None
            with open(entry.file_path, "rb") as f:
                while True:
                    avail = entry.current_disk_bytes()
                    if pos < avail:
                        stall_since = None
                        f.seek(pos)
                        chunk = f.read(min(65536, avail - pos))
                        if chunk:
                            writer.write(chunk)
                            await writer.drain()
                            pos += len(chunk)
                            continue
                    if entry.done:
                        break
                    now = time.monotonic()
                    if stall_since is None:
                        stall_since = now
                    elif (now - stall_since) > 25.0:
                        break
                    await asyncio.sleep(0.02)

        try:
            if writer.can_write_eof():
                writer.write_eof()
        except Exception:
            pass
    except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
        pass
    except Exception as exc:
        logger.debug("External video stream relay closed: %s", exc)
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


# ============================================================================
# Client Session Handler
# ============================================================================
class AmigaClientSession:
    """Manages a single connected AmigaOS 4 client, its Playwright page, CDP screencast, audio streamer, and downloads."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        browser: Union[Browser, BrowserContext],
        width: int,
        height: int,
        pixel_format: int,
        target_fps: int,
        start_url: str,
        portal_url: str,
        audio_enabled: bool = True,
        jpeg_quality: int = 100,
        codec_mode: str = "auto",
        engine: str = "chromium",
        stream_mode: str = "auto",
        video_bitrate: int = 4000,
        storage_state_file: str = "",
        context_state: Optional[Dict[str, Any]] = None,
        browser_locale: str = "",
        locale_explicit: bool = False,
        use_rustwright: bool = False,
        use_patchright: bool = False,
        audio_device: str = "",
        tab_audio_bridge: Optional[SilentTabAudioBridge] = None,
        close_browser_on_exit: bool = True,
    ):
        self.reader = reader
        self.writer = writer
        self.browser = browser
        self.is_persistent_context: bool = isinstance(browser, _PERSISTENT_CONTEXT_TYPES)
        self.close_browser_on_exit: bool = bool(close_browser_on_exit)
        self._storage_saved_on_exit: bool = False
        self.engine: str = engine.lower()
        self.is_chromium_engine: bool = _is_chromium_engine(self.engine)
        self.storage_state_file: str = storage_state_file or get_vortex_storage_state_path(self.engine)
        self._context_state: Dict[str, Any] = context_state if context_state is not None else {}
        self.browser_locale: str = normalize_bcp47_locale(browser_locale) or _SERVER_LOCALE
        self.locale_explicit: bool = bool(locale_explicit)
        self.use_rustwright: bool = bool(use_rustwright)
        self.use_patchright: bool = bool(use_patchright)
        # Stealth mode (Patchright or Camoufox): skip our own JS/CDP fingerprint patches,
        # which anti-bot systems such as Cloudflare Turnstile detect as non-native overrides.
        self.stealth_mode: bool = self.use_patchright or self.engine == "camoufox"
        self.audio_device: str = audio_device
        self.tab_audio_bridge: Optional[SilentTabAudioBridge] = tab_audio_bridge
        self.width = width
        self.height = height
        self.pixel_format = pixel_format
        self.target_fps = max(1, min(60, target_fps))
        self.start_url = start_url
        self.portal_url = portal_url
        self.audio_enabled = audio_enabled
        self.base_jpeg_quality: int = max(20, min(100, jpeg_quality))
        self.video_jpeg_quality: int = min(self.base_jpeg_quality, 75)
        self.current_screencast_quality: int = self.base_jpeg_quality
        self.jpeg_quality: int = self.base_jpeg_quality
        self.is_video_mode: bool = False
        self._last_video_eval_time: float = 0.0
        self._last_video_state_time: float = 0.0
        self._video_element_playing: bool = False
        self._frames_last_sec: int = 0
        self._sec_start_time: float = time.monotonic()
        self.codec_mode: str = codec_mode
        self.stream_mode: str = stream_mode.lower()
        self.video_bitrate_k: int = max(500, min(50000, video_bitrate))
        self._h264_encoder: Optional[H264LiveStreamEncoder] = None
        self._total_h264_frames: int = 0

        self.write_lock = asyncio.Lock()
        self.client_paused: bool = False        # @PAUSE: modal dialog on the Amiga, no frames and no audio
        self.client_video_paused: bool = False  # @PAUSE_VIDEO: window iconified, audio keeps playing
        self.running = True
        self.force_frame_event = asyncio.Event()
        self.force_full_frame = True
        self.active_until: float = time.monotonic() + 2.5
        self.pause_frames_until: float = 0.0
        self.last_frame_hash: Optional[bytes] = None
        self.prev_raw_buf = None
        self.prev_dims: Tuple[int, int] = (0, 0)

        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self.cdp: Optional[Union[CDPSession, DirectCDPSession]] = None
        self.tabs: List[Page] = []
        self.active_tab_idx: int = 0
        self.cdp_port: int = 9222

        self.soft_scroll: bool = True
        self.pause_bg_media: bool = False
        self.ext_play_auto_youtube: bool = False
        self._last_ext_play_time: float = 0.0
        self._active_drag_data: Optional[Dict[str, Any]] = None
        self._drag_entered: bool = False
        self._active_js_dialog: Optional[Dict[str, Any]] = None
        self.last_hover_url: Optional[str] = None
        self.last_hover_time: float = 0.0
        self.hover_task: Optional[asyncio.Task] = None

        # Per-Tab Explicit Navigation History Stacks (immune to redirect loops & cross-tab mixing)
        self._tab_histories: Dict[Tuple[str, Any], Dict[str, Any]] = {}

        self.next_download_id: int = 1
        self.pending_downloads: Dict[int, asyncio.Future] = {}
        self._active_download_cancels: Dict[int, asyncio.Event] = {}
        self._browser_dl_ws: Any = None
        self._browser_dl_task: Optional[asyncio.Task] = None
        self._browser_dl_dir: str = ""
        self._browser_dl_cmd_id: int = 10
        self._cdp_downloads: Dict[str, Dict[str, Any]] = {}
        self._cdp_handled_guids: Set[str] = set()
        self._cdp_handled_keys: Dict[Tuple[str, str], float] = {}
        self.next_upload_id: int = 1
        self.pending_uploads: Dict[int, Tuple[Any, asyncio.Future, asyncio.Queue]] = {}
        self.background_tasks: set = set()
        self._storage_save_lock = asyncio.Lock()
        self._last_storage_save_time: float = 0.0
        self._pending_storage_save_task: Optional[asyncio.Task] = None
        self._closed_event = asyncio.Event()
        self._cdp_lock = asyncio.Lock()
        self._viewport_lock = asyncio.Lock()
        self._switching_tab: bool = False
        self._tab_generation: int = 0
        self._nav_task: Optional[asyncio.Task] = None
        self._tab_nav_tasks: Dict[Tuple[str, Any], asyncio.Task] = {}
        self._client_nav_received = asyncio.Event()
        self._err_aborted_counts: Dict[Tuple[str, Any], int] = {}
        self._wedged_pages: Set[Tuple[str, Any]] = set()
        self._last_download_time: float = 0.0
        self._pending_ack_tasks: int = 0
        self.last_audio_time: float = 0.0
        self._encode_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="vb_enc",
        )

        self.web_zoom_pct: int = 100
        self.web_font_size: int = 16
        self.web_font_family: str = "sans-serif"
        self._screencast_frame_seq: int = 0
        self.web_charset: str = "utf-8"
        self.dark_mode: int = 0  # 0 = Light, 1 = Dark, 2 = Auto
        self.allow_yuv_rect: bool = False
        self.spoof_profile: str = normalize_spoof_profile(
            str(self._context_state.get("initial_spoof_profile", "default"))
        )
        self._chrome_major: str = str(self._context_state.get("chrome_major", "134"))
        self._default_user_agent: str = str(self._context_state.get("default_user_agent", ""))

        try:
            sock = self.writer.get_extra_info("socket")
            if sock is not None:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1024 * 1024)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                if hasattr(socket, "TCP_KEEPIDLE"):
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 15)
                if hasattr(socket, "TCP_KEEPINTVL"):
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 5)
                if hasattr(socket, "TCP_KEEPCNT"):
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
        except Exception:
            pass

        # CDP screencast (push-based frame streaming, no per-frame request/response overhead)
        self.screencast_queue: Optional[asyncio.Queue] = None
        self.screencast_active: bool = False
        self._screencast_handler = None
        self.last_screencast_frame_time: float = 0.0
        self._video_eval_in_flight: bool = False
        self._cached_page_url: str = ""

        # Mouse click tracking for gesture stabilization & upload trigger
        self._mouse_down_x: int = -1
        self._mouse_down_y: int = -1
        self._mouse_down_btn: str = ""
        self._mouse_down_time: float = 0.0
        self._last_click_time: float = 0.0
        self._last_click_x: int = -1
        self._last_click_y: int = -1
        self._click_count: int = 1
        self._scrollbar_drag_offset: Optional[float] = None
        self._popup_adopt_lock = asyncio.Lock()
        self._adopting_popups: set = set()
        self.last_upload_intercept_time: float = 0.0
        self._server_clipboard: str = ""

        # Pre-allocated pixel conversion buffers (reused across frames to avoid alloc churn)
        self._argb_buf: Optional[ctypes.Array] = None
        self._rgb565_buf: Optional[ctypes.Array] = None
        self._yuv_buf: Optional[ctypes.Array] = None
        self._rect_buf: Optional[ctypes.Array] = None
        self._pkt_buf: Optional[ctypes.Array] = None

    def _get_h264_encoder(self, width: int, height: int) -> Optional[H264LiveStreamEncoder]:
        if (
            self._h264_encoder is not None
            and (self._h264_encoder.width != width or self._h264_encoder.height != height or self._h264_encoder.fps != self.target_fps)
        ):
            self._h264_encoder.stop()
            self._h264_encoder = None
        if self._h264_encoder is None:
            # The client's bitrate slider (1000..20000 kbps since 1.2.8) is used as is, so what the user
            # sets is what is sent. VORTEX_VIDEO_BITRATE_SCALE_60FPS can still scale it at 50+ fps
            # (default 1 = off; 25 and 50 Mbit/s stalled the X1000, hence the cap below).
            br = self.video_bitrate_k
            if self.target_fps >= 50:
                try:
                    scale = float(os.environ.get("VORTEX_VIDEO_BITRATE_SCALE_60FPS", "1.0"))
                except ValueError:
                    scale = 1.0
                # Cap at 20 Mbit/s: an X1000 client stalls at 25 Mbit/s and above.
                cap = 50000 if scale > 2.0 else 20000
                br = min(cap, max(br, int(br * max(1.0, scale))))
            self._h264_encoder = H264LiveStreamEncoder(width, height, self.target_fps, br)
        return self._h264_encoder

    async def _detach_cdp_unlocked(self) -> None:
        cdp = self.cdp
        self.cdp = None
        if cdp is None:
            return
        if isinstance(cdp, DirectCDPSession):
            try:
                await cdp.close()
            except Exception:
                pass
        else:
            try:
                cdp.remove_listener("Page.fileChooserOpened", self._on_cdp_file_chooser_opened)
            except Exception:
                pass
            await _safe_detach_cdp_session(cdp)

    async def _detach_cdp(self) -> None:
        async with self._cdp_lock:
            await self._detach_cdp_unlocked()

    async def _gc_current_cdp_page(self) -> None:
        if self.cdp is None:
            return
        try:
            await asyncio.wait_for(self.cdp.send("HeapProfiler.collectGarbage"), timeout=0.3)
        except Exception:
            pass

    async def _attach_direct_cdp(self, target_page: Page) -> None:
        """Creates a DirectCDP WebSocket connection directly to Chromium's DevTools port,
        detaching the bootstrap Playwright CDP session immediately once DirectCDP is connected.
        """
        async with self._cdp_lock:
            gen = self._tab_generation
            if self.page is not target_page or not self.running:
                return
            await self._cancel_mobile_metrics_check()
            await self._detach_cdp_unlocked()
            if (
                not self.context
                or not self.is_chromium_engine
                or self._tab_generation != gen
                or self.page is not target_page
                or not self.running
            ):
                return

            base_cdp = None
            target_id = None
            try:
                base_cdp = await self.context.new_cdp_session(target_page)
                t_info = await asyncio.wait_for(base_cdp.send("Target.getTargetInfo"), timeout=1.5)
                target_id = (t_info.get("targetInfo") or {}).get("targetId")
            except Exception as exc:
                logger.debug("Base CDP session creation warning: %s", exc)

            if self._tab_generation != gen or self.page is not target_page or not self.running:
                await _safe_detach_cdp_session(base_cdp)
                return

            if _HAS_WEBSOCKETS and self.cdp_port > 0:
                ws_url = None
                if target_id:
                    ws_url = f"ws://127.0.0.1:{self.cdp_port}/devtools/page/{target_id}"
                else:
                    try:
                        def _fetch_targets():
                            with urllib.request.urlopen(f"http://127.0.0.1:{self.cdp_port}/json", timeout=1.0) as r:
                                return json.loads(r.read().decode("utf-8", errors="replace"))
                        targets = await asyncio.to_thread(_fetch_targets)
                        target_url = ""
                        try:
                            target_url = target_page.url or ""
                        except Exception:
                            pass
                        page_targets = [
                            t for t in targets
                            if t.get("type") == "page" and t.get("webSocketDebuggerUrl")
                        ]
                        for t in page_targets:
                            if target_url and t.get("url") == target_url:
                                ws_url = t["webSocketDebuggerUrl"]
                                break
                        if not ws_url and len(page_targets) == 1:
                            ws_url = page_targets[0]["webSocketDebuggerUrl"]
                    except Exception:
                        pass

                if ws_url:
                    direct = DirectCDPSession(ws_url, fallback_cdp=None)
                    if await direct.connect():
                        await _safe_detach_cdp_session(base_cdp)
                        if self._tab_generation != gen or self.page is not target_page or not self.running:
                            await direct.close()
                            return
                        self.cdp = direct
                        if getattr(self, "_init_turbo_js", None) and not getattr(target_page, "_vb_turbo_injected", False):
                            try:
                                await self.cdp.send("Page.enable")
                                await self.cdp.send("Page.setInterceptFileChooserDialog", {"enabled": True})
                                await self.cdp.send("Input.setInterceptDrags", {"enabled": True})
                                await self.cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": self._init_turbo_js})
                                await self.cdp.send("Runtime.evaluate", {"expression": self._init_turbo_js})
                                try:
                                    setattr(target_page, "_vb_turbo_injected", True)
                                except Exception:
                                    pass
                            except Exception:
                                pass
                        else:
                            try:
                                await self.cdp.send("Page.enable")
                                await self.cdp.send("Page.setInterceptFileChooserDialog", {"enabled": True})
                                await self.cdp.send("Input.setInterceptDrags", {"enabled": True})
                            except Exception:
                                pass
                        # Apply active OS/Device Spoofing profile on this page's DirectCDP session
                        await self._apply_spoof_cdp_to_session(self.cdp, target_page=target_page)
                        await self._schedule_mobile_metrics_check(target_page)
                        # Listen for Page.fileChooserOpened, Input.dragIntercepted, Page.windowOpen & unexpected close on DirectCDP
                        if (
                            self.cdp is direct
                            and self._tab_generation == gen
                            and self.page is target_page
                            and self.running
                        ):
                            self.cdp.on("Page.fileChooserOpened", self._on_cdp_file_chooser_opened)
                            self.cdp.on("Input.dragIntercepted", self._on_cdp_drag_intercepted)
                            self.cdp.on("Page.windowOpen", self._on_cdp_window_open)
                            self.cdp.on("Page.javascriptDialogOpening", self._on_cdp_js_dialog)
                            self.cdp.on(
                                "_disconnected",
                                lambda _=None, tp=target_page, g=gen: self._on_cdp_unexpected_disconnect(tp, g),
                            )
                        return
                    await direct.close()

            if self._tab_generation != gen or self.page is not target_page or not self.running:
                await _safe_detach_cdp_session(base_cdp)
                return
            self.cdp = base_cdp
            if self.cdp is not None:
                await self._apply_spoof_cdp_to_session(self.cdp, target_page=target_page)
                await self._schedule_mobile_metrics_check(target_page)

    def _current_spoof_spec(self) -> Dict[str, Any]:
        spec = build_spoof_profile_spec(
            self.spoof_profile,
            chrome_major=self._chrome_major,
            locale=self.browser_locale,
            default_ua=self._default_user_agent,
        )
        if _is_firefox_engine(self.engine):
            spec = dict(spec)
            spec["user_agent"] = spec["firefox_ua"]
        elif self.engine == "webkit":
            spec = dict(spec)
            spec["user_agent"] = spec["webkit_ua"]
        return spec

    def _build_spoof_js_snippet(self, spec: Optional[Dict[str, Any]] = None) -> str:
        sp = spec if spec is not None else self._current_spoof_spec()
        js_cfg = {
            "id": sp["id"],
            "userAgent": sp["user_agent"],
            "platform": sp["navigator_platform"],
            "oscpu": sp["oscpu"],
            "vendor": sp["vendor"],
            "maxTouchPoints": int(sp["max_touch_points"]),
            "hasTouch": bool(sp["has_touch"]),
            "isMobile": bool(sp["is_mobile"]),
            "uaMetadata": sp["ua_metadata"],
        }
        return f"window.__vortex_spoof = {json.dumps(js_cfg)}; if (window.__vortexApplySpoof) window.__vortexApplySpoof(window.__vortex_spoof);"

    async def _apply_spoof_cdp_to_session(self, cdp_sess: Any, target_page: Optional[Page] = None) -> None:
        if cdp_sess is None or not self.is_chromium_engine:
            return
        spec = self._current_spoof_spec()
        if getattr(self, "stealth_mode", False) and spec.get("id") == "default":
            # Patchright stealth with the default profile: keep the browser's own, consistent
            # User-Agent/Client-Hints/timezone instead of CDP Emulation overrides.
            return
        accept_lang = build_accept_language(self.browser_locale)
        spoof_js = self._build_spoof_js_snippet(spec)
        try:
            await cdp_sess.send(
                "Emulation.setUserAgentOverride",
                {
                    "userAgent": spec["user_agent"],
                    "acceptLanguage": accept_lang,
                    "platform": spec["navigator_platform"],
                    "userAgentMetadata": spec["ua_metadata"],
                },
            )
        except Exception as exc:
            logger.debug("CDP setUserAgentOverride notice: %s", exc)
        try:
            await cdp_sess.send("Emulation.setTimezoneOverride", {"timezoneId": spec["timezone_id"]})
        except Exception:
            pass
        try:
            await cdp_sess.send("Emulation.setLocaleOverride", {"locale": spec["locale"]})
        except Exception:
            pass
        try:
            await cdp_sess.send(
                "Emulation.setTouchEmulationEnabled",
                {
                    "enabled": bool(spec["has_touch"]),
                    "maxTouchPoints": max(1, int(spec["max_touch_points"])) if spec["has_touch"] else 1,
                },
            )
        except Exception:
            pass
        try:
            await cdp_sess.send(
                "Emulation.setEmitTouchEventsForMouse",
                {
                    "enabled": bool(spec["has_touch"]),
                    "configuration": "mobile" if spec["is_mobile"] else "desktop",
                },
            )
        except Exception:
            pass
        if not getattr(self, "_full_desktop_mode", False):
            try:
                if spec["is_mobile"]:
                    # Playwright keeps its own mobile viewport override (from the launch size,
                    # 1920x1080) and it can win over ours: the page was then laid out at the old
                    # size and squeezed into the Amiga-sized frame (blurry, squashed text). Bring
                    # Playwright's viewport to the window size first, then set ours.
                    if target_page is not None:
                        try:
                            vs = target_page.viewport_size or {}
                            if (vs.get("width"), vs.get("height")) != (int(self.width), int(self.height)):
                                await self._set_viewport(target_page, self.width, self.height)
                        except Exception:
                            pass
                    async with self._viewport_change():
                        await cdp_sess.send(
                            "Emulation.setDeviceMetricsOverride",
                            {
                                "width": int(self.width),
                                "height": int(self.height),
                                "deviceScaleFactor": 1,
                                "mobile": True,
                                "screenWidth": int(self.width),
                                "screenHeight": int(self.height),
                            },
                        )
                else:
                    # Desktop: leave the viewport to Playwright's own emulation. Setting a second
                    # override on this CDP session kept a stale size after a later @RESIZE, and the
                    # page was then laid out narrower than the frame (content left, empty right).
                    await cdp_sess.send("Emulation.clearDeviceMetricsOverride")
            except Exception:
                pass
        try:
            await cdp_sess.send("Page.addScriptToEvaluateOnNewDocument", {"source": spoof_js})
        except Exception:
            pass
        try:
            await cdp_sess.send("Runtime.evaluate", {"expression": spoof_js})
        except Exception:
            pass

    def _mobile_emulation_active(self) -> bool:
        return (
            self.is_chromium_engine
            and not getattr(self, "_full_desktop_mode", False)
            and bool(self._current_spoof_spec().get("is_mobile"))
        )

    @contextlib.asynccontextmanager
    async def _viewport_change(self):
        """Keep viewport changes and screenshots apart while a mobile profile is active.

        Chromium puts back the emulated size from before a Page.captureScreenshot when the
        capture ends. A size set during a capture was lost that way: the page stayed at the
        old size and was squeezed into the window. A hanging capture is waited for only
        briefly; the background check repairs the size after it.
        """
        locked = False
        if self._mobile_emulation_active():
            try:
                await asyncio.wait_for(self._viewport_lock.acquire(), timeout=0.5)
                locked = True
            except asyncio.TimeoutError:
                pass
        try:
            yield
        finally:
            if locked:
                self._viewport_lock.release()

    async def _set_viewport(self, page: Page, width: int, height: int) -> None:
        async with self._viewport_change():
            await page.set_viewport_size({"width": int(width), "height": int(height)})
        if page is self.page:
            await self._sync_hidden_x11_window()

    async def _capture_guarded(self, capture: Callable[[], Any]) -> Any:
        """Run one screenshot; see _viewport_change."""
        if not self._mobile_emulation_active():
            return await capture()
        async with self._viewport_lock:
            return await capture()

    async def _cancel_mobile_metrics_check(self) -> None:
        """Stop a running background check before the viewport or the CDP session changes."""
        task = getattr(self, "_mobile_metrics_task", None)
        self._mobile_metrics_task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _schedule_mobile_metrics_check(self, page: Optional[Page] = None) -> None:
        """Run _verify_mobile_metrics in the background, so a hanging page delays nothing."""
        await self._cancel_mobile_metrics_check()
        page = page or self.page
        if (
            page is None
            or not self.is_chromium_engine
            or getattr(self, "_full_desktop_mode", False)
            or not self._current_spoof_spec().get("is_mobile")
        ):
            return
        task = asyncio.create_task(self._verify_mobile_metrics(page, self.cdp, self._tab_generation))
        self._mobile_metrics_task = task
        self.background_tasks.add(task)
        task.add_done_callback(self.background_tasks.discard)

    async def _verify_mobile_metrics(self, page: Page, cdp: Any, gen: int) -> None:
        """Mobile profile: check that the page really got the Amiga window size.

        The screencast frame always has the window size, so a stale emulation (page laid
        out at 1920x1080 and scaled into the frame) can't be seen from the frame. The page's
        own screen size can: with our override it equals the window. Re-pin once if not.
        cdp and gen are those at scheduling time: after a tab switch the check does nothing.
        """

        def _current() -> bool:
            return (
                self.running
                and cdp is not None
                and self.cdp is cdp
                and self.page is page
                and self._tab_generation == gen
            )

        for attempt in range(2):
            # A capture still running would put the old size back after this check.
            async with self._viewport_lock:
                pass
            if not _current():
                return
            try:
                sw, sh = await asyncio.wait_for(page.evaluate("[screen.width, screen.height]"), timeout=1.5)
            except Exception:
                return
            if not _current():
                return
            if abs(int(sw) - self.width) <= 2 and abs(int(sh) - self.height) <= 2:
                return
            if attempt:
                logger.warning("Mobile emulation still %sx%s instead of %dx%d", sw, sh, self.width, self.height)
                return
            logger.info("Mobile emulation is %sx%s, window %dx%d -> re-pinning", sw, sh, self.width, self.height)
            try:
                await self._set_viewport(page, self.width, self.height)
            except Exception:
                pass
            if not _current():
                return
            await self._apply_spoof_cdp_to_session(cdp, target_page=page)
            # Not streaming yet (attach still in progress): the caller starts the screencast itself.
            if _current() and self.screencast_active:
                await self._stop_screencast()
                await self._start_screencast()
                self.last_frame_hash = None
                self._trigger_full_refresh(True)

    async def _apply_spoof_profile(self, raw_profile: str, reload_active: bool = False) -> None:
        new_id = normalize_spoof_profile(raw_profile)
        changed = (new_id != self.spoof_profile)
        self.spoof_profile = new_id
        _save_spoof_profile_override(new_id)
        spec = self._current_spoof_spec()
        spoof_js = self._build_spoof_js_snippet(spec)
        accept_lang = build_accept_language(self.browser_locale)

        if self.context is not None:
            try:
                headers: Dict[str, str] = {"Accept-Language": accept_lang}
                if not self.is_chromium_engine:
                    headers["User-Agent"] = spec["user_agent"]
                await self.context.set_extra_http_headers(headers)
            except Exception:
                pass
            try:
                await self.context.add_init_script(spoof_js)
            except Exception:
                pass

        # Apply to active tab CDP immediately
        if self.cdp is not None and self.is_chromium_engine:
            await self._apply_spoof_cdp_to_session(self.cdp, target_page=self.page)
            await self._schedule_mobile_metrics_check(self.page)

        # Apply to any background tabs as well
        for tab in list(self.tabs):
            if self._is_page_closed(tab):
                continue
            if self.page is not None and self._page_identity(tab) == self._page_identity(self.page):
                if not self.is_chromium_engine:
                    try:
                        await tab.evaluate(spoof_js)
                    except Exception:
                        pass
                continue
            if self.context is not None and self.is_chromium_engine:
                tmp_cdp = None
                try:
                    tmp_cdp = await asyncio.wait_for(self.context.new_cdp_session(tab), timeout=1.2)
                    await self._apply_spoof_cdp_to_session(tmp_cdp, target_page=tab)
                except Exception:
                    pass
                finally:
                    await _safe_detach_cdp_session(tmp_cdp)
            else:
                try:
                    await tab.evaluate(spoof_js)
                except Exception:
                    pass

        logger.info(
            "Applied Browser Spoofing Profile: %s (%s | UA=%s | TZ=%s | Touch=%s | Viewport=%dx%d)",
            spec["id"],
            spec["label"],
            spec["user_agent"],
            spec["timezone_id"],
            spec["has_touch"],
            self.width,
            self.height,
        )

        if reload_active and changed and self.page is not None and not self._is_page_closed(self.page):
            cur_u = (self.page.url or "").strip()
            if cur_u and not cur_u.startswith("about:") and not is_startpage_url(cur_u, self.portal_url):
                try:
                    self._send_progress(35, f"Profil {spec['label']}...")
                    await self.page.reload(wait_until="commit", timeout=15000)
                    self._send_progress(100, "Fertig")
                except Exception as exc:
                    logger.debug("Spoof reload notice: %s", exc)
            self._trigger_full_refresh(True)
            self._schedule_delayed_frames()

    async def send_packet(self, data: bytes) -> bool:
        if not self.running:
            return False
        async with self.write_lock:
            if not self.running:
                return False
            try:
                self.writer.write(data)
                await asyncio.wait_for(self.writer.drain(), timeout=10.0)
                return True
            except Exception as exc:
                logger.warning("Socket write failed: %s", exc)
                self.running = False
                try:
                    self.writer.close()
                except Exception:
                    pass
                return False

    async def _launch_external_player(self, raw_target: str) -> None:
        """Prebuffers a YouTube / Twitch / Mediathek / HTML5 video into a single-upstream local cache
        and launches V-MPlayer / Emotion on Amiga over plain-HTTP IPv4 LAN (port 7779) with zero YouTube 429s."""
        resolved_url = (raw_target or "").strip()
        try:
            if self.page:
                if not resolved_url and self.page.url:
                    resolved_url = self.page.url.strip()
                try:
                    dom_media = await self.page.evaluate("""() => {
                        let foundSrc = '';
                        document.querySelectorAll('video').forEach(v => {
                            try { v.pause(); } catch(e) {}
                            const s = v.currentSrc || v.src || '';
                            if (!foundSrc && s && (s.startsWith('http://') || s.startsWith('https://')) && !s.includes('googlevideo.com')) {
                                foundSrc = s;
                            }
                        });
                        return foundSrc;
                    }""")
                    if dom_media and (
                        not resolved_url
                        or resolved_url.lower() == getattr(self, "_cached_page_url", "")
                    ) and "youtube.com" not in resolved_url.lower() and "youtu.be" not in resolved_url.lower():
                        resolved_url = dom_media
                except Exception:
                    pass

            if not resolved_url or not resolved_url.startswith(("http://", "https://")):
                return

            self._send_progress(25, "Externes Video wird vorbereitet...")

            cookies_list: List[Dict[str, Any]] = []
            if self.context is not None:
                try:
                    cookies_list = await asyncio.wait_for(self.context.cookies(), timeout=1.5)
                except Exception:
                    cookies_list = []

            entry = register_ext_video_stream(resolved_url, cookies=cookies_list)

            # Wait until initial MP4 moov + media frames (or 256 KB of MPEG-TS) are buffered on disk
            # so YouTube's JS challenge & site-enforced sleep complete BEFORE V-MPlayer connects.
            t_wait_start = time.monotonic()
            sent_mid_status = False
            while self.running and (time.monotonic() - t_wait_start) < 28.0:
                if entry.is_ready_to_launch():
                    break
                if entry.failed and entry.current_disk_bytes() == 0:
                    break
                if not sent_mid_status and (time.monotonic() - t_wait_start) > 2.5:
                    sent_mid_status = True
                    self._send_progress(60, "Puffere Videostream fuer externen Player...")
                await asyncio.sleep(0.05)

            if not self.running:
                return

            if entry.current_disk_bytes() == 0 and entry.failed:
                logger.warning("External player stream preparation failed for '%s': %s", resolved_url, entry.error_msg)
                self._send_progress(100, f"Externes Video Fehler: {entry.error_msg[:36]}" if entry.error_msg else "Externes Video nicht verfuegbar")
                return

            server_ip = (os.environ.get("VORTEX_PUBLIC_HOST") or "").strip()
            if not server_ip:
                server_ip = "127.0.0.1"
                try:
                    sockname = self.writer.get_extra_info("sockname")
                    if sockname and isinstance(sockname, (tuple, list)) and sockname[0]:
                        raw_ip = str(sockname[0])
                        if raw_ip.startswith("::ffff:"):
                            raw_ip = raw_ip[7:]
                        if raw_ip not in ("0.0.0.0", "::", ""):
                            server_ip = raw_ip
                except Exception:
                    pass

            stream_port = int(os.environ.get("VORTEX_STREAM_PORT", "7779"))
            play_url = f"http://{server_ip}:{stream_port}/video/{entry.sid}.{entry.ext}"
            self._send_progress(100, "Starte externen Video-Player...")
            logger.info("Sending @EXTPLAY_LAUNCH to Amiga: %s -> %s (buffered=%d bytes)", resolved_url, play_url, entry.current_disk_bytes())
            self._send_nav_update(f"@EXTPLAY_LAUNCH:{play_url}", title="External Video")
        except Exception as e:
            logger.warning("Error in _launch_external_player('%s'): %s", raw_target, e)
            self._send_progress(100, "Externes Video Fehler")

    def _send_nav_update(self, url: str, tab_idx: int = -1, title: str = "") -> None:
        if not self.running or not url:
            return
        if not url.startswith("@") and (tab_idx < 0 or tab_idx == self.active_tab_idx):
            self._cached_page_url = url.lower()

        async def _do_send():
            nonlocal title
            t_idx = tab_idx
            if t_idx < 0:
                try:
                    found_idx = self._find_tab_index(self.page) if (self.page and self.tabs) else -1
                    t_idx = found_idx if found_idx >= 0 else self.active_tab_idx
                except Exception:
                    t_idx = 0

            target_page = self.tabs[t_idx] if (0 <= t_idx < len(self.tabs)) else self.page

            # Try to fetch real document title from target page
            if not title and target_page:
                try:
                    raw_title = await asyncio.wait_for(target_page.title(), timeout=0.6)
                    title = (raw_title or "").strip()
                except Exception:
                    title = ""

            # Fallback title if empty
            if not title:
                if "127.0.0.1" in url or "localhost" in url or url.startswith("@"):
                    title = "Startseite"
                else:
                    h = url
                    if h.startswith("http://"): h = h[7:]
                    elif h.startswith("https://"): h = h[8:]
                    if h.startswith("www."): h = h[4:]
                    h = h.split("/", 1)[0].split(":", 1)[0]
                    title = h if h else "Webseite"

            url_bytes = url.encode("utf-8", errors="replace")[:511].ljust(512, b"\x00")
            title_bytes = title.encode("utf-8", errors="replace")[:127].ljust(128, b"\x00")
            pkt = STRUCT_MSG_NAV_UPDATE.pack(MSG_NAV_UPDATE, max(0, t_idx), url_bytes, title_bytes)
            await self.send_packet(pkt)

        t = asyncio.create_task(_do_send())
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    def _send_tab_sync(
        self,
        action: int,
        tab_idx: int,
        active_idx: int,
        make_active: bool = True,
        url: str = "",
        title: str = "",
    ) -> None:
        if not self.running:
            return
        url_str = (url or "").strip()
        if url_str.startswith("about:") and action != TAB_SYNC_ADD:
            url_str = ""
        url_bytes = url_str.encode("utf-8", errors="replace")[:511].ljust(512, b"\x00")
        title_bytes = (title or "").encode("utf-8", errors="replace")[:127].ljust(128, b"\x00")
        pkt = STRUCT_MSG_TAB_SYNC.pack(
            MSG_TAB_SYNC,
            int(action),
            1 if make_active else 0,
            max(0, int(tab_idx)),
            max(0, int(active_idx)),
            max(1, len(self.tabs)),
            url_bytes,
            title_bytes,
        )
        t = asyncio.create_task(self.send_packet(pkt))
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    @staticmethod
    def _page_identity(page: Any) -> Tuple[str, Any]:
        raw = getattr(page, "_sync", page)
        tid = getattr(raw, "_target_id", None) or getattr(page, "_target_id", None)
        if tid:
            return ("target_id", str(tid))
        return ("obj", id(raw))

    def _find_tab_index(self, page: Any) -> int:
        if page is None:
            return -1
        try:
            return self.tabs.index(page)
        except ValueError:
            pass
        key = self._page_identity(page)
        for i, tab in enumerate(self.tabs):
            if self._page_identity(tab) == key:
                return i
        return -1

    async def _fetch_live_page_target_ids(self) -> Optional[set]:
        try:
            def _get():
                with urllib.request.urlopen(f"http://127.0.0.1:{self.cdp_port}/json/list", timeout=0.6) as r:
                    return json.loads(r.read().decode("utf-8", errors="replace"))
            targets = await asyncio.to_thread(_get)
            return {str(t["id"]) for t in targets if t.get("type") == "page" and t.get("id")}
        except Exception:
            return None

    async def _adopt_rustwright_popups(self) -> None:
        """Pump Rustwright's target discovery so popups/target=_blank opened during DirectCDP clicks are adopted."""
        if not self.running or not self.context or getattr(self, "_creating_tab", False):
            return
        async with self._popup_adopt_lock:
            if not self.running or not self.context or getattr(self, "_creating_tab", False):
                return
            try:
                live_ids = await self._fetch_live_page_target_ids() if self.is_chromium_engine else None
                known = {self._page_identity(t) for t in self.tabs}
                if live_ids is not None:
                    known_tid_strs = {v for kind, v in known if kind == "target_id"}
                    if live_ids.issubset(known_tid_strs):
                        return

                sync_ctx = getattr(self.context, "_sync", None)
                if self.use_rustwright and sync_ctx is not None and hasattr(sync_ctx, "_adopt_existing_pages"):
                    await asyncio.wait_for(asyncio.to_thread(sync_ctx._adopt_existing_pages), timeout=0.6)
                pages = list(getattr(self.context, "pages", []) or [])
                for p in pages:
                    pkey = self._page_identity(p)
                    if pkey not in known and pkey not in self._adopting_popups:
                        self._on_popup_page(p)
            except Exception as exc:
                logger.debug("Popup target adopt notice: %s", exc)

    def _on_cdp_unexpected_disconnect(self, target_page: Page, gen: int) -> None:
        if not self.running or self._switching_tab or self._tab_generation != gen:
            return

        async def _check_closed() -> None:
            await asyncio.sleep(0.12)
            if not self.running or self._switching_tab or self._tab_generation != gen:
                return
            live_ids = await self._fetch_live_page_target_ids()
            if live_ids is None:
                return
            for tab in list(self.tabs):
                kind, val = self._page_identity(tab)
                if kind == "target_id" and str(val) not in live_ids:
                    self._on_page_closed(tab)

        t = asyncio.create_task(_check_closed())
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    def _on_cdp_window_open(self, params: Optional[Dict[str, Any]] = None) -> None:
        if not self.running or getattr(self, "_creating_tab", False):
            return

        async def _check() -> None:
            for delay in (0.05, 0.15, 0.35):
                await asyncio.sleep(delay)
                if not self.running or getattr(self, "_creating_tab", False):
                    return
                await self._adopt_rustwright_popups()

        t = asyncio.create_task(_check())
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    def _on_cdp_js_dialog(self, params: Optional[Dict[str, Any]] = None) -> None:
        """Handles JS alert/confirm/prompt interactively in headless mode; auto-accepts beforeunload."""
        if not self.running or not isinstance(self.cdp, DirectCDPSession) or not self.cdp.connected:
            return
        p = params or {}
        dtype = str(p.get("type") or "").lower()
        cdp_ref = self.cdp
        if dtype == "beforeunload":
            async def _acc() -> None:
                try:
                    await asyncio.wait_for(cdp_ref.send("Page.handleJavaScriptDialog", {"accept": True}), timeout=1.0)
                except Exception:
                    pass
            t = asyncio.create_task(_acc())
            self.background_tasks.add(t)
            t.add_done_callback(self.background_tasks.discard)
            return
        if getattr(self, "_full_desktop_mode", False):
            # In Full-Desktop X11/Win32 mode Chromium renders its own native dialog window on screen
            return
        msg = str(p.get("message") or "")
        default_prompt = str(p.get("defaultPrompt") or "")
        self._open_js_dialog(dtype or "alert", msg, default_prompt, cdp_ref=cdp_ref, pw_dialog=None)

    def _on_dialog_event(self, dialog: Any) -> None:
        """Handles Playwright JS dialogs interactively (alert/confirm/prompt) and auto-accepts beforeunload."""
        if dialog is None:
            return
        dtype = str(getattr(dialog, "type", "") or "").lower()
        if dtype == "beforeunload":
            async def _acc_pw() -> None:
                try:
                    await dialog.accept()
                except Exception:
                    pass
            t = asyncio.create_task(_acc_pw())
            self.background_tasks.add(t)
            t.add_done_callback(self.background_tasks.discard)
            return
        if getattr(self, "_full_desktop_mode", False):
            return
        # If DirectCDP already opened this exact dialog, don't duplicate
        if self._active_js_dialog is not None and self._active_js_dialog.get("cdp") is not None:
            return
        msg = str(getattr(dialog, "message", "") or "")
        default_prompt = str(getattr(dialog, "default_value", "") or "")
        self._open_js_dialog(dtype or "alert", msg, default_prompt, cdp_ref=None, pw_dialog=dialog)

    def _open_js_dialog(
        self,
        dtype: str,
        message: str,
        default_prompt: str,
        cdp_ref: Any = None,
        pw_dialog: Any = None,
    ) -> None:
        logger.info("Opening interactive JS %s dialog: %r", dtype, message[:100])
        self._active_js_dialog = {
            "type": dtype,
            "message": message,
            "text": default_prompt,
            "cdp": cdp_ref,
            "dialog": pw_dialog,
            "ok_rect": (0, 0, 0, 0),
            "cancel_rect": (0, 0, 0, 0),
        }
        t = asyncio.create_task(self._render_and_send_js_dialog())
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    async def _finish_js_dialog(self, accept: bool) -> None:
        dlg = self._active_js_dialog
        self._active_js_dialog = None
        if not dlg:
            return
        text_val = str(dlg.get("text") or "")
        dtype = str(dlg.get("type") or "alert")
        cdp_ref = dlg.get("cdp")
        pw_dialog = dlg.get("dialog")
        try:
            if cdp_ref is not None and getattr(cdp_ref, "connected", False):
                payload: Dict[str, Any] = {"accept": bool(accept)}
                if accept and dtype == "prompt":
                    payload["promptText"] = text_val
                await asyncio.wait_for(cdp_ref.send("Page.handleJavaScriptDialog", payload), timeout=2.0)
            elif pw_dialog is not None:
                if accept:
                    if dtype == "prompt":
                        await asyncio.wait_for(pw_dialog.accept(text_val), timeout=2.0)
                    else:
                        await asyncio.wait_for(pw_dialog.accept(), timeout=2.0)
                else:
                    await asyncio.wait_for(pw_dialog.dismiss(), timeout=2.0)
        except Exception as exc:
            logger.debug("JS dialog reply notice: %s", exc)
        self.last_frame_hash = None
        self.force_full_frame = True
        self._trigger_full_refresh(True)
        self._schedule_delayed_frames()

    async def _render_and_send_js_dialog(self) -> None:
        """Renders an interactive modal dialog overlay (prompt/confirm/alert) directly to the Amiga."""
        dlg = self._active_js_dialog
        if not dlg or not self.running:
            return
        try:
            from PIL import ImageDraw, ImageFont
            w = max(320, int(self.width))
            h = max(200, int(self.height))
            dtype = str(dlg.get("type") or "alert")
            msg = str(dlg.get("message") or "")
            text_val = str(dlg.get("text") or "")

            img = Image.new("RGB", (w, h), (22, 26, 34))
            draw = ImageDraw.Draw(img)
            try:
                font_title = ImageFont.truetype("/usr/share/fonts/TTF/DejaVuSans-Bold.ttf", 16)
                font_body = ImageFont.truetype("/usr/share/fonts/TTF/DejaVuSans.ttf", 14)
                font_small = ImageFont.truetype("/usr/share/fonts/TTF/DejaVuSans.ttf", 12)
            except Exception:
                font_title = ImageFont.load_default()
                font_body = font_title
                font_small = font_title

            box_w = min(560, w - 40)
            box_h = 220 if dtype == "prompt" else 175
            bx0 = (w - box_w) // 2
            by0 = (h - box_h) // 2
            bx1 = bx0 + box_w
            by1 = by0 + box_h

            # Shadow + Card + Titlebar
            draw.rectangle([bx0 + 6, by0 + 6, bx1 + 6, by1 + 6], fill=(10, 12, 16))
            draw.rectangle([bx0, by0, bx1, by1], fill=(38, 43, 54), outline=(96, 130, 196), width=2)
            draw.rectangle([bx0 + 2, by0 + 2, bx1 - 2, by0 + 36], fill=(48, 86, 152))
            title_txt = {"prompt": "Eingabe (Prompt)", "confirm": "Bestaetigen (Confirm)"}.get(dtype, "Hinweis (Alert)")
            draw.text((bx0 + 14, by0 + 10), title_txt, fill=(255, 255, 255), font=font_title)

            # Wrap message into up to 3 lines
            max_chars = max(24, (box_w - 32) // 8)
            lines: List[str] = []
            for raw_ln in (msg or " ").splitlines():
                cur = raw_ln
                while len(cur) > max_chars and len(lines) < 3:
                    lines.append(cur[:max_chars])
                    cur = cur[max_chars:]
                if len(lines) < 3:
                    lines.append(cur)
            for idx, ln in enumerate(lines[:3]):
                draw.text((bx0 + 16, by0 + 48 + idx * 20), ln, fill=(235, 240, 248), font=font_body)

            if dtype == "prompt":
                ix0, iy0, ix1, iy1 = bx0 + 16, by0 + 114, bx1 - 16, by0 + 148
                draw.rectangle([ix0, iy0, ix1, iy1], fill=(255, 255, 255), outline=(90, 150, 255), width=2)
                vis_max = max(20, (ix1 - ix0 - 16) // 8)
                shown = text_val[-vis_max:] if len(text_val) > vis_max else text_val
                draw.text((ix0 + 8, iy0 + 9), shown + "|", fill=(18, 22, 30), font=font_body)

            # Buttons
            btn_w, btn_h = 96, 32
            btn_y1 = by1 - 14
            btn_y0 = btn_y1 - btn_h
            ok_x1 = bx1 - 16
            ok_x0 = ok_x1 - btn_w
            draw.rectangle([ok_x0, btn_y0, ok_x1, btn_y1], fill=(54, 118, 214), outline=(140, 185, 255), width=1)
            draw.text((ok_x0 + 34, btn_y0 + 8), "OK", fill=(255, 255, 255), font=font_body)
            dlg["ok_rect"] = (ok_x0, btn_y0, ok_x1, btn_y1)

            if dtype in ("prompt", "confirm"):
                can_x1 = ok_x0 - 12
                can_x0 = can_x1 - btn_w
                draw.rectangle([can_x0, btn_y0, can_x1, btn_y1], fill=(74, 80, 94), outline=(130, 138, 154), width=1)
                draw.text((can_x0 + 22, btn_y0 + 8), "Cancel", fill=(235, 240, 248), font=font_body)
                dlg["cancel_rect"] = (can_x0, btn_y0, can_x1, btn_y1)
            else:
                dlg["cancel_rect"] = (0, 0, 0, 0)

            hint = "Enter=OK  Esc=Cancel  Ctrl+V=Paste" if dtype == "prompt" else "Enter=OK  Esc=Cancel"
            draw.text((bx0 + 16, btn_y0 + 9), hint, fill=(165, 176, 196), font=font_small)

            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=90)
            await self._encode_and_send_png(buf.getvalue(), force=True)
        except Exception as exc:
            logger.debug("JS dialog render notice: %s", exc)

    async def _handle_js_dialog_input(self, event_type: int, cx: int, cy: int, key_code: int, text_or_url: str) -> None:
        dlg = self._active_js_dialog
        if not dlg:
            return
        dtype = str(dlg.get("type") or "alert")
        if event_type in (INPUT_CLICK, INPUT_MOUSE_UP):
            ox0, oy0, ox1, oy1 = dlg.get("ok_rect", (0, 0, 0, 0))
            if ox0 <= cx <= ox1 and oy0 <= cy <= oy1:
                await self._finish_js_dialog(True)
                return
            cx0, cy0, cx1, cy1 = dlg.get("cancel_rect", (0, 0, 0, 0))
            if cx0 <= cx <= cx1 and cy0 <= cy <= cy1:
                await self._finish_js_dialog(False)
                return
            return
        if event_type == INPUT_KEY_DOWN:
            t = text_or_url or ""
            if t in ("Enter", "Return") or key_code in (13, 0x43, 0x44):
                await self._finish_js_dialog(True)
                return
            if t == "Escape" or key_code in (27, 0x45):
                await self._finish_js_dialog(False)
                return
            if dtype != "prompt":
                return
            if t == "Backspace" or key_code in (8, 0x41):
                dlg["text"] = str(dlg.get("text") or "")[:-1]
            elif t in ("Paste", "Control+v", "Control+V") or key_code == 22:
                clip = getattr(self, "_server_clipboard", "") or getattr(self, "_amiga_clipboard", "") or ""
                if clip:
                    dlg["text"] = str(dlg.get("text") or "") + clip.replace("\r", "").replace("\n", " ")
            elif t == "Space" or t == " " or key_code == 0x40:
                dlg["text"] = str(dlg.get("text") or "") + " "
            elif len(t) >= 1 and not t.startswith(("Arrow", "Page", "Home", "End", "F", "Shift+", "Control+", "Delete", "Tab")):
                dlg["text"] = str(dlg.get("text") or "") + t
            elif 0x20 <= key_code <= 0x7E:
                dlg["text"] = str(dlg.get("text") or "") + chr(key_code)
            await self._render_and_send_js_dialog()

    @staticmethod
    def _is_page_closed(page: Any) -> bool:
        if page is None:
            return True
        try:
            return bool(page.is_closed())
        except Exception:
            return True

    def _cancel_nav_task(self, page: Any = None) -> None:
        if page is not None:
            pkey = self._page_identity(page)
            pt = self._tab_nav_tasks.pop(pkey, None)
            if pt is not None and not pt.done():
                pt.cancel()
            if self._nav_task is pt:
                self._nav_task = None
            return
        t = self._nav_task
        self._nav_task = None
        if t is not None and not t.done():
            t.cancel()

    def _get_tab_history(self, page: Any) -> Dict[str, Any]:
        pkey = self._page_identity(page)
        hist = self._tab_histories.get(pkey)
        if hist is None:
            hist = {
                "history": [],
                "times": [],
                "idx": -1,
                "jumping": False,
                "force_push": False,
            }
            self._tab_histories[pkey] = hist
        return hist

    def _record_tab_history(self, tab_page: Page, url: str) -> None:
        if tab_page is None:
            return
        url = (url or "").strip()
        if not url or url.startswith("about:") or url.startswith("javascript:"):
            return
        hist = self._get_tab_history(tab_page)
        now = time.monotonic()
        tidx = self._find_tab_index(tab_page)
        h_list: List[str] = hist["history"]
        h_times: List[float] = hist["times"]
        h_idx: int = hist["idx"]

        if hist["jumping"]:
            if 0 <= h_idx < len(h_list):
                h_list[h_idx] = url
                h_times[h_idx] = now
            return

        if 0 <= h_idx < len(h_list):
            if h_list[h_idx] == url:
                return
            force_push = bool(hist.get("force_push", False))
            hist["force_push"] = False
            # If the previous navigation occurred < 1.2s ago (and wasn't the portal or an explicit user URL),
            # treat this as an automatic HTTP/JS redirect and update the top entry in-place
            # so clicking Back doesn't get stuck in a redirect loop!
            elapsed = now - h_times[h_idx]
            prev_url = h_list[h_idx]
            if not force_push and elapsed < 1.2 and not is_startpage_url(prev_url, self.portal_url):
                h_list[h_idx] = url
                h_times[h_idx] = now
                logger.info("Tab[%d] history updated redirect in-place [%d]: %s", tidx, h_idx, url)
                return
        else:
            hist["force_push"] = False

        # Push new history entry (bounded to 200 entries per tab)
        h_list[:] = h_list[: h_idx + 1]
        h_times[:] = h_times[: h_idx + 1]
        if len(h_list) >= 200:
            overflow = len(h_list) - 199
            del h_list[:overflow]
            del h_times[:overflow]
        h_list.append(url)
        h_times.append(now)
        hist["idx"] = len(h_list) - 1
        logger.info("Tab[%d] history push [%d/%d]: %s", tidx, hist["idx"], len(h_list), url)

    async def _force_close_page(self, page: Any) -> None:
        if page is None:
            return
        pkey = self._page_identity(page)
        self._cancel_nav_task(page)
        self._err_aborted_counts.pop(pkey, None)
        self._wedged_pages.discard(pkey)
        self._tab_histories.pop(pkey, None)
        self._detach_page_listeners(page)
        if not self._is_page_closed(page):
            closed = False
            try:
                await asyncio.wait_for(page.close(run_before_unload=False), timeout=2.0)
                closed = True
            except TypeError:
                try:
                    await asyncio.wait_for(page.close(), timeout=2.0)
                    closed = True
                except Exception:
                    pass
            except Exception:
                pass
            if not closed and not self._is_page_closed(page):
                kind, tid = pkey
                if kind == "target_id" and isinstance(self.cdp, DirectCDPSession) and self.cdp.connected:
                    try:
                        await asyncio.wait_for(
                            self.cdp.send("Target.closeTarget", {"targetId": str(tid)}),
                            timeout=1.5,
                        )
                    except Exception:
                        pass

    async def _stop_page_loading(self, target_page: Page) -> None:
        if self._is_page_closed(target_page):
            return
        if (
            self.page is not None
            and self._page_identity(self.page) == self._page_identity(target_page)
            and isinstance(self.cdp, DirectCDPSession)
            and self.cdp.connected
        ):
            try:
                await asyncio.wait_for(self.cdp.send("Page.stopLoading"), timeout=0.6)
            except Exception:
                pass
        try:
            await asyncio.wait_for(
                target_page.evaluate("() => { try { window.onbeforeunload = null; } catch(e) {} try { window.stop(); } catch(e) {} }"),
                timeout=0.5,
            )
        except Exception:
            pass

    async def _replace_tab_page(self, tidx: int, reason: str = "wedged") -> Optional[Page]:
        """Replaces a wedged/closed Page with a fresh context.new_page() and rebinds CDP screencast."""
        if not self.running or not self.context:
            return None
        old_page = self.tabs[tidx] if (0 <= tidx < len(self.tabs)) else self.page
        was_active = (
            (tidx == self.active_tab_idx)
            or (
                old_page is not None
                and self.page is not None
                and self._page_identity(old_page) == self._page_identity(self.page)
            )
        )
        old_key = self._page_identity(old_page) if old_page is not None else None
        migrated_hist = None
        if old_key is not None:
            self._err_aborted_counts.pop(old_key, None)
            self._wedged_pages.discard(old_key)
            migrated_hist = self._tab_histories.pop(old_key, None)

        prev_creating = getattr(self, "_creating_tab", False)
        self._creating_tab = True
        try:
            new_page = await asyncio.wait_for(self.context.new_page(), timeout=5.0)
        except Exception as exc:
            if old_key is not None and migrated_hist is not None:
                self._tab_histories[old_key] = migrated_hist
            logger.warning("Failed spawning replacement Page for tab [%d] (%s): %s", tidx, reason, exc)
            return None
        finally:
            self._creating_tab = prev_creating

        if migrated_hist is not None:
            self._tab_histories[self._page_identity(new_page)] = migrated_hist

        if not getattr(self, "_full_desktop_mode", False):
            try:
                await self._set_viewport(new_page, self.width, self.height)
            except Exception:
                pass
        self._setup_page_listeners(new_page)

        if 0 <= tidx < len(self.tabs):
            self.tabs[tidx] = new_page
        else:
            self.tabs.append(new_page)
            tidx = len(self.tabs) - 1

        if was_active:
            self._tab_generation += 1
            self._switching_tab = True
            try:
                await self._stop_screencast()
                await self._detach_cdp()
                self.page = new_page
                self.active_tab_idx = tidx
                self._video_element_playing = False
                self._last_video_eval_time = 0.0
                self.last_frame_hash = None
                self.force_full_frame = True
                try:
                    await new_page.bring_to_front()
                except Exception:
                    pass
                if self.is_chromium_engine:
                    await self._attach_direct_cdp(new_page)
                    await self._start_screencast()
                else:
                    self.cdp = None
            finally:
                self._switching_tab = False
            await self._apply_dark_mode(new_page)
        else:
            await self._apply_dark_mode(new_page)

        if old_page is not None and self._page_identity(old_page) != self._page_identity(new_page):
            await self._force_close_page(old_page)

        logger.warning("Replaced %s tab [%d] with a fresh browser Page", reason, tidx)
        return new_page

    async def _safe_page_goto(
        self,
        target_page: Page,
        url: str,
        *,
        wait_until: str = "commit",
        timeout: int = 15000,
        allow_replace: bool = True,
    ) -> Page:
        """Navigates target_page resiliently, recovering from closed pages or repeated net::ERR_ABORTED."""
        tidx = self._find_tab_index(target_page)
        if tidx < 0:
            tidx = self.active_tab_idx

        if self._is_page_closed(target_page):
            if not allow_replace:
                raise RuntimeError("Target page is closed")
            fresh = await self._replace_tab_page(tidx, reason="closed")
            if fresh is None:
                raise RuntimeError("Could not replace closed page")
            target_page = fresh

        for attempt in range(2):
            pkey = self._page_identity(target_page)
            try:
                await target_page.goto(url, wait_until=wait_until, timeout=timeout)
                self._err_aborted_counts.pop(pkey, None)
                self._wedged_pages.discard(pkey)
                return target_page
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                err_s = str(exc)
                is_download_abort = (
                    (time.monotonic() - self._last_download_time) < 1.5
                    or bool(self.pending_downloads)
                    or "Download is starting" in err_s
                )
                if is_download_abort:
                    raise

                is_dead = (
                    self._is_page_closed(target_page)
                    or "Session with given id not found" in err_s
                    or "Target closed" in err_s
                    or "has been closed" in err_s
                )
                if is_dead and allow_replace:
                    cur_tidx = self._find_tab_index(target_page)
                    if cur_tidx < 0:
                        if not self.running or not self.tabs or self.page is None or self._page_identity(self.page) != pkey:
                            raise
                        cur_tidx = self.active_tab_idx
                    fresh = await self._replace_tab_page(cur_tidx, reason="closed/detached")
                    if fresh is None:
                        raise
                    await fresh.goto(url, wait_until=wait_until, timeout=timeout)
                    fkey = self._page_identity(fresh)
                    self._err_aborted_counts.pop(fkey, None)
                    self._wedged_pages.discard(fkey)
                    return fresh

                if "ERR_ABORTED" in err_s and allow_replace:
                    cnt = self._err_aborted_counts.get(pkey, 0) + 1
                    self._err_aborted_counts[pkey] = cnt
                    cur_tidx = self._find_tab_index(target_page)
                    if cur_tidx < 0:
                        if not self.running or not self.tabs or self.page is None or self._page_identity(self.page) != pkey:
                            raise
                        cur_tidx = self.active_tab_idx
                    if cnt >= 2:
                        self._wedged_pages.add(pkey)
                        logger.warning(
                            "Page.goto hit net::ERR_ABORTED %d times on tab [%d]; replacing wedged Page for %s",
                            cnt, cur_tidx, url,
                        )
                        fresh = await self._replace_tab_page(cur_tidx, reason="ERR_ABORTED wedged")
                        if fresh is None:
                            raise
                        await fresh.goto(url, wait_until=wait_until, timeout=timeout)
                        fkey = self._page_identity(fresh)
                        self._err_aborted_counts.pop(fkey, None)
                        self._wedged_pages.discard(fkey)
                        return fresh
                    if attempt == 0:
                        logger.info(
                            "Page.goto aborted once on tab [%d] (%s); stopping pending load and retrying",
                            cur_tidx, url,
                        )
                        await self._stop_page_loading(target_page)
                        continue
                raise
        return target_page

    def _schedule_popup_adopt_check(self) -> None:
        if not (self.running and self.use_rustwright and self.is_chromium_engine):
            return

        async def _poll() -> None:
            for delay in (0.10, 0.30):
                await asyncio.sleep(delay)
                if not self.running or getattr(self, "_creating_tab", False):
                    return
                await self._adopt_rustwright_popups()

        t = asyncio.create_task(_poll())
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    def _send_progress(self, percent: int, status: str = "") -> None:
        if not self.running:
            return
        status_bytes = status.encode("utf-8", errors="replace")[:63].ljust(64, b"\x00")
        pkt = STRUCT_MSG_PROGRESS.pack(MSG_PAGE_PROGRESS, max(0, min(100, int(percent))), status_bytes)
        t = asyncio.create_task(self.send_packet(pkt))
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    def _send_password_save(self, url: str, username: str, password: str) -> None:
        if not self.running or not url or not username or not password:
            return
        url_bytes = url.encode("utf-8", errors="replace")[:255].ljust(256, b"\x00")
        user_bytes = username.encode("utf-8", errors="replace")[:127].ljust(128, b"\x00")
        pass_bytes = password.encode("utf-8", errors="replace")[:127].ljust(128, b"\x00")
        pkt = STRUCT_MSG_PASSWORD_SAVE.pack(MSG_PASSWORD_SAVE, url_bytes, user_bytes, pass_bytes)
        t = asyncio.create_task(self.send_packet(pkt))
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    @staticmethod
    def _binding_source_url(source: Any) -> str:
        """Returns the URL of the frame that invoked an exposed binding (never trust page-supplied domains)."""
        frame = None
        try:
            if isinstance(source, dict):
                frame = source.get("frame") or source.get("page")
            else:
                frame = getattr(source, "frame", None) or getattr(source, "page", None)
            url = getattr(frame, "url", "") if frame is not None else ""
            if callable(url):
                url = url()
            return str(url or "")
        except Exception:
            return ""

    async def _on_password_submitted(self, source, domain: str, username: str, password: str) -> None:
        # The domain argument comes from page JavaScript and can be forged by any site
        # (e.g. a page claiming to be "bank.example"). Use the invoking frame's real origin instead.
        frame_url = self._binding_source_url(source)
        if frame_url:
            try:
                parsed = urlparse(frame_url)
                if parsed.scheme in ("http", "https") and parsed.hostname:
                    domain = parsed.hostname
                else:
                    return
            except Exception:
                return
        if not domain or not username or not password:
            return
        if "127.0.0.1" in domain or "localhost" in domain:
            return
        now = time.monotonic()
        key = (domain, username, password)
        if getattr(self, "_last_pw_save_key", None) == key and now - getattr(self, "_last_pw_save_time", 0.0) < 5.0:
            return
        self._last_pw_save_key = key
        self._last_pw_save_time = now
        logger.info("Captured submitted login credentials: domain=%s user=%s", domain, username)
        self._send_password_save(domain, username, password)
        self._schedule_storage_save(delay=1.5)

    def _setup_page_listeners(self, page: Page) -> None:
        page.on("dialog", self._on_dialog_event)
        page.on("filechooser", self._on_filechooser_event)
        page.on("download", self._on_download_event)
        page.on("framenavigated", self._on_main_frame_navigated)
        page.on("load", self._on_page_loaded)
        page.on("domcontentloaded", self._on_dom_content_loaded)
        page.on("close", self._on_page_closed)
        page.on("crash", self._on_page_crashed)

    def _detach_page_listeners(self, page: Any) -> None:
        if page is None:
            return
        for ev, cb in (
            ("dialog", self._on_dialog_event),
            ("filechooser", self._on_filechooser_event),
            ("download", self._on_download_event),
            ("framenavigated", self._on_main_frame_navigated),
            ("load", self._on_page_loaded),
            ("domcontentloaded", self._on_dom_content_loaded),
            ("close", self._on_page_closed),
            ("crash", self._on_page_crashed),
        ):
            try:
                page.remove_listener(ev, cb)
            except Exception:
                pass

    def _on_page_crashed(self, *args) -> None:
        crashed_page = args[0] if args else self.page
        crashed_url = ""
        try:
            crashed_url = crashed_page.url if crashed_page else ""
        except Exception:
            pass
        logger.error("Browser tab crashed (%s) — recovering tab without dropping Amiga session", crashed_url or "unknown")
        if not self.running or not self.context:
            return

        async def _recover_crashed_tab() -> None:
            if not self.running or not self.context:
                return
            found = self._find_tab_index(crashed_page)
            idx = found if found >= 0 else self.active_tab_idx
            try:
                new_page = await self._replace_tab_page(idx, reason="crashed")
                if new_page is not None and self.page is not None and self._page_identity(self.page) == self._page_identity(new_page):
                    try:
                        await new_page.goto(self.portal_url, wait_until="domcontentloaded", timeout=8000)
                    except Exception:
                        pass
                    self._send_progress(100, "Tab wiederhergestellt")
                    self._send_nav_update(self.portal_url)
                    self._trigger_full_refresh(True)
            except Exception as rec_exc:
                logger.warning("Tab crash recovery warning: %s", rec_exc)

        t = asyncio.create_task(_recover_crashed_tab())
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    def _on_page_closed(self, *args) -> None:
        closed_page = args[0] if args else None
        if closed_page is None:
            return
        self._detach_page_listeners(closed_page)
        ckey = self._page_identity(closed_page)
        self._err_aborted_counts.pop(ckey, None)
        self._wedged_pages.discard(ckey)
        self._tab_histories.pop(ckey, None)
        if not self.tabs:
            return
        idx = self._find_tab_index(closed_page)
        if idx < 0:
            return
        self.tabs.pop(idx)
        was_active = (self._page_identity(closed_page) == self._page_identity(self.page)) if self.page else False
        if idx < self.active_tab_idx:
            self.active_tab_idx -= 1
        elif self.active_tab_idx >= len(self.tabs):
            self.active_tab_idx = max(0, len(self.tabs) - 1)
        if was_active:
            if self.running and self.tabs:
                self.page = self.tabs[self.active_tab_idx]
                self._send_tab_sync(
                    TAB_SYNC_CLOSE,
                    idx,
                    self.active_tab_idx,
                    make_active=True,
                    url=(self.page.url or ""),
                )
                t = asyncio.create_task(self._activate_tab(self.active_tab_idx))
                self.background_tasks.add(t)
                t.add_done_callback(self.background_tasks.discard)
            else:
                self.page = None
                self._send_tab_sync(TAB_SYNC_CLOSE, idx, 0, make_active=True)
        elif self.running:
            self._send_tab_sync(TAB_SYNC_CLOSE, idx, self.active_tab_idx, make_active=False)

    def _on_page_loaded(self, *args) -> None:
        if not self.running:
            return
        sender = args[0] if args else self.page
        if sender is not None and (
            self.web_zoom_pct != 100
            or self.web_font_size != 16
            or self.web_font_family != "sans-serif"
        ):
            t_sty = asyncio.create_task(self._apply_web_styling(sender))
            self.background_tasks.add(t_sty)
            t_sty.add_done_callback(self.background_tasks.discard)
        if self.page and self._page_identity(sender) != self._page_identity(self.page):
            tidx = self._find_tab_index(sender)
            if tidx >= 0 and getattr(sender, "url", None):
                self._send_nav_update(sender.url, tab_idx=tidx)
            return
        self._send_progress(100, "Fertig")
        self._on_page_updated()
        if self.page and self.page.url:
            self._send_nav_update(self.page.url)
        self._schedule_storage_save(delay=2.0)

    def _on_dom_content_loaded(self, *args) -> None:
        if not self.running:
            return
        sender = args[0] if args else self.page
        if sender is not None and (
            self.web_zoom_pct != 100
            or self.web_font_size != 16
            or self.web_font_family != "sans-serif"
        ):
            t_sty = asyncio.create_task(self._apply_web_styling(sender))
            self.background_tasks.add(t_sty)
            t_sty.add_done_callback(self.background_tasks.discard)
        if self.page and self._page_identity(sender) != self._page_identity(self.page):
            tidx = self._find_tab_index(sender)
            if tidx >= 0 and getattr(sender, "url", None):
                self._send_nav_update(sender.url, tab_idx=tidx)
            return
        self._send_progress(75, "Erstelle Seite...")
        self._on_page_updated()
        if self.page and self.page.url:
            self._send_nav_update(self.page.url)

    def _on_main_frame_navigated(self, frame: Frame) -> None:
        if not self.running or frame is None:
            return
        # Ignore sub-frames (iframes)
        try:
            if getattr(frame, "parent_frame", None) is not None:
                return
        except Exception:
            pass

        tab_page: Optional[Page] = None
        try:
            fp = getattr(frame, "page", None)
            if fp is not None:
                tidx_fp = self._find_tab_index(fp)
                if tidx_fp >= 0:
                    tab_page = self.tabs[tidx_fp]
                elif self.page is not None and self._page_identity(fp) == self._page_identity(self.page):
                    tab_page = self.page
        except Exception:
            tab_page = None

        if tab_page is None:
            for p in list(self.tabs):
                try:
                    if p.main_frame == frame:
                        tab_page = p
                        break
                except Exception:
                    continue
        if tab_page is None and self.page is not None:
            try:
                if self.page.main_frame == frame:
                    tab_page = self.page
            except Exception:
                pass
        if tab_page is None:
            return
        try:
            if tab_page.main_frame != frame:
                return
        except Exception:
            pass

        url = (frame.url or "").strip()
        if not url or url.startswith("about:") or url.startswith("javascript:"):
            return

        self._record_tab_history(tab_page, url)

        is_active = (
            self.page is not None
            and self._page_identity(tab_page) == self._page_identity(self.page)
        )
        if not is_active:
            tidx = self._find_tab_index(tab_page)
            if tidx >= 0:
                self._send_nav_update(url, tab_idx=tidx)
            return

        now = time.monotonic()
        self._viewport_resync_count = 0
        self.force_full_frame = True
        self.active_until = now + 2.0
        self.force_frame_event.set()
        self._schedule_delayed_frames()
        self._send_nav_update(url)
        self._schedule_storage_save(delay=3.0)

        if self.dark_mode == 1 and self.page:
            t = asyncio.create_task(self._apply_dark_mode(self.page))
            self.background_tasks.add(t)
            t.add_done_callback(self.background_tasks.discard)

    def _on_popup_page(self, new_page: Page) -> None:
        """Adopts target='_blank' links and window.open() popups as real tabs while preserving window.opener."""
        if not self.running or getattr(self, "_creating_tab", False):
            return
        if not self.page:
            return
        pkey = self._page_identity(new_page)
        if pkey == self._page_identity(self.page) or self._find_tab_index(new_page) >= 0:
            return
        if pkey in self._adopting_popups:
            return
        self._adopting_popups.add(pkey)

        async def _adopt_popup():
            try:
                if not self.running or getattr(self, "_creating_tab", False):
                    return
                if not self.page or self._find_tab_index(new_page) >= 0:
                    return
                # Wait briefly for initial navigation URL if blank (keep new_page alive for window.opener / document.write popups)
                popup_url = (new_page.url or "").strip()
                if not popup_url or popup_url == "about:blank":
                    for _ in range(10):
                        await asyncio.sleep(0.05)
                        if not self.running or getattr(self, "_creating_tab", False):
                            return
                        if self._find_tab_index(new_page) >= 0:
                            return
                        popup_url = (new_page.url or "").strip()
                        if popup_url and popup_url != "about:blank":
                            break
                if not self.running or getattr(self, "_creating_tab", False):
                    return
                if self._find_tab_index(new_page) >= 0:
                    return
                if popup_url.startswith("chrome:") or popup_url.startswith("resource:"):
                    try:
                        await new_page.close()
                    except Exception:
                        pass
                    return

                # Fallback if max client tabs (VB_MAX_TABS=16) reached
                if len(self.tabs) >= VB_MAX_TABS:
                    try:
                        await new_page.close()
                    except Exception:
                        pass
                    if popup_url and not popup_url.startswith("about:") and self.page and popup_url != self.page.url:
                        logger.info("Max tabs reached (%d); opening popup in current tab: %s", VB_MAX_TABS, popup_url)
                        await self._handle_navigation(popup_url)
                    return

                old_page = self.page
                self.tabs.append(new_page)
                new_idx = len(self.tabs) - 1
                self._setup_page_listeners(new_page)
                tab_url = "" if (not popup_url or popup_url.startswith("about:")) else popup_url
                if tab_url:
                    self._record_tab_history(new_page, tab_url)
                title = ""
                try:
                    title = (await asyncio.wait_for(new_page.title(), timeout=0.3) or "").strip()
                except Exception:
                    title = ""
                logger.info("Adopted popup/new-tab [%d]: %s", new_idx, tab_url or "Popup")
                self._send_tab_sync(TAB_SYNC_ADD, new_idx, new_idx, make_active=True, url=tab_url, title=title)
                await self._activate_tab(new_idx, old_page=old_page)
            except Exception as exc:
                logger.debug("Popup adoption error: %s", exc)
            finally:
                self._adopting_popups.discard(pkey)

        t = asyncio.create_task(_adopt_popup())
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    async def run(self) -> None:
        peer = self.writer.get_extra_info("peername")
        logger.info("AmigaOS 4 client connected from %s", peer)

        try:
            if self.is_persistent_context:
                self.context = self.browser  # type: ignore
                logger.info("Using persistent %s profile context (saved cookies & website settings active)", self.engine.capitalize())
            else:
                self.context = await self.browser.new_context(
                    viewport={"width": self.width, "height": self.height},
                    accept_downloads=True,
                    locale=self.browser_locale,
                )
            # Pre-set Google & YouTube Cookie Consent (SOCS / CONSENT) so cookie walls never block browsing
            try:
                await self.context.add_cookies([
                    {"name": "SOCS", "value": "CAISHAgBEhJnd3NfMjAyMzA4MTUtMF9SQzIaAmRlIAEaBgiAo_CmBg", "domain": ".youtube.com", "path": "/"},
                    {"name": "SOCS", "value": "CAISHAgBEhJnd3NfMjAyMzA4MTUtMF9SQzIaAmRlIAEaBgiAo_CmBg", "domain": ".google.com", "path": "/"},
                    {"name": "SOCS", "value": "CAISHAgBEhJnd3NfMjAyMzA4MTUtMF9SQzIaAmRlIAEaBgiAo_CmBg", "domain": ".google.de", "path": "/"},
                    {"name": "CONSENT", "value": "YES+cb.20230531-04-p0.de+FX+999", "domain": ".youtube.com", "path": "/"},
                    {"name": "CONSENT", "value": "YES+cb.20230531-04-p0.de+FX+999", "domain": ".google.com", "path": "/"},
                    {"name": "CONSENT", "value": "YES+cb.20230531-04-p0.de+FX+999", "domain": ".google.de", "path": "/"},
                ])
            except Exception:
                pass

            # Pre-load Twitch auth / full session cookies if configured in user profile dir (never from repo CWD)
            try:
                cfg_dir = get_vortex_config_dir()
                cookie_candidates = list(dict.fromkeys([
                    os.path.join(cfg_dir, "twitch_cookies.json"),
                    os.path.expanduser("~/.config/vortexremotebrowser/twitch_cookies.json"),
                ]))
                try:
                    has_twitch_login = any(
                        c.get("name") == "auth-token" and "twitch.tv" in str(c.get("domain", ""))
                        and float(c.get("expires") or 0) > 0
                        for c in await self.context.cookies()
                    )
                except Exception:
                    has_twitch_login = False
                loaded_twitch = False
                for j_path in cookie_candidates:
                    if os.path.exists(j_path):
                        if self.is_persistent_context and not _exported_login_pending(j_path, has_twitch_login):
                            loaded_twitch = True
                            break
                        try:
                            with open(j_path, "r", encoding="utf-8") as f:
                                raw_cookies = json.load(f)
                            clean_list = []
                            for c in raw_cookies:
                                ck = {
                                    "name": c["name"],
                                    "value": c["value"],
                                    "domain": c["domain"],
                                    "path": c.get("path", "/"),
                                    "secure": c.get("secure", True),
                                    "httpOnly": c.get("httpOnly", False),
                                    "expires": _exported_cookie_expiry(c),
                                }
                                if "sameSite" in c and c["sameSite"] in ("Strict", "Lax", "None"):
                                    ck["sameSite"] = c["sameSite"]
                                clean_list.append(ck)
                            if clean_list:
                                await _cdp_set_cookies(self.context, clean_list)
                                _mark_login_imported(j_path)
                                logger.info("Pre-loaded %d Twitch session cookies from %s", len(clean_list), j_path)
                                loaded_twitch = True
                                break
                        except Exception as _je:
                            logger.debug("Twitch json cookie load error: %s", _je)

                if not loaded_twitch:
                    token_candidates = list(dict.fromkeys([
                        os.path.join(cfg_dir, "twitch_token.txt"),
                        os.path.expanduser("~/.config/vortexremotebrowser/twitch_token.txt"),
                    ]))
                    for t_path in token_candidates:
                        if os.path.exists(t_path):
                            if self.is_persistent_context and not _exported_login_pending(t_path, has_twitch_login):
                                break
                            with open(t_path, "r", encoding="utf-8") as f:
                                t_val = f.read().strip()
                                if t_val:
                                    await _cdp_set_cookies(self.context, [{
                                        "name": "auth-token",
                                        "value": t_val,
                                        "domain": ".twitch.tv",
                                        "path": "/",
                                        "expires": time.time() + 180 * 86400.0,
                                    }])
                                    _mark_login_imported(t_path)
                                    logger.info("Pre-loaded Twitch auth-token from %s", t_path)
                                    break
            except Exception as _te:
                logger.debug("Twitch cookie load error: %s", _te)

            # Pre-load Discord & extra site session cookies / Discord auth token from user profile dir
            try:
                cfg_dir = get_vortex_config_dir()
                for extra_json_name in ("discord_cookies.json", "extra_cookies.json"):
                    extra_candidates = list(dict.fromkeys([
                        os.path.join(cfg_dir, extra_json_name),
                        os.path.expanduser(f"~/.config/vortexremotebrowser/{extra_json_name}"),
                    ]))
                    for j_path in extra_candidates:
                        if os.path.exists(j_path):
                            if self.is_persistent_context and not _exported_login_pending(j_path, False):
                                break
                            try:
                                with open(j_path, "r", encoding="utf-8") as f:
                                    raw_cookies = json.load(f)
                                clean_list = []
                                for c in raw_cookies:
                                    ck = {
                                        "name": c["name"],
                                        "value": c["value"],
                                        "domain": c["domain"],
                                        "path": c.get("path", "/"),
                                        "secure": c.get("secure", True),
                                        "httpOnly": c.get("httpOnly", False),
                                        "expires": _exported_cookie_expiry(c),
                                    }
                                    if "sameSite" in c and c["sameSite"] in ("Strict", "Lax", "None"):
                                        ck["sameSite"] = c["sameSite"]
                                    clean_list.append(ck)
                                if clean_list:
                                    await _cdp_set_cookies(self.context, clean_list)
                                    _mark_login_imported(j_path)
                                    logger.info("Pre-loaded %d session cookies from %s", len(clean_list), j_path)
                                    break
                            except Exception as _dje:
                                logger.debug("Extra cookie load error (%s): %s", j_path, _dje)

                discord_tok_candidates = list(dict.fromkeys([
                    os.path.join(cfg_dir, "discord_token.txt"),
                    os.path.expanduser("~/.config/vortexremotebrowser/discord_token.txt"),
                ]))
                self._discord_preload_js = ""
                for dt_path in discord_tok_candidates:
                    if os.path.exists(dt_path):
                        if self.is_persistent_context and not _exported_login_pending(
                            dt_path, _storage_state_has_key(self.storage_state_file, "https://discord.com", "token")
                        ):
                            break
                        with open(dt_path, "r", encoding="utf-8") as f:
                            raw_dt = f.read().strip()
                        if raw_dt:
                            if ":" in raw_dt and raw_dt.split(":", 1)[0].isdigit():
                                d_uid, d_tok = raw_dt.split(":", 1)
                            else:
                                d_uid, d_tok = "", raw_dt
                            d_tok = d_tok.strip().strip('"')
                            # The token only gets into the profile when a Discord page opens, so a cookie
                            # there marks it as applied (Discord empties its localStorage on logout).
                            d_mark = f"__vortex_dc_import={_exported_login_version(dt_path)}"
                            if d_tok:
                                self._discord_preload_js = (
                                    "try {\n"
                                    "  const h = (location && location.hostname) ? location.hostname.toLowerCase() : '';\n"
                                    "  if (h === 'discord.com' || h.endsWith('.discord.com') || h === 'discordapp.com' || h.endsWith('.discordapp.com')) {\n"
                                    f"    const mark = {json.dumps(d_mark)};\n"
                                    "    if (document.cookie.split('; ').includes(mark)) throw 0;\n"
                                    "    const dom = h.endsWith('discordapp.com') ? 'discordapp.com' : 'discord.com';\n"
                                    "    document.cookie = mark + '; domain=' + dom + '; path=/; max-age=34560000; secure';\n"
                                    f"    const tok = {json.dumps(d_tok)};\n"
                                    f"    const uid = {json.dumps(d_uid)};\n"
                                    "    const applyLs = (ls) => {\n"
                                    "      if (!ls) return;\n"
                                    "      ls.setItem('token', JSON.stringify(tok));\n"
                                    "      if (uid) {\n"
                                    "        ls.setItem('user_id_cache', JSON.stringify(uid));\n"
                                    "        ls.setItem('tokens', JSON.stringify({ [uid]: tok }));\n"
                                    "      }\n"
                                    "    };\n"
                                    "    try { applyLs(window.localStorage); } catch (e) {}\n"
                                    "    try {\n"
                                    "      const ifr = document.createElement('iframe');\n"
                                    "      ifr.style.display = 'none';\n"
                                    "      (document.documentElement || document.head || document.body).appendChild(ifr);\n"
                                    "      applyLs(ifr.contentWindow.localStorage);\n"
                                    "      ifr.remove();\n"
                                    "    } catch (e) {}\n"
                                    "  }\n"
                                    "} catch (e) {}\n"
                                )
                                logger.info("Pre-loaded Discord session token init script from %s", dt_path)
                                break
            except Exception as _de:
                self._discord_preload_js = ""
                logger.debug("Discord session preload error: %s", _de)

            # Anti-Bot & Anti-Detection Stealth + YouTube/Twitch Dirty-Rect Turbo Script
            nav_langs_json = json.dumps(build_navigator_languages(self.browser_locale))
            # In stealth mode (Patchright/Camoufox) the browser itself hides automation traces;
            # our JS getter overrides would only add detectable non-native functions.
            legacy_stealth_js = "" if self.stealth_mode else (
"""                try {
                    delete Object.getPrototypeOf(navigator).webdriver;
                } catch (e) {
                    try {
                        Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
                    } catch (e2) {}
                }
                if (!window.chrome) {
                    window.chrome = {
                        runtime: {},
                        loadTimes: function() {},
                        csi: function() {},
                        app: { isInstalled: false }
                    };
                }
                if (!navigator.plugins || navigator.plugins.length === 0) {
                    const fakePlugins = [
                        { name: 'PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
                        { name: 'Chrome PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
                        { name: 'Chromium PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' }
                    ];
                    Object.defineProperty(navigator, 'plugins', { get: () => fakePlugins });
                }
                try {
                    const _defaultLangs = """ + nav_langs_json + """;
                    Object.defineProperty(navigator, 'languages', { get: () => window.__vortex_languages || _defaultLangs });
                    Object.defineProperty(navigator, 'language', { get: () => (window.__vortex_languages || _defaultLangs)[0] });
                } catch (e) {}
"""
            )
            # Cloudflare challenge pages (403/503 "Just a moment...") and the Turnstile iframe must see an
            # untouched browser; in stealth mode skip the whole helper script there.
            cf_guard_js = (
                """
                try {
                    const _nav = performance.getEntriesByType('navigation')[0];
                    const _st = _nav && _nav.responseStatus;
                    if (_st === 403 || _st === 503 || _st === 429) return;
                } catch (e) {}
                """ if self.stealth_mode else ""
            )
            self._init_turbo_js = """(() => {
                if (location.hostname === 'challenges.cloudflare.com') return;
                """ + cf_guard_js + """
                if (window.__vortexTurboInjected) return;
                try {
                    Object.defineProperty(window, '__vortexTurboInjected', { value: true, enumerable: false, configurable: false });
                } catch (e) {
                    window.__vortexTurboInjected = true;
                }
                """ + legacy_stealth_js + """
                window.__vortexApplySpoof = function(cfg) {
                    if (!cfg) return;
                    window.__vortex_spoof = cfg;
                    const navProto = Object.getPrototypeOf(navigator) || Navigator.prototype;
                    const defNav = (prop, getter) => {
                        try {
                            Object.defineProperty(navProto, prop, { get: getter, configurable: true });
                        } catch (e) {
                            try {
                                Object.defineProperty(navigator, prop, { get: getter, configurable: true });
                            } catch (e2) {}
                        }
                    };
                    if (cfg.userAgent) {
                        defNav('userAgent', () => (window.__vortex_spoof && window.__vortex_spoof.userAgent) || cfg.userAgent);
                        defNav('appVersion', () => {
                            const ua = (window.__vortex_spoof && window.__vortex_spoof.userAgent) || cfg.userAgent;
                            return ua.startsWith('Mozilla/') ? ua.slice(8) : ua;
                        });
                    }
                    if (cfg.platform) {
                        defNav('platform', () => (window.__vortex_spoof && window.__vortex_spoof.platform) || cfg.platform);
                    }
                    if (cfg.vendor) {
                        defNav('vendor', () => (window.__vortex_spoof && window.__vortex_spoof.vendor) || cfg.vendor);
                    }
                    if (cfg.oscpu) {
                        defNav('oscpu', () => (window.__vortex_spoof && window.__vortex_spoof.oscpu) || cfg.oscpu);
                    }
                    if (typeof cfg.maxTouchPoints === 'number') {
                        defNav('maxTouchPoints', () => {
                            const s = window.__vortex_spoof || cfg;
                            return typeof s.maxTouchPoints === 'number' ? s.maxTouchPoints : 0;
                        });
                    }
                    if (cfg.uaMetadata) {
                        const makeUAData = () => {
                            const s = window.__vortex_spoof || cfg;
                            const m = s.uaMetadata || cfg.uaMetadata;
                            return {
                                brands: m.brands || [],
                                mobile: !!m.mobile,
                                platform: m.platform || '',
                                getHighEntropyValues: function(hints) {
                                    const out = {
                                        brands: m.brands || [],
                                        mobile: !!m.mobile,
                                        platform: m.platform || ''
                                    };
                                    const list = Array.isArray(hints) ? hints : [];
                                    for (const h of list) {
                                        if (h === 'architecture') out.architecture = m.architecture || '';
                                        else if (h === 'bitness') out.bitness = m.bitness || '64';
                                        else if (h === 'model') out.model = m.model || '';
                                        else if (h === 'platformVersion') out.platformVersion = m.platformVersion || '';
                                        else if (h === 'uaFullVersion') out.uaFullVersion = m.fullVersion || '';
                                        else if (h === 'fullVersionList') out.fullVersionList = m.fullVersionList || m.brands || [];
                                        else if (h === 'wow64') out.wow64 = !!m.wow64;
                                        else if (h === 'formFactors') out.formFactors = m.mobile ? ['Mobile'] : ['Desktop'];
                                    }
                                    return Promise.resolve(out);
                                },
                                toJSON: function() {
                                    return {
                                        brands: m.brands || [],
                                        mobile: !!m.mobile,
                                        platform: m.platform || ''
                                    };
                                }
                            };
                        };
                        defNav('userAgentData', makeUAData);
                    }
                };
                if (!window.__vortex_spoof) {
                    window.__vortex_spoof = """ + json.dumps({
                        "id": self._current_spoof_spec()["id"],
                        "userAgent": self._current_spoof_spec()["user_agent"],
                        "platform": self._current_spoof_spec()["navigator_platform"],
                        "oscpu": self._current_spoof_spec()["oscpu"],
                        "vendor": self._current_spoof_spec()["vendor"],
                        "maxTouchPoints": int(self._current_spoof_spec()["max_touch_points"]),
                        "hasTouch": bool(self._current_spoof_spec()["has_touch"]),
                        "isMobile": bool(self._current_spoof_spec()["is_mobile"]),
                        "uaMetadata": self._current_spoof_spec()["ua_metadata"],
                    }) + """;
                }
                if (window.__vortex_spoof && window.__vortex_spoof.id !== 'default') {
                    window.__vortexApplySpoof(window.__vortex_spoof);
                }
                """ + getattr(self, "_discord_preload_js", "") + """

                // Disable File System Access save/directory pickers so web editors (e.g. WordCraft, Photopea)
                // fall back to standard <a download> blob downloads handled by the Amiga Download Manager.
                try {
                    if ('showSaveFilePicker' in window) {
                        try { delete window.showSaveFilePicker; } catch (e) {}
                        if ('showSaveFilePicker' in window) {
                            Object.defineProperty(window, 'showSaveFilePicker', { value: undefined, configurable: true, writable: true });
                        }
                    }
                    if ('showDirectoryPicker' in window) {
                        try { delete window.showDirectoryPicker; } catch (e) {}
                        if ('showDirectoryPicker' in window) {
                            Object.defineProperty(window, 'showDirectoryPicker', { value: undefined, configurable: true, writable: true });
                        }
                    }
                } catch (e) {}

                // Media & YouTube Performance Turbo (H.264 only, block 60fps & VP9/AV1, disable Ambient Mode)
                try {
                    const origCanPlayType = HTMLMediaElement.prototype.canPlayType;
                    HTMLMediaElement.prototype.canPlayType = function(type) {
                        if (!type) return '';
                        const lower = String(type).toLowerCase();
                        if (lower.includes('vp9') || lower.includes('vp09') || lower.includes('av01') || lower.includes('av1') || lower.includes('webm')) {
                            return '';
                        }
                        return origCanPlayType.call(this, type);
                    };

                    if (window.MediaSource && window.MediaSource.isTypeSupported) {
                        const origIsTypeSupported = window.MediaSource.isTypeSupported.bind(window.MediaSource);
                        window.MediaSource.isTypeSupported = function(type) {
                            if (!type) return false;
                            const lower = String(type).toLowerCase();
                            if (lower.includes('vp9') || lower.includes('vp09') || lower.includes('vp8') ||
                                lower.includes('av01') || lower.includes('av1') || lower.includes('webm') ||
                                lower.includes('framerate=60') || lower.includes('fps=60') || lower.includes('framerate=50')) {
                                return false;
                            }
                            return origIsTypeSupported(type);
                        };
                    }

                    const injectYtStyle = () => {
                        if (document.getElementById('__vortex_yt_style')) return;
                        const ytStyle = document.createElement('style');
                        ytStyle.id = '__vortex_yt_style';
                        ytStyle.textContent = `
                            #cinematics, #cinematics-container, #background.ytd-cinematics, ytd-cinematics,
                            canvas.ytd-cinematics, .ytp-ambient-lighting, #movie_player .html5-ambient-video,
                            ytd-video-preview, #preview, .ytd-video-preview,
                            tp-yt-paper-spinner-lite, .ytp-spinner {
                                display: none !important;
                                visibility: hidden !important;
                                opacity: 0 !important;
                                pointer-events: none !important;
                            }
                        `;
                        (document.head || document.documentElement).appendChild(ytStyle);
                    };
                    if (document.head || document.documentElement) {
                        injectYtStyle();
                    }
                    document.addEventListener('DOMContentLoaded', injectYtStyle);

                    try {
                        window.localStorage.setItem('yt-player-quality', JSON.stringify({
                            data: '{"quality":720,"previousQuality":720}',
                            creation: Date.now()
                        }));
                        window.localStorage.setItem('yt-player-ambient-mode-enabled', JSON.stringify({
                            data: 'false',
                            creation: Date.now()
                        }));
                    } catch(e) {}

                    if (window === window.top && /(?:^|\\.)youtube\\.com$/i.test(location.hostname)) {
                        setInterval(() => {
                            if (document.hidden) return;
                            injectYtStyle();
                            const flexy = document.querySelector('ytd-watch-flexy[cinematics-enabled]');
                            if (flexy) flexy.removeAttribute('cinematics-enabled');
                            const cin = document.getElementById('cinematics');
                            if (cin && cin.innerHTML) cin.innerHTML = '';
                            const player = document.getElementById('movie_player');
                            if (player && typeof player.setPlaybackQualityRange === 'function') {
                                try {
                                    player.setPlaybackQualityRange('hd720', 'hd720');
                                } catch(e) {}
                            }
                        }, 1500);
                    }
                } catch(e) {}

                // Twitch Performance Turbo (Pre-set 720p30 / freeze animated emotes / hide bloat)
                try {
                    try {
                        window.localStorage.setItem('video-quality', JSON.stringify({ default: '720p30' }));
                        window.localStorage.setItem('twilight.player.quality', '"720p30"');
                        window.localStorage.setItem('lowLatencyMode', 'false');
                        if (location.hostname.includes('twitch.tv')) {
                            try {
                                const m = document.cookie.match(/(?:^|;\\s*)auth-token=([^;]+)/);
                                if (m && !window.localStorage.getItem('auth-token')) {
                                    window.localStorage.setItem('auth-token', decodeURIComponent(m[1]));
                                }
                            } catch(e) {}
                        }
                    } catch(e) {}

                    const injectTwStyle = () => {
                        if (document.getElementById('__vortex_tw_style')) return;
                        const twStyle = document.createElement('style');
                        twStyle.id = '__vortex_tw_style';
                        twStyle.textContent = `
                            .chat-image, .chat-line__message--emote {
                                animation-play-state: paused !important;
                            }
                            .community-points-summary,
                            .channel-points-reward-line,
                            .bits-card,
                            .tw-carousel,
                            .carousel-player,
                            .front-page-carousel,
                            [data-a-target="player-overlay-mature-accept"],
                            [data-a-target="user-channel-status-notice"] {
                                display: none !important;
                                visibility: hidden !important;
                            }
                        `;
                        (document.head || document.documentElement).appendChild(twStyle);
                    };
                    if (document.head || document.documentElement) {
                        injectTwStyle();
                    }
                    document.addEventListener('DOMContentLoaded', injectTwStyle);
                } catch(e) {}

                // Twitch chat overlay in player fullscreen: Twitch hides its chat there, so lay the
                // channel's popout chat semi-transparently over the lower right third of the fullscreen player.
                // It opens when the mouse goes into the lower right corner and closes when the mouse leaves
                // it. Key C (outside text fields) keeps it open / back to automatic; the choice is remembered.
                try {
                    const isEditable = (el) => !!el && (el.isContentEditable ||
                        /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName || ''));
                    const isToggleKey = (ev) => (ev.key === 'c' || ev.key === 'C') &&
                        !ev.ctrlKey && !ev.metaKey && !ev.altKey && !isEditable(ev.target) &&
                        !isEditable(document.activeElement);
                    // Inside the overlay chat itself: pass C to the page that holds the overlay
                    if (location.hostname.endsWith('twitch.tv') && window.top !== window &&
                        location.pathname.indexOf('/popout/') === 0) {
                        document.addEventListener('keydown', (ev) => {
                            if (!isToggleKey(ev)) return;
                            try {
                                if (window.parent && window.parent.__vortexToggleTwChat) {
                                    ev.preventDefault(); ev.stopPropagation();
                                    window.parent.__vortexToggleTwChat();
                                }
                            } catch(e) {}
                        }, true);
                    }
                    if (location.hostname.endsWith('twitch.tv') && window.top === window &&
                        location.pathname.indexOf('/popout/') !== 0) {
                        const OVL_ID = '__vortex_tw_chat_ovl';
                        const SKIP = ['directory', 'videos', 'settings', 'search', 'downloads', 'subscriptions',
                                      'inventory', 'wallet', 'drops', 'u', 'p', 'turbo', 'prime', 'store', 'jobs',
                                      'friends', 'following', 'moderator', 'login', 'signup'];
                        const channelName = () => {
                            const parts = location.pathname.split('/').filter(Boolean);
                            if (!parts.length || SKIP.indexOf(parts[0].toLowerCase()) >= 0) return null;
                            return parts[0];
                        };
                        const KEY_PIN = '__vortex_tw_chat_pinned';
                        const chatPinned = () => { try { return localStorage.getItem(KEY_PIN) === '1'; } catch(e) { return false; } };
                        const CORNER = 120;      // px from the lower right corner that open the chat
                        const CONTROLS = 64;     // px left free below the chat for the player buttons
                        const CLOSE_MS = 500;
                        let chatOpen = false, closeTimer = 0;
                        const updateChatOverlay = () => {
                            const fs = document.fullscreenElement || document.webkitFullscreenElement;
                            let ovl = document.getElementById(OVL_ID);
                            const ch = channelName();
                            if (!fs || !ch) { chatOpen = false; if (ovl) ovl.remove(); return; }
                            if (ovl && (ovl.parentElement !== fs || ovl.__vortexCh !== ch)) { ovl.remove(); ovl = null; }
                            const show = chatOpen || chatPinned();
                            if (!ovl && show) {
                                ovl = document.createElement('iframe');
                                ovl.id = OVL_ID;
                                ovl.__vortexCh = ch;
                                ovl.src = 'https://www.twitch.tv/popout/' + encodeURIComponent(ch) + '/chat?popout=&darkpopout';
                                ovl.setAttribute('style',
                                    'position:absolute;bottom:' + CONTROLS + 'px;right:0;width:340px;height:33%;border:0;' +
                                    'z-index:2147483647;opacity:0.65;background:transparent;color-scheme:dark;');
                                // Back on the chat within CLOSE_MS: the iframe swallows the moves, but not this
                                ovl.addEventListener('mouseenter', () => setChatOpen(true));
                                fs.appendChild(ovl);
                            }
                            // Closed: only hidden, so it is up to date at once when opened again
                            if (ovl) ovl.style.visibility = show ? 'visible' : 'hidden';
                        };
                        const setChatOpen = (open) => {
                            if (open) {
                                clearTimeout(closeTimer); closeTimer = 0;
                                if (!chatOpen) { chatOpen = true; updateChatOverlay(); }
                            } else if (chatOpen && !closeTimer) {
                                closeTimer = setTimeout(() => { closeTimer = 0; chatOpen = false; updateChatOverlay(); }, CLOSE_MS);
                            }
                        };
                        // While the mouse is over the chat (an iframe) this page gets no mouse moves: it stays open
                        window.addEventListener('mousemove', (ev) => {
                            if (!document.fullscreenElement && !document.webkitFullscreenElement) return;
                            const ovl = chatOpen && document.getElementById(OVL_ID);
                            if (ovl) {
                                const r = ovl.getBoundingClientRect();
                                setChatOpen(ev.clientX >= r.left && ev.clientY >= r.top);
                            } else {
                                setChatOpen(ev.clientX >= innerWidth - CORNER && ev.clientY >= innerHeight - CORNER);
                            }
                        }, true);
                        document.addEventListener('fullscreenchange', updateChatOverlay, true);
                        document.addEventListener('webkitfullscreenchange', updateChatOverlay, true);
                        window.__vortexToggleTwChat = () => {
                            const pin = !chatPinned();
                            try { localStorage.setItem(KEY_PIN, pin ? '1' : '0'); } catch(e) {}
                            if (!pin) { clearTimeout(closeTimer); closeTimer = 0; chatOpen = false; }
                            updateChatOverlay();
                        };
                        document.addEventListener('keydown', (ev) => {
                            const fs = document.fullscreenElement || document.webkitFullscreenElement;
                            if (!fs || !isToggleKey(ev)) return;
                            ev.preventDefault(); ev.stopPropagation();
                            window.__vortexToggleTwChat();
                        }, true);
                    }
                } catch(e) {}

                // Forum/phpBB File Attachment Helper:
                // Auto-scroll "Dateien hinzufügen" button into center view when "Dateianhänge" tab is clicked,
                // style button prominently, and ensure click always triggers file chooser.
                // Universal Forum File Attachment Helper (phpBB Plupload, XenForo, standard inputs)
                try {
                    const upStyle = document.createElement('style');
                    upStyle.id = '__vb_upload_style';
                    upStyle.textContent = `
                        #add_files, .attach-panel-multi input[type=button], .js-attachmentUpload {
                            cursor: pointer !important;
                            pointer-events: auto !important;
                        }
                    `;
                    const injectUpStyle = () => {
                        if (document.head || document.documentElement) {
                            (document.head || document.documentElement).appendChild(upStyle);
                        }
                    };
                    injectUpStyle();
                    document.addEventListener('DOMContentLoaded', injectUpStyle);

                    const syncMoxieShim = () => {
                        const btn = document.getElementById('add_files') || document.querySelector('.attach-panel-multi input[type=button]');
                        const shim = document.querySelector('.moxie-shim, .moxie-shim-html5');
                        if (btn && shim) {
                            shim.style.top = btn.offsetTop + 'px';
                            shim.style.left = btn.offsetLeft + 'px';
                            shim.style.width = btn.offsetWidth + 'px';
                            shim.style.height = btn.offsetHeight + 'px';
                            shim.style.zIndex = '999999';
                        }
                    };

                    // Prevent HTML5 drag-and-drop from hijacking text selections over links/images
                    window.addEventListener('dragstart', (e) => {
                        e.preventDefault();
                    }, true);

                    // Ensure text selection is visibly highlighted in headless Chromium
                    try {
                        const selStyle = document.createElement('style');
                        selStyle.id = '__vortex_selection_style';
                        selStyle.textContent = '*::selection, ::selection, *::-moz-selection, ::-moz-selection { background-color: #3390ff !important; color: #ffffff !important; -webkit-text-fill-color: #ffffff !important; }';
                        (document.head || document.documentElement).appendChild(selStyle);
                    } catch(e) {}

                    // Direct DOM-level selection controller using caretRangeFromPoint for 100% reliable freeform drag selection
                    window.__vortex_selection = {
                        startX: -1,
                        startY: -1,
                        isDragging: false,

                        start: function(x, y) {
                            this.startX = x;
                            this.startY = y;
                            this.isDragging = false;
                        },

                        update: function(x, y) {
                            if (this.startX < 0 || this.startY < 0) return;
                            let dist = Math.hypot(x - this.startX, y - this.startY);
                            if (dist < 4) return;
                            this.isDragging = true;

                            let el = document.elementFromPoint(this.startX, this.startY);
                            if (el) {
                                try {
                                    const cs = window.getComputedStyle(el);
                                    if (cs && (cs.userSelect === 'none' || cs.webkitUserSelect === 'none')) return;
                                } catch (e) {}
                                if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable || el.tagName === 'IFRAME' || el.shadowRoot || (el.closest && el.closest('[data-vortex-select-popup], [draggable="true"], [draggable], [data-draggable], tr, [role="row"], [role="gridcell"], [role="listitem"], [role="option"], [role="treeitem"], .draggable, .ui-draggable, button, a'))) return;
                            }

                            let r1 = document.caretRangeFromPoint ? document.caretRangeFromPoint(this.startX, this.startY) : null;
                            let r2 = document.caretRangeFromPoint ? document.caretRangeFromPoint(x, y) : null;
                            if (!r1 || !r2) return;

                            let range = document.createRange();
                            let comp = r1.startContainer.compareDocumentPosition(r2.startContainer);
                            if (comp === 0) {
                                if (r1.startOffset <= r2.startOffset) {
                                    range.setStart(r1.startContainer, r1.startOffset);
                                    range.setEnd(r2.startContainer, r2.startOffset);
                                } else {
                                    range.setStart(r2.startContainer, r2.startOffset);
                                    range.setEnd(r1.startContainer, r1.startOffset);
                                }
                            } else if (comp & Node.DOCUMENT_POSITION_FOLLOWING) {
                                range.setStart(r1.startContainer, r1.startOffset);
                                range.setEnd(r2.startContainer, r2.startOffset);
                            } else {
                                range.setStart(r2.startContainer, r2.startOffset);
                                range.setEnd(r1.startContainer, r1.startOffset);
                            }

                            let s = window.getSelection();
                            if (s) {
                                s.removeAllRanges();
                                s.addRange(range);
                            }
                        },

                        finish: function(x, y) {
                            let dragged = this.isDragging;
                            this.startX = -1;
                            this.startY = -1;
                            this.isDragging = false;
                            let doc = document, win = window, el = document.activeElement;
                            for (let i = 0; i < 8 && el; i++) {
                                if (el.tagName === 'IFRAME') {
                                    try {
                                        const cd = el.contentDocument || (el.contentWindow && el.contentWindow.document);
                                        if (!cd) break;
                                        doc = cd;
                                        win = el.contentWindow || doc.defaultView || win;
                                        el = doc.activeElement;
                                        continue;
                                    } catch (e) { break; }
                                }
                                if (el.shadowRoot && el.shadowRoot.activeElement) {
                                    el = el.shadowRoot.activeElement;
                                    continue;
                                }
                                break;
                            }
                            let s = (win && win.getSelection) ? win.getSelection().toString() : (doc.getSelection ? doc.getSelection().toString() : '');
                            if (s && s.length > 0) return { dragged: dragged, text: s };

                            if (el && (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT')) {
                                try {
                                    let sub = el.value.substring(el.selectionStart, el.selectionEnd);
                                    if (sub && sub.length > 0) return { dragged: dragged, text: sub };
                                } catch (e) {}
                            }
                            return { dragged: dragged, text: '' };
                        }
                    };

                    document.addEventListener('click', (e) => {
                        const tab = e.target && e.target.closest ? e.target.closest('#attach-panel-tab, [data-subpanel="attach-panel"], a[href*="attach"]') : null;
                        if (tab) {
                            setTimeout(() => {
                                const btn = document.getElementById('add_files') || document.querySelector('#attach-panel input[type=button]');
                                if (btn) {
                                    btn.scrollIntoView({ behavior: 'auto', block: 'center' });
                                    if (window.phpbb && window.phpbb.plupload && window.phpbb.plupload.uploader) {
                                        try { window.phpbb.plupload.uploader.refresh(); } catch(err) {}
                                    }
                                    syncMoxieShim();
                                }
                            }, 80);
                        }
                    }, true);
                } catch(e) {}

                // --- Automatic Login & Password Submission Interceptor ---
                function _vortexExtractCredentials(formOrElem) {
                    try {
                        if (!window.__vortex_save_password) return;
                        const root = formOrElem ? (formOrElem.closest ? (formOrElem.closest('form') || formOrElem) : formOrElem) : document;
                        let pwInputs = Array.from(root.querySelectorAll ? root.querySelectorAll('input[type="password"]') : []);
                        if (pwInputs.length === 0 && formOrElem && formOrElem.form) {
                            pwInputs = Array.from(formOrElem.form.querySelectorAll('input[type="password"]'));
                        }
                        if (pwInputs.length === 0) {
                            pwInputs = Array.from(document.querySelectorAll('input[type="password"]'));
                        }
                        let pwInput = pwInputs.find(p => p.value && p.value.length > 0);
                        if (!pwInput) return;
                        const pass = pwInput.value;
                        if (!pass) return;

                        let form = pwInput.closest('form') || root;
                        let userInputs = Array.from(form.querySelectorAll(
                            'input[autocomplete="username"], input[autocomplete="email"], input[type="email"], ' +
                            'input[name*="user" i], input[name*="login" i], input[name*="email" i], input[name*="account" i], ' +
                            'input[id*="user" i], input[id*="login" i], input[id*="email" i], input[id*="account" i], ' +
                            'input[type="text"]'
                        ));
                        let userVal = '';
                        for (const u of userInputs) {
                            if (u !== pwInput && u.value && u.value.trim().length > 0) {
                                userVal = u.value.trim();
                                break;
                            }
                        }
                        if (!userVal) {
                            const allText = Array.from(document.querySelectorAll('input[type="text"], input[type="email"], input:not([type])'));
                            for (const u of allText) {
                                if (u !== pwInput && u.value && u.value.trim().length > 0) {
                                    userVal = u.value.trim();
                                    break;
                                }
                            }
                        }
                        if (!userVal) return;

                        let domain = window.location.hostname || '';
                        if (!domain && window.location.href) {
                            try { domain = new URL(window.location.href).hostname; } catch(e) {}
                        }
                        if (domain) {
                            window.__vortex_save_password(domain, userVal, pass);
                        }
                    } catch(err) {}
                }

                document.addEventListener('submit', function(e) {
                    _vortexExtractCredentials(e.target);
                }, true);

                document.addEventListener('click', function(e) {
                    const btn = e.target && e.target.closest ? e.target.closest('button, input[type="submit"], input[type="button"], a[role="button"]') : null;
                    if (btn) {
                        _vortexExtractCredentials(btn);
                    }
                }, true);

                document.addEventListener('keydown', function(e) {
                    if (e.key === 'Enter') {
                        _vortexExtractCredentials(e.target);
                    }
                }, true);

                // --- Lightweight WeakRef Media & AudioContext Registry for Background Tab Pause ---
                if (!window.__vortexMediaReg) {
                    window.__vortexMediaReg = true;
                    const _vbMediaRefs = new Set();
                    const _vbAudioCtxRefs = new Set();
                    const _vbPruneRefs = (s, maxLen) => {
                        if (s.size <= maxLen) return;
                        for (const r of s) {
                            if (!r.deref()) s.delete(r);
                        }
                    };
                    const _vbTrackMedia = (el) => {
                        if (!el || typeof WeakRef === 'undefined') return;
                        try {
                            for (const r of _vbMediaRefs) {
                                if (r.deref() === el) return;
                            }
                            _vbMediaRefs.add(new WeakRef(el));
                            _vbPruneRefs(_vbMediaRefs, 64);
                        } catch (e) {}
                    };
                    const _vbTrackCtx = (ctx) => {
                        if (!ctx || typeof WeakRef === 'undefined') return;
                        try {
                            for (const r of _vbAudioCtxRefs) {
                                if (r.deref() === ctx) return;
                            }
                            _vbAudioCtxRefs.add(new WeakRef(ctx));
                            _vbPruneRefs(_vbAudioCtxRefs, 32);
                        } catch (e) {}
                    };
                    try {
                        if (window.HTMLMediaElement && HTMLMediaElement.prototype.play) {
                            const origPlay = HTMLMediaElement.prototype.play;
                            HTMLMediaElement.prototype.play = function() {
                                _vbTrackMedia(this);
                                return origPlay.apply(this, arguments);
                            };
                        }
                    } catch (e) {}
                    const _vbWrapAudioCtx = (propName) => {
                        try {
                            const OrigCtx = window[propName];
                            if (!OrigCtx || OrigCtx.__vbWrapped) return;
                            const WrappedCtx = function(...args) {
                                const inst = new OrigCtx(...args);
                                _vbTrackCtx(inst);
                                return inst;
                            };
                            WrappedCtx.prototype = OrigCtx.prototype;
                            Object.setPrototypeOf(WrappedCtx, OrigCtx);
                            WrappedCtx.__vbWrapped = true;
                            window[propName] = WrappedCtx;
                        } catch (e) {}
                    };
                    _vbWrapAudioCtx('AudioContext');
                    _vbWrapAudioCtx('webkitAudioContext');
                    const _vbResumeSuspendedCtx = () => {
                        for (const r of _vbAudioCtxRefs) {
                            const c = r.deref();
                            if (!c) { _vbAudioCtxRefs.delete(r); continue; }
                            try {
                                if (c.__vbSuspendedByTabSwitch && c.state === 'suspended' && typeof c.resume === 'function') {
                                    c.__vbSuspendedByTabSwitch = false;
                                    Promise.resolve(c.resume()).catch(() => {});
                                }
                            } catch (e) {}
                        }
                    };
                    window.addEventListener('pointerdown', _vbResumeSuspendedCtx, true);
                    window.addEventListener('keydown', _vbResumeSuspendedCtx, true);
                    window.__vortexPauseMedia = () => {
                        const pauseRoot = (root) => {
                            if (!root || !root.querySelectorAll) return;
                            try {
                                root.querySelectorAll('video, audio').forEach(m => {
                                    try { if (!m.paused) m.pause(); } catch (e) {}
                                });
                            } catch (e) {}
                            try {
                                root.querySelectorAll('*').forEach(el => {
                                    if (el.shadowRoot) pauseRoot(el.shadowRoot);
                                });
                            } catch (e) {}
                        };
                        pauseRoot(document);
                        for (const r of _vbMediaRefs) {
                            const m = r.deref();
                            if (!m) { _vbMediaRefs.delete(r); continue; }
                            try { if (!m.paused && typeof m.pause === 'function') m.pause(); } catch (e) {}
                        }
                        for (const r of _vbAudioCtxRefs) {
                            const c = r.deref();
                            if (!c) { _vbAudioCtxRefs.delete(r); continue; }
                            try {
                                if (c.state === 'running' && typeof c.suspend === 'function') {
                                    c.__vbSuspendedByTabSwitch = true;
                                    Promise.resolve(c.suspend()).catch(() => {});
                                }
                            } catch (e) {}
                        }
                    };
                }

                // In-DOM <select> dropdown overlay for headless Chromium screencast
                // (Chromium's native OS <select> popup renders outside the compositor surface and is invisible in CDP screencast)
                if (!window.__vortexSelectOverlayInstalled) {
                    window.__vortexSelectOverlayInstalled = true;
                    let _activeSelect = null;
                    let _popupEl = null;
                    let _optRows = [];
                    let _hiIdx = -1;
                    let _typeBuf = '';
                    let _typeTimer = 0;

                    const _isDarkColor = (rgbStr) => {
                        const m = String(rgbStr || '').match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?/);
                        if (!m) return false;
                        if (m[4] !== undefined && parseFloat(m[4]) < 0.25) return false;
                        const lum = 0.299 * (+m[1]) + 0.587 * (+m[2]) + 0.114 * (+m[3]);
                        return lum < 128;
                    };

                    const _closeSelectPopup = () => {
                        if (_popupEl && _popupEl.parentNode) {
                            _popupEl.parentNode.removeChild(_popupEl);
                        }
                        _popupEl = null;
                        _activeSelect = null;
                        _optRows = [];
                        _hiIdx = -1;
                        _typeBuf = '';
                        if (_typeTimer) { clearTimeout(_typeTimer); _typeTimer = 0; }
                    };

                    const _setHighlight = (idx, scrollIntoView) => {
                        if (!_optRows.length) return;
                        if (idx < 0) idx = 0;
                        if (idx >= _optRows.length) idx = _optRows.length - 1;
                        if (_hiIdx >= 0 && _hiIdx < _optRows.length) {
                            const prev = _optRows[_hiIdx];
                            prev.el.style.background = prev.selected ? prev.selBg : 'transparent';
                            prev.el.style.color = prev.selected ? prev.selFg : prev.fg;
                        }
                        _hiIdx = idx;
                        const cur = _optRows[_hiIdx];
                        if (cur) {
                            cur.el.style.background = cur.hiBg;
                            cur.el.style.color = cur.hiFg;
                            if (scrollIntoView) {
                                try { cur.el.scrollIntoView({ block: 'nearest' }); } catch (e) {}
                            }
                        }
                    };

                    const _commitOption = (sel, opt) => {
                        if (!sel || !opt || opt.disabled) return;
                        const prevIdx = sel.selectedIndex;
                        try {
                            const desc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
                            if (desc && desc.set) {
                                desc.set.call(sel, opt.value);
                            } else {
                                sel.value = opt.value;
                            }
                        } catch (e) {
                            try { sel.value = opt.value; } catch (e2) {}
                        }
                        try { sel.selectedIndex = opt.index; } catch (e) {}
                        if (sel.selectedIndex !== prevIdx) {
                            try { sel.dispatchEvent(new Event('input', { bubbles: true, composed: true })); } catch (e) {}
                            try { sel.dispatchEvent(new Event('change', { bubbles: true, composed: true })); } catch (e) {}
                        }
                        _closeSelectPopup();
                    };

                    const _openSelectPopup = (sel) => {
                        if (_activeSelect === sel && _popupEl) {
                            _closeSelectPopup();
                            return;
                        }
                        _closeSelectPopup();
                        if (!sel || sel.disabled || sel.multiple || (sel.size && sel.size > 1)) return;

                        const rect = sel.getBoundingClientRect();
                        if (rect.width <= 0 && rect.height <= 0) return;

                        const cs = window.getComputedStyle ? window.getComputedStyle(sel) : null;
                        const bodyCs = (document.body && window.getComputedStyle) ? window.getComputedStyle(document.body) : null;
                        const dark = _isDarkColor(cs && cs.backgroundColor) || _isDarkColor(bodyCs && bodyCs.backgroundColor);

                        const bg = dark ? '#22262e' : '#ffffff';
                        const fg = dark ? '#f1f5f9' : '#111827';
                        const borderCol = dark ? '#4b5563' : '#9ca3af';
                        const grpFg = dark ? '#9ca3af' : '#6b7280';
                        const hiBg = '#2563eb';
                        const hiFg = '#ffffff';
                        const selBg = dark ? '#1e3a5f' : '#dbeafe';
                        const selFg = dark ? '#ffffff' : '#1e3a8a';

                        const popup = document.createElement('div');
                        popup.setAttribute('data-vortex-select-popup', '1');
                        const vw = window.innerWidth || document.documentElement.clientWidth || 1024;
                        const vh = window.innerHeight || document.documentElement.clientHeight || 768;
                        const spaceBelow = vh - rect.bottom - 8;
                        const spaceAbove = rect.top - 8;
                        const openAbove = spaceBelow < 180 && spaceAbove > spaceBelow;
                        const maxH = Math.max(120, Math.min(320, Math.floor((openAbove ? spaceAbove : spaceBelow))));
                        const minW = Math.max(110, Math.min(vw - 16, Math.round(rect.width)));
                        const maxW = Math.max(minW, Math.min(vw - 16, 420));

                        popup.style.cssText =
                            'position:fixed !important;' +
                            'z-index:2147483647 !important;' +
                            'box-sizing:border-box !important;' +
                            'min-width:' + minW + 'px !important;' +
                            'max-width:' + maxW + 'px !important;' +
                            'max-height:' + maxH + 'px !important;' +
                            'overflow-y:auto !important;' +
                            'overflow-x:hidden !important;' +
                            'background:' + bg + ' !important;' +
                            'color:' + fg + ' !important;' +
                            'border:1px solid ' + borderCol + ' !important;' +
                            'border-radius:6px !important;' +
                            'box-shadow:0 8px 24px rgba(0,0,0,0.35) !important;' +
                            'padding:4px 0 !important;' +
                            'margin:0 !important;' +
                            'font-family:' + ((cs && cs.fontFamily) || 'system-ui, sans-serif') + ' !important;' +
                            'font-size:' + ((cs && cs.fontSize) || '14px') + ' !important;' +
                            'line-height:1.35 !important;' +
                            'text-align:left !important;' +
                            'user-select:none !important;' +
                            'pointer-events:auto !important;';

                        _optRows = [];
                        let selectedRowIdx = -1;

                        const appendOption = (opt, indented) => {
                            if (opt.hidden) return;
                            const row = document.createElement('div');
                            const isSel = (opt.index === sel.selectedIndex);
                            const isDis = Boolean(opt.disabled || (opt.parentElement && opt.parentElement.tagName === 'OPTGROUP' && opt.parentElement.disabled));
                            row.textContent = opt.label || opt.textContent || opt.value || '';
                            row.style.cssText =
                                'padding:5px ' + (indented ? '20px' : '12px') + ' !important;' +
                                'cursor:' + (isDis ? 'default' : 'pointer') + ' !important;' +
                                'white-space:nowrap !important;' +
                                'overflow:hidden !important;' +
                                'text-overflow:ellipsis !important;' +
                                'background:' + (isSel ? selBg : 'transparent') + ' !important;' +
                                'color:' + (isDis ? grpFg : (isSel ? selFg : fg)) + ' !important;' +
                                'font-weight:' + (isSel ? '600' : '400') + ' !important;' +
                                'opacity:' + (isDis ? '0.55' : '1') + ' !important;';
                            if (!isDis) {
                                const rIdx = _optRows.length;
                                _optRows.push({ el: row, opt: opt, selected: isSel, fg: fg, selBg: selBg, selFg: selFg, hiBg: hiBg, hiFg: hiFg });
                                if (isSel) selectedRowIdx = rIdx;
                                row.addEventListener('mouseenter', () => _setHighlight(rIdx, false));
                                row.addEventListener('mousedown', (ev) => {
                                    ev.preventDefault();
                                    ev.stopPropagation();
                                });
                                row.addEventListener('click', (ev) => {
                                    ev.preventDefault();
                                    ev.stopPropagation();
                                    _commitOption(sel, opt);
                                });
                            }
                            popup.appendChild(row);
                        };

                        for (const child of Array.from(sel.children)) {
                            if (child.tagName === 'OPTGROUP') {
                                if (child.hidden) continue;
                                const hdr = document.createElement('div');
                                hdr.textContent = child.label || '';
                                hdr.style.cssText =
                                    'padding:5px 10px 3px 10px !important;' +
                                    'font-size:12px !important;' +
                                    'font-weight:700 !important;' +
                                    'color:' + grpFg + ' !important;' +
                                    'pointer-events:none !important;';
                                popup.appendChild(hdr);
                                for (const opt of Array.from(child.children)) {
                                    if (opt.tagName === 'OPTION') appendOption(opt, true);
                                }
                            } else if (child.tagName === 'OPTION') {
                                appendOption(child, false);
                            }
                        }

                        if (!_optRows.length) return;

                        (document.body || document.documentElement).appendChild(popup);
                        const popRect = popup.getBoundingClientRect();
                        let left = Math.round(rect.left);
                        if (left + popRect.width > vw - 8) left = Math.max(8, Math.round(vw - popRect.width - 8));
                        if (left < 8) left = 8;
                        let top = openAbove ? Math.max(8, Math.round(rect.top - popRect.height - 2)) : Math.round(rect.bottom + 2);
                        if (top + popRect.height > vh - 8) top = Math.max(8, Math.round(vh - popRect.height - 8));

                        popup.style.left = left + 'px';
                        popup.style.top = top + 'px';

                        _activeSelect = sel;
                        _popupEl = popup;
                        if (selectedRowIdx >= 0) {
                            _setHighlight(selectedRowIdx, true);
                        } else {
                            _setHighlight(0, false);
                        }
                    };

                    const _findSelectTarget = (ev) => {
                        const path = (typeof ev.composedPath === 'function') ? ev.composedPath() : [ev.target];
                        for (const node of path) {
                            if (node && node.tagName === 'SELECT') return node;
                        }
                        return null;
                    };

                    document.addEventListener('mousedown', (ev) => {
                        if (ev.button !== 0) return;
                        if (_popupEl && _popupEl.contains(ev.target)) return;
                        const sel = _findSelectTarget(ev);
                        if (sel && !sel.disabled && !sel.multiple && (!sel.size || sel.size <= 1)) {
                            ev.preventDefault();
                            try { sel.focus(); } catch (e) {}
                            _openSelectPopup(sel);
                        } else if (_popupEl) {
                            _closeSelectPopup();
                        }
                    }, true);

                    document.addEventListener('keydown', (ev) => {
                        if (!_popupEl || !_activeSelect) return;
                        if (ev.key === 'Escape') {
                            ev.preventDefault();
                            ev.stopPropagation();
                            _closeSelectPopup();
                        } else if (ev.key === 'ArrowDown') {
                            ev.preventDefault();
                            ev.stopPropagation();
                            _setHighlight(_hiIdx + 1, true);
                        } else if (ev.key === 'ArrowUp') {
                            ev.preventDefault();
                            ev.stopPropagation();
                            _setHighlight(_hiIdx - 1, true);
                        } else if (ev.key === 'Enter' || ev.key === ' ') {
                            ev.preventDefault();
                            ev.stopPropagation();
                            if (_hiIdx >= 0 && _hiIdx < _optRows.length) {
                                _commitOption(_activeSelect, _optRows[_hiIdx].opt);
                            }
                        } else if (ev.key && ev.key.length === 1 && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
                            _typeBuf += ev.key.toLowerCase();
                            if (_typeTimer) clearTimeout(_typeTimer);
                            _typeTimer = setTimeout(() => { _typeBuf = ''; }, 700);
                            const matchIdx = _optRows.findIndex(r => (r.el.textContent || '').trim().toLowerCase().startsWith(_typeBuf));
                            if (matchIdx >= 0) _setHighlight(matchIdx, true);
                        }
                    }, true);

                    window.addEventListener('scroll', (ev) => {
                        if (_popupEl && ev.target !== _popupEl && !(_popupEl.contains && _popupEl.contains(ev.target))) {
                            _closeSelectPopup();
                        }
                    }, true);
                    window.addEventListener('resize', _closeSelectPopup);
                }

                // In-DOM <input type="date|datetime-local|month|time"> picker for headless Chromium screencast
                // (Chromium's native OS date/time popups flicker and ignore CDP mouse clicks)
                if (!window.__vortexDateOverlayInstalled) {
                    window.__vortexDateOverlayInstalled = true;
                    let _activeDateInput = null;
                    let _datePopupEl = null;

                    const _isPickerInput = (node) => {
                        if (!node || node.tagName !== 'INPUT') return false;
                        const t = (node.type || '').toLowerCase();
                        return (t === 'date' || t === 'datetime-local' || t === 'month' || t === 'time');
                    };

                    const _isDarkColDate = (rgbStr) => {
                        const m = String(rgbStr || '').match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?/);
                        if (!m) return false;
                        if (m[4] !== undefined && parseFloat(m[4]) < 0.25) return false;
                        return (0.299 * (+m[1]) + 0.587 * (+m[2]) + 0.114 * (+m[3])) < 128;
                    };

                    const _pad2 = (n) => (n < 10 ? '0' + n : '' + n);
                    const _fmtDate = (y, m0, d) => y + '-' + _pad2(m0 + 1) + '-' + _pad2(d);
                    const _fmtMonth = (y, m0) => y + '-' + _pad2(m0 + 1);
                    const _fmtTime = (hh, mm) => _pad2(hh) + ':' + _pad2(mm);
                    const _parseTemporal = (s) => {
                        const str = String(s || '');
                        const mDT = str.match(/^(\\d{4})-(\\d{2})-(\\d{2})(?:[T ](\\d{2}):(\\d{2}))?/);
                        if (mDT) {
                            return { y: +mDT[1], m0: (+mDT[2]) - 1, d: +mDT[3], hh: mDT[4] !== undefined ? +mDT[4] : 12, mm: mDT[5] !== undefined ? +mDT[5] : 0 };
                        }
                        const mM = str.match(/^(\\d{4})-(\\d{2})$/);
                        if (mM) return { y: +mM[1], m0: (+mM[2]) - 1, d: 1, hh: 12, mm: 0 };
                        const mT = str.match(/^(\\d{2}):(\\d{2})/);
                        if (mT) {
                            const n = new Date();
                            return { y: n.getFullYear(), m0: n.getMonth(), d: n.getDate(), hh: +mT[1], mm: +mT[2] };
                        }
                        return null;
                    };

                    const _closeDatePopup = () => {
                        if (_datePopupEl && _datePopupEl.parentNode) {
                            _datePopupEl.parentNode.removeChild(_datePopupEl);
                        }
                        _datePopupEl = null;
                        _activeDateInput = null;
                    };

                    const _writeDateValue = (inp, valStr, closeAfter) => {
                        if (!inp || inp.disabled || inp.readOnly) return;
                        try {
                            const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
                            if (desc && desc.set) desc.set.call(inp, valStr);
                            else inp.value = valStr;
                        } catch (e) {
                            try { inp.value = valStr; } catch (e2) {}
                        }
                        try { inp.dispatchEvent(new Event('input', { bubbles: true, composed: true })); } catch (e) {}
                        try { inp.dispatchEvent(new Event('change', { bubbles: true, composed: true })); } catch (e) {}
                        if (closeAfter) _closeDatePopup();
                    };

                    const _openDatePopup = (inp) => {
                        if (!inp || inp.disabled || inp.readOnly) return;
                        if (_activeDateInput === inp && _datePopupEl) {
                            _closeDatePopup();
                            return;
                        }
                        _closeDatePopup();

                        const rect = inp.getBoundingClientRect();
                        if (rect.width <= 0 && rect.height <= 0) return;

                        const itype = (inp.type || 'date').toLowerCase();
                        const cs = window.getComputedStyle ? window.getComputedStyle(inp) : null;
                        const bodyCs = (document.body && window.getComputedStyle) ? window.getComputedStyle(document.body) : null;
                        const dark = _isDarkColDate(cs && cs.backgroundColor) || _isDarkColDate(bodyCs && bodyCs.backgroundColor);

                        const bg = dark ? '#1f242d' : '#ffffff';
                        const fg = dark ? '#f1f5f9' : '#111827';
                        const mutedFg = dark ? '#64748b' : '#9ca3af';
                        const borderCol = dark ? '#475569' : '#cbd5e1';
                        const btnBg = dark ? '#2d3440' : '#f1f5f9';
                        const hiBg = '#2563eb';
                        const hiFg = '#ffffff';
                        const todayBg = dark ? '#1e3a5f' : '#dbeafe';

                        const now = new Date();
                        const parsed = _parseTemporal(inp.value);
                        let viewYear = parsed ? parsed.y : now.getFullYear();
                        let viewMonth = parsed ? parsed.m0 : now.getMonth();
                        let selDateStr = parsed ? _fmtDate(parsed.y, parsed.m0, parsed.d) : _fmtDate(now.getFullYear(), now.getMonth(), now.getDate());
                        let selHour = parsed ? parsed.hh : now.getHours();
                        let selMin = parsed ? parsed.mm : now.getMinutes();
                        let showYears = false;

                        const minVal = inp.min || '';
                        const maxVal = inp.max || '';
                        const lang = (navigator.language || 'en-US');
                        const isDe = lang.toLowerCase().startsWith('de');
                        const monthNames = isDe
                            ? ['Januar','Februar','März','April','Mai','Juni','Juli','August','September','Oktober','November','Dezember']
                            : ['January','February','March','April','May','June','July','August','September','October','November','December'];
                        const monthShort = isDe
                            ? ['Jan','Feb','Mär','Apr','Mai','Jun','Jul','Aug','Sep','Okt','Nov','Dez']
                            : ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
                        const dayNames = isDe
                            ? ['Mo','Di','Mi','Do','Fr','Sa','So']
                            : ['Mo','Tu','We','Th','Fr','Sa','Su'];

                        const host = document.createElement('div');
                        host.setAttribute('data-vortex-select-popup', '1');
                        host.style.cssText =
                            'all:initial !important;' +
                            'position:fixed !important;' +
                            'z-index:2147483647 !important;' +
                            'display:block !important;' +
                            'pointer-events:auto !important;';
                        const shadow = host.attachShadow({ mode: 'open' });
                        const st = document.createElement('style');
                        st.textContent =
                            '*, *::before, *::after { box-sizing: border-box; margin: 0; font-family: system-ui, -apple-system, sans-serif; }' +
                            'button { appearance: none; -webkit-appearance: none; min-width: 0; max-width: 100%; line-height: 1.2; text-align: center; }';
                        shadow.appendChild(st);

                        const popup = document.createElement('div');
                        popup.style.cssText =
                            'box-sizing:border-box;' +
                            'width:' + (itype === 'time' ? '220px' : '284px') + ';' +
                            'background:' + bg + ';' +
                            'color:' + fg + ';' +
                            'border:1px solid ' + borderCol + ';' +
                            'border-radius:8px;' +
                            'box-shadow:0 10px 28px rgba(0,0,0,0.38);' +
                            'padding:10px;' +
                            'font-size:13px;' +
                            'user-select:none;' +
                            'overflow:hidden;';
                        shadow.appendChild(popup);

                        popup.addEventListener('mousedown', (ev) => {
                            ev.preventDefault();
                            ev.stopPropagation();
                        });

                        const mkBtn = (txt, title, fn, extraCss) => {
                            const b = document.createElement('button');
                            b.type = 'button';
                            b.textContent = txt;
                            if (title) b.title = title;
                            b.style.cssText =
                                'border:1px solid ' + borderCol + ';background:' + btnBg + ';color:' + fg + ';' +
                                'border-radius:5px;cursor:pointer;font-size:12px;font-weight:600;padding:4px 8px;' + (extraCss || '');
                            b.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); fn(); });
                            return b;
                        };

                        const appendTimeControls = (parent, liveCommit) => {
                            const tRow = document.createElement('div');
                            tRow.style.cssText = 'display:flex;align-items:center;justify-content:center;gap:6px;margin-top:8px;padding-top:8px;border-top:1px solid ' + borderCol + ';';

                            const lbl = document.createElement('span');
                            lbl.textContent = isDe ? 'Zeit:' : 'Time:';
                            lbl.style.cssText = 'font-size:12px;font-weight:600;color:' + mutedFg + ';';
                            tRow.appendChild(lbl);

                            const syncTime = () => {
                                if (itype === 'datetime-local') {
                                    _writeDateValue(inp, selDateStr + 'T' + _fmtTime(selHour, selMin), false);
                                } else if (itype === 'time') {
                                    _writeDateValue(inp, _fmtTime(selHour, selMin), false);
                                }
                                render();
                            };

                            tRow.appendChild(mkBtn('−', '-1h', () => { selHour = (selHour + 23) % 24; syncTime(); }, 'width:24px;height:24px;padding:0;'));
                            const hSpan = document.createElement('span');
                            hSpan.textContent = _pad2(selHour);
                            hSpan.style.cssText = 'min-width:24px;text-align:center;font-weight:700;font-size:14px;';
                            tRow.appendChild(hSpan);
                            tRow.appendChild(mkBtn('+', '+1h', () => { selHour = (selHour + 1) % 24; syncTime(); }, 'width:24px;height:24px;padding:0;'));

                            const colon = document.createElement('span');
                            colon.textContent = ':';
                            colon.style.cssText = 'font-weight:700;font-size:14px;';
                            tRow.appendChild(colon);

                            tRow.appendChild(mkBtn('−', '-1m', () => { selMin = (selMin + 59) % 60; syncTime(); }, 'width:24px;height:24px;padding:0;'));
                            const mSpan = document.createElement('span');
                            mSpan.textContent = _pad2(selMin);
                            mSpan.style.cssText = 'min-width:24px;text-align:center;font-weight:700;font-size:14px;';
                            tRow.appendChild(mSpan);
                            tRow.appendChild(mkBtn('+', '+1m', () => { selMin = (selMin + 1) % 60; syncTime(); }, 'width:24px;height:24px;padding:0;'));

                            parent.appendChild(tRow);
                        };

                        const render = () => {
                            popup.innerHTML = '';

                            if (itype !== 'time') {
                                const hdr = document.createElement('div');
                                hdr.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:4px;margin-bottom:8px;';

                                const titleBtn = document.createElement('button');
                                titleBtn.type = 'button';
                                titleBtn.textContent = (itype === 'month' ? ('' + viewYear) : (monthNames[viewMonth] + ' ' + viewYear)) + (showYears ? ' ▲' : ' ▼');
                                titleBtn.style.cssText =
                                    'flex:1;border:1px solid ' + borderCol + ';background:' + btnBg + ';color:' + fg + ';' +
                                    'border-radius:5px;height:26px;cursor:pointer;font-size:13px;font-weight:600;padding:0 6px;';
                                titleBtn.addEventListener('click', (ev) => {
                                    ev.preventDefault(); ev.stopPropagation();
                                    showYears = !showYears;
                                    render();
                                });

                                hdr.appendChild(mkBtn('«', '-1 Year', () => { viewYear--; render(); }, 'width:28px;height:26px;padding:0;font-size:14px;'));
                                if (itype !== 'month') {
                                    hdr.appendChild(mkBtn('‹', '-1 Month', () => { viewMonth--; if (viewMonth < 0) { viewMonth = 11; viewYear--; } render(); }, 'width:28px;height:26px;padding:0;font-size:14px;'));
                                }
                                hdr.appendChild(titleBtn);
                                if (itype !== 'month') {
                                    hdr.appendChild(mkBtn('›', '+1 Month', () => { viewMonth++; if (viewMonth > 11) { viewMonth = 0; viewYear++; } render(); }, 'width:28px;height:26px;padding:0;font-size:14px;'));
                                }
                                hdr.appendChild(mkBtn('»', '+1 Year', () => { viewYear++; render(); }, 'width:28px;height:26px;padding:0;font-size:14px;'));
                                popup.appendChild(hdr);
                            }

                            if (itype === 'time') {
                                appendTimeControls(popup, true);
                            } else if (showYears) {
                                const yList = document.createElement('div');
                                yList.setAttribute('data-vortex-select-popup', '1');
                                yList.style.cssText = 'display:grid;grid-template-columns:repeat(4,1fr);gap:4px;max-height:200px;overflow-y:auto;padding:2px;';
                                const maxY = Math.max(now.getFullYear() + 15, viewYear + 10);
                                let activeYearBtn = null;
                                for (let y = 1900; y <= maxY; y++) {
                                    const yb = document.createElement('button');
                                    yb.type = 'button';
                                    yb.textContent = '' + y;
                                    const isCurY = (y === viewYear);
                                    yb.style.cssText =
                                        'border:none;border-radius:5px;padding:6px 2px;cursor:pointer;font-size:12px;' +
                                        'background:' + (isCurY ? hiBg : btnBg) + ';color:' + (isCurY ? hiFg : fg) + ';' +
                                        'font-weight:' + (isCurY ? '700' : '400') + ';';
                                    yb.addEventListener('click', (ev) => {
                                        ev.preventDefault(); ev.stopPropagation();
                                        viewYear = y;
                                        showYears = false;
                                        render();
                                    });
                                    if (isCurY) activeYearBtn = yb;
                                    yList.appendChild(yb);
                                }
                                popup.appendChild(yList);
                                if (activeYearBtn) {
                                    setTimeout(() => { try { activeYearBtn.scrollIntoView({ block: 'center' }); } catch (e) {} }, 0);
                                }
                            } else if (itype === 'month') {
                                const mGrid = document.createElement('div');
                                mGrid.style.cssText = 'display:grid;grid-template-columns:repeat(3,1fr);gap:6px;';
                                for (let m0 = 0; m0 < 12; m0++) {
                                    const ms = _fmtMonth(viewYear, m0);
                                    const isSel = (inp.value === ms);
                                    const mb = document.createElement('button');
                                    mb.type = 'button';
                                    mb.textContent = monthShort[m0];
                                    mb.style.cssText =
                                        'border:none;border-radius:5px;padding:8px 4px;cursor:pointer;font-size:13px;' +
                                        'background:' + (isSel ? hiBg : btnBg) + ';color:' + (isSel ? hiFg : fg) + ';' +
                                        'font-weight:' + (isSel ? '700' : '500') + ';';
                                    mb.addEventListener('click', (ev) => {
                                        ev.preventDefault(); ev.stopPropagation();
                                        _writeDateValue(inp, ms, true);
                                    });
                                    mGrid.appendChild(mb);
                                }
                                popup.appendChild(mGrid);
                            } else {
                                const grid = document.createElement('div');
                                grid.style.cssText = 'display:grid;grid-template-columns:repeat(7,1fr);gap:2px;text-align:center;';
                                for (const dn of dayNames) {
                                    const dh = document.createElement('div');
                                    dh.textContent = dn;
                                    dh.style.cssText = 'font-size:11px;font-weight:700;color:' + mutedFg + ';padding:3px 0;';
                                    grid.appendChild(dh);
                                }

                                const firstDow = (new Date(viewYear, viewMonth, 1).getDay() + 6) % 7;
                                const daysInMonth = new Date(viewYear, viewMonth + 1, 0).getDate();
                                const daysInPrev = new Date(viewYear, viewMonth, 0).getDate();
                                const todayStr = _fmtDate(now.getFullYear(), now.getMonth(), now.getDate());
                                const activeDayStr = (itype === 'datetime-local') ? selDateStr : (inp.value || '');

                                for (let i = 0; i < 42; i++) {
                                    let cy = viewYear, cm = viewMonth, cd = 1, inMonth = true;
                                    if (i < firstDow) {
                                        inMonth = false;
                                        cm = viewMonth - 1;
                                        if (cm < 0) { cm = 11; cy--; }
                                        cd = daysInPrev - (firstDow - 1 - i);
                                    } else if (i >= firstDow + daysInMonth) {
                                        inMonth = false;
                                        cm = viewMonth + 1;
                                        if (cm > 11) { cm = 0; cy++; }
                                        cd = i - (firstDow + daysInMonth) + 1;
                                    } else {
                                        cd = i - firstDow + 1;
                                    }
                                    const ds = _fmtDate(cy, cm, cd);
                                    const minCmp = minVal ? minVal.slice(0, 10) : '';
                                    const maxCmp = maxVal ? maxVal.slice(0, 10) : '';
                                    const disabled = (minCmp && ds < minCmp) || (maxCmp && ds > maxCmp);
                                    const isSel = (ds === activeDayStr);
                                    const isToday = (ds === todayStr);

                                    const cell = document.createElement('button');
                                    cell.type = 'button';
                                    cell.textContent = '' + cd;
                                    cell.disabled = disabled;
                                    cell.style.cssText =
                                        'border:none;border-radius:5px;height:28px;padding:0;font-size:12px;' +
                                        'cursor:' + (disabled ? 'default' : 'pointer') + ';' +
                                        'background:' + (isSel ? hiBg : (isToday ? todayBg : 'transparent')) + ';' +
                                        'color:' + (isSel ? hiFg : (disabled ? mutedFg : (inMonth ? fg : mutedFg))) + ';' +
                                        'font-weight:' + ((isSel || isToday) ? '700' : '400') + ';' +
                                        'opacity:' + (disabled ? '0.4' : '1') + ';';
                                    if (!disabled) {
                                        cell.addEventListener('mouseenter', () => { if (!isSel) cell.style.background = btnBg; });
                                        cell.addEventListener('mouseleave', () => { if (!isSel) cell.style.background = isToday ? todayBg : 'transparent'; });
                                        cell.addEventListener('click', (ev) => {
                                            ev.preventDefault(); ev.stopPropagation();
                                            if (itype === 'datetime-local') {
                                                selDateStr = ds;
                                                viewYear = cy;
                                                viewMonth = cm;
                                                _writeDateValue(inp, selDateStr + 'T' + _fmtTime(selHour, selMin), false);
                                                render();
                                            } else {
                                                _writeDateValue(inp, ds, true);
                                            }
                                        });
                                    }
                                    grid.appendChild(cell);
                                }
                                popup.appendChild(grid);

                                if (itype === 'datetime-local') {
                                    appendTimeControls(popup, true);
                                }
                            }

                            const ftr = document.createElement('div');
                            ftr.style.cssText = 'display:flex;justify-content:space-between;gap:6px;margin-top:8px;padding-top:6px;border-top:1px solid ' + borderCol + ';';
                            ftr.appendChild(mkBtn(isDe ? 'Löschen' : 'Clear', '', () => _writeDateValue(inp, '', true)));
                            if (itype === 'datetime-local') {
                                ftr.appendChild(mkBtn(isDe ? 'Jetzt' : 'Now', '', () => {
                                    const n2 = new Date();
                                    selDateStr = _fmtDate(n2.getFullYear(), n2.getMonth(), n2.getDate());
                                    selHour = n2.getHours();
                                    selMin = n2.getMinutes();
                                    _writeDateValue(inp, selDateStr + 'T' + _fmtTime(selHour, selMin), true);
                                }));
                                ftr.appendChild(mkBtn('OK', '', () => {
                                    _writeDateValue(inp, selDateStr + 'T' + _fmtTime(selHour, selMin), true);
                                }, 'background:' + hiBg + ';color:' + hiFg + ';border-color:' + hiBg + ';'));
                            } else if (itype === 'time') {
                                ftr.appendChild(mkBtn('OK', '', () => {
                                    _writeDateValue(inp, _fmtTime(selHour, selMin), true);
                                }, 'background:' + hiBg + ';color:' + hiFg + ';border-color:' + hiBg + ';'));
                            } else if (itype === 'month') {
                                ftr.appendChild(mkBtn(isDe ? 'Diesen Monat' : 'This Month', '', () => _writeDateValue(inp, _fmtMonth(now.getFullYear(), now.getMonth()), true)));
                            } else {
                                ftr.appendChild(mkBtn(isDe ? 'Heute' : 'Today', '', () => _writeDateValue(inp, _fmtDate(now.getFullYear(), now.getMonth(), now.getDate()), true)));
                            }
                            popup.appendChild(ftr);
                        };

                        render();
                        (document.body || document.documentElement).appendChild(host);

                        const vw = window.innerWidth || document.documentElement.clientWidth || 1024;
                        const vh = window.innerHeight || document.documentElement.clientHeight || 768;
                        const popRect = host.getBoundingClientRect();
                        let left = Math.round(rect.left);
                        if (left + popRect.width > vw - 8) left = Math.max(8, Math.round(vw - popRect.width - 8));
                        if (left < 8) left = 8;
                        const openAbove = (vh - rect.bottom - 8) < popRect.height && rect.top > (vh - rect.bottom);
                        let top = openAbove ? Math.max(8, Math.round(rect.top - popRect.height - 4)) : Math.round(rect.bottom + 4);
                        if (top + popRect.height > vh - 8) top = Math.max(8, Math.round(vh - popRect.height - 8));
                        host.style.left = left + 'px';
                        host.style.top = top + 'px';

                        _activeDateInput = inp;
                        _datePopupEl = host;
                    };

                    const _findDateInput = (ev) => {
                        const path = (typeof ev.composedPath === 'function') ? ev.composedPath() : [ev.target];
                        for (const node of path) {
                            if (_isPickerInput(node)) return node;
                        }
                        return null;
                    };

                    try {
                        if (window.HTMLInputElement && HTMLInputElement.prototype.showPicker) {
                            const origShowPicker = HTMLInputElement.prototype.showPicker;
                            HTMLInputElement.prototype.showPicker = function() {
                                if (_isPickerInput(this)) {
                                    _openDatePopup(this);
                                    return;
                                }
                                return origShowPicker.apply(this, arguments);
                            };
                        }
                    } catch (e) {}

                    const _isInDatePopup = (ev) => {
                        if (!_datePopupEl) return false;
                        if (typeof ev.composedPath === 'function') {
                            return ev.composedPath().includes(_datePopupEl);
                        }
                        return _datePopupEl.contains(ev.target);
                    };

                    document.addEventListener('mousedown', (ev) => {
                        if (ev.button !== 0) return;
                        if (_isInDatePopup(ev)) return;
                        const inp = _findDateInput(ev);
                        if (inp && !inp.disabled && !inp.readOnly) {
                            const r = inp.getBoundingClientRect();
                            if (ev.clientX >= r.right - 38) {
                                ev.preventDefault();
                                try { inp.focus(); } catch (e) {}
                                _openDatePopup(inp);
                            } else if (_activeDateInput !== inp) {
                                _openDatePopup(inp);
                            }
                        } else if (_datePopupEl) {
                            _closeDatePopup();
                        }
                    }, true);

                    document.addEventListener('click', (ev) => {
                        if (_isInDatePopup(ev)) return;
                        const inp = _findDateInput(ev);
                        if (inp) {
                            const r = inp.getBoundingClientRect();
                            if (ev.clientX >= r.right - 38) {
                                ev.preventDefault();
                            }
                        }
                    }, true);

                    document.addEventListener('keydown', (ev) => {
                        if (_datePopupEl && ev.key === 'Escape') {
                            ev.preventDefault();
                            ev.stopPropagation();
                            _closeDatePopup();
                        }
                    }, true);

                    window.addEventListener('resize', _closeDatePopup);
                }

                // In-DOM "Find in Page" floating bar (Shadow DOM + CSS Custom Highlight API, zero DOM mutation)
                if (!window.__vortexFindInPage) {
                    let _findHost = null;
                    let _findInput = null;
                    let _findCountEl = null;
                    let _findCaseBtn = null;
                    let _findRanges = [];
                    let _findIdx = -1;
                    let _findCaseSensitive = false;
                    let _findHighlightStyle = null;

                    const _ensureHighlightStyle = () => {
                        if (_findHighlightStyle && _findHighlightStyle.parentNode) return;
                        try {
                            const st = document.createElement('style');
                            st.id = '__vortex_find_hl_style';
                            st.textContent =
                                '::highlight(vortex-find-all) { background-color: #fde047; color: #111827; }' +
                                '::highlight(vortex-find-active) { background-color: #f97316; color: #ffffff; }';
                            (document.head || document.documentElement).appendChild(st);
                            _findHighlightStyle = st;
                        } catch (e) {}
                    };

                    const _clearHighlights = () => {
                        _findRanges = [];
                        _findIdx = -1;
                        try {
                            if (window.CSS && CSS.highlights) {
                                CSS.highlights.delete('vortex-find-all');
                                CSS.highlights.delete('vortex-find-active');
                            }
                        } catch (e) {}
                    };

                    const _updateCounter = () => {
                        if (!_findCountEl) return;
                        const total = _findRanges.length;
                        if (total === 0) {
                            const hasQ = _findInput && _findInput.value.length > 0;
                            _findCountEl.textContent = hasQ ? '0 / 0' : '';
                            _findCountEl.style.color = hasQ ? '#ef4444' : '#94a3b8';
                        } else {
                            _findCountEl.textContent = (_findIdx + 1) + ' / ' + total;
                            _findCountEl.style.color = '#94a3b8';
                        }
                    };

                    const _applyActiveHighlight = () => {
                        _updateCounter();
                        if (_findIdx < 0 || _findIdx >= _findRanges.length) return;
                        const activeRange = _findRanges[_findIdx];
                        try {
                            if (window.CSS && CSS.highlights && typeof Highlight !== 'undefined') {
                                CSS.highlights.set('vortex-find-active', new Highlight(activeRange));
                            } else {
                                const sel = window.getSelection();
                                if (sel) {
                                    sel.removeAllRanges();
                                    sel.addRange(activeRange);
                                }
                            }
                        } catch (e) {}
                        try {
                            const rect = activeRange.getBoundingClientRect();
                            if (rect && (rect.width > 0 || rect.height > 0)) {
                                const vh = window.innerHeight || document.documentElement.clientHeight || 768;
                                if (rect.top < 64 || rect.bottom > vh - 40) {
                                    window.scrollBy({ top: Math.round(rect.top - vh * 0.38), left: 0, behavior: 'instant' });
                                }
                            }
                        } catch (e) {}
                    };

                    const _runSearch = (query) => {
                        _clearHighlights();
                        const q = String(query || '');
                        if (!q) {
                            _updateCounter();
                            return;
                        }
                        _ensureHighlightStyle();
                        const needle = _findCaseSensitive ? q : q.toLowerCase();
                        const nLen = needle.length;
                        const skipTags = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'TEXTAREA', 'TITLE']);

                        try {
                            const root = document.body || document.documentElement;
                            if (!root) return;
                            const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
                            let node;
                            while ((node = walker.nextNode())) {
                                const parent = node.parentElement;
                                if (!parent || skipTags.has(parent.tagName)) continue;
                                if (_findHost && (parent === _findHost || _findHost.contains(parent))) continue;
                                if (parent.offsetParent === null && parent.tagName !== 'BODY') {
                                    const cs = window.getComputedStyle ? window.getComputedStyle(parent) : null;
                                    if (!cs || cs.position !== 'fixed' || cs.display === 'none' || cs.visibility === 'hidden') continue;
                                }
                                const text = node.nodeValue || '';
                                if (!text) continue;
                                const hay = _findCaseSensitive ? text : text.toLowerCase();
                                let pos = 0;
                                while ((pos = hay.indexOf(needle, pos)) !== -1) {
                                    const r = document.createRange();
                                    r.setStart(node, pos);
                                    r.setEnd(node, pos + nLen);
                                    _findRanges.push(r);
                                    pos += nLen;
                                    if (_findRanges.length >= 1500) break;
                                }
                                if (_findRanges.length >= 1500) break;
                            }
                        } catch (e) {}

                        if (_findRanges.length > 0) {
                            try {
                                if (window.CSS && CSS.highlights && typeof Highlight !== 'undefined') {
                                    CSS.highlights.set('vortex-find-all', new Highlight(..._findRanges));
                                }
                            } catch (e) {}
                            _findIdx = 0;
                            _applyActiveHighlight();
                        } else {
                            _updateCounter();
                        }
                    };

                    const _closeFind = () => {
                        _clearHighlights();
                        if (_findHost && _findHost.parentNode) {
                            _findHost.parentNode.removeChild(_findHost);
                        }
                        _findHost = null;
                        _findInput = null;
                        _findCountEl = null;
                        _findCaseBtn = null;
                    };

                    const _stepMatch = (delta) => {
                        if (!_findHost) {
                            _openFind();
                            return;
                        }
                        if (!_findRanges.length && _findInput && _findInput.value) {
                            _runSearch(_findInput.value);
                            return;
                        }
                        if (!_findRanges.length) return;
                        _findIdx = (_findIdx + delta + _findRanges.length) % _findRanges.length;
                        _applyActiveHighlight();
                    };

                    const _openFind = () => {
                        let prefill = '';
                        try {
                            const s = (window.getSelection && window.getSelection().toString()) || '';
                            if (s && s.trim().length > 0 && s.trim().length <= 80 && !s.includes('\\n')) {
                                prefill = s.trim();
                            }
                        } catch (e) {}

                        if (_findHost && _findInput) {
                            if (prefill && _findInput.value !== prefill) {
                                _findInput.value = prefill;
                                _runSearch(prefill);
                            }
                            try { _findInput.focus(); _findInput.select(); } catch (e) {}
                            return;
                        }

                        const isDe = (navigator.language || '').toLowerCase().startsWith('de');
                        const host = document.createElement('div');
                        host.setAttribute('data-vortex-select-popup', '1');
                        host.style.cssText =
                            'all:initial !important;' +
                            'position:fixed !important;' +
                            'top:12px !important;' +
                            'right:20px !important;' +
                            'z-index:2147483647 !important;' +
                            'display:block !important;' +
                            'pointer-events:auto !important;';
                        const shadow = host.attachShadow({ mode: 'open' });
                        const st = document.createElement('style');
                        st.textContent =
                            '*, *::before, *::after { box-sizing: border-box; margin: 0; font-family: system-ui, -apple-system, sans-serif; }' +
                            '.bar { display:flex; align-items:center; gap:6px; background:#1e2430; color:#f1f5f9; border:1px solid #475569; border-radius:8px; padding:6px 8px; box-shadow:0 8px 24px rgba(0,0,0,0.45); }' +
                            'input { width:190px; height:28px; padding:0 8px; border:1px solid #475569; border-radius:5px; background:#0f172a; color:#f8fafc; font-size:13px; outline:none; }' +
                            'input:focus { border-color:#3b82f6; }' +
                            '.cnt { min-width:46px; text-align:center; font-size:12px; color:#94a3b8; font-variant-numeric:tabular-nums; }' +
                            'button { appearance:none; border:1px solid #475569; background:#2d3748; color:#f1f5f9; border-radius:5px; height:28px; min-width:28px; padding:0 6px; cursor:pointer; font-size:12px; font-weight:700; }' +
                            'button:hover { background:#3b475c; }' +
                            'button.active { background:#2563eb; border-color:#2563eb; color:#ffffff; }';
                        shadow.appendChild(st);

                        const bar = document.createElement('div');
                        bar.className = 'bar';

                        const inp = document.createElement('input');
                        inp.type = 'text';
                        inp.placeholder = isDe ? 'Auf Seite suchen...' : 'Find in page...';
                        inp.value = prefill;

                        const cnt = document.createElement('span');
                        cnt.className = 'cnt';

                        const btnPrev = document.createElement('button');
                        btnPrev.type = 'button';
                        btnPrev.textContent = '▲';
                        btnPrev.title = isDe ? 'Vorheriges (Shift+Enter)' : 'Previous (Shift+Enter)';

                        const btnNext = document.createElement('button');
                        btnNext.type = 'button';
                        btnNext.textContent = '▼';
                        btnNext.title = isDe ? 'Nächstes (Enter)' : 'Next (Enter)';

                        const btnCase = document.createElement('button');
                        btnCase.type = 'button';
                        btnCase.textContent = 'Aa';
                        btnCase.title = isDe ? 'Groß-/Kleinschreibung' : 'Match Case';
                        if (_findCaseSensitive) btnCase.className = 'active';

                        const btnClose = document.createElement('button');
                        btnClose.type = 'button';
                        btnClose.textContent = '✕';
                        btnClose.title = isDe ? 'Schließen (Esc)' : 'Close (Esc)';

                        inp.addEventListener('input', () => _runSearch(inp.value));
                        inp.addEventListener('keydown', (ev) => {
                            if (ev.key === 'Enter') {
                                ev.preventDefault();
                                ev.stopPropagation();
                                _stepMatch(ev.shiftKey ? -1 : 1);
                            } else if (ev.key === 'Escape') {
                                ev.preventDefault();
                                ev.stopPropagation();
                                _closeFind();
                            }
                        });
                        btnPrev.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); _stepMatch(-1); inp.focus(); });
                        btnNext.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); _stepMatch(1); inp.focus(); });
                        btnCase.addEventListener('click', (ev) => {
                            ev.preventDefault(); ev.stopPropagation();
                            _findCaseSensitive = !_findCaseSensitive;
                            btnCase.className = _findCaseSensitive ? 'active' : '';
                            _runSearch(inp.value);
                            inp.focus();
                        });
                        btnClose.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); _closeFind(); });

                        bar.appendChild(inp);
                        bar.appendChild(cnt);
                        bar.appendChild(btnPrev);
                        bar.appendChild(btnNext);
                        bar.appendChild(btnCase);
                        bar.appendChild(btnClose);
                        shadow.appendChild(bar);
                        (document.body || document.documentElement).appendChild(host);

                        _findHost = host;
                        _findInput = inp;
                        _findCountEl = cnt;
                        _findCaseBtn = btnCase;

                        if (prefill) _runSearch(prefill);
                        setTimeout(() => { try { inp.focus(); inp.select(); } catch (e) {} }, 10);
                    };

                    document.addEventListener('keydown', (ev) => {
                        if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && (ev.key === 'f' || ev.key === 'F')) {
                            ev.preventDefault();
                            ev.stopPropagation();
                            _openFind();
                        } else if (ev.key === 'F3') {
                            ev.preventDefault();
                            ev.stopPropagation();
                            _stepMatch(ev.shiftKey ? -1 : 1);
                        } else if (ev.key === 'Escape' && _findHost) {
                            ev.preventDefault();
                            ev.stopPropagation();
                            _closeFind();
                        }
                    }, true);

                    window.__vortexFindInPage = {
                        open: _openFind,
                        close: _closeFind,
                        next: () => _stepMatch(1),
                        prev: () => _stepMatch(-1)
                    };
                }
            })()"""
            self._context_state["active_session"] = self
            x11_disp_str = self._context_state.get("x11_display") if (_HAS_X11_CAPTURE and _FAST_PIXCONV is not None) else None
            self._x11_display_bytes: Optional[bytes] = x11_disp_str.encode("utf-8") if x11_disp_str else None
            self._win32_desktop: Optional[_Win32DesktopBridge] = self._context_state.get("win32_desktop") if _IS_WINDOWS else None
            self._full_desktop_mode: bool = bool(self._x11_display_bytes or self._win32_desktop)
            x11_video_str = self._context_state.get("x11_video_display") if (_HAS_X11_YUV_CAPTURE and not self._full_desktop_mode) else None
            self._x11_video_display_bytes: Optional[bytes] = x11_video_str.encode("utf-8") if x11_video_str else None
            try:
                # Always name the automation core and whether the browser runs headed, so the
                # Amiga shows what its @CORE / @HEADED choice actually gave (also in X11/Win32 mode).
                if self.use_patchright:
                    core_label = "Patchright Stealth"
                elif self.use_rustwright:
                    core_label = "Rustwright DirectCDP"
                else:
                    core_label = "Playwright"
                if self._x11_display_bytes:
                    mode_label = "Headed X11/Xvfb"
                elif self._win32_desktop:
                    mode_label = "Win32 Desktop"
                elif self._context_state.get("headed"):
                    mode_label = "Headed"
                elif self._x11_video_display_bytes:
                    mode_label = "Headless, Video X11"
                else:
                    mode_label = "Headless"
                if self.engine == "camoufox":
                    eng_label = f"Camoufox (Stealth Firefox, {mode_label})"
                elif self.engine == "firefox":
                    eng_label = f"Firefox (Playwright, {mode_label})"
                elif self.engine == "webkit":
                    eng_label = f"WebKit (Playwright, {mode_label})"
                else:
                    eng_label = f"{self.engine.capitalize()} ({core_label}, {mode_label})"
                eng_bytes = eng_label.encode("utf-8", errors="replace")[:63].ljust(64, b"\x00")
                await self.send_packet(STRUCT_MSG_SERVER_INFO.pack(MSG_SERVER_INFO, eng_bytes))
            except Exception as _se:
                logger.debug("send MSG_SERVER_INFO warning: %s", _se)
            if not self._context_state.get("scripts_initialized"):
                ctx_state = self._context_state

                async def _dispatch_pw_save(source, domain: str, username: str, password: str) -> None:
                    sess = ctx_state.get("active_session")
                    if sess is not None:
                        await sess._on_password_submitted(source, domain, username, password)

                try:
                    await self.context.expose_binding("__vortex_save_password", _dispatch_pw_save)
                except Exception as _pe:
                    logger.debug("expose_binding warning: %s", _pe)
                try:
                    await self.context.add_init_script(self._init_turbo_js)
                except Exception:
                    pass
                self._context_state["scripts_initialized"] = True

            live_pages = [p for p in list(getattr(self.context, "pages", []) or []) if not self._is_page_closed(p)]
            if self.is_persistent_context and live_pages:
                self.page = live_pages[0]
                for stray in live_pages[1:]:
                    await self._force_close_page(stray)
                if not self._full_desktop_mode:
                    try:
                        await self._set_viewport(self.page, self.width, self.height)
                    except Exception:
                        pass
            else:
                self.page = await self.context.new_page()
            try:
                await self.page.bring_to_front()
            except Exception:
                pass
            if self._x11_display_bytes and _FAST_PIXCONV is not None:
                try:
                    _FAST_PIXCONV.x11_resize_main_window(self._x11_display_bytes, self.width, self.height)
                except Exception:
                    pass
            elif self._win32_desktop is not None:
                self._win32_desktop.resize_window(self.width, self.height)
            self.tabs = [self.page]
            self.active_tab_idx = 0
            self.context.on("page", self._on_popup_page)
            if self.is_chromium_engine:
                await self._attach_direct_cdp(self.page)
                await self._start_browser_download_monitor()
            else:
                self.cdp = None

            self._setup_page_listeners(self.page)
            await self._apply_dark_mode(self.page)

            # Pre-allocate ONLY the pixel conversion buffers needed for active format
            self._ensure_work_buffers(self.width, self.height, self.pixel_format)

            # Start CDP screencast (push-based frame streaming, no request/response overhead)
            if self.is_chromium_engine and not self._full_desktop_mode:
                await self._start_screencast()

            tasks = [
                asyncio.create_task(self._frame_stream_loop()),
                asyncio.create_task(self._input_read_loop()),
            ]
            if self.is_persistent_context:
                tasks.append(asyncio.create_task(self._periodic_storage_sync_loop()))
            if self.audio_enabled:
                tasks.append(asyncio.create_task(self._audio_stream_loop()))

            curr_url = self.page.url if self.page else ""
            has_existing_page = bool(curr_url and not is_startpage_url(curr_url, self.portal_url))

            initial_url = self.start_url if self.start_url else self.portal_url
            logger.info("Initial viewport ready (%dx%d, has_existing_page=%s) — waiting briefly for client tab sync", self.width, self.height, has_existing_page)
            async def _init_nav():
                # Give the Amiga client a short window to send its saved tabs / start URL
                # so the static start page never overwrites restored tabs on startup.
                if not self.start_url:
                    try:
                        await asyncio.wait_for(self._client_nav_received.wait(), timeout=2.0)
                        logger.info("Client sent initial tab/URL sync; skipping default start page load")
                        return
                    except asyncio.TimeoutError:
                        pass
                    except asyncio.CancelledError:
                        return
                if not self.running or self._client_nav_received.is_set():
                    return
                if not has_existing_page and self.page is not None:
                    try:
                        await self._safe_page_goto(self.page, initial_url, wait_until="domcontentloaded", timeout=12000)
                    except asyncio.CancelledError:
                        return
                    except Exception as nav_exc:
                        logger.warning("Initial navigation warning (%s), falling back to start page", nav_exc)
                        if initial_url != self.portal_url and self.page is not None:
                            try:
                                await self._safe_page_goto(self.page, self.portal_url, wait_until="domcontentloaded", timeout=8000)
                            except Exception:
                                pass
                elif self.page is not None:
                    self._record_tab_history(self.page, self.page.url)
                    self._send_nav_update(self.page.url)
                self.active_until = time.monotonic() + 3.0
                self._trigger_full_refresh(True)
                self._schedule_delayed_frames()

            t_init = asyncio.create_task(_init_nav())
            self._nav_task = t_init
            self.background_tasks.add(t_init)
            t_init.add_done_callback(self.background_tasks.discard)

            done, pending = await asyncio.wait(
                tasks,
                return_when=asyncio.FIRST_COMPLETED,
            )
            self.running = False
            for t in pending:
                t.cancel()
            if pending:
                try:
                    await asyncio.wait_for(
                        asyncio.gather(*pending, return_exceptions=True),
                        timeout=2.0,
                    )
                except Exception:
                    pass
        except Exception as exc:
            logger.error("Session error: %s", exc)
        finally:
            try:
                self.running = False
                # Close client TCP transport immediately so socket never lingers in CLOSE-WAIT
                try:
                    self.writer.close()
                    await asyncio.wait_for(self.writer.wait_closed(), timeout=1.0)
                except Exception:
                    pass
                if self._h264_encoder is not None:
                    self._h264_encoder.stop()
                    self._h264_encoder = None
                try:
                    await asyncio.wait_for(self._stop_screencast(), timeout=1.5)
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(self._detach_cdp(), timeout=1.5)
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(self._stop_browser_download_monitor(), timeout=1.5)
                except Exception:
                    pass
                if self.context:
                    try:
                        self.context.remove_listener("page", self._on_popup_page)
                    except Exception:
                        pass
                for tab in list(self.tabs):
                    self._detach_page_listeners(tab)
                for fut in self.pending_downloads.values():
                    if not fut.done():
                        fut.cancel()
                self.pending_downloads.clear()
                for ev in self._active_download_cancels.values():
                    ev.set()
                self._active_download_cancels.clear()
                for entry in self.pending_uploads.values():
                    if len(entry) >= 2 and entry[1] and not entry[1].done():
                        entry[1].cancel()
                self.pending_uploads.clear()
                self._cancel_nav_task()
                for pt in list(self._tab_nav_tasks.values()):
                    if not pt.done():
                        pt.cancel()
                self._tab_nav_tasks.clear()
                if self._pending_storage_save_task and not self._pending_storage_save_task.done():
                    self._pending_storage_save_task.cancel()
                self._pending_storage_save_task = None
                bg_list = list(self.background_tasks)
                for t in bg_list:
                    if not t.done():
                        t.cancel()
                if bg_list:
                    try:
                        await asyncio.wait_for(
                            asyncio.gather(*bg_list, return_exceptions=True),
                            timeout=1.0,
                        )
                    except Exception:
                        pass
                self.background_tasks.clear()
                if getattr(self, "_win32_desktop", None) is not None:
                    try:
                        self._win32_desktop.close()
                    except Exception:
                        pass
                if self._context_state.get("active_session") is self:
                    self._context_state["active_session"] = None
                if self.is_persistent_context:
                    try:
                        await asyncio.wait_for(self.save_storage_state(force=True), timeout=3.0)
                        self._storage_saved_on_exit = True
                    except Exception:
                        pass
                    if not self.close_browser_on_exit:
                        for tab in list(self.tabs[1:]):
                            await self._force_close_page(tab)
                        if self.context:
                            try:
                                tab0_id = self._page_identity(self.tabs[0]) if self.tabs else None
                                for stray in list(getattr(self.context, "pages", []) or []):
                                    if tab0_id is None or self._page_identity(stray) != tab0_id:
                                        await self._force_close_page(stray)
                            except Exception:
                                pass
                        if self.tabs:
                            tab0 = self.tabs[0]
                            tab0_clean = False
                            t0_key = self._page_identity(tab0)
                            if not self._is_page_closed(tab0) and t0_key not in self._wedged_pages:
                                try:
                                    await self._stop_page_loading(tab0)
                                    await asyncio.wait_for(
                                        tab0.goto("about:blank", wait_until="commit", timeout=3000),
                                        timeout=3.5,
                                    )
                                    tab0_clean = True
                                except Exception:
                                    tab0_clean = False
                            if not tab0_clean and self.context:
                                try:
                                    logger.info("Teardown: replacing wedged/unresettable tab[0] with fresh blank Page")
                                    fresh0 = await asyncio.wait_for(self.context.new_page(), timeout=3.0)
                                    await self._force_close_page(tab0)
                                    self.tabs[0] = fresh0
                                except Exception:
                                    pass
                elif self.context:
                    try:
                        await asyncio.wait_for(self.context.close(), timeout=3.0)
                    except Exception:
                        pass
                self.tabs.clear()
                self.page = None
                self.context = None
                self.browser = None
                self.cdp = None
                self._tab_histories.clear()
                self._err_aborted_counts.clear()
                self._wedged_pages.clear()
                self._cdp_downloads.clear()
                self._cdp_handled_guids.clear()
                self._cdp_handled_keys.clear()
                self._adopting_popups.clear()
                self._server_clipboard = ""
                self.prev_raw_buf = None
                self.last_frame_hash = None
                self._argb_buf = None
                self._rgb565_buf = None
                self._yuv_buf = None
                self._rect_buf = None
                self._pkt_buf = None
                self.screencast_queue = None
                self._screencast_handler = None
                if getattr(self, "_encode_executor", None) is not None:
                    enc_exec = self._encode_executor
                    self._encode_executor = None
                    if _FAST_PIXCONV is not None and hasattr(_FAST_PIXCONV, "fast_pixconv_release_tls"):
                        try:
                            fut = enc_exec.submit(_FAST_PIXCONV.fast_pixconv_release_tls)
                            await asyncio.wait_for(asyncio.wrap_future(fut), timeout=0.5)
                        except Exception:
                            pass
                    try:
                        enc_exec.shutdown(wait=False, cancel_futures=True)
                    except TypeError:
                        try:
                            enc_exec.shutdown(wait=False)
                        except Exception:
                            pass
                    except Exception:
                        pass
                _reclaim_python_memory()
                logger.info("AmigaOS 4 client session closed (%s)", peer)
            finally:
                self._closed_event.set()

    async def _safe_eval(self, script: str, arg: Any = None, timeout: float = 0.6, default: Any = None) -> Any:
        if not self.page or not self.running:
            return default
        if isinstance(self.cdp, DirectCDPSession) and self.cdp.connected:
            try:
                s = script.strip()
                if arg is not None:
                    expr = f"({s})({json.dumps(arg)})"
                elif s.startswith("()"):
                    expr = f"({s})()"
                else:
                    expr = s
                res = await asyncio.wait_for(
                    self.cdp.send(
                        "Runtime.evaluate",
                        {"expression": expr, "returnByValue": True, "awaitPromise": False},
                    ),
                    timeout=timeout,
                )
                if isinstance(res, dict) and "exceptionDetails" not in res:
                    val_obj = res.get("result")
                    if isinstance(val_obj, dict) and "value" in val_obj:
                        return val_obj["value"]
                    return default
            except Exception:
                return default
        try:
            coro = self.page.evaluate(script) if arg is None else self.page.evaluate(script, arg)
            return await asyncio.wait_for(coro, timeout=timeout)
        except Exception:
            return default

    async def _cdp_mouse(
        self,
        cdp_type: str,
        x: int,
        y: int,
        button: str = "none",
        click_count: int = 0,
        delta_y: float = 0.0,
        timeout: float = 0.25,
        buttons: Optional[int] = None,
    ) -> bool:
        """Dispatch mouse events directly via DirectCDP WebSocket, bypassing Rustwright PyO3/Tokio locks."""
        if not (isinstance(self.cdp, DirectCDPSession) and self.cdp.connected):
            return False
        btn_mask_map = {"left": 1, "right": 2, "middle": 4}
        if buttons is None:
            if cdp_type == "mousePressed" or (cdp_type == "mouseMoved" and button != "none"):
                buttons = btn_mask_map.get(button, 0)
            else:
                buttons = 0
        params: Dict[str, Any] = {
            "type": cdp_type,
            "x": float(x),
            "y": float(y),
            "button": button,
            "buttons": int(buttons),
        }
        if click_count > 0:
            params["clickCount"] = int(click_count)
        if cdp_type == "mouseWheel":
            params["deltaX"] = 0.0
            params["deltaY"] = float(delta_y)
        try:
            await asyncio.wait_for(self.cdp.send("Input.dispatchMouseEvent", params), timeout=timeout)
            return True
        except Exception:
            return False

    def _safe_dispatch_resize(self) -> None:
        if not self.page or not self.running:
            return
        async def _eval() -> None:
            try:
                if self.page and self.running:
                    await self.page.evaluate("window.dispatchEvent(new Event('resize'))")
            except Exception:
                pass
        t = asyncio.create_task(_eval())
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    def _trigger_full_refresh(self, full_frame: bool = False) -> None:
        if full_frame:
            self.force_full_frame = True
            self.last_frame_hash = None
            self._last_b64_frame = None
        self.active_until = time.monotonic() + 3.0
        self.force_frame_event.set()

    def _ack_screencast_frame(self, params_or_sid: Any) -> None:
        cdp_ref = self.cdp
        if params_or_sid is None or cdp_ref is None or not self.running:
            return
        if isinstance(params_or_sid, dict):
            if params_or_sid.get("_acked"):
                return
            params_or_sid["_acked"] = True
            session_id = params_or_sid.get("sessionId")
        else:
            session_id = params_or_sid
        if session_id is None:
            return
        if self._pending_ack_tasks >= 8:
            return

        self._pending_ack_tasks += 1

        async def _send_ack() -> None:
            try:
                await asyncio.wait_for(
                    cdp_ref.send("Page.screencastFrameAck", {"sessionId": session_id}),
                    timeout=1.5,
                )
            except Exception:
                pass

        def _on_ack_done(task: asyncio.Task) -> None:
            self.background_tasks.discard(task)
            self._pending_ack_tasks = max(0, self._pending_ack_tasks - 1)

        try:
            t = asyncio.create_task(_send_ack())
            self.background_tasks.add(t)
            t.add_done_callback(_on_ack_done)
        except Exception:
            self._pending_ack_tasks = max(0, self._pending_ack_tasks - 1)

    async def _sync_hidden_x11_window(self) -> None:
        """Keep the hidden Chromium window (headless with video from X11) at the Amiga window size.

        The window used to stay at 1920x1080 (Rustwright), so whenever the viewport emulation was
        dropped for a moment (new tab, navigation) the screencast delivered the whole big window
        scaled down: small blurry text until the user resized the Amiga window. Playwright and
        Patchright also take the window out of fullscreen when they set the viewport, which put
        the tab strip and address bar into the X11 video picture. A fullscreen window of exactly
        the Amiga size has nothing to scale and no browser bars.
        """
        disp = getattr(self, "_x11_video_display_bytes", None)
        cdp = self.cdp
        if not disp or cdp is None or not self.is_chromium_engine or _FAST_PIXCONV is None or not _HAS_X11_CAPTURE:
            return
        try:
            info = await asyncio.wait_for(cdp.send("Browser.getWindowForTarget"), timeout=2.0) or {}
            bounds = info.get("bounds") or {}
            fullscreen = bounds.get("windowState") == "fullscreen"
            if fullscreen and (bounds.get("width"), bounds.get("height")) == (self.width, self.height):
                return
            if not fullscreen and info.get("windowId") is not None:
                await asyncio.wait_for(
                    cdp.send(
                        "Browser.setWindowBounds",
                        {"windowId": info["windowId"], "bounds": {"windowState": "fullscreen"}},
                    ),
                    timeout=2.0,
                )
            _FAST_PIXCONV.x11_resize_main_window(disp, self.width, self.height)
            await asyncio.sleep(0.15)  # let Chromium take the new size before the next frame
        except Exception as exc:
            logger.warning("Could not fit the hidden browser window to %dx%d: %s", self.width, self.height, exc)

    def _recheck_screencast_frame_size(self, params: dict, seq: int) -> None:
        """Check a wrong-sized frame again later if it is still the newest one.

        A static page sends no further frame, so without this the wrong picture just stayed.
        """
        if (
            self.running
            and seq == self._screencast_frame_seq
            and not getattr(self, "_x11_video_active", False)
        ):
            self._check_screencast_frame_size(params, recheck=True)

    def _check_screencast_frame_size(self, params: dict, recheck: bool = False) -> None:
        """Self-heal when screencast frames stop matching the Amiga window.

        After some navigations Chromium can drop the viewport emulation; frames then
        arrive at another size, get rescaled to the Amiga window (blurry) until the
        user resizes the window. Detect that from the size of the JPEG frame itself
        and re-pin the viewport.

        The frame metadata (deviceWidth/deviceHeight) is not used: it reports the
        browser window or the page scale (mobile emulation) rather than the picture,
        so it can disagree with a perfectly fitting frame and made the viewport get
        re-pinned over and over (the picture zoomed in and out at start-up).
        """
        if not recheck:
            self._screencast_frame_seq += 1
        if getattr(self, "_full_desktop_mode", False) or self._switching_tab:
            return
        size = _jpeg_size_from_b64(params.get("data"))
        if size is None:
            return
        fw, fh = size
        if abs(fw - self.width) <= 2 and abs(fh - self.height) <= 2:
            self._viewport_mismatch_since = 0.0
            return
        now = time.monotonic()
        if getattr(self, "_viewport_resync_task", None) is not None:
            return
        if getattr(self, "_viewport_resync_count", 0) < 3:
            asyncio.get_running_loop().call_later(
                1.1, self._recheck_screencast_frame_size, params, self._screencast_frame_seq
            )
        # Frames still in flight right after a client @RESIZE have the old size: only act
        # when the mismatch persists, and give up after a few tries per page instead of
        # re-pinning forever (which made the window content shrink and grow over and over).
        # The counter is reset only by a navigation or a client @RESIZE.
        if now - getattr(self, "_last_client_resize", 0.0) < 3.0:
            return
        since = getattr(self, "_viewport_mismatch_since", 0.0)
        if not since:
            self._viewport_mismatch_since = now
            return
        if now - since < 1.0:
            return
        if now - getattr(self, "_last_viewport_resync", 0.0) < 5.0:
            return
        if getattr(self, "_viewport_resync_count", 0) >= 3:
            return
        self._viewport_resync_count = getattr(self, "_viewport_resync_count", 0) + 1
        self._viewport_mismatch_since = 0.0
        self._last_viewport_resync = now
        logger.info(
            "Screencast frame %dx%d does not match Amiga window %dx%d -> re-pinning viewport (try %d)",
            fw, fh, self.width, self.height, self._viewport_resync_count,
        )
        try:
            t = asyncio.get_running_loop().create_task(self._resync_viewport())
        except RuntimeError:
            return
        self._viewport_resync_task = t
        self.background_tasks.add(t)

        def _done(task: asyncio.Task) -> None:
            self.background_tasks.discard(task)
            self._viewport_resync_task = None

        t.add_done_callback(_done)

    async def _resync_viewport(self) -> None:
        page = self.page
        gen = self._tab_generation
        if page is None or not self.running:
            return
        await self._cancel_mobile_metrics_check()
        try:
            if getattr(self, "_viewport_resync_count", 0) >= 2:
                # Playwright skips a viewport equal to the last one it set: change it first.
                await self._set_viewport(page, self.width, self.height - 2)
            await self._set_viewport(page, self.width, self.height)
        except Exception:
            pass
        if (
            self.cdp is not None
            and self._tab_generation == gen
            and self.page is page
            and self._current_spoof_spec().get("is_mobile")
        ):
            try:
                await self._apply_spoof_cdp_to_session(self.cdp, target_page=page)
            except Exception:
                pass
        if self.is_chromium_engine and self._tab_generation == gen and self.page is page and self.running:
            await self._stop_screencast()
            await self._start_screencast()
            await self._schedule_mobile_metrics_check(page)
        self.last_frame_hash = None
        self._trigger_full_refresh(True)
        self._schedule_delayed_frames()

    async def _start_screencast(self) -> bool:
        """Start CDP Page.screencast — push-based frame delivery with 2-frame backpressure."""
        if not self.cdp or not self.page or self.screencast_active:
            return False
        if getattr(self, "_x11_video_active", False):
            return False  # video comes from X11 meanwhile; restarted when it ends
        await self._sync_hidden_x11_window()
        if not self.cdp or not self.page or self.screencast_active:
            return False
        try:
            self.screencast_queue = asyncio.Queue(maxsize=2)
            self.screencast_active = True

            def _screencast_handler(params: dict) -> None:
                self.last_screencast_frame_time = time.monotonic()
                self._check_screencast_frame_size(params)
                q = self.screencast_queue
                if q is not None:
                    was_full = q.full()
                    if was_full:
                        try:
                            dropped = q.get_nowait()
                            self._ack_screencast_frame(dropped)
                        except asyncio.QueueEmpty:
                            pass
                    else:
                        # Queue has room: ACK immediately so Chromium pipelines next GPU frame in parallel!
                        self._ack_screencast_frame(params)
                    try:
                        q.put_nowait(params)
                    except asyncio.QueueFull:
                        self._ack_screencast_frame(params)
                self.force_frame_event.set()

            self._screencast_handler = _screencast_handler
            self.cdp.on("Page.screencastFrame", _screencast_handler)

            await asyncio.wait_for(
                self.cdp.send(
                    "Page.startScreencast",
                    {
                        "format": "jpeg",
                        "quality": self.jpeg_quality,
                        "everyNthFrame": 1,
                        "maxWidth": self.width,
                        "maxHeight": self.height,
                    },
                ),
                timeout=2.0,
            )
            self.last_screencast_frame_time = time.monotonic()
            logger.info(
                "CDP Page.screencast started via %s (push-based frame streaming, JPEG q%d)",
                "DirectCDP WebSocket" if isinstance(self.cdp, DirectCDPSession) and self.cdp.connected else "Rustwright/CDP",
                self.jpeg_quality,
            )
            return True
        except Exception as exc:
            logger.debug("Could not start CDP screencast: %s", exc)
            self.screencast_active = False
            self.screencast_queue = None
            return False

    async def _stop_screencast(self) -> None:
        if not self.screencast_active:
            return
        self.screencast_active = False
        try:
            if self.cdp and self._screencast_handler:
                try:
                    self.cdp.remove_listener("Page.screencastFrame", self._screencast_handler)
                except Exception:
                    pass
            if self.cdp:
                try:
                    await self.cdp.send("Page.stopScreencast")
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            if self.screencast_queue is not None:
                while not self.screencast_queue.empty():
                    try:
                        self.screencast_queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
            self._screencast_handler = None
            self.screencast_queue = None

    async def _set_screencast_quality(self, new_quality: int) -> None:
        """Dynamically adjusts CDP screencast JPEG quality (e.g. q60 during video, q100 for crisp text)."""
        new_quality = max(20, min(100, int(new_quality)))
        if new_quality == self.current_screencast_quality:
            return
        self.current_screencast_quality = new_quality
        self.jpeg_quality = new_quality
        if self.cdp and self.screencast_active and self._screencast_handler:
            try:
                # Stop and immediately restart screencast with new quality.
                # Event listener remains attached and receives frames seamlessly.
                await self.cdp.send("Page.stopScreencast")
                await self.cdp.send(
                    "Page.startScreencast",
                    {
                        "format": "jpeg",
                        "quality": new_quality,
                        "everyNthFrame": 1,
                        "maxWidth": self.width,
                        "maxHeight": self.height,
                    },
                )
                logger.info(
                    "Dynamic JPEG quality switched to %d (Video mode: %s)",
                    new_quality,
                    new_quality < self.base_jpeg_quality,
                )
            except Exception as exc:
                logger.debug("Failed updating screencast quality: %s", exc)

    async def send_clipboard_to_amiga(self, text: str) -> bool:
        if not text or not self.running:
            return False
        try:
            payload = text.encode("utf-8")
            pkt = struct.pack(">BI", MSG_CLIPBOARD, len(payload)) + payload
            return await self.send_packet(pkt)
        except Exception as e:
            logger.warning("Error sending clipboard to Amiga: %s", e)
            return False

    async def save_storage_state(self, force: bool = False) -> None:
        if not self.context:
            return
        now = time.monotonic()
        if not force and (now - self._last_storage_save_time) < 15.0:
            return
        async with self._storage_save_lock:
            now2 = time.monotonic()
            if not force and (now2 - self._last_storage_save_time) < 15.0:
                return
            saved = await export_merged_storage_state(self.context, self.storage_state_file)
            if saved:
                self._last_storage_save_time = time.monotonic()
                logger.info("Saved persistent website cookies and storage state to %s", self.storage_state_file)

    def _schedule_storage_save(self, delay: float = 3.0) -> None:
        if not self.running or not self.is_persistent_context or not self.context:
            return
        if self._pending_storage_save_task and not self._pending_storage_save_task.done():
            return

        async def _delayed_save() -> None:
            try:
                await asyncio.sleep(delay)
                await self.save_storage_state(force=True)
            except asyncio.CancelledError:
                pass
            except Exception as e:
                logger.debug("_delayed_save warning: %s", e)

        task = asyncio.create_task(_delayed_save())
        self._pending_storage_save_task = task
        self.background_tasks.add(task)
        task.add_done_callback(self.background_tasks.discard)

    async def _periodic_storage_sync_loop(self) -> None:
        while self.running:
            try:
                await asyncio.sleep(120.0)
                if not self.running:
                    break
                await self.save_storage_state(force=False)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug("Periodic storage sync warning: %s", e)

    # ------------------------------------------------------------------------
    # Real-Time Audio Capture & Streaming Loop (PipeWire / macOS / Windows WASAPI -> Amiga AHI)
    # ------------------------------------------------------------------------
    async def _send_pcm_chunk(self, chunk: bytes, state: Dict[str, int]) -> None:
        if self.client_paused or self.pending_uploads:
            return
        if _FAST_PIXCONV is not None:
            if _FAST_PIXCONV.pcm_s16be_is_silent(chunk, len(chunk), 10) == 1:
                state["silent_streak"] += 1
                return
        else:
            if chunk == b"\x00" * len(chunk):
                state["silent_streak"] += 1
                return
        state["silent_streak"] = 0

        comp = lz4.block.compress(chunk, store_size=False)
        if len(comp) < len(chunk):
            codec = CODEC_LZ4
            payload = comp
        else:
            codec = CODEC_RAW
            payload = chunk

        hdr = STRUCT_MSG_AUDIO.pack(
            MSG_AUDIO,
            AUDIO_SAMPLE_RATE,
            AUDIO_CHANNELS,
            codec,
            len(chunk),
            len(payload),
        )
        await self.send_packet(hdr + payload)
        self.last_audio_time = time.monotonic()
        state["chunks_sent"] += 1
        if state["chunks_sent"] == 1 or state["chunks_sent"] % 50 == 0:
            logger.info("Streamed %d audio chunks to Amiga AHI (latest=%dB)", state["chunks_sent"], len(payload))

    async def _audio_stream_windows_wasapi(self) -> bool:
        """Captures native Windows WASAPI loopback via PyAudioWPatch (zero virtual audio driver required)."""
        import array
        import pyaudiowpatch as pyaudio  # type: ignore

        loop = asyncio.get_running_loop()
        pcm_q: asyncio.Queue = asyncio.Queue(maxsize=32)
        stop_flag = threading.Event()
        resampler: Optional[subprocess.Popen] = None

        def _wasapi_worker() -> None:
            nonlocal resampler
            pa = None
            stream = None
            try:
                pa = pyaudio.PyAudio()
                dev = pa.get_default_wasapi_loopback()
                if not dev:
                    return
                src_rate = int(round(float(dev.get("defaultSampleRate", AUDIO_SAMPLE_RATE))))
                src_ch = max(1, int(dev.get("maxInputChannels", AUDIO_CHANNELS)))
                dev_name = str(dev.get("name", "WASAPI Loopback"))
                need_resample = (src_rate != AUDIO_SAMPLE_RATE or src_ch != AUDIO_CHANNELS)
                frames_per_buf = max(512, int(src_rate * 0.04))

                if need_resample:
                    resampler = subprocess.Popen(
                        [
                            "ffmpeg", "-loglevel", "error",
                            "-f", "s16le", "-ar", str(src_rate), "-ac", str(src_ch), "-i", "-",
                            "-ar", str(AUDIO_SAMPLE_RATE), "-ac", str(AUDIO_CHANNELS),
                            "-f", "s16be", "-",
                        ],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        bufsize=0,
                        creationflags=_SUBPROC_NO_WINDOW,
                    )

                    def _drain_resampled() -> None:
                        buf = bytearray()
                        try:
                            while not stop_flag.is_set() and resampler and resampler.stdout:
                                data = resampler.stdout.read(AUDIO_CHUNK_BYTES)
                                if not data:
                                    break
                                buf.extend(data)
                                while len(buf) >= AUDIO_CHUNK_BYTES:
                                    pkt = bytes(buf[:AUDIO_CHUNK_BYTES])
                                    del buf[:AUDIO_CHUNK_BYTES]
                                    def _put(b=pkt):
                                        if pcm_q.full():
                                            try:
                                                pcm_q.get_nowait()
                                            except asyncio.QueueEmpty:
                                                pass
                                        try:
                                            pcm_q.put_nowait(b)
                                        except asyncio.QueueFull:
                                            pass
                                    loop.call_soon_threadsafe(_put)
                        except Exception:
                            pass

                    threading.Thread(target=_drain_resampled, daemon=True, name="vb_wasapi_resample").start()

                logger.info(
                    "Windows WASAPI loopback active ('%s', %dHz %dch -> %dHz S16BE Stereo)",
                    dev_name, src_rate, src_ch, AUDIO_SAMPLE_RATE,
                )
                stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=src_ch,
                    rate=src_rate,
                    input=True,
                    input_device_index=int(dev["index"]),
                    frames_per_buffer=frames_per_buf,
                )
                direct_buf = bytearray()
                while not stop_flag.is_set() and self.running:
                    raw = stream.read(frames_per_buf, exception_on_overflow=False)
                    if not raw:
                        continue
                    if need_resample and resampler and resampler.stdin:
                        try:
                            resampler.stdin.write(raw)
                            resampler.stdin.flush()
                        except Exception:
                            break
                    else:
                        # Already 44100Hz stereo S16LE -> fast in-place byteswap to S16BE
                        arr = array.array("h")
                        arr.frombytes(raw)
                        arr.byteswap()
                        direct_buf.extend(arr.tobytes())
                        while len(direct_buf) >= AUDIO_CHUNK_BYTES:
                            pkt = bytes(direct_buf[:AUDIO_CHUNK_BYTES])
                            del direct_buf[:AUDIO_CHUNK_BYTES]
                            def _put_direct(b=pkt):
                                if pcm_q.full():
                                    try:
                                        pcm_q.get_nowait()
                                    except asyncio.QueueEmpty:
                                        pass
                                try:
                                    pcm_q.put_nowait(b)
                                except asyncio.QueueFull:
                                    pass
                            loop.call_soon_threadsafe(_put_direct)
            except Exception as exc:
                logger.debug("Windows WASAPI loopback worker ended: %s", exc)
            finally:
                if stream is not None:
                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception:
                        pass
                if pa is not None:
                    try:
                        pa.terminate()
                    except Exception:
                        pass
                if resampler is not None:
                    try:
                        if resampler.stdin:
                            resampler.stdin.close()
                        resampler.terminate()
                    except Exception:
                        pass
                try:
                    loop.call_soon_threadsafe(pcm_q.put_nowait, None)
                except Exception:
                    pass

        worker = threading.Thread(target=_wasapi_worker, daemon=True, name="vb_wasapi_cap")
        worker.start()
        state = {"chunks_sent": 0, "silent_streak": 0}
        try:
            while self.running:
                try:
                    chunk = await asyncio.wait_for(pcm_q.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    chunk = b""
                if self._tabcapture_connected_late():
                    return True
                if chunk is None or not self.running:
                    break
                if chunk:
                    await self._send_pcm_chunk(chunk, state)
        finally:
            stop_flag.set()
        return False

    async def _audio_stream_tabcapture(self) -> bool:
        """Streams silent browser-internal MV3 TabCapture PCM directly to Amiga AHI.
        Returns True if the extension connected and streamed, False if fallback is needed."""
        bridge = self.tab_audio_bridge
        if bridge is None:
            return False
        pcm_q = bridge.attach_consumer(maxsize=24)
        try:
            if not bridge.connected_event.is_set():
                try:
                    await asyncio.wait_for(bridge.connected_event.wait(), timeout=_TABCAPTURE_CONNECT_TIMEOUT)
                except asyncio.TimeoutError:
                    logger.warning(
                        "SilentTabAudioBridge did not connect within %.0fs (branded Chrome/Edge 137+ ignore --load-extension, "
                        "or the PC is slow). Falling back to OS audio capture: on Windows/macOS the sound then plays on the "
                        "host speakers AND on the Amiga. Use Playwright Chromium (python -m playwright install chromium) or "
                        "Ungoogled-Chromium for silent host audio. Will switch to TabCapture automatically if it connects later.",
                        _TABCAPTURE_CONNECT_TIMEOUT,
                    )
                    return False
            if not self.running:
                return True
            logger.info(
                "Silent Browser TabCapture audio active (ws://127.0.0.1:%d -> %dHz S16BE Stereo; host speakers muted)",
                bridge.ws_port,
                AUDIO_SAMPLE_RATE,
            )
            state = {"chunks_sent": 0, "silent_streak": 0}
            while self.running:
                try:
                    chunk = await asyncio.wait_for(pcm_q.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                if not self.running:
                    break
                await self._send_pcm_chunk(chunk, state)
            return True
        finally:
            bridge.detach_consumer(pcm_q)

    def _tabcapture_connected_late(self) -> bool:
        bridge = self.tab_audio_bridge
        return bool(bridge is not None and bridge.connected_event.is_set())

    async def _audio_stream_loop(self) -> None:
        if self.tab_audio_bridge is not None:
            if await self._audio_stream_tabcapture():
                return
            if not self.running:
                return
        switched = await self._audio_stream_os_capture()
        if switched and self.running:
            # The silent TabCapture extension connected after the fallback started: stop the OS capture
            # (which also records the host speakers -> double audio) and use the muted tab stream instead.
            logger.info("SilentTabAudioBridge connected late: switching from OS audio capture to silent TabCapture")
            await self._audio_stream_tabcapture()

    async def _audio_stream_os_capture(self) -> bool:
        """OS-level audio capture fallback. Returns True if it stopped because TabCapture connected late."""
        proc: Optional[asyncio.subprocess.Process] = None
        switched = False
        try:
            unmute_all_browser_sink_inputs()
            if _IS_WINDOWS:
                win_backend, win_dev = _select_windows_audio_backend(self.audio_device)
                if win_backend == "wasapi":
                    return await self._audio_stream_windows_wasapi()
                if win_backend == "dshow" and win_dev:
                    proc = await asyncio.create_subprocess_exec(
                        "ffmpeg", "-loglevel", "error",
                        "-f", "dshow",
                        "-i", f"audio={win_dev}",
                        "-ar", str(AUDIO_SAMPLE_RATE),
                        "-ac", str(AUDIO_CHANNELS),
                        "-f", "s16be",
                        "-",
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL,
                        creationflags=_SUBPROC_NO_WINDOW,
                    )
                    logger.info(
                        "Windows DirectShow audio capture active ('%s' -> %dHz S16BE Stereo)",
                        win_dev,
                        AUDIO_SAMPLE_RATE,
                    )
                else:
                    return False
            elif platform.system() == "Darwin":
                mac_dev = _find_macos_audio_device()
                if not mac_dev:
                    return False
                proc = await asyncio.create_subprocess_exec(
                    "ffmpeg", "-loglevel", "error",
                    "-f", "avfoundation",
                    "-i", f":{mac_dev}",
                    "-ar", str(AUDIO_SAMPLE_RATE),
                    "-ac", str(AUDIO_CHANNELS),
                    "-f", "s16be",
                    "-",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                logger.info(
                    "macOS Audio stream capture active (%s -> %dHz S16BE Stereo)",
                    mac_dev,
                    AUDIO_SAMPLE_RATE,
                )
            else:
                proc = await asyncio.create_subprocess_exec(
                    "parec",
                    f"--device={AUDIO_SINK_NAME}.monitor",
                    "--format=s16be",
                    f"--rate={AUDIO_SAMPLE_RATE}",
                    f"--channels={AUDIO_CHANNELS}",
                    "--latency-msec=45",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                logger.info(
                    "Audio stream capture active (%s.monitor -> %dHz S16BE Stereo)",
                    AUDIO_SINK_NAME,
                    AUDIO_SAMPLE_RATE,
                )
            state = {"chunks_sent": 0, "silent_streak": 0}
            loop_iter = 0
            audio_loop = asyncio.get_running_loop()
            while self.running and proc.stdout:
                chunk = await proc.stdout.readexactly(AUDIO_CHUNK_BYTES)
                if not self.running:
                    break

                loop_iter += 1
                if loop_iter == 1 or loop_iter % 25 == 1:
                    await audio_loop.run_in_executor(None, unmute_all_browser_sink_inputs)
                if self._tabcapture_connected_late():
                    switched = True
                    break

                await self._send_pcm_chunk(chunk, state)
        except asyncio.CancelledError:
            pass
        except asyncio.IncompleteReadError:
            pass
        except Exception as exc:
            logger.debug("Audio capture loop ended: %s", exc)
        finally:
            if proc is not None:
                try:
                    if proc.returncode is None:
                        proc.terminate()
                        await asyncio.wait_for(proc.wait(), timeout=1.0)
                except Exception:
                    try:
                        if proc.returncode is None:
                            proc.kill()
                        await asyncio.wait_for(proc.wait(), timeout=1.0)
                    except Exception:
                        pass
        return switched

    # ------------------------------------------------------------------------
    # Frame Capture & Dirty-Slice LZ4 Streaming Loop
    # ------------------------------------------------------------------------
    async def _capture_jpeg_fast(self) -> Optional[bytes]:
        gen = self._tab_generation
        cdp_ref = self.cdp
        page_ref = self.page
        if self._switching_tab or not self.running or page_ref is None:
            return None
        if cdp_ref is not None:
            try:
                res = await asyncio.wait_for(
                    self._capture_guarded(
                        lambda: cdp_ref.send(
                            "Page.captureScreenshot",
                            {
                                "format": "jpeg",
                                "quality": self.jpeg_quality,
                                "optimizeForSpeed": True,
                            },
                        )
                    ),
                    timeout=2.5,
                )
                b64_data = res.get("data")
                if b64_data:
                    return base64.b64decode(b64_data)
            except Exception as exc:
                logger.debug("CDP screenshot error: %s", exc)
                if self._switching_tab or self._tab_generation != gen or self.cdp is not cdp_ref or not self.running:
                    return None
                exc_str = str(exc)
                if "Not attached to an active page" in exc_str:
                    return None
                if self.screencast_active:
                    if "DirectCDP WebSocket closed" not in exc_str:
                        try:
                            await cdp_ref.send("Page.stopScreencast")
                            res = await asyncio.wait_for(
                                self._capture_guarded(
                                    lambda: cdp_ref.send(
                                        "Page.captureScreenshot",
                                        {
                                            "format": "jpeg",
                                            "quality": self.jpeg_quality,
                                            "optimizeForSpeed": True,
                                        },
                                    )
                                ),
                                timeout=2.0,
                            )
                            b64_data = res.get("data")
                            if b64_data:
                                return base64.b64decode(b64_data)
                        except Exception:
                            pass
                        finally:
                            if (
                                self.screencast_active
                                and not self._switching_tab
                                and self._tab_generation == gen
                                and self.cdp is cdp_ref
                            ):
                                try:
                                    await cdp_ref.send(
                                        "Page.startScreencast",
                                        {
                                            "format": "jpeg",
                                            "quality": self.jpeg_quality,
                                            "everyNthFrame": 1,
                                            "maxWidth": self.width,
                                            "maxHeight": self.height,
                                        },
                                    )
                                except Exception:
                                    pass
                elif (
                    not self._switching_tab
                    and self._tab_generation == gen
                    and self.context
                    and self.page is page_ref
                    and self.is_chromium_engine
                ):
                    try:
                        await asyncio.wait_for(
                            self._attach_direct_cdp(page_ref),
                            timeout=2.0,
                        )
                    except Exception:
                        if self._tab_generation == gen and self.cdp is cdp_ref:
                            self.cdp = None
        if self._switching_tab or self._tab_generation != gen or self.page is not page_ref or page_ref is None or not self.running:
            return None
        try:
            return await asyncio.wait_for(
                self._capture_guarded(
                    lambda: page_ref.screenshot(
                        type="jpeg",
                        quality=self.jpeg_quality,
                        full_page=False,
                        timeout=2000,
                        animations="disabled",
                        caret="initial",
                    )
                ),
                timeout=2.5,
            )
        except Exception:
            return None

    async def _capture_and_send_frame(self, force: bool = False) -> None:
        if not self.running or not self.page or self._switching_tab:
            return
        if self._active_js_dialog is not None:
            return
        gen = self._tab_generation

        # X11 Full-Window Desktop Capture Mode (Xvfb + browser chrome + extension popups)
        if getattr(self, "_x11_display_bytes", None) and _FAST_PIXCONV is not None and _HAS_X11_CAPTURE:
            await self._capture_and_send_x11_desktop(force=force, tab_gen=gen)
            return
        # Windows Win32 Full-Window Desktop Capture Mode (GDI/DWM + browser chrome + extension popups)
        if getattr(self, "_win32_desktop", None) is not None:
            await self._capture_and_send_win32_desktop(force=force, tab_gen=gen)
            return

        # Headless with hidden X11 window: video comes from X11 as H.264 (no screencast drop-outs)
        x11_video = getattr(self, "_x11_video_display_bytes", None)
        if x11_video:
            if self._x11_should_h264():
                if not getattr(self, "_x11_video_active", False):
                    # Pause the screencast while the video comes from X11: Chromium then only
                    # has to draw its window, not also JPEG-encode every frame for CDP.
                    self._x11_video_active = True
                    await self._stop_screencast()
                now = time.monotonic()
                if now - getattr(self, "_last_x11_video_grab", 0.0) < 0.0155:
                    return
                self._last_x11_video_grab = now
                if await self._capture_and_send_x11_h264(x11_video, gen):
                    return
            elif getattr(self, "_x11_video_active", False):
                self._x11_video_active = False
                self.force_full_frame = True
                await self._start_screencast()

        # Prefer CDP screencast (push-based) when available — no request/response overhead
        if self.screencast_active and self.screencast_queue is not None:
            params = None
            while not self.screencast_queue.empty():
                try:
                    nxt = self.screencast_queue.get_nowait()
                    if params is not None:
                        self._ack_screencast_frame(params)
                    params = nxt
                except asyncio.QueueEmpty:
                    break

            if params is not None:
                try:
                    b64_data = params.get("data")
                    self._ack_screencast_frame(params)
                    if b64_data:
                        if self._switching_tab or self._tab_generation != gen:
                            return
                        if await self._try_fast_b64_screencast_send(b64_data, tab_gen=gen):
                            return
                        jpeg_bytes = base64.b64decode(b64_data)
                        await self._encode_and_send_png(jpeg_bytes, self.force_full_frame, tab_gen=gen)
                        return
                except Exception as exc:
                    logger.debug("Screencast frame decode error: %s", exc)

            if self._switching_tab or self._tab_generation != gen:
                return

            # If screencast is active and queue was empty, capture fallback screenshot if:
            # - No initial frame has EVER been sent yet (self.last_frame_hash is None), OR
            # - An explicit full refresh was requested (self.force_full_frame), OR
            # - Video/active interaction is ongoing and CDP screencast hasn't pushed a frame for > 65ms.
            now = time.monotonic()
            is_dynamic = (
                self.is_video_mode
                or self._video_element_playing
                or (now < self.active_until)
            )
            screencast_stalled = is_dynamic and ((now - self.last_screencast_frame_time) >= 0.065)
            needs_frame = self.force_full_frame or (self.last_frame_hash is None) or screencast_stalled
            if not needs_frame:
                return

        if self._switching_tab or self._tab_generation != gen:
            return

        # Fallback to direct fast CDP screenshot (when screencast is not active or frame is forced)
        try:
            jpeg_bytes = await self._capture_jpeg_fast()
            if not jpeg_bytes:
                return
        except Exception as exc:
            logger.debug("Screenshot skipped during navigation: %s", exc)
            return

        if self._switching_tab or self._tab_generation != gen:
            return

        await self._encode_and_send_png(jpeg_bytes, self.force_full_frame, tab_gen=gen)

    def _encode_h264_frame_sync(
        self,
        png_bytes: bytes,
        w: int,
        h: int,
        yuv_buf: ctypes.Array,
    ) -> Optional[bytes]:
        """Decode JPEG -> YUV420P and encode H.264 NAL packet in worker thread."""
        yuv_raw: Optional[Union[bytes, bytearray, memoryview]] = None
        expected_len = (w * h * 3) // 2

        if _FAST_PIXCONV is not None and _HAS_NATIVE_YUV_DECODER:
            try:
                if _FAST_PIXCONV.decode_jpeg_to_yuv420p(png_bytes, len(png_bytes), w, h, yuv_buf) == 0:
                    yuv_raw = memoryview(yuv_buf).cast("B")
            except Exception:
                pass

        if yuv_raw is None and _TURBO_JPEG is not None:
            try:
                yarr, _ = _TURBO_JPEG.decode_to_yuv(png_bytes, pad=1)
                if len(yarr) == expected_len:
                    yuv_raw = memoryview(yarr)
            except Exception:
                pass

        if yuv_raw is None:
            try:
                im = Image.open(io.BytesIO(png_bytes)).convert("YCbCr")
                if im.size != (w, h):
                    im = im.resize((w, h))
                y, cb, cr = im.split()
                y_b = y.tobytes()
                cb_sub = cb.resize((w // 2, h // 2), Image.Resampling.BILINEAR).tobytes()
                cr_sub = cr.resize((w // 2, h // 2), Image.Resampling.BILINEAR).tobytes()
                yuv_raw = y_b + cb_sub + cr_sub
            except Exception:
                pass

        if yuv_raw is None:
            return None

        enc = self._get_h264_encoder(w, h)
        if not enc:
            return None
        return enc.encode_frame(yuv_raw)

    def _ensure_work_buffers(self, width: int, height: int, fmt: int) -> Tuple[int, int]:
        num_px = width * height
        if fmt == FMT_YUV420P:
            bpp = 1
            frame_bytes_len = (num_px * 3) // 2
            if self._yuv_buf is None or len(self._yuv_buf) != frame_bytes_len:
                self._yuv_buf = ctypes.create_string_buffer(frame_bytes_len)
            self._argb_buf = None
            self._rgb565_buf = None
        elif fmt == FMT_RGB565:
            bpp = 2
            frame_bytes_len = num_px * 2
            if self._rgb565_buf is None or len(self._rgb565_buf) != frame_bytes_len:
                self._rgb565_buf = ctypes.create_string_buffer(frame_bytes_len)
            self._argb_buf = None
            self._yuv_buf = None
        else:
            bpp = 4
            frame_bytes_len = num_px * 4
            if self._argb_buf is None or len(self._argb_buf) != frame_bytes_len:
                self._argb_buf = ctypes.create_string_buffer(frame_bytes_len)
            self._rgb565_buf = None
            self._yuv_buf = None

        max_pkt_len = frame_bytes_len + (frame_bytes_len // 255) + 4096
        if self.prev_raw_buf is None or len(self.prev_raw_buf) != frame_bytes_len or self.prev_dims != (width, height):
            self.prev_raw_buf = ctypes.create_string_buffer(frame_bytes_len)
            self.prev_dims = (width, height)
            self._pkt_buf = ctypes.create_string_buffer(max_pkt_len)
        elif self._pkt_buf is None or len(self._pkt_buf) < max_pkt_len:
            self._pkt_buf = ctypes.create_string_buffer(max_pkt_len)
        return bpp, frame_bytes_len

    @staticmethod
    def _encode_b64_frame_sync(
        b64_ascii: bytes,
        width: int,
        height: int,
        pixel_format: int,
        prev_buf: ctypes.Array,
        force_full: bool,
        argb_buf: Optional[ctypes.Array],
        rgb565_buf: Optional[ctypes.Array],
        yuv_buf: Optional[ctypes.Array],
        pkt_buf: Optional[ctypes.Array],
        allow_yuv_rect: bool,
        is_video_mode: bool,
    ) -> Tuple[int, Optional[bytes]]:
        if _FAST_PIXCONV is None or not _HAS_B64_PACKET_ENCODER or pkt_buf is None:
            return -1, None
        work_buf = yuv_buf if pixel_format == FMT_YUV420P else (rgb565_buf if pixel_format == FMT_RGB565 else argb_buf)
        if work_buf is None:
            return -1, None
        lz4_accel = (3 | 0x100) if is_video_mode else 3
        pkt_len = _FAST_PIXCONV.encode_b64_jpeg_to_frame_packet(
            b64_ascii,
            len(b64_ascii),
            width,
            height,
            pixel_format,
            1 if force_full else 0,
            1 if allow_yuv_rect else 0,
            lz4_accel,
            prev_buf,
            work_buf,
            pkt_buf,
            len(pkt_buf),
        )
        if pkt_len == 0:
            return 0, None
        if pkt_len > 0:
            return pkt_len, ctypes.string_at(pkt_buf, pkt_len)
        return pkt_len, None

    async def _try_fast_b64_screencast_send(self, b64_data: str, tab_gen: Optional[int] = None) -> bool:
        """Zero-Python-b64decode/MD5 fast path: decodes Base64 + JPEG + Multi-Rect + LZ4 entirely in C worker."""
        if _FAST_PIXCONV is None or not _HAS_B64_PACKET_ENCODER:
            return False
        gen = self._tab_generation if tab_gen is None else tab_gen
        if self._switching_tab or self._tab_generation != gen or not self.running:
            return True

        t0 = time.monotonic()
        use_mjpeg = (self.codec_mode == "jpeg")
        if use_mjpeg:
            return False
        cur_url = self._cached_page_url if self.page else ""
        is_video_site = _is_video_platform_url(cur_url)
        last_audio = getattr(self, "last_audio_time", 0.0)
        audio_active = (last_audio > 0.0) and (last_audio > t0 - 2.0)
        should_h264 = (
            (self.codec_mode == "h264")
            or (self.stream_mode == "h264")
            or (self.stream_mode == "auto" and (self.is_video_mode or self._video_element_playing or (is_video_site and audio_active)))
        )
        if should_h264:
            return False

        was_h264 = getattr(self, "_was_h264", False)
        force_full = self.force_full_frame or (self.last_frame_hash is None) or was_h264
        last_b64 = getattr(self, "_last_b64_frame", None)
        if not force_full and last_b64 is not None and b64_data == last_b64:
            return True

        w = self.width
        h = self.height
        fmt = self.pixel_format
        prev_dims_before = self.prev_dims
        prev_buf_before = self.prev_raw_buf
        self._ensure_work_buffers(w, h, fmt)
        if prev_buf_before is None or prev_dims_before != (w, h):
            force_full = True

        b64_ascii = b64_data.encode("ascii", errors="ignore")
        loop = asyncio.get_running_loop()
        status_code, header_and_payload = await loop.run_in_executor(
            self._encode_executor,
            self._encode_b64_frame_sync,
            b64_ascii,
            w,
            h,
            fmt,
            self.prev_raw_buf,
            force_full,
            self._argb_buf,
            self._rgb565_buf,
            self._yuv_buf,
            self._pkt_buf,
            self.allow_yuv_rect,
            self.is_video_mode or self._video_element_playing,
        )
        if status_code < 0:
            # e.g. JPEG dimension mismatch during viewport resize -> let Python fallback handle resizing
            return False
        if self._switching_tab or self._tab_generation != gen or not self.running:
            # prev_raw_buf already holds this frame but it is not sent: resync with a full frame
            self.force_full_frame = True
            return True
        self._last_b64_frame = b64_data
        self.force_full_frame = False
        self._was_h264 = False
        if header_and_payload:
            self._frame_seq = getattr(self, "_frame_seq", 0) + 1
            self.last_frame_hash = self._frame_seq.to_bytes(8, "big")
            await self.send_packet(header_and_payload)
            if not hasattr(self, "_total_frames_sent"):
                self._total_frames_sent = 0
            self._total_frames_sent += 1
        elif self.last_frame_hash is None:
            self.last_frame_hash = b"INIT"
        return True

    @staticmethod
    def _encode_x11_frame_sync(
        disp_bytes: bytes,
        width: int,
        height: int,
        pixel_format: int,
        prev_buf: ctypes.Array,
        force_full: bool,
        argb_buf: Optional[ctypes.Array],
        rgb565_buf: Optional[ctypes.Array],
        yuv_buf: Optional[ctypes.Array],
        pkt_buf: Optional[ctypes.Array],
        allow_yuv_rect: bool,
        is_video_mode: bool,
    ) -> Tuple[int, Optional[bytes]]:
        if _FAST_PIXCONV is None or not _HAS_X11_CAPTURE or pkt_buf is None:
            return -1, None
        work_buf = yuv_buf if pixel_format == FMT_YUV420P else (rgb565_buf if pixel_format == FMT_RGB565 else argb_buf)
        if work_buf is None:
            return -1, None
        lz4_accel = (3 | 0x100) if is_video_mode else 3
        pkt_len = _FAST_PIXCONV.x11_capture_to_frame_packet(
            disp_bytes,
            width,
            height,
            pixel_format,
            1 if force_full else 0,
            1 if allow_yuv_rect else 0,
            lz4_accel,
            prev_buf,
            work_buf,
            pkt_buf,
            len(pkt_buf),
        )
        if pkt_len == 0:
            return 0, None
        if pkt_len > 0:
            return pkt_len, ctypes.string_at(pkt_buf, pkt_len)
        return pkt_len, None

    def _encode_x11_h264_frame_sync(self, disp_bytes: bytes, w: int, h: int, yuv_buf: ctypes.Array) -> Optional[bytes]:
        """Grab the X11 browser window as YUV420P and encode one H.264 packet (worker thread)."""
        if _FAST_PIXCONV is None or not _HAS_X11_YUV_CAPTURE:
            return None
        if _FAST_PIXCONV.x11_capture_yuv420p(disp_bytes, w, h, yuv_buf) != 0:
            return None
        enc = self._get_h264_encoder(w, h)
        if not enc:
            return None
        return enc.encode_frame(memoryview(yuv_buf).cast("B"))

    def _x11_should_h264(self) -> bool:
        """Video in headed mode: the X11 picture is what Chromium really draws (the CDP screencast
        drops out for ~270 ms every few seconds on Twitch), so send it through the H.264 encoder
        instead of lossless dirty rects, which need about four times the bandwidth."""
        if not _HAS_X11_YUV_CAPTURE or self.codec_mode == "jpeg":
            return False
        if (self.width % 2) or (self.height % 2):
            return False
        backend = H264LiveStreamEncoder._cached_backend
        if backend is not None and backend[0] == "none":
            return False
        if self.codec_mode == "h264" or self.stream_mode == "h264":
            return True
        return self.stream_mode == "auto" and (self.is_video_mode or self._video_element_playing)

    async def _capture_and_send_x11_h264(self, disp_bytes: bytes, gen: int) -> bool:
        """Send one X11 frame as H.264. True when this tick is handled (sent, or skipped while the
        encoder warms up); False when the caller should fall back to its normal path."""
        w = self.width
        h = self.height
        yuv_len = (w * h * 3) // 2
        if self._yuv_buf is None or len(self._yuv_buf) != yuv_len:
            self._yuv_buf = ctypes.create_string_buffer(yuv_len)
        loop = asyncio.get_running_loop()
        h264_pkt = await loop.run_in_executor(
            self._encode_executor, self._encode_x11_h264_frame_sync, disp_bytes, w, h, self._yuv_buf,
        )
        if self._switching_tab or self._tab_generation != gen or not self.running:
            return True
        if h264_pkt:
            self._x11_h264_misses = 0
            self.force_full_frame = False
            self._was_h264 = True
            self._frame_seq = getattr(self, "_frame_seq", 0) + 1
            self.last_frame_hash = self._frame_seq.to_bytes(8, "big")
            hdr = STRUCT_MSG_FRAME.pack(MSG_FRAME, w, h, FMT_YUV420P, CODEC_H264, len(h264_pkt))
            await self.send_packet(hdr + h264_pkt)
            self._total_h264_frames += 1
            return True
        # No NAL yet (encoder warming up or slow): skip a few ticks rather than mixing in other
        # frames; if it keeps failing, let the caller fall back for this tick.
        self._x11_h264_misses = getattr(self, "_x11_h264_misses", 0) + 1
        return self._x11_h264_misses <= 5

    async def _capture_and_send_x11_desktop(self, force: bool = False, tab_gen: Optional[int] = None) -> None:
        disp_bytes = getattr(self, "_x11_display_bytes", None)
        if not disp_bytes or _FAST_PIXCONV is None or not _HAS_X11_CAPTURE:
            return
        gen = self._tab_generation if tab_gen is None else tab_gen
        if self._switching_tab or self._tab_generation != gen or not self.running:
            return

        now = time.monotonic()
        # Periodically ensure main browser window stays snapped at (0, 0, width, height)
        if now - getattr(self, "_last_x11_win_sync", 0.0) >= 1.5:
            self._last_x11_win_sync = now
            try:
                _FAST_PIXCONV.x11_resize_main_window(disp_bytes, self.width, self.height)
            except Exception:
                pass

        w = self.width
        h = self.height
        fmt = self.pixel_format

        if self._x11_should_h264() and await self._capture_and_send_x11_h264(disp_bytes, gen):
            return

        # Back from H.264 the dirty-rect reference buffer is stale: send a full frame
        force_full = self.force_full_frame or force or (self.last_frame_hash is None) or getattr(self, "_was_h264", False)
        prev_dims_before = self.prev_dims
        prev_buf_before = self.prev_raw_buf
        self._ensure_work_buffers(w, h, fmt)
        if prev_buf_before is None or prev_dims_before != (w, h):
            force_full = True

        loop = asyncio.get_running_loop()
        status_code, header_and_payload = await loop.run_in_executor(
            self._encode_executor,
            self._encode_x11_frame_sync,
            disp_bytes,
            w,
            h,
            fmt,
            self.prev_raw_buf,
            force_full,
            self._argb_buf,
            self._rgb565_buf,
            self._yuv_buf,
            self._pkt_buf,
            self.allow_yuv_rect,
            self.is_video_mode or self._video_element_playing,
        )
        if status_code < 0 or self._switching_tab or self._tab_generation != gen or not self.running:
            return
        self.force_full_frame = False
        self._was_h264 = False
        if header_and_payload:
            self._frame_seq = getattr(self, "_frame_seq", 0) + 1
            self.last_frame_hash = self._frame_seq.to_bytes(8, "big")
            await self.send_packet(header_and_payload)
            if not hasattr(self, "_total_frames_sent"):
                self._total_frames_sent = 0
            self._total_frames_sent += 1
        elif self.last_frame_hash is None:
            self.last_frame_hash = b"X11INIT"

    @staticmethod
    def _encode_win32_rgb_frame_sync(
        win32_bridge: _Win32DesktopBridge,
        width: int,
        height: int,
        pixel_format: int,
        bpp: int,
        prev_buf: ctypes.Array,
        force_full: bool,
        argb_buf: Optional[ctypes.Array],
        rgb565_buf: Optional[ctypes.Array],
        yuv_buf: Optional[ctypes.Array],
        pkt_buf: Optional[ctypes.Array],
        allow_yuv_rect: bool,
        is_video_mode: bool,
    ) -> Optional[bytes]:
        work_buf = yuv_buf if pixel_format == FMT_YUV420P else (rgb565_buf if pixel_format == FMT_RGB565 else argb_buf)
        if _FAST_PIXCONV is not None and _HAS_WIN32_CAPTURE and work_buf is not None and pkt_buf is not None:
            hwnd = win32_bridge._find_browser_hwnd()
            if not hwnd:
                return None
            lz4_accel = (3 | 0x100) if is_video_mode else 3
            pkt_len = _FAST_PIXCONV.win32_capture_to_frame_packet(
                int(hwnd),
                int(win32_bridge.pid),
                width,
                height,
                pixel_format,
                1 if force_full else 0,
                1 if allow_yuv_rect else 0,
                lz4_accel,
                prev_buf,
                work_buf,
                pkt_buf,
                len(pkt_buf),
            )
            if pkt_len == 0:
                return b""
            if pkt_len > 0:
                return ctypes.string_at(pkt_buf, pkt_len)
            return None

        rgb_bytes = win32_bridge.capture_rgb24(width, height)
        if not rgb_bytes or len(rgb_bytes) != width * height * 3:
            return None

        num_pixels = width * height
        work_buf = yuv_buf if pixel_format == FMT_YUV420P else (rgb565_buf if pixel_format == FMT_RGB565 else argb_buf)
        if _FAST_PIXCONV is not None and work_buf is not None:
            if pixel_format == FMT_YUV420P:
                raw_len = (num_pixels * 3) // 2
                _FAST_PIXCONV.rgb24_to_yuv420p(rgb_bytes, work_buf, width, height)
            elif pixel_format == FMT_RGB565:
                raw_len = num_pixels * 2
                _FAST_PIXCONV.rgb24_to_be_rgb565(rgb_bytes, work_buf, num_pixels)
            else:
                raw_len = num_pixels * 4
                _FAST_PIXCONV.rgb24_to_be_argb32(rgb_bytes, work_buf, num_pixels)

            if not force_full and (pixel_format != FMT_YUV420P or allow_yuv_rect):
                rx = ctypes.c_int(0)
                ry = ctypes.c_int(0)
                rw = ctypes.c_int(0)
                rh = ctypes.c_int(0)
                eff_bpp = 1 if pixel_format == FMT_YUV420P else bpp
                changed = _FAST_PIXCONV.find_and_update_dirty_rect(
                    work_buf, prev_buf, width, height, eff_bpp,
                    ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(rw), ctypes.byref(rh),
                )
                if changed == 0:
                    return b""
                rx_v, ry_v, rw_v, rh_v = rx.value, ry.value, rw.value, rh.value
                if rw_v > 0 and rh_v > 0 and (rw_v * rh_v) < (num_pixels * 95) // 100:
                    sub_sz = ((rw_v * rh_v * 3) // 2) if pixel_format == FMT_YUV420P else (rw_v * rh_v * bpp)
                    sub_buf = ctypes.create_string_buffer(sub_sz)
                    if pixel_format == FMT_YUV420P:
                        _FAST_PIXCONV.pack_sub_rect_yuv420p(work_buf, sub_buf, width, height, rx_v, ry_v, rw_v, rh_v)
                    else:
                        _FAST_PIXCONV.pack_sub_rect(work_buf, sub_buf, width, bpp, rx_v, ry_v, rw_v, rh_v)
                    comp = lz4.block.compress(sub_buf.raw, mode="fast", acceleration=3, store_size=False)
                    rhdr = STRUCT_RECT_HDR.pack(rx_v, ry_v, rw_v, rh_v)
                    fhdr = STRUCT_MSG_FRAME.pack(MSG_FRAME, width, height, pixel_format, CODEC_LZ4_RECT, len(rhdr) + len(comp))
                    return fhdr + rhdr + comp
            else:
                ctypes.memmove(prev_buf, work_buf, raw_len)

            comp_full = lz4.block.compress(ctypes.string_at(work_buf, raw_len), mode="fast", acceleration=3, store_size=False)
            fhdr = STRUCT_MSG_FRAME.pack(MSG_FRAME, width, height, pixel_format, CODEC_LZ4, len(comp_full))
            return fhdr + comp_full

        # Pure-Python fallback if fast_pixconv DLL wasn't loaded
        im = Image.frombytes("RGB", (width, height), rgb_bytes).convert("YCbCr")
        y_p, u_p, v_p = im.split()
        raw_yuv = (
            y_p.tobytes()
            + u_p.resize((width // 2, height // 2), Image.Resampling.BILINEAR).tobytes()
            + v_p.resize((width // 2, height // 2), Image.Resampling.BILINEAR).tobytes()
        )
        comp_fb = lz4.block.compress(raw_yuv, mode="fast", acceleration=3, store_size=False)
        fhdr = STRUCT_MSG_FRAME.pack(MSG_FRAME, width, height, FMT_YUV420P, CODEC_LZ4, len(comp_fb))
        return fhdr + comp_fb

    async def _capture_and_send_win32_desktop(self, force: bool = False, tab_gen: Optional[int] = None) -> None:
        w32 = getattr(self, "_win32_desktop", None)
        if w32 is None or not _IS_WINDOWS:
            return
        gen = self._tab_generation if tab_gen is None else tab_gen
        if self._switching_tab or self._tab_generation != gen or not self.running:
            return

        now = time.monotonic()
        if now - getattr(self, "_last_w32_win_sync", 0.0) >= 1.5:
            self._last_w32_win_sync = now
            w32.resize_window(self.width, self.height)

        w = self.width
        h = self.height
        fmt = self.pixel_format
        force_full = self.force_full_frame or force or (self.last_frame_hash is None)
        prev_dims_before = self.prev_dims
        prev_buf_before = self.prev_raw_buf
        bpp, _ = self._ensure_work_buffers(w, h, fmt)
        if prev_buf_before is None or prev_dims_before != (w, h):
            force_full = True

        loop = asyncio.get_running_loop()
        pkt = await loop.run_in_executor(
            self._encode_executor,
            self._encode_win32_rgb_frame_sync,
            w32,
            w,
            h,
            fmt,
            bpp,
            self.prev_raw_buf,
            force_full,
            self._argb_buf,
            self._rgb565_buf,
            self._yuv_buf,
            self._pkt_buf,
            self.allow_yuv_rect,
            self.is_video_mode or self._video_element_playing,
        )
        if pkt is None or self._switching_tab or self._tab_generation != gen or not self.running:
            return
        self.force_full_frame = False
        self._was_h264 = False
        if len(pkt) > 0:
            self._frame_seq = getattr(self, "_frame_seq", 0) + 1
            self.last_frame_hash = self._frame_seq.to_bytes(8, "big")
            await self.send_packet(pkt)
            if not hasattr(self, "_total_frames_sent"):
                self._total_frames_sent = 0
            self._total_frames_sent += 1
        elif self.last_frame_hash is None:
            self.last_frame_hash = b"W32INIT"

    async def _encode_and_send_png(self, png_bytes: bytes, force: bool = False, tab_gen: Optional[int] = None) -> None:
        """Decode PNG/JPEG, run dirty-region detection, LZ4 compress, and send to Amiga."""
        gen = self._tab_generation if tab_gen is None else tab_gen
        if self._switching_tab or self._tab_generation != gen or not self.running:
            return

        t0 = time.monotonic()
        w = self.width
        h = self.height
        fmt = self.pixel_format

        # Use Motion-JPEG only if explicitly requested via @CODEC:jpeg / @CODEC:mjpeg.
        # Otherwise default to LZ4 dirty-slice streaming which is 100x faster for the Amiga CPU!
        use_mjpeg = (self.codec_mode == "jpeg")
        cur_url = self._cached_page_url if (not use_mjpeg and self.page) else ""
        is_video_site = _is_video_platform_url(cur_url)
        last_audio = getattr(self, "last_audio_time", 0.0)
        audio_active = (last_audio > 0.0) and (last_audio > t0 - 2.0)
        # Emit H.264 video stream when in video stream mode, on video sites or when requested
        should_h264 = (not use_mjpeg) and (
            (self.codec_mode == "h264")
            or (self.stream_mode == "h264")
            or (self.stream_mode == "auto" and (self.is_video_mode or self._video_element_playing or (is_video_site and audio_active)))
        )

        was_h264 = getattr(self, "_was_h264", False)
        force_full = self.force_full_frame or force or (self.last_frame_hash is None) or (not should_h264 and was_h264)

        digest: Optional[bytes] = None
        if not should_h264:
            digest = hashlib.md5(png_bytes).digest()
            if not force_full and digest == self.last_frame_hash:
                return

        if use_mjpeg:
            if self._switching_tab or self._tab_generation != gen or not self.running:
                return
            self.last_frame_hash = digest
            self.force_full_frame = False
            self._was_h264 = False
            hdr = STRUCT_MSG_FRAME.pack(
                MSG_FRAME,
                w,
                h,
                FMT_ARGB32,
                CODEC_JPEG,
                len(png_bytes),
            )
            await self.send_packet(hdr + png_bytes)
            return

        if should_h264:
            yuv_len = (w * h * 3) // 2
            if self._yuv_buf is None or len(self._yuv_buf) != yuv_len:
                self._yuv_buf = ctypes.create_string_buffer(yuv_len)
            loop = asyncio.get_running_loop()
            h264_pkt = await loop.run_in_executor(
                self._encode_executor,
                self._encode_h264_frame_sync,
                png_bytes,
                w,
                h,
                self._yuv_buf,
            )
            if self._switching_tab or self._tab_generation != gen or not self.running:
                return
            if h264_pkt:
                self.force_full_frame = False
                self.last_frame_hash = b"H264"
                self._was_h264 = True
                hdr = STRUCT_MSG_FRAME.pack(
                    MSG_FRAME,
                    w,
                    h,
                    FMT_YUV420P,
                    CODEC_H264,
                    len(h264_pkt),
                )
                await self.send_packet(hdr + h264_pkt)
                self._total_h264_frames += 1
                if (self._total_h264_frames % 50) == 1:
                    logger.info("Sent H.264 video frame #%d: len=%d (%dx%d via VA-API/libx264)",
                                self._total_h264_frames, len(h264_pkt), w, h)
                return
            # Fallback to LZ4 if H.264 encoder produced no frame yet
            digest = hashlib.md5(png_bytes).digest()
            if was_h264:
                force_full = True

        prev_dims_before = self.prev_dims
        prev_buf_before = self.prev_raw_buf
        bpp, _ = self._ensure_work_buffers(w, h, fmt)
        if prev_buf_before is None or prev_dims_before != (w, h):
            force_full = True

        t_decode = time.monotonic()
        loop = asyncio.get_running_loop()
        header_and_payload = await loop.run_in_executor(
            self._encode_executor,
            self._encode_frame_or_slice_sync,
            png_bytes,
            w,
            h,
            fmt,
            bpp,
            self.prev_raw_buf,
            force_full,
            self._argb_buf,
            self._rgb565_buf,
            self._yuv_buf,
            self._pkt_buf,
            self.allow_yuv_rect,
            self.is_video_mode or self._video_element_playing,
        )
        if self._switching_tab or self._tab_generation != gen or not self.running:
            # prev_raw_buf already holds this frame but it is not sent: resync with a full frame
            self.force_full_frame = True
            return
        self.last_frame_hash = digest
        self.force_full_frame = False
        self._was_h264 = False
        t_encode = time.monotonic()
        if header_and_payload:
            await self.send_packet(header_and_payload)
            if not hasattr(self, '_total_frames_sent'):
                self._total_frames_sent = 0
            self._total_frames_sent += 1
            if self._total_frames_sent <= 10 or (self._total_frames_sent % 30) == 0:
                logger.info("Sent frame #%d to Amiga: len=%d (dims=%dx%d, fmt=%d, force=%s)",
                            self._total_frames_sent, len(header_and_payload), w, h, fmt, force_full)
        t_send = time.monotonic()

        # Log per-frame timing every 5 seconds to find the bottleneck
        now2 = time.monotonic()
        if not hasattr(self, '_perf_log_time'):
            self._perf_log_time = now2
            self._perf_times = []
        if now2 - self._perf_log_time >= 5.0:
            self._perf_times.append((t_decode - t0, t_encode - t_decode, t_send - t_encode, t_send - t0))
            if len(self._perf_times) >= 30:
                avg_decode = sum(x[0] for x in self._perf_times) / len(self._perf_times)
                avg_encode = sum(x[1] for x in self._perf_times) / len(self._perf_times)
                avg_send = sum(x[2] for x in self._perf_times) / len(self._perf_times)
                avg_total = sum(x[3] for x in self._perf_times) / len(self._perf_times)
                logger.info("Frame timing (ms): decode=%.1f encode=%.1f send=%.1f total=%.1f (target=33ms)",
                            avg_decode * 1000, avg_encode * 1000, avg_send * 1000, avg_total * 1000)
                self._perf_times = []
                self._perf_log_time = now2

    @staticmethod
    def _encode_frame_or_slice_sync(
        jpeg_bytes: bytes,
        width: int,
        height: int,
        pixel_format: int,
        bpp: int,
        prev_buf: ctypes.Array,
        force_full: bool,
        argb_buf: Optional[ctypes.Array] = None,
        rgb565_buf: Optional[ctypes.Array] = None,
        yuv_buf: Optional[ctypes.Array] = None,
        pkt_buf: Optional[ctypes.Array] = None,
        allow_yuv_rect: bool = False,
        is_video_mode: bool = False,
    ) -> Optional[bytes]:
        try:
            # 1. Ultra-Fast C-Native Pipeline (libturbojpeg SIMD + AVX2 dirty-rect + liblz4 in a single C call)
            if _FAST_PIXCONV is not None and _HAS_NATIVE_PACKET_ENCODER and pkt_buf is not None:
                work_buf = yuv_buf if pixel_format == FMT_YUV420P else (rgb565_buf if pixel_format == FMT_RGB565 else argb_buf)
                if work_buf is not None:
                    lz4_accel = (3 | 0x100) if is_video_mode else 3
                    pkt_len = _FAST_PIXCONV.encode_jpeg_to_frame_packet(
                        jpeg_bytes,
                        len(jpeg_bytes),
                        width,
                        height,
                        pixel_format,
                        1 if force_full else 0,
                        1 if allow_yuv_rect else 0,
                        lz4_accel,
                        prev_buf,
                        work_buf,
                        pkt_buf,
                        len(pkt_buf),
                    )
                    if pkt_len == 0:
                        return None
                    if pkt_len > 0:
                        return ctypes.string_at(pkt_buf, pkt_len)

            raw_bytes: Optional[bytes] = None
            if _TURBO_JPEG is not None:
                try:
                    jw, jh, jsub, _ = _TURBO_JPEG.decode_header(jpeg_bytes)
                    if jw == width and jh == height:
                        if pixel_format == FMT_YUV420P and jsub == TJSAMP_420:
                            # Direct hardware-SIMD planar YUV420 extraction (skips RGB conversion completely!)
                            # MUST pass pad=1 so row stride has NO alignment padding, exactly matching
                            # the Amiga client's (w * h * 3) // 2 planar layout!
                            yuv_arr, _ = _TURBO_JPEG.decode_to_yuv(jpeg_bytes, pad=1)
                            expected_len = (width * height * 3) // 2
                            if len(yuv_arr) == expected_len:
                                raw_bytes = yuv_arr.tobytes()
                        else:
                            rgb_arr = _TURBO_JPEG.decode(jpeg_bytes, pixel_format=TJPF_RGB)
                            raw_rgb = rgb_arr.tobytes()
                            num_pixels = width * height
                            if pixel_format == FMT_RGB565:
                                if rgb565_buf is None or len(rgb565_buf) != num_pixels * 2:
                                    rgb565_buf = ctypes.create_string_buffer(num_pixels * 2)
                                if _FAST_PIXCONV is not None:
                                    _FAST_PIXCONV.rgb24_to_be_rgb565(raw_rgb, rgb565_buf, num_pixels)
                                    raw_bytes = rgb565_buf.raw
                            elif pixel_format == FMT_ARGB32:
                                if argb_buf is None or len(argb_buf) != num_pixels * 4:
                                    argb_buf = ctypes.create_string_buffer(num_pixels * 4)
                                if _FAST_PIXCONV is not None:
                                    _FAST_PIXCONV.rgb24_to_be_argb32(raw_rgb, argb_buf, num_pixels)
                                    raw_bytes = argb_buf.raw
                            elif pixel_format == FMT_YUV420P:
                                if yuv_buf is None or len(yuv_buf) != (num_pixels * 3) // 2:
                                    yuv_buf = ctypes.create_string_buffer((num_pixels * 3) // 2)
                                if _FAST_PIXCONV is not None:
                                    _FAST_PIXCONV.rgb24_to_yuv420p(raw_rgb, yuv_buf, width, height)
                                    raw_bytes = yuv_buf.raw
                except Exception:
                    raw_bytes = None

            if raw_bytes is None:
                img = Image.open(io.BytesIO(jpeg_bytes))
                raw_bytes = image_to_big_endian_pixels(
                    img, width, height, pixel_format, argb_buf, rgb565_buf, yuv_buf
                )

            if pixel_format == FMT_YUV420P and not allow_yuv_rect:
                # 12 bpp Planar YUV420: Stream Y, U, V planes compressed with LZ4
                if not force_full and prev_buf is not None and len(prev_buf) == len(raw_bytes):
                    if prev_buf.raw == raw_bytes:
                        return None
                if prev_buf is not None and len(prev_buf) == len(raw_bytes):
                    ctypes.memmove(prev_buf, raw_bytes, len(raw_bytes))
                compressed = lz4.block.compress(raw_bytes, store_size=False)
                hdr = STRUCT_MSG_FRAME.pack(
                    MSG_FRAME,
                    width,
                    height,
                    pixel_format,
                    CODEC_LZ4,
                    len(compressed),
                )
                return hdr + compressed

            if not force_full and _FAST_PIXCONV is not None:
                rx = ctypes.c_int(0)
                ry = ctypes.c_int(0)
                rw = ctypes.c_int(0)
                rh = ctypes.c_int(0)
                changed = _FAST_PIXCONV.find_and_update_dirty_rect(
                    raw_bytes,
                    prev_buf,
                    width,
                    height,
                    bpp,
                    ctypes.byref(rx),
                    ctypes.byref(ry),
                    ctypes.byref(rw),
                    ctypes.byref(rh),
                )
                if changed == 0:
                    return None
                rx_val = rx.value
                ry_val = ry.value
                rw_val = rw.value
                rh_val = rh.value

                # 2D Bounding Box optimization: If changed area is < 85% of total viewport, send CODEC_LZ4_RECT!
                if 0 < rw_val <= width and 0 < rh_val <= height and (rw_val * rh_val < int(width * height * 0.85)):
                    if pixel_format == FMT_YUV420P and hasattr(_FAST_PIXCONV, "pack_sub_rect_yuv420p"):
                        pack_buf = ctypes.create_string_buffer((rw_val * rh_val * 3) // 2)
                        _FAST_PIXCONV.pack_sub_rect_yuv420p(raw_bytes, pack_buf, width, height, rx_val, ry_val, rw_val, rh_val)
                    else:
                        pack_buf = ctypes.create_string_buffer(rw_val * rh_val * bpp)
                        _FAST_PIXCONV.pack_sub_rect(raw_bytes, pack_buf, width, bpp, rx_val, ry_val, rw_val, rh_val)
                    comp_rect = lz4.block.compress(pack_buf.raw, store_size=False)
                    rect_payload = STRUCT_RECT_HDR.pack(rx_val, ry_val, rw_val, rh_val) + comp_rect
                    hdr = STRUCT_MSG_FRAME.pack(
                        MSG_FRAME,
                        width,
                        height,
                        pixel_format,
                        CODEC_LZ4_RECT,
                        len(rect_payload),
                    )
                    return hdr + rect_payload
            else:
                ctypes.memmove(prev_buf, raw_bytes, len(raw_bytes))

            compressed = lz4.block.compress(raw_bytes, store_size=False)
            hdr = STRUCT_MSG_FRAME.pack(
                MSG_FRAME,
                width,
                height,
                pixel_format,
                CODEC_LZ4,
                len(compressed),
            )
            return hdr + compressed
        except Exception as exc:
            logger.error("Frame encoding error: %s", exc)
            return None

    async def _frame_stream_loop(self) -> None:
        interval = 1.0 / float(self.target_fps)
        await self._capture_and_send_frame(force=True)

        idle_ticks = 0
        frames_sent = 0
        frames_in_sec = 0
        fps_report_time = time.monotonic()
        while self.running:
            if time.monotonic() < self.pause_frames_until:
                await asyncio.sleep(0.04)
                continue
            if self._switching_tab:
                await asyncio.sleep(0.02)
                continue
            if self.pending_downloads and any(not f.done() for f in self.pending_downloads.values()):
                await asyncio.sleep(0.04)
                continue
            # The Amiga client is blocked in a modal requester (upload/download/password dialog) or
            # iconified and is not reading the socket. Keep streaming and the TCP buffer fills up,
            # drain() times out after 10 s and the whole session is dropped.
            if self.client_paused or self.client_video_paused or self.pending_uploads:
                await asyncio.sleep(0.05)
                continue

            now_tick = time.monotonic()
            if now_tick - self._sec_start_time >= 1.0:
                self._frames_last_sec = frames_in_sec
                frames_in_sec = 0
                self._sec_start_time = now_tick

            # Dynamic Video Detection:
            # 1. Real audio streaming active (paired with video-platform URL or <video> playback)
            last_audio = getattr(self, "last_audio_time", 0.0)
            audio_active = (last_audio > 0.0) and (last_audio > now_tick - 2.0)

            # 2. Page URL check (YouTube watch page, Twitch, video platforms)
            cur_url = self._cached_page_url if self.page else ""
            is_video_site = _is_video_platform_url(cur_url)

            # 3. Query HTML5 <video> element playback state asynchronously every 0.6 seconds (non-overlapping)
            if self.page and not self._switching_tab and not self._video_eval_in_flight and (now_tick - self._last_video_eval_time) >= 0.6:
                self._last_video_eval_time = now_tick
                self._video_eval_in_flight = True
                target_page = self.page
                eval_gen = self._tab_generation
                is_vid_site = is_video_site
                async def _eval_video(tp=target_page, eg=eval_gen, vs=is_vid_site):
                    try:
                        if (
                            not tp
                            or not self.running
                            or self._switching_tab
                            or self._tab_generation != eg
                            or self.page is not tp
                        ):
                            return
                        check_js = """(isVideoSite) => {
                            try {
                                const vw = window.innerWidth || 1280;
                                const vh = window.innerHeight || 720;
                                const checkRoot = (root) => {
                                    if (!root || !root.querySelectorAll) return false;
                                    for (const v of root.querySelectorAll('video')) {
                                        if (!v.paused && !v.ended && v.readyState >= 2) {
                                            const r = v.getBoundingClientRect ? v.getBoundingClientRect() : null;
                                            if (!r) {
                                                if (isVideoSite) return true;
                                                continue;
                                            }
                                            if (isVideoSite) {
                                                if (r.width >= 32 && r.height >= 32) return true;
                                            } else {
                                                const visible = (r.bottom > 0 && r.top < vh && r.right > 0 && r.left < vw);
                                                const hasAudio = (!v.muted && v.volume > 0);
                                                if (visible && ((hasAudio && r.width >= 200 && r.height >= 120) || (r.width >= 640 && r.height >= 360))) {
                                                    return true;
                                                }
                                            }
                                        }
                                    }
                                    for (const el of root.querySelectorAll('*')) {
                                        if (el.shadowRoot && checkRoot(el.shadowRoot)) return true;
                                    }
                                    return false;
                                };
                                if (checkRoot(document)) return true;
                                const yt = document.getElementById('movie_player');
                                if (yt && typeof yt.getPlayerState === 'function') {
                                    const st = yt.getPlayerState();
                                    if (st === 1 || st === 3) return true;
                                }
                            } catch (e) {}
                            return false;
                        }"""
                        is_playing = False
                        if isinstance(self.cdp, DirectCDPSession) and self.cdp.connected:
                            is_playing = bool(await self._safe_eval(check_js, vs, timeout=0.35, default=False))
                        else:
                            max_frames = 6 if vs else 3
                            frames = list(getattr(tp, "frames", None) or [])[:max_frames]
                            if not frames:
                                frames = [tp]
                            for frame in frames:
                                if (
                                    not self.running
                                    or self._switching_tab
                                    or self._tab_generation != eg
                                    or self.page is not tp
                                ):
                                    return
                                try:
                                    res = await asyncio.wait_for(frame.evaluate(check_js, vs), timeout=0.35)
                                    if res:
                                        is_playing = True
                                        break
                                except Exception:
                                    pass
                        if (
                            self.running
                            and not self._switching_tab
                            and self._tab_generation == eg
                            and self.page is tp
                        ):
                            self._video_element_playing = bool(is_playing)
                    except Exception:
                        pass
                    finally:
                        self._video_eval_in_flight = False
                t_vid = asyncio.create_task(_eval_video())
                self.background_tasks.add(t_vid)
                t_vid.add_done_callback(self.background_tasks.discard)

            video_active = self._video_element_playing or (is_video_site and audio_active)
            if video_active:
                self._last_video_state_time = now_tick
                if not self.is_video_mode:
                    self.is_video_mode = True
                    logger.info("Video playback detected (audio=%s, elem=%s, site=%s) -> Entering Video Stream mode",
                                audio_active, self._video_element_playing, is_video_site)
                    try:
                        await self._set_screencast_quality(self.video_jpeg_quality)
                    except Exception:
                        pass
            elif self.is_video_mode:
                # Video ended/paused; wait 3.0s of static/quiet before restoring crisp high quality (e.g. q80)
                if (now_tick - self._last_video_state_time) >= 3.0:
                    self.is_video_mode = False
                    logger.info("Video playback ended/idle -> Restoring standard browsing mode")
                    try:
                        await self._set_screencast_quality(self.base_jpeg_quality)
                    except Exception:
                        pass
            elif (
                self._h264_encoder is not None
                and self.stream_mode != "h264"
                and self.codec_mode != "h264"
                and (now_tick - self._last_video_state_time) >= 10.0
            ):
                logger.info("Video idle for 10s -> stopping H.264 encoder subprocess to reclaim RAM")
                self._h264_encoder.stop()
                self._h264_encoder = None

            t0 = time.monotonic()
            forced = self.force_frame_event.is_set()
            if forced:
                self.force_frame_event.clear()
                idle_ticks = 0

            prev_hash = self.last_frame_hash
            try:
                await self._capture_and_send_frame(force=forced)
            except Exception as frame_exc:
                logger.debug("Frame capture warning (session kept alive): %s", frame_exc)
                await asyncio.sleep(0.05)

            # A frame was actually sent if the content hash changed
            if self.last_frame_hash != prev_hash:
                frames_sent += 1
                frames_in_sec += 1
                idle_ticks = 0
            else:
                now_loop = time.monotonic()
                if (
                    self.is_video_mode
                    or self._video_element_playing
                    or now_loop < self.active_until
                ):
                    idle_ticks = 0
                else:
                    idle_ticks += 1

            elapsed = time.monotonic() - t0
            # When page has been static for > 5 frames, back off to 6 FPS to save Pi 4 CPU,
            # while waking up instantly (0ms) on user input or animation
            cur_interval = interval if idle_ticks < 6 else 0.16
            wait_time = cur_interval - elapsed
            if wait_time > 0.001:
                try:
                    await asyncio.wait_for(self.force_frame_event.wait(), timeout=wait_time)
                except asyncio.TimeoutError:
                    pass
            else:
                # Cooperatively yield if behind schedule without adding artificial delays
                await asyncio.sleep(0)

            # Log actual FPS every 5 seconds
            now = time.monotonic()
            if now - fps_report_time >= 5.0:
                actual_fps = frames_sent / (now - fps_report_time)
                logger.info("Streaming FPS: %.1f (target=%d, idle_ticks=%d, format=%s)",
                            actual_fps, self.target_fps, idle_ticks,
                            "YUV420P" if self.pixel_format == FMT_YUV420P else
                            "RGB565" if self.pixel_format == FMT_RGB565 else "ARGB32")
                frames_sent = 0
                fps_report_time = now

    # ------------------------------------------------------------------------
    # Native AmigaOS 4 Right-Click Context Menu Target Inspection
    # ------------------------------------------------------------------------
    async def _send_native_context_menu(self, cx: int, cy: int) -> None:
        """Inspects the DOM element at (cx, cy) and sends MSG_CONTEXT_MENU to open AmigaOS 4 popupmenu.class."""
        self.pause_frames_until = time.monotonic() + 1.2
        link_url = ""
        link_text = ""
        media_url = ""
        if self.page:
            try:
                info = await asyncio.wait_for(
                    self.page.evaluate(
                        """([x, y]) => {
                            const probePoints = [
                                [0, 0], [0, -3], [0, 3], [-4, 0], [4, 0],
                                [-4, -4], [4, -4], [-4, 4], [4, 4],
                                [0, -7], [0, 7], [-8, 0], [8, 0],
                                [-12, 0], [12, 0], [-16, 0], [16, 0]
                            ];
                            let foundA = null;
                            let foundImg = null;
                            let foundMedia = null;

                            for (const [dx, dy] of probePoints) {
                                const px = Math.max(0, x + dx);
                                const py = Math.max(0, y + dy);
                                let el = document.elementFromPoint(px, py);
                                if (!el) continue;
                                while (el && el.shadowRoot && el.shadowRoot.elementFromPoint) {
                                    const inner = el.shadowRoot.elementFromPoint(px, py);
                                    if (!inner || inner === el) break;
                                    el = inner;
                                }
                                if (!foundA) {
                                    const a = el.closest ? el.closest('a[href], a[xlink\\\\:href], [role="link"]') : (el.tagName === 'A' ? el : null);
                                    if (a) {
                                        let h = '';
                                        if (typeof a.href === 'string' && a.href) h = a.href;
                                        else if (a.href && typeof a.href.baseVal === 'string') h = a.href.baseVal;
                                        else h = a.getAttribute('href') || a.getAttribute('xlink:href') || '';
                                        if (h && !h.startsWith('javascript:')) foundA = a;
                                    }
                                    if (!foundA && el.closest) {
                                        const ytCard = el.closest('ytd-thumbnail, yt-thumbnail-view-model, ytd-rich-item-renderer, ytd-video-renderer, ytd-compact-video-renderer, ytd-grid-video-renderer, ytd-reel-item-renderer, yt-lockup-view-model, ytm-video-with-context-renderer, ytm-media-item');
                                        if (ytCard && ytCard.querySelector) {
                                            const ya = ytCard.querySelector('a#thumbnail[href*="/watch"], a#thumbnail[href*="/shorts/"], a#video-title-link[href], a[href*="/watch?v="], a[href*="/shorts/"]');
                                            if (ya) foundA = ya;
                                        }
                                    }
                                }
                                if (!foundImg) {
                                    const img = (el.tagName === 'IMG') ? el : (el.closest ? el.closest('img[src]') : null);
                                    if (img && (img.currentSrc || img.src)) foundImg = img;
                                }
                                if (!foundMedia) {
                                    const media = el.closest ? el.closest('video,audio,source') : null;
                                    if (media) foundMedia = media;
                                }
                                if (foundA) break;
                            }

                            let linkHref = '';
                            let linkLabel = '';
                            if (foundA) {
                                let rawHref = '';
                                if (typeof foundA.href === 'string' && foundA.href) {
                                    rawHref = foundA.href;
                                } else if (foundA.href && typeof foundA.href.baseVal === 'string') {
                                    rawHref = foundA.href.baseVal;
                                } else {
                                    rawHref = foundA.getAttribute('href') || foundA.getAttribute('xlink:href') || '';
                                }
                                try {
                                    linkHref = new URL(rawHref, document.baseURI).href;
                                } catch (e) {
                                    linkHref = rawHref;
                                }
                                linkLabel = (foundA.innerText || foundA.textContent || foundA.getAttribute('title') || foundA.getAttribute('aria-label') || linkHref || '').trim().replace(/\\s+/g, ' ').slice(0, 72);
                            }

                            let mSrc = '';
                            if (foundImg) {
                                mSrc = foundImg.currentSrc || foundImg.src || '';
                            } else if (foundMedia) {
                                mSrc = foundMedia.currentSrc || foundMedia.src || '';
                                if (!mSrc && foundMedia.querySelector) {
                                    const s = foundMedia.querySelector('source[src]');
                                    if (s) mSrc = s.src || '';
                                }
                            }
                            if (mSrc) {
                                try {
                                    mSrc = new URL(mSrc, document.baseURI).href;
                                } catch (e) {}
                            }
                            let isEditable = false;
                            try {
                                let targetEl = document.elementFromPoint(x, y);
                                let targetDoc = document;
                                let hostFrame = null;
                                let fx = x, fy = y;
                                for (let i = 0; i < 6 && targetEl; i++) {
                                    if (targetEl.shadowRoot && targetEl.shadowRoot.elementFromPoint) {
                                        const inner = targetEl.shadowRoot.elementFromPoint(fx, fy);
                                        if (inner && inner !== targetEl) { targetEl = inner; continue; }
                                    }
                                    if (targetEl.tagName === 'IFRAME') {
                                        const cd = targetEl.contentDocument || (targetEl.contentWindow && targetEl.contentWindow.document);
                                        if (!cd) break;
                                        const r = targetEl.getBoundingClientRect();
                                        fx -= r.left; fy -= r.top;
                                        hostFrame = targetEl;
                                        targetDoc = cd;
                                        targetEl = cd.elementFromPoint(fx, fy);
                                        continue;
                                    }
                                    break;
                                }
                                if (targetEl) {
                                    const tag = (targetEl.tagName || '').toUpperCase();
                                    if (tag === 'INPUT' || tag === 'TEXTAREA' || targetEl.isContentEditable || (targetDoc && targetDoc.designMode === 'on')) {
                                        isEditable = true;
                                        const needsFocus = (hostFrame && document.activeElement !== hostFrame) || (targetDoc.activeElement !== targetEl);
                                        if (needsFocus) {
                                            if (hostFrame && typeof hostFrame.focus === 'function') {
                                                hostFrame.focus({ preventScroll: true });
                                            }
                                            if (typeof targetEl.focus === 'function') {
                                                targetEl.focus({ preventScroll: true });
                                            }
                                            if ((targetEl.isContentEditable || (targetDoc && targetDoc.designMode === 'on')) && targetDoc.getSelection) {
                                                const sel = targetDoc.getSelection();
                                                if (sel && sel.rangeCount === 0) {
                                                    const r = targetDoc.caretRangeFromPoint ? targetDoc.caretRangeFromPoint(fx, fy) : null;
                                                    if (r) {
                                                        sel.addRange(r);
                                                    } else {
                                                        const nr = targetDoc.createRange();
                                                        nr.selectNodeContents(targetEl);
                                                        nr.collapse(false);
                                                        sel.addRange(nr);
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            } catch (e) {}

                            return { linkHref, linkLabel, mSrc, isEditable };
                        }""",
                        [cx, cy],
                    ),
                    timeout=1.0,
                )
                is_editable = False
                if isinstance(info, dict):
                    link_url = str(info.get("linkHref") or "")
                    link_text = str(info.get("linkLabel") or "")
                    media_url = str(info.get("mSrc") or "")
                    is_editable = bool(info.get("isEditable", False))
            except Exception as exc:
                is_editable = False
                logger.warning("Context menu target inspection warning at (%d, %d): %s", cx, cy, exc)

            if not is_editable and not link_url and self.last_hover_url:
                link_url = self.last_hover_url
                logger.info("Using last_hover_url fallback for context menu: %s", link_url)
                if not link_text:
                    link_text = link_url.split("/")[-1] or link_url

        logger.info(
            "Sending Native AmigaOS 4 Context Menu for (%d, %d): link=%r text=%r media=%r",
            cx, cy, link_url, link_text, media_url,
        )
        link_b = link_url.encode("utf-8", errors="replace")[:511].ljust(512, b"\x00")
        text_b = link_text.encode("latin-1", errors="replace")[:127].ljust(128, b"\x00")
        media_b = media_url.encode("utf-8", errors="replace")[:511].ljust(512, b"\x00")
        pkt = STRUCT_MSG_CTX_MENU.pack(MSG_CONTEXT_MENU, link_b, text_b, media_b)
        await self.send_packet(pkt)

    # ------------------------------------------------------------------------
    # Input & Control Channel Reader (Amiga -> Server)
    # ------------------------------------------------------------------------
    async def _input_read_loop(self) -> None:
        while self.running:
            try:
                type_byte = await self.reader.readexactly(1)
            except (asyncio.IncompleteReadError, ConnectionResetError):
                logger.info("Client closed connection.")
                break
            except Exception as exc:
                logger.error("Socket read error: %s", exc)
                break

            msg_type = type_byte[0]
            if msg_type == MSG_INPUT:
                try:
                    body = await self.reader.readexactly(STRUCT_MSG_INPUT_BODY.size)
                except asyncio.IncompleteReadError:
                    break
                event_type, x, y, delta_y, key_code, raw_text = STRUCT_MSG_INPUT_BODY.unpack(body)
                if event_type == INPUT_WHEEL:
                    pkt_len = 1 + STRUCT_MSG_INPUT_BODY.size
                    buf = getattr(self.reader, "_buffer", None)
                    while buf is not None and len(buf) >= pkt_len and buf[0] == MSG_INPUT and buf[1] == INPUT_WHEEL:
                        try:
                            nxt = await self.reader.readexactly(pkt_len)
                            _, nx, ny, ndy, _, _ = STRUCT_MSG_INPUT_BODY.unpack(nxt[1:])
                            x, y = nx, ny
                            delta_y += ndy
                        except Exception:
                            break
                elif event_type == INPUT_MOUSE_MOVE:
                    pkt_len = 1 + STRUCT_MSG_INPUT_BODY.size
                    buf = getattr(self.reader, "_buffer", None)
                    while buf is not None and len(buf) >= pkt_len and buf[0] == MSG_INPUT and buf[1] == INPUT_MOUSE_MOVE:
                        try:
                            nxt = await self.reader.readexactly(pkt_len)
                            _, nx, ny, _, _, _ = STRUCT_MSG_INPUT_BODY.unpack(nxt[1:])
                            x, y = nx, ny
                        except Exception:
                            break
                text_str = raw_text.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
                await self._handle_input(event_type, x, y, delta_y, key_code, text_str)

            elif msg_type == MSG_DOWNLOAD_RESPONSE:
                try:
                    body = await self.reader.readexactly(STRUCT_MSG_DL_RESP_BODY.size)
                except asyncio.IncompleteReadError:
                    break
                download_id, accepted = STRUCT_MSG_DL_RESP_BODY.unpack(body)
                logger.info("Received MSG_DOWNLOAD_RESPONSE: id=%d, accepted=%d", download_id, accepted)
                fut = self.pending_downloads.get(download_id)
                if fut and not fut.done():
                    fut.set_result(bool(accepted == 1))
                elif accepted == 0:
                    cancel_ev = self._active_download_cancels.get(download_id)
                    if cancel_ev is not None:
                        logger.info("Mid-transfer cancel requested by Amiga for download id=%d", download_id)
                        cancel_ev.set()

            elif msg_type == MSG_UPLOAD_RESPONSE:
                try:
                    body = await self.reader.readexactly(STRUCT_MSG_UPLOAD_RESP.size)
                except asyncio.IncompleteReadError:
                    break
                upload_id, file_size, accepted, pad, raw_fname = STRUCT_MSG_UPLOAD_RESP.unpack(body)
                fname = raw_fname.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
                logger.info("Received MSG_UPLOAD_RESPONSE: id=%d, size=%d, accepted=%d, fname='%s'",
                            upload_id, file_size, accepted, fname)
                entry = self.pending_uploads.get(upload_id)
                if entry:
                    fc, fut, chunk_queue = entry
                    if not fut.done():
                        fut.set_result((bool(accepted == 1), file_size, fname))

            elif msg_type == MSG_UPLOAD_CHUNK:
                try:
                    chunk_hdr = await self.reader.readexactly(struct.calcsize(">II"))
                    u_id, chunk_len = struct.unpack(">II", chunk_hdr)
                    if chunk_len > _MAX_UPLOAD_CHUNK_LEN:
                        logger.warning("MSG_UPLOAD_CHUNK too large (%d bytes); closing connection", chunk_len)
                        break
                    chunk_data = await self.reader.readexactly(chunk_len)
                except asyncio.IncompleteReadError:
                    break
                entry = self.pending_uploads.get(u_id)
                if entry:
                    _, _, chunk_queue = entry
                    await chunk_queue.put(chunk_data)

            elif msg_type == MSG_CLIPBOARD:
                try:
                    clip_hdr = await self.reader.readexactly(struct.calcsize(">I"))
                    (text_len,) = struct.unpack(">I", clip_hdr)
                    if text_len > 1048576:
                        # Payload cannot be skipped safely without reading it; the stream would desync.
                        logger.warning("MSG_CLIPBOARD too large (%d bytes); closing connection", text_len)
                        break
                    if 0 < text_len:
                        clip_bytes = await self.reader.readexactly(text_len)
                        try:
                            clip_text = clip_bytes.decode("utf-8")
                        except UnicodeDecodeError:
                            clip_text = clip_bytes.decode("latin-1", errors="replace")
                        logger.info("Received MSG_CLIPBOARD from Amiga (%d chars)", len(clip_text))
                        self._server_clipboard = clip_text
                        if self._active_js_dialog is not None:
                            if str(self._active_js_dialog.get("type") or "").lower() == "prompt":
                                clean_clip = clip_text.replace("\r", "").replace("\n", " ")
                                self._active_js_dialog["text"] = str(self._active_js_dialog.get("text") or "") + clean_clip
                                await self._render_and_send_js_dialog()
                        elif self.page:
                            await self._paste_text_into_active(clip_text)
                except asyncio.IncompleteReadError:
                    break
                except Exception as e:
                    logger.warning("Error handling MSG_CLIPBOARD: %s", e)
            else:
                # The protocol has no generic length field, so an unknown message cannot be skipped:
                # continuing would interpret payload bytes as message headers. Drop the connection.
                logger.warning("Unknown msg_type=0x%02x from client; closing connection", msg_type)
                break

    def _schedule_delayed_frames(self) -> None:
        async def _follow_up():
            for delay in (0.05, 0.15, 0.35, 0.65, 1.10, 1.80, 2.80):
                await asyncio.sleep(delay)
                if not self.running:
                    break
                self.force_frame_event.set()
        t = asyncio.create_task(_follow_up())
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    _X11_SPECIAL_KEYSYMS: Dict[str, int] = {
        "Enter": 0xFF0D,
        "Return": 0xFF0D,
        "Backspace": 0xFF08,
        "Tab": 0xFF09,
        "Escape": 0xFF1B,
        "Delete": 0xFFFF,
        "Home": 0xFF50,
        "ArrowLeft": 0xFF51,
        "ArrowUp": 0xFF52,
        "ArrowRight": 0xFF53,
        "ArrowDown": 0xFF54,
        "PageUp": 0xFF55,
        "PageDown": 0xFF56,
        "End": 0xFF57,
        "Space": 0x0020,
        " ": 0x0020,
        "F1": 0xFFBE,
        "F2": 0xFFBF,
        "F3": 0xFFC0,
        "F4": 0xFFC1,
        "F5": 0xFFC2,
        "F6": 0xFFC3,
        "F7": 0xFFC4,
        "F8": 0xFFC5,
        "F9": 0xFFC6,
        "F10": 0xFFC7,
    }

    async def _dispatch_x11_input(
        self,
        x11_disp: bytes,
        event_type: int,
        cx: int,
        cy: int,
        delta_y: int,
        key_code: int,
        text_or_url: str,
    ) -> None:
        """Dispatches mouse & keyboard directly into Xvfb X11 server so Chromium's tabs, URL bar & extension popups are 100% interactive."""
        if _FAST_PIXCONV is None or not _HAS_X11_CAPTURE:
            return
        try:
            if event_type == INPUT_MOUSE_MOVE:
                _FAST_PIXCONV.x11_send_mouse(x11_disp, 0, cx, cy, 0)
                self.active_until = time.monotonic() + 0.6
                self.force_frame_event.set()
            elif event_type == INPUT_MOUSE_DOWN:
                btn = int(key_code) if key_code in (1, 2, 3) else 1
                _FAST_PIXCONV.x11_send_mouse(x11_disp, 1, cx, cy, btn)
                self.active_until = time.monotonic() + 2.0
                self.force_frame_event.set()
            elif event_type == INPUT_MOUSE_UP:
                btn = int(key_code) if key_code in (1, 2, 3) else 1
                _FAST_PIXCONV.x11_send_mouse(x11_disp, 2, cx, cy, btn)
                self._schedule_storage_save(delay=3.5)
                self.active_until = time.monotonic() + 2.5
                self.force_frame_event.set()
                self._schedule_delayed_frames()
            elif event_type == INPUT_CLICK:
                btn = int(key_code) if key_code in (1, 2, 3) else 1
                _FAST_PIXCONV.x11_send_mouse(x11_disp, 3, cx, cy, btn)
                self._schedule_storage_save(delay=3.5)
                self.active_until = time.monotonic() + 2.5
                self.force_frame_event.set()
                self._schedule_delayed_frames()
            elif event_type == INPUT_WHEEL:
                dy = int(delta_y) if delta_y != 0 else 120
                _FAST_PIXCONV.x11_send_mouse(x11_disp, 4, cx, cy, dy)
                self.active_until = time.monotonic() + 1.5
                self.force_frame_event.set()
            elif event_type == INPUT_KEY_DOWN:
                t = text_or_url or ""
                if t in ("Paste", "Control+v", "Control+V") or key_code == 22:
                    clip = getattr(self, "_amiga_clipboard", "") or ""
                    for ch in clip:
                        cp = ord(ch)
                        if ch in ("\r", "\n"):
                            _FAST_PIXCONV.x11_send_keysym(x11_disp, 0xFF0D, 0, 0, 0)
                        elif cp >= 0x20:
                            ks = cp if cp <= 0xFF else (0x01000000 | cp)
                            _FAST_PIXCONV.x11_send_keysym(x11_disp, ks, 0, 0, 0)
                elif t in ("Copy", "Control+c", "Control+C") or key_code == 3:
                    _FAST_PIXCONV.x11_send_keysym(x11_disp, ord("c"), 0, 1, 0)
                elif t in ("Cut", "Control+x", "Control+X") or key_code == 24:
                    _FAST_PIXCONV.x11_send_keysym(x11_disp, ord("x"), 0, 1, 0)
                elif t in ("SelectAll", "Control+a", "Control+A") or key_code == 1:
                    _FAST_PIXCONV.x11_send_keysym(x11_disp, ord("a"), 0, 1, 0)
                elif t in ("Undo", "Control+z", "Control+Z") or key_code == 26:
                    _FAST_PIXCONV.x11_send_keysym(x11_disp, ord("z"), 0, 1, 0)
                elif t in ("Redo", "Control+y", "Control+Y") or key_code == 25:
                    _FAST_PIXCONV.x11_send_keysym(x11_disp, ord("y"), 0, 1, 0)
                elif t.startswith("Shift+"):
                    sub = t.split("+", 1)[1]
                    ks = self._X11_SPECIAL_KEYSYMS.get(sub, 0)
                    if ks:
                        _FAST_PIXCONV.x11_send_keysym(x11_disp, ks, 1, 0, 0)
                elif t in self._X11_SPECIAL_KEYSYMS:
                    _FAST_PIXCONV.x11_send_keysym(x11_disp, self._X11_SPECIAL_KEYSYMS[t], 0, 0, 0)
                elif len(t) >= 1:
                    for ch in t:
                        cp = ord(ch)
                        ks = cp if cp <= 0xFF else (0x01000000 | cp)
                        shift = 1 if ("A" <= ch <= "Z") else 0
                        _FAST_PIXCONV.x11_send_keysym(x11_disp, ks, shift, 0, 0)
                elif 0x20 <= key_code <= 0x7E:
                    ch = chr(key_code)
                    _FAST_PIXCONV.x11_send_keysym(x11_disp, key_code, 1 if ("A" <= ch <= "Z") else 0, 0, 0)

                if t in ("Enter", "Return", "Shift+Enter") or key_code in (13, 0x44):
                    self._schedule_storage_save(delay=3.5)
                self.active_until = time.monotonic() + 2.0
                self.force_frame_event.set()
        except Exception as exc:
            logger.debug("X11 input warning: %s", exc)

    async def _dispatch_win32_input(
        self,
        w32: _Win32DesktopBridge,
        event_type: int,
        cx: int,
        cy: int,
        delta_y: int,
        key_code: int,
        text_or_url: str,
    ) -> None:
        try:
            if event_type == INPUT_MOUSE_MOVE:
                w32.send_mouse(0, cx, cy, 0)
                self.active_until = time.monotonic() + 0.6
                self.force_frame_event.set()
            elif event_type == INPUT_MOUSE_DOWN:
                btn = int(key_code) if key_code in (1, 2, 3) else 1
                w32.send_mouse(1, cx, cy, btn)
                self.active_until = time.monotonic() + 2.0
                self.force_frame_event.set()
            elif event_type == INPUT_MOUSE_UP:
                btn = int(key_code) if key_code in (1, 2, 3) else 1
                w32.send_mouse(2, cx, cy, btn)
                self._schedule_storage_save(delay=3.5)
                self.active_until = time.monotonic() + 2.5
                self.force_frame_event.set()
                self._schedule_delayed_frames()
            elif event_type == INPUT_CLICK:
                btn = int(key_code) if key_code in (1, 2, 3) else 1
                w32.send_mouse(3, cx, cy, btn)
                self._schedule_storage_save(delay=3.5)
                self.active_until = time.monotonic() + 2.5
                self.force_frame_event.set()
                self._schedule_delayed_frames()
            elif event_type == INPUT_WHEEL:
                dy = int(delta_y) if delta_y != 0 else 120
                w32.send_mouse(4, cx, cy, dy)
                self.active_until = time.monotonic() + 1.5
                self.force_frame_event.set()
            elif event_type == INPUT_KEY_DOWN:
                clip = getattr(self, "_amiga_clipboard", "") or ""
                w32.send_key(key_code, text_or_url or "", amiga_clipboard=clip)
                if (text_or_url or "") in ("Enter", "Return", "Shift+Enter") or key_code in (13, 0x44):
                    self._schedule_storage_save(delay=3.5)
                self.active_until = time.monotonic() + 2.0
                self.force_frame_event.set()
        except Exception as exc:
            logger.debug("Win32 input warning: %s", exc)

    async def _handle_input(
        self,
        event_type: int,
        x: int,
        y: int,
        delta_y: int,
        key_code: int,
        text_or_url: str,
    ) -> None:
        if not self.page:
            return

        cx = max(0, min(self.width - 1, int(x)))
        cy = max(0, min(self.height - 1, int(y)))

        if self._active_js_dialog is not None and event_type != INPUT_GOTO_URL:
            await self._handle_js_dialog_input(event_type, cx, cy, key_code, text_or_url)
            return

        x11_disp = getattr(self, "_x11_display_bytes", None)
        if x11_disp and _FAST_PIXCONV is not None and _HAS_X11_CAPTURE and event_type != INPUT_GOTO_URL:
            await self._dispatch_x11_input(x11_disp, event_type, cx, cy, delta_y, key_code, text_or_url)
            return
        w32_desk = getattr(self, "_win32_desktop", None)
        if w32_desk is not None and _IS_WINDOWS and event_type != INPUT_GOTO_URL:
            await self._dispatch_win32_input(w32_desk, event_type, cx, cy, delta_y, key_code, text_or_url)
            return

        try:
            if event_type == INPUT_CLICK:
                btn = "left"
                if key_code == 2:
                    btn = "middle"
                elif key_code == 3:
                    btn = "right"
                logger.info("INPUT_CLICK (%s) at (%d, %d)", btn, cx, cy)

                if btn == "right":
                    # Inspect element at (cx, cy) and trigger native AmigaOS 4 popupmenu.class
                    await self._send_native_context_menu(cx, cy)
                    return

                if btn == "left" and cx >= (self.width - 20):
                    ratio = float(cy) / float(max(1, self.height))
                    await self._safe_eval(
                        f"(() => {{ const se = document.scrollingElement || document.documentElement || document.body; if (se) window.scrollTo(0, Math.max(0, (se.scrollHeight - window.innerHeight) * {ratio:.4f})); }})()"
                    )
                else:
                    if not await self._cdp_mouse("mouseMoved", cx, cy, "none", 0):
                        await asyncio.wait_for(self.page.mouse.click(cx, cy, button=btn), timeout=1.5)
                    else:
                        await self._cdp_mouse("mousePressed", cx, cy, btn, 1)
                        await self._cdp_mouse("mouseReleased", cx, cy, btn, 1)
                    if btn == "left":
                        self._schedule_storage_save(delay=3.5)
                    if btn in ("left", "middle"):
                        self._schedule_popup_adopt_check()
                self._trigger_full_refresh(True)
                self._schedule_delayed_frames()

            elif event_type == INPUT_MOUSE_DOWN:
                btn = "left"
                if key_code == 2:
                    btn = "middle"
                elif key_code == 3:
                    btn = "right"
                elif key_code == 4:
                    # Client Ctrl+left click: middle click (new tab) only over a link, else a normal left click
                    on_link = await self._safe_eval(
                        """([x, y]) => {
                            let el = document.elementFromPoint(x, y);
                            while (el && el.shadowRoot) {
                                const inner = el.shadowRoot.elementFromPoint(x, y);
                                if (!inner || inner === el) break;
                                el = inner;
                            }
                            const a = el && el.closest ? el.closest('a[href], area[href]') : null;
                            if (!a) return false;
                            const h = (a.getAttribute('href') || '').trim().toLowerCase();
                            return !!h && !h.startsWith('#') && !h.startsWith('javascript:');
                        }""",
                        [cx, cy],
                        timeout=0.35,
                        default=False,
                    )
                    btn = "middle" if on_link else "left"
                    self._ctrl_click_btn = btn
                logger.info("INPUT_MOUSE_DOWN (%s) at (%d, %d)", btn, cx, cy)

                now = time.monotonic()
                if btn == "left":
                    if (now - self._last_click_time) < 0.35 and abs(cx - self._last_click_x) <= 4 and abs(cy - self._last_click_y) <= 4:
                        self._click_count = min(3, self._click_count + 1)
                    else:
                        self._click_count = 1
                    self._last_click_time = now
                    self._last_click_x = cx
                    self._last_click_y = cy
                else:
                    self._click_count = 1

                self._mouse_down_x = cx
                self._mouse_down_y = cy
                self._mouse_down_btn = btn
                self._mouse_down_time = now
                self._scrollbar_drag_offset = None
                self._active_drag_data = None
                self._drag_entered = False

                if btn == "right":
                    await self._send_native_context_menu(cx, cy)
                    return

                sb_handled = False
                if btn == "left" and cx >= (self.width - 20):
                    sb_res = await self._safe_eval(
                        """([cy]) => {
                            const se = document.scrollingElement || document.documentElement || document.body;
                            if (!se) return { scrollable: false };
                            const sh = se.scrollHeight || 0;
                            const ch = window.innerHeight || document.documentElement.clientHeight || 0;
                            if (sh <= ch + 1) return { scrollable: false };
                            const maxScroll = sh - ch;
                            const thumbH = Math.max(20, Math.round(ch * (ch / sh)));
                            const trackSpan = Math.max(1, ch - thumbH);
                            const thumbTop = (se.scrollTop / Math.max(1, maxScroll)) * trackSpan;
                            let grabOffset;
                            if (cy >= thumbTop - 4 && cy <= thumbTop + thumbH + 4) {
                                grabOffset = cy - thumbTop;
                            } else {
                                grabOffset = thumbH * 0.5;
                                const newTop = Math.max(0, Math.min(trackSpan, cy - grabOffset));
                                window.scrollTo({ top: (newTop / trackSpan) * maxScroll, left: se.scrollLeft || 0, behavior: 'instant' });
                            }
                            return { scrollable: true, grabOffset: grabOffset };
                        }""",
                        [cy],
                        timeout=0.35,
                        default=None,
                    )
                    if isinstance(sb_res, dict) and sb_res.get("scrollable"):
                        self._scrollbar_drag_offset = float(sb_res.get("grabOffset", 0.0))
                        sb_handled = True

                if not sb_handled:
                    if btn == "left":
                        await self._safe_eval("([x, y]) => window.__vortex_selection && window.__vortex_selection.start(x, y)", [cx, cy], timeout=0.4)
                    if not await self._cdp_mouse("mouseMoved", cx, cy, "none", 0):
                        await asyncio.wait_for(self.page.mouse.move(cx, cy), timeout=1.0)
                        await asyncio.wait_for(self.page.mouse.down(button=btn, click_count=self._click_count), timeout=1.0)
                    else:
                        await self._cdp_mouse("mousePressed", cx, cy, btn, self._click_count)
                self._trigger_full_refresh(True)
                self._schedule_delayed_frames()

            elif event_type == INPUT_MOUSE_UP:
                btn = "left"
                if key_code == 2:
                    btn = "middle"
                elif key_code == 3:
                    btn = "right"
                elif key_code == 4:
                    btn = getattr(self, "_ctrl_click_btn", "left")
                logger.info("INPUT_MOUSE_UP (%s) at (%d, %d)", btn, cx, cy)

                if btn == "left" and self._scrollbar_drag_offset is not None:
                    self._scrollbar_drag_offset = None
                    self._mouse_down_btn = ""
                    self._trigger_full_refresh(True)
                    self._schedule_delayed_frames()
                    return

                if btn == "left" and self._active_drag_data is not None:
                    drag_data = self._active_drag_data
                    was_entered = self._drag_entered
                    self._active_drag_data = None
                    self._drag_entered = False
                    self._mouse_down_btn = ""
                    if isinstance(self.cdp, DirectCDPSession) and self.cdp.connected:
                        try:
                            if not was_entered:
                                await asyncio.wait_for(
                                    self.cdp.send("Input.dispatchDragEvent", {"type": "dragEnter", "x": float(cx), "y": float(cy), "data": drag_data}),
                                    timeout=0.4,
                                )
                            await asyncio.wait_for(
                                self.cdp.send("Input.dispatchDragEvent", {"type": "dragOver", "x": float(cx), "y": float(cy), "data": drag_data}),
                                timeout=0.4,
                            )
                            await asyncio.wait_for(
                                self.cdp.send("Input.dispatchDragEvent", {"type": "drop", "x": float(cx), "y": float(cy), "data": drag_data}),
                                timeout=0.5,
                            )
                            logger.info("Dispatched HTML5 Drag&Drop 'drop' at (%d, %d)", cx, cy)
                        except Exception as drag_err:
                            logger.debug("HTML5 Drag&Drop drop notice: %s", drag_err)
                    await self._cdp_mouse("mouseReleased", cx, cy, "left", 1, buttons=0)
                    self._trigger_full_refresh(True)
                    self._schedule_delayed_frames()
                    return

                if btn != "right":
                    down_x = self._mouse_down_x if self._mouse_down_x >= 0 else cx
                    down_y = self._mouse_down_y if self._mouse_down_y >= 0 else cy
                    dist = ((cx - down_x) ** 2 + (cy - down_y) ** 2) ** 0.5

                    dragged = False
                    sel_text = ""
                    if btn == "left":
                        res = await self._safe_eval("([x, y]) => window.__vortex_selection ? window.__vortex_selection.finish(x, y) : {dragged: false, text: ''}", [cx, cy], timeout=0.4)
                        if res and isinstance(res, dict):
                            dragged = bool(res.get("dragged", False))
                            sel_text = res.get("text", "") or ""

                    # If user dragged, release with click_count=1 to finalize the freeform selection
                    if dist > 4 or dragged:
                        self._click_count = 1

                    # Automatic YouTube video click -> External Player (V-MPlayer) interception
                    yt_intercept_url = ""
                    if (
                        btn == "left"
                        and dist <= 10
                        and not dragged
                        and self.ext_play_auto_youtube
                        and (time.monotonic() - self._last_ext_play_time) >= 1.2
                    ):
                        yt_hit = await self._safe_eval(
                            """([x, y]) => {
                                let el = document.elementFromPoint(x, y);
                                if (!el) return '';
                                while (el && el.shadowRoot && el.shadowRoot.elementFromPoint) {
                                    const inner = el.shadowRoot.elementFromPoint(x, y);
                                    if (!inner || inner === el) break;
                                    el = inner;
                                }
                                const elem = el.nodeType === 1 ? el : el.parentElement;
                                if (!elem || !elem.closest) return '';

                                // Never intercept search inputs, header/masthead, menus, dialogs, or player control bar
                                if (elem.closest('input, textarea, select, [contenteditable="true"], ytd-masthead, #masthead-container, ytd-searchbox, #search-form, tp-yt-app-drawer, #guide, ytd-menu-popup-renderer, tp-yt-paper-dialog, .ytp-chrome-bottom, .ytp-settings-menu, ytd-comments, #comments')) {
                                    return '';
                                }
                                // Ignore subscribe/like/share/action buttons that are not play buttons or thumbnails
                                const btnEl = elem.closest('button, [role="button"]');
                                if (btnEl && !btnEl.classList.contains('ytp-large-play-button') && !btnEl.closest('ytd-thumbnail, yt-thumbnail-view-model')) {
                                    return '';
                                }

                                const isYtVideoUrl = (u) => {
                                    if (!u) return false;
                                    try {
                                        const parsed = new URL(u, document.baseURI);
                                        const h = parsed.hostname.toLowerCase();
                                        const p = parsed.pathname;
                                        if (h === 'youtu.be' && p.length > 1) return true;
                                        if (h === 'youtube.com' || h.endsWith('.youtube.com') || h === 'youtube-nocookie.com' || h.endsWith('.youtube-nocookie.com')) {
                                            if (p === '/watch' && parsed.searchParams.has('v')) return true;
                                            if (p.startsWith('/shorts/') || p.startsWith('/embed/') || p.startsWith('/live/')) return true;
                                        }
                                    } catch (e) {}
                                    return false;
                                };

                                let targetHref = '';
                                const a = elem.closest('a[href]');
                                if (a) {
                                    const raw = (typeof a.href === 'string' && a.href) ? a.href : (a.getAttribute('href') || '');
                                    try {
                                        const abs = new URL(raw, document.baseURI).href;
                                        if (isYtVideoUrl(abs)) targetHref = abs;
                                    } catch (e) {}
                                }

                                if (!targetHref) {
                                    const thumbCard = elem.closest('ytd-thumbnail, yt-thumbnail-view-model, ytd-reel-item-renderer, ytm-media-item, .yt-lockup-view-model__content-image');
                                    if (thumbCard) {
                                        const card = thumbCard.closest('ytd-rich-item-renderer, ytd-video-renderer, ytd-compact-video-renderer, ytd-grid-video-renderer, ytd-reel-item-renderer, yt-lockup-view-model, ytm-video-with-context-renderer') || thumbCard;
                                        const ya = card.querySelector ? card.querySelector('a#thumbnail[href], a[href*="/watch?v="], a[href*="/shorts/"], a#video-title-link[href]') : null;
                                        if (ya) {
                                            try {
                                                const abs = new URL(ya.getAttribute('href') || ya.href, document.baseURI).href;
                                                if (isYtVideoUrl(abs)) targetHref = abs;
                                            } catch (e) {}
                                        }
                                    }
                                }

                                // Also detect clicking the main video surface / big play button on an already open YouTube watch/shorts page
                                if (!targetHref && isYtVideoUrl(location.href)) {
                                    if (elem.closest('.html5-video-player, video.html5-main-video, .ytp-cued-thumbnail-overlay, .ytp-large-play-button, #player-container')) {
                                        targetHref = location.href;
                                    }
                                }

                                if (targetHref) {
                                    const swallow = (ev) => {
                                        try {
                                            ev.preventDefault();
                                            ev.stopPropagation();
                                            ev.stopImmediatePropagation();
                                        } catch (e) {}
                                    };
                                    window.addEventListener('click', swallow, { capture: true, once: true });
                                    window.addEventListener('mouseup', swallow, { capture: true, once: true });
                                    window.addEventListener('pointerup', swallow, { capture: true, once: true });
                                    setTimeout(() => {
                                        window.removeEventListener('click', swallow, { capture: true });
                                        window.removeEventListener('mouseup', swallow, { capture: true });
                                        window.removeEventListener('pointerup', swallow, { capture: true });
                                    }, 400);
                                    try {
                                        document.querySelectorAll('video').forEach(v => { try { v.pause(); } catch (e) {} });
                                    } catch (e) {}
                                    return targetHref;
                                }
                                return '';
                            }""",
                            [cx, cy],
                            timeout=0.45,
                            default="",
                        )
                        if isinstance(yt_hit, str) and yt_hit.startswith(("http://", "https://")):
                            yt_intercept_url = yt_hit
                            self._last_ext_play_time = time.monotonic()

                    if cx != down_x or cy != down_y:
                        if not await self._cdp_mouse("mouseMoved", cx, cy, btn, 0):
                            await asyncio.wait_for(self.page.mouse.move(cx, cy), timeout=1.0)
                    if not await self._cdp_mouse("mouseReleased", cx, cy, btn, self._click_count):
                        await asyncio.wait_for(self.page.mouse.up(button=btn, click_count=self._click_count), timeout=1.0)

                    self._mouse_down_btn = ""

                    if yt_intercept_url:
                        logger.info("YouTube video click detected at (%d, %d) -> External Player: %s", cx, cy, yt_intercept_url)
                        self._spawn_bg(self._launch_external_player(yt_intercept_url))
                        self._trigger_full_refresh(True)
                        return

                    # Universal check: only if stationary click AND not dragged AND no upload is pending/recent
                    now_up = time.monotonic()
                    if btn == "left" and dist <= 10 and not dragged and not self.pending_uploads and (now_up - self.last_upload_intercept_time) >= 3.0:
                        try:
                            upload_hit = await self._safe_eval("""([x, y]) => {
                                let el = document.elementFromPoint(x, y);
                                if (!el) return false;
                                let elem = el.nodeType === 1 ? el : el.parentElement;
                                if (!elem) return false;

                                // 1. Direct file input
                                if (elem.tagName === 'INPUT' && elem.type === 'file') {
                                    elem.click();
                                    return true;
                                }

                                // 2. Direct small button/label wrapping a file input (never match toolbars or save buttons)
                                const tag2 = (elem.tagName || '').toUpperCase();
                                if (tag2 === 'LABEL' || tag2 === 'BUTTON' || tag2 === 'SPAN') {
                                    let finp = elem.querySelector ? elem.querySelector('input[type="file"]') : null;
                                    if (finp && elem.children.length <= 2) {
                                        finp.click();
                                        return true;
                                    }
                                }

                                // 3. Label pointing to file input
                                let lbl = elem.closest ? elem.closest('label') : null;
                                if (lbl && lbl.htmlFor) {
                                    let inp = document.getElementById(lbl.htmlFor);
                                    if (inp && inp.type === 'file') {
                                        inp.click();
                                        return true;
                                    }
                                }

                                // 4. Button / anchor / upload trigger element
                                let uploadBtn = elem.closest ? elem.closest(
                                    '#add_files, .attach-panel-multi, .js-attachmentUpload, .js-attachButton, [data-action="upload"], ' +
                                    'input[type="file"], .moxie-shim, .moxie-shim-html5'
                                ) : null;
                                if (uploadBtn) {
                                    let moxieInp = document.querySelector('.moxie-shim input[type="file"], .moxie-shim-html5 input[type="file"]');
                                    if (moxieInp) {
                                        moxieInp.click();
                                        return true;
                                    }
                                    let allInp = Array.from(document.querySelectorAll('input[type="file"]'));
                                    for (let inp of allInp) {
                                        if (inp.id !== 'fileupload' || allInp.length === 1) {
                                            inp.click();
                                            return true;
                                        }
                                    }
                                    if (allInp.length > 0) {
                                        allInp[0].click();
                                        return true;
                                    }
                                }
                                return false;
                            }""", [down_x, down_y], timeout=0.35, default=False)
                            if upload_hit:
                                logger.info("Fallback upload click triggered at (%d, %d)", down_x, down_y)
                                self.last_upload_intercept_time = time.monotonic()
                        except Exception as e:
                            logger.info("Upload element check notice: %s", e)

                    if btn in ("left", "middle") and dist <= 10:
                        self._schedule_popup_adopt_check()

                    if btn == "left":
                        if sel_text and len(sel_text.strip()) > 0:
                            logger.info("Selected text (%d chars): %r", len(sel_text), sel_text[:60])
                            self._server_clipboard = sel_text
                            await self.send_clipboard_to_amiga(sel_text)
                        else:
                            try:
                                sel = await self._safe_eval(self._JS_GET_DEEP_SELECTION, timeout=0.35, default="")
                                if sel and len(sel.strip()) > 0:
                                    logger.info("Selected text (%d chars): %r", len(sel), sel[:60])
                                    self._server_clipboard = sel
                                    await self.send_clipboard_to_amiga(sel)
                            except Exception:
                                pass
                        self._schedule_storage_save(delay=3.5)
                self._trigger_full_refresh(True)
                self._schedule_delayed_frames()

            elif event_type == INPUT_MOUSE_MOVE:
                try:
                    if self._mouse_down_btn == "left":
                        if self._scrollbar_drag_offset is not None:
                            await self._safe_eval(
                                """([cy, grabOffset]) => {
                                    const se = document.scrollingElement || document.documentElement || document.body;
                                    if (!se) return;
                                    const sh = se.scrollHeight || 0;
                                    const ch = window.innerHeight || document.documentElement.clientHeight || 0;
                                    if (sh <= ch + 1) return;
                                    const maxScroll = sh - ch;
                                    const thumbH = Math.max(20, Math.round(ch * (ch / sh)));
                                    const trackSpan = Math.max(1, ch - thumbH);
                                    const newTop = Math.max(0, Math.min(trackSpan, cy - grabOffset));
                                    window.scrollTo({ top: (newTop / trackSpan) * maxScroll, left: se.scrollLeft || 0, behavior: 'instant' });
                                }""",
                                [cy, self._scrollbar_drag_offset],
                                timeout=0.25,
                            )
                            self._trigger_full_refresh(False)
                        else:
                            if self._active_drag_data is not None and isinstance(self.cdp, DirectCDPSession) and self.cdp.connected:
                                try:
                                    if not self._drag_entered:
                                        await asyncio.wait_for(
                                            self.cdp.send("Input.dispatchDragEvent", {"type": "dragEnter", "x": float(cx), "y": float(cy), "data": self._active_drag_data}),
                                            timeout=0.25,
                                        )
                                        self._drag_entered = True
                                    await asyncio.wait_for(
                                        self.cdp.send("Input.dispatchDragEvent", {"type": "dragOver", "x": float(cx), "y": float(cy), "data": self._active_drag_data}),
                                        timeout=0.25,
                                    )
                                except Exception:
                                    pass
                                self._trigger_full_refresh(False)
                            else:
                                # Dispatch mouseMoved with buttons=1 FIRST so Blink can initiate HTML5 dragstart / dragIntercepted
                                if not await self._cdp_mouse("mouseMoved", cx, cy, "left", 0, timeout=0.2, buttons=1):
                                    await asyncio.wait_for(self.page.mouse.move(cx, cy), timeout=0.2)
                                dist = ((cx - self._mouse_down_x) ** 2 + (cy - self._mouse_down_y) ** 2) ** 0.5
                                if dist > 4 and self._active_drag_data is None:
                                    self._click_count = 1
                                    await self._safe_eval("([x, y]) => window.__vortex_selection && window.__vortex_selection.update(x, y)", [cx, cy], timeout=0.25)
                                self._trigger_full_refresh(False)
                    else:
                        if not await self._cdp_mouse("mouseMoved", cx, cy, "none", 0, timeout=0.15):
                            await asyncio.wait_for(self.page.mouse.move(cx, cy), timeout=0.15)
                except Exception:
                    pass

                now = time.monotonic()
                if (now - self.last_hover_time) >= 0.25:
                    if self.hover_task and not self.hover_task.done():
                        pass
                    else:
                        self.last_hover_time = now
                        async def _check_hover_async(hx: int, hy: int):
                            if not self.page:
                                return
                            try:
                                hover_url = await asyncio.wait_for(
                                    self.page.evaluate(
                                        """([x, y]) => {
                                            const el = document.elementFromPoint(x, y);
                                            if (!el) return null;
                                            const a = el.closest('a');
                                            return (a && a.href) ? a.href : null;
                                        }""",
                                        [hx, hy],
                                    ),
                                    timeout=0.08,
                                )
                                if hover_url != self.last_hover_url:
                                    self.last_hover_url = hover_url
                                    if hover_url:
                                        self._send_progress(100, f"Link: {hover_url[:55]}")
                                    else:
                                        self._send_progress(100, "Bereit")
                            except Exception:
                                pass
                        self.hover_task = asyncio.create_task(_check_hover_async(cx, cy))
                        self.background_tasks.add(self.hover_task)
                        self.hover_task.add_done_callback(self.background_tasks.discard)

            elif event_type == INPUT_WHEEL:
                dy = max(-960, min(960, int(delta_y)))
                if dy == 0 and delta_y != 0:
                    dy = 120 if delta_y > 0 else -120
                logger.info("INPUT_WHEEL dy=%d at (%d, %d) soft=%s", dy, cx, cy, self.soft_scroll)
                scrolled = False
                scrolled = bool(
                    await self._safe_eval(
                        """([x, y, dy]) => {
                            let el = document.elementFromPoint(x, y);
                            while (el && el.shadowRoot && el.shadowRoot.elementFromPoint) {
                                const inner = el.shadowRoot.elementFromPoint(x, y);
                                if (!inner || inner === el) break;
                                el = inner;
                            }
                            while (el && el !== document.body && el !== document.documentElement) {
                                if (el.hasAttribute && el.hasAttribute('data-vortex-select-popup')) {
                                    el.scrollTop += dy;
                                    return true;
                                }
                                const style = window.getComputedStyle(el);
                                const oy = style ? style.overflowY : '';
                                if ((oy === 'auto' || oy === 'scroll' || oy === 'overlay') &&
                                    el.clientHeight >= 120 && el.clientWidth >= 150 &&
                                    el.scrollHeight > el.clientHeight + 24) {
                                    const canUp = (dy < 0 && el.scrollTop > 1);
                                    const canDown = (dy > 0 && (el.scrollTop + el.clientHeight) < (el.scrollHeight - 2));
                                    if (canUp || canDown) {
                                        const prev = el.scrollTop;
                                        el.scrollBy({ top: dy, left: 0, behavior: 'instant' });
                                        if (el.scrollTop === prev) {
                                            el.scrollTop = prev + dy;
                                        }
                                        if (el.scrollTop !== prev) return true;
                                    }
                                }
                                el = el.parentElement;
                            }
                            const root = document.documentElement;
                            const prevBehavior = root ? root.style.scrollBehavior : '';
                            if (root) root.style.scrollBehavior = 'auto';
                            const se = document.scrollingElement || document.documentElement || document.body;
                            const prevWin = window.scrollY || window.pageYOffset || (se ? se.scrollTop : 0) || 0;
                            window.scrollBy({ top: dy, left: 0, behavior: 'instant' });
                            let afterWin = window.scrollY || window.pageYOffset || (se ? se.scrollTop : 0) || 0;
                            if (afterWin === prevWin && se) {
                                se.scrollTop = prevWin + dy;
                                afterWin = se.scrollTop;
                            }
                            if (afterWin === prevWin && document.body) {
                                const pb = document.body.scrollTop;
                                document.body.scrollBy({ top: dy, left: 0, behavior: 'instant' });
                                if (document.body.scrollTop === pb) document.body.scrollTop = pb + dy;
                                if (document.body.scrollTop !== pb) afterWin = document.body.scrollTop;
                            }
                            if (root) root.style.scrollBehavior = prevBehavior;
                            return (afterWin !== prevWin) || (dy < 0 && prevWin <= 0);
                        }""",
                        [cx, cy, dy],
                        timeout=0.4,
                        default=False,
                    )
                )
                if not scrolled:
                    try:
                        if not await self._cdp_mouse("mouseWheel", cx, cy, "none", 0, delta_y=float(dy), timeout=0.4):
                            await asyncio.wait_for(self.page.mouse.move(cx, cy), timeout=0.2)
                            await asyncio.wait_for(self.page.mouse.wheel(0, float(dy)), timeout=0.4)
                    except Exception:
                        pass
                if self.screencast_queue is not None:
                    while not self.screencast_queue.empty():
                        try:
                            dropped = self.screencast_queue.get_nowait()
                            self._ack_screencast_frame(dropped)
                        except asyncio.QueueEmpty:
                            break
                self._trigger_full_refresh(True)

            elif event_type == INPUT_KEY_DOWN:
                await self._handle_key_down(key_code, text_or_url)
                if text_or_url in ("Enter", "Return") or key_code in (13, 0x44):
                    self._schedule_storage_save(delay=3.5)
                self.force_frame_event.set()
                self.active_until = time.monotonic() + 1.5

            elif event_type == INPUT_KEY_UP:
                pass

            elif event_type == INPUT_GOTO_URL:
                await self._handle_navigation(text_or_url)
                self._schedule_storage_save(delay=3.0)
                self._trigger_full_refresh(True)
        except Exception as exc:
            logger.warning("Input execution warning (type=%d): %s", event_type, exc)

    _JS_GET_DEEP_SELECTION = """() => {
        let doc = document, win = window, el = document.activeElement;
        for (let i = 0; i < 8 && el; i++) {
            if (el.tagName === 'IFRAME') {
                try {
                    const cd = el.contentDocument || (el.contentWindow && el.contentWindow.document);
                    if (!cd) break;
                    doc = cd;
                    win = el.contentWindow || doc.defaultView || win;
                    el = doc.activeElement;
                    continue;
                } catch (e) { break; }
            }
            if (el.shadowRoot && el.shadowRoot.activeElement) {
                el = el.shadowRoot.activeElement;
                continue;
            }
            break;
        }
        const s = (win && win.getSelection) ? win.getSelection().toString() : (doc.getSelection ? doc.getSelection().toString() : '');
        if (s && s.length > 0) return s;
        if (el && (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT')) {
            try {
                return el.value.substring(el.selectionStart, el.selectionEnd);
            } catch (e) {}
        }
        return '';
    }"""

    _JS_GET_ACTIVE_TEXT = """() => {
        let doc = document, el = document.activeElement;
        for (let i = 0; i < 8 && el; i++) {
            if (el.tagName === 'IFRAME') {
                try {
                    const cd = el.contentDocument || (el.contentWindow && el.contentWindow.document);
                    if (!cd) break;
                    doc = cd;
                    el = doc.activeElement;
                    continue;
                } catch (e) { break; }
            }
            if (el.shadowRoot && el.shadowRoot.activeElement) {
                el = el.shadowRoot.activeElement;
                continue;
            }
            break;
        }
        if (!el) return null;
        if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') return el.value;
        return el.innerText;
    }"""

    _JS_INSERT_TEXT_DEEP = """([text]) => {
        let doc = document, el = document.activeElement;
        for (let i = 0; i < 8 && el; i++) {
            if (el.tagName === 'IFRAME') {
                try {
                    const cd = el.contentDocument || (el.contentWindow && el.contentWindow.document);
                    if (!cd) break;
                    doc = cd;
                    el = doc.activeElement;
                    continue;
                } catch (e) { break; }
            }
            if (el.shadowRoot && el.shadowRoot.activeElement) {
                el = el.shadowRoot.activeElement;
                continue;
            }
            break;
        }
        if (!el) return false;
        const tag = (el.tagName || '').toUpperCase();
        if (tag === 'TEXTAREA' || tag === 'INPUT') {
            try {
                const s = typeof el.selectionStart === 'number' ? el.selectionStart : el.value.length;
                const e = typeof el.selectionEnd === 'number' ? el.selectionEnd : s;
                if (typeof el.setRangeText === 'function') {
                    el.setRangeText(text, s, e, 'end');
                } else {
                    el.value = el.value.slice(0, s) + text + el.value.slice(e);
                    el.selectionStart = el.selectionEnd = s + text.length;
                }
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                return true;
            } catch (err) {}
        }
        if (el.isContentEditable || (doc && doc.designMode === 'on')) {
            try {
                const sel = doc.getSelection ? doc.getSelection() : null;
                if (sel && sel.rangeCount === 0) {
                    const nr = doc.createRange();
                    nr.selectNodeContents(el);
                    nr.collapse(false);
                    sel.addRange(nr);
                }
                if (doc.execCommand && doc.execCommand('insertText', false, text)) {
                    return true;
                }
            } catch (err) {}
        }
        return false;
    }"""

    async def _paste_text_into_active(self, clip_text: str) -> None:
        if not self.page or not clip_text:
            return
        before_text = await self._safe_eval(self._JS_GET_ACTIVE_TEXT, timeout=0.25, default=None)
        inserted = False
        if isinstance(self.cdp, DirectCDPSession) and self.cdp.connected:
            try:
                await asyncio.wait_for(
                    self.cdp.send("Input.insertText", {"text": clip_text}),
                    timeout=1.0,
                )
                inserted = True
            except Exception:
                inserted = False
        if not inserted:
            try:
                await asyncio.wait_for(self.page.keyboard.insert_text(clip_text), timeout=1.5)
                inserted = True
            except Exception:
                inserted = False
        if before_text is not None:
            after_text = await self._safe_eval(self._JS_GET_ACTIVE_TEXT, timeout=0.25, default=None)
            if after_text == before_text:
                await self._safe_eval(self._JS_INSERT_TEXT_DEEP, [clip_text], timeout=0.4, default=False)
        self._trigger_full_refresh(True)
        self._schedule_delayed_frames()

    _CDP_KEY_DEFS = {
        "a": ("a", "KeyA", 65),
        "c": ("c", "KeyC", 67),
        "v": ("v", "KeyV", 86),
        "x": ("x", "KeyX", 88),
        "y": ("y", "KeyY", 89),
        "z": ("z", "KeyZ", 90),
        "ArrowLeft":  ("ArrowLeft",  "ArrowLeft",  37),
        "ArrowUp":    ("ArrowUp",    "ArrowUp",    38),
        "ArrowRight": ("ArrowRight", "ArrowRight", 39),
        "ArrowDown":  ("ArrowDown",  "ArrowDown",  40),
        "Home":       ("Home",       "Home",       36),
        "End":        ("End",        "End",        35),
    }

    async def _cdp_dispatch_key(
        self,
        key_id: str,
        modifiers: int = 0,
        command: Optional[str] = None,
        timeout: float = 0.6,
    ) -> bool:
        """Dispatch key shortcut directly via DirectCDP WebSocket (supports editing commands in iframes)."""
        if not (isinstance(self.cdp, DirectCDPSession) and self.cdp.connected):
            return False
        kdef = self._CDP_KEY_DEFS.get(key_id)
        if not kdef:
            return False
        key_val, code_val, vk = kdef
        down_params: Dict[str, Any] = {
            "type": "rawKeyDown",
            "modifiers": int(modifiers),
            "key": key_val,
            "code": code_val,
            "windowsVirtualKeyCode": int(vk),
            "nativeVirtualKeyCode": int(vk),
        }
        if command:
            down_params["commands"] = [command]
        up_params: Dict[str, Any] = {
            "type": "keyUp",
            "modifiers": int(modifiers),
            "key": key_val,
            "code": code_val,
            "windowsVirtualKeyCode": int(vk),
            "nativeVirtualKeyCode": int(vk),
        }
        try:
            await asyncio.wait_for(self.cdp.send("Input.dispatchKeyEvent", down_params), timeout=timeout)
            await asyncio.wait_for(self.cdp.send("Input.dispatchKeyEvent", up_params), timeout=timeout)
            return True
        except Exception:
            return False

    async def _scroll_if_not_editing(self, dy: int, absolute: Optional[str] = None) -> bool:
        if not self.page:
            return False
        try:
            is_editing = await self._safe_eval(
                """() => {
                    let doc = document, el = document.activeElement;
                    for (let i = 0; i < 8 && el; i++) {
                        if (el.tagName === 'IFRAME') {
                            try {
                                const cd = el.contentDocument || (el.contentWindow && el.contentWindow.document);
                                if (!cd) break;
                                doc = cd;
                                el = doc.activeElement;
                                continue;
                            } catch (e) { break; }
                        }
                        if (el.shadowRoot && el.shadowRoot.activeElement) {
                            el = el.shadowRoot.activeElement;
                            continue;
                        }
                        break;
                    }
                    if (doc && doc.designMode === 'on') return true;
                    if (!el) return false;
                    const tag = (el.tagName || '').toUpperCase();
                    return (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable);
                }""",
                timeout=0.5,
                default=False,
            )
            if is_editing:
                return False
            if absolute == "top":
                await self._safe_eval("window.scrollTo({ top: 0, left: 0, behavior: 'instant' })", timeout=0.5)
            elif absolute == "bottom":
                await self._safe_eval("window.scrollTo({ top: document.documentElement.scrollHeight, left: 0, behavior: 'instant' })", timeout=0.5)
            else:
                await self._safe_eval(f"window.scrollBy({{ top: {int(dy)}, left: 0, behavior: 'instant' }})", timeout=0.5)
            return True
        except Exception:
            return False

    async def _handle_key_down(self, key_code: int, text_or_url: str) -> None:
        if not self.page:
            return
        logger.info("INPUT_KEY_DOWN key_code=0x%02x text=%r", key_code, text_or_url)

        # 1. Explicit key name or character sent in text_or_url (preferred, unambiguous path)
        if text_or_url:
            if text_or_url == "ArrowDown":
                if await self._scroll_if_not_editing(120):
                    return
                await self.page.keyboard.press("ArrowDown")
                return
            elif text_or_url == "ArrowUp":
                if await self._scroll_if_not_editing(-120):
                    return
                await self.page.keyboard.press("ArrowUp")
                return
            elif text_or_url == "PageDown":
                if await self._scroll_if_not_editing(520):
                    return
                await self.page.keyboard.press("PageDown")
                return
            elif text_or_url == "PageUp":
                if await self._scroll_if_not_editing(-520):
                    return
                await self.page.keyboard.press("PageUp")
                return
            elif text_or_url == "Home":
                if await self._scroll_if_not_editing(0, absolute="top"):
                    return
                await self.page.keyboard.press("Home")
                return
            elif text_or_url == "End":
                if await self._scroll_if_not_editing(0, absolute="bottom"):
                    return
                await self.page.keyboard.press("End")
                return
            elif text_or_url in ("Shift+Tab", "Shift+Enter"):
                await asyncio.wait_for(self.page.keyboard.press(text_or_url), timeout=1.5)
                return
            elif text_or_url in ("Shift+ArrowLeft", "Shift+ArrowRight", "Shift+ArrowUp", "Shift+ArrowDown", "Shift+Home", "Shift+End"):
                base_k = text_or_url.split("+", 1)[1]
                if not await self._cdp_dispatch_key(base_k, modifiers=8):
                    await asyncio.wait_for(self.page.keyboard.press(text_or_url), timeout=1.5)
                return
            elif text_or_url in (" ", "Space"):
                if await self._scroll_if_not_editing(420):
                    return
                await self.page.keyboard.type(" ")
                return
            elif text_or_url in (
                "Enter", "Backspace", "Tab", "Escape", "Delete",
                "ArrowLeft", "ArrowRight",
                "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10",
            ):
                await asyncio.wait_for(self.page.keyboard.press(text_or_url), timeout=1.5)
                return
            elif text_or_url in ("Copy", "Control+c", "Control+C", "Cut", "Control+x", "Control+X") or key_code in (3, 24):
                is_cut = text_or_url in ("Cut", "Control+x", "Control+X") or key_code == 24
                try:
                    sel = await self._safe_eval(self._JS_GET_DEEP_SELECTION, timeout=0.35, default="")
                    if sel and len(sel) > 0:
                        logger.info("Copying selection (%d chars) to Amiga clipboard", len(sel))
                        self._server_clipboard = sel
                        await self.send_clipboard_to_amiga(sel)
                except Exception:
                    pass
                kchar, kcmd, kcombo = ("x", "cut", "Control+x") if is_cut else ("c", "copy", "Control+c")
                if not await self._cdp_dispatch_key(kchar, modifiers=2, command=kcmd):
                    await asyncio.wait_for(self.page.keyboard.press(kcombo), timeout=1.5)
                return
            elif text_or_url in ("Paste", "Control+v", "Control+V") or key_code == 22:
                before_text = None
                if self._server_clipboard:
                    before_text = await self._safe_eval(self._JS_GET_ACTIVE_TEXT, timeout=0.25, default=None)
                if not await self._cdp_dispatch_key("v", modifiers=2, command="paste"):
                    await asyncio.wait_for(self.page.keyboard.press("Control+v"), timeout=1.5)
                if self._server_clipboard and before_text is not None:
                    after_text = await self._safe_eval(self._JS_GET_ACTIVE_TEXT, timeout=0.25, default=None)
                    if after_text == before_text:
                        await self._paste_text_into_active(self._server_clipboard)
                return
            elif text_or_url in ("Control+a", "Control+A", "Control+z", "Control+Z", "Control+y", "Control+Y") or key_code in (1, 25, 26):
                ctrl_map = {1: ("a", "selectAll"), 25: ("y", "redo"), 26: ("z", "undo")}
                if text_or_url.lower().startswith("control+"):
                    kchar = text_or_url[-1].lower()
                    kcmd = {"a": "selectAll", "y": "redo", "z": "undo"}.get(kchar, "selectAll")
                else:
                    kchar, kcmd = ctrl_map.get(key_code, ("a", "selectAll"))
                if not await self._cdp_dispatch_key(kchar, modifiers=2, command=kcmd):
                    await asyncio.wait_for(self.page.keyboard.press(f"Control+{kchar}"), timeout=1.5)
                return
            else:
                await asyncio.wait_for(self.page.keyboard.type(text_or_url), timeout=1.5)
                return

        # 2. Fallback when text_or_url is empty: check ASCII / Latin-1 FIRST before AMIGA_RAWKEY_MAP
        if key_code == 8:
            await self.page.keyboard.press("Backspace")
        elif key_code == 127:
            await self.page.keyboard.press("Delete")
        elif key_code in (10, 13):
            await self.page.keyboard.press("Enter")
        elif key_code == 9:
            await self.page.keyboard.press("Tab")
        elif key_code == 27:
            await self.page.keyboard.press("Escape")
        elif key_code == 32:
            if not await self._scroll_if_not_editing(420):
                await self.page.keyboard.type(" ")
        elif (33 <= key_code <= 126) or (160 <= key_code <= 255):
            await self.page.keyboard.type(chr(key_code))
        elif key_code in AMIGA_RAWKEY_MAP:
            kname = AMIGA_RAWKEY_MAP[key_code]
            await self.page.keyboard.press(" " if kname == "Space" else kname)

    async def _activate_tab(self, tidx: int, old_page=None) -> None:
        if tidx < 0 or tidx >= len(self.tabs):
            return
        # Do NOT cancel in-flight background navigations on other tabs (e.g. during startup tab restore)
        target_page = self.tabs[tidx]
        if self._is_page_closed(target_page):
            fresh = await self._replace_tab_page(tidx, reason="closed on switch")
            if fresh is None:
                return
            if (
                self.active_tab_idx == tidx
                and self.page is not None
                and self._page_identity(self.page) == self._page_identity(fresh)
            ):
                self._cached_page_url = (fresh.url or "").lower()
                self._trigger_full_refresh(True)
                self._send_nav_update(fresh.url or self.portal_url, tab_idx=tidx)
                self._schedule_delayed_frames()
                return
            target_page = fresh
        self._tab_generation += 1
        self._switching_tab = True
        try:
            if old_page and self._page_identity(old_page) != self._page_identity(target_page):
                try:
                    await asyncio.wait_for(self._pause_page_media(old_page), timeout=0.6)
                except Exception:
                    pass
            await self._gc_current_cdp_page()
            await self._stop_screencast()
            await self._detach_cdp()
            self.active_tab_idx = tidx
            self.page = target_page
            self._video_element_playing = False
            self._last_video_eval_time = 0.0
            if self.is_video_mode and self.stream_mode != "h264" and self.codec_mode != "h264":
                self.is_video_mode = False
                self.jpeg_quality = self.base_jpeg_quality
                self.current_screencast_quality = self.base_jpeg_quality
            self.last_frame_hash = None
            self.force_full_frame = True

            # Wake Chromium renderer immediately from background throttling
            try:
                await target_page.bring_to_front()
            except Exception:
                pass

            # Only resize viewport when dimensions actually changed — avoids triggering
            # expensive full-page re-layout / re-pagination on heavy apps like read.amazon.com
            if not getattr(self, "_full_desktop_mode", False):
                try:
                    vp = target_page.viewport_size
                    if not vp or vp.get("width") != self.width or vp.get("height") != self.height:
                        await self._set_viewport(target_page, self.width, self.height)
                except Exception:
                    pass

            if self.context and self.is_chromium_engine:
                await self._attach_direct_cdp(target_page)
                if not getattr(self, "_full_desktop_mode", False):
                    await self._start_screencast()
            else:
                self.cdp = None
        finally:
            self._switching_tab = False

        # Trigger immediate frame capture BEFORE running background JS tasks
        self.last_frame_hash = None
        self.force_full_frame = True
        self._trigger_full_refresh(True)
        cur_page = self.page
        if cur_page is not None:
            self._cached_page_url = (cur_page.url or "").lower()
            self._send_nav_update(cur_page.url or "", tab_idx=tidx)
        self._schedule_delayed_frames()

        async def _post_switch_tasks() -> None:
            p = cur_page
            if not p or self.page is not p or not self.running:
                return
            need_refresh = False
            if getattr(p, "_vb_applied_dark_mode", None) != self.dark_mode:
                await self._apply_dark_mode(p)
                try:
                    setattr(p, "_vb_applied_dark_mode", self.dark_mode)
                except Exception:
                    pass
                need_refresh = True
            elif getattr(p, "_vb_applied_zoom", 100) != self.web_zoom_pct:
                await self._apply_web_styling(p)
                need_refresh = True
            if need_refresh and self.page is p:
                self._trigger_full_refresh(True)

        t = asyncio.create_task(_post_switch_tasks())
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    async def _pause_page_media(self, page) -> None:
        if not self.pause_bg_media or not page:
            return
        pause_js = """
        (() => {
            try {
                if (typeof window.__vortexPauseMedia === 'function') {
                    window.__vortexPauseMedia();
                }
            } catch(e) {}
            try {
                const pauseRoot = (root) => {
                    if (!root || !root.querySelectorAll) return;
                    root.querySelectorAll('video, audio').forEach(m => {
                        try { if (!m.paused) m.pause(); } catch(e) {}
                    });
                    root.querySelectorAll('*').forEach(el => {
                        if (el.shadowRoot) pauseRoot(el.shadowRoot);
                    });
                };
                pauseRoot(document);
            } catch(e) {}
        })();
        """
        try:
            frames = list(getattr(page, "frames", None) or [])
            if not frames:
                frames = [page]
            await asyncio.gather(
                *(asyncio.wait_for(frame.evaluate(pause_js), timeout=0.45) for frame in frames),
                return_exceptions=True,
            )
            self.last_audio_time = 0.0
        except Exception:
            pass

    async def _apply_dark_mode(self, page=None) -> None:
        target_page = page or self.page
        if not target_page:
            return
        is_dark = (self.dark_mode == 1)
        color_scheme = "dark" if is_dark else ("light" if self.dark_mode == 0 else "no-preference")
        try:
            await target_page.emulate_media(color_scheme=color_scheme)
        except Exception as exc:
            logger.debug("emulate_media color_scheme error: %s", exc)

        page_url = ""
        try:
            page_url = target_page.url or ""
        except Exception:
            pass

        lower_url = page_url.lower()
        is_twitch = "twitch.tv" in lower_url
        is_kindle = ("read.amazon." in lower_url) or ("lesen.amazon." in lower_url)

        if self.cdp is not None and self.is_chromium_engine:
            try:
                # Do NOT force Chromium Emulation.setAutoDarkModeOverride on Twitch or Kindle
                # because AutoDarkMode forcefully inverts video/canvas book surfaces into unreadable boxes!
                auto_dark = is_dark and not is_twitch and not is_kindle
                await self.cdp.send("Emulation.setAutoDarkModeOverride", {"enabled": auto_dark})
            except Exception as exc:
                logger.debug("Emulation.setAutoDarkModeOverride error: %s", exc)

        if is_kindle:
            # Kindle Cloud Reader renders book pages onto <canvas> / transparent bitmap <img> tiles.
            # If the user already has Kindle's native dark theme active (.kg-client-theme--dark or dark body),
            # we MUST NOT apply DarkReader, AutoDarkMode, or CSS inversion — otherwise black turns white!
            # Only apply CSS inversion when Kindle is in light mode (light background).
            try:
                if is_dark:
                    kindle_dark_js = """
                    (() => {
                        try {
                            if (typeof DarkReader !== 'undefined') DarkReader.disable();
                            let f = document.getElementById('__vb_dark_flash');
                            if (f) f.remove();
                            let s = document.getElementById('__vb_kindle_dark_fix');
                            const hasNativeDark = !!document.querySelector('.kg-client-theme--dark');
                            let isDarkBg = hasNativeDark;
                            if (!isDarkBg && document.body) {
                                const m = getComputedStyle(document.body).backgroundColor.match(/\\d+/g);
                                if (m && m.length >= 3) {
                                    const lum = parseInt(m[0], 10) + parseInt(m[1], 10) + parseInt(m[2], 10);
                                    if (lum < 200 && !(m[3] === '0')) isDarkBg = true;
                                }
                            }
                            if (isDarkBg) {
                                if (s) s.remove();
                            } else {
                                if (!s && document.head) {
                                    s = document.createElement('style');
                                    s.id = '__vb_kindle_dark_fix';
                                    document.head.appendChild(s);
                                }
                                if (s) {
                                    s.textContent = `
                                        html {
                                            filter: invert(0.91) hue-rotate(180deg) !important;
                                            background-color: #ffffff !important;
                                        }
                                        img[src*="images-amazon"], img[src*="media-amazon"], video {
                                            filter: invert(1) hue-rotate(180deg) !important;
                                        }
                                    `;
                                }
                            }
                        } catch(e) {}
                    })();
                    """
                    await target_page.evaluate(kindle_dark_js)
                else:
                    kindle_light_js = """
                    (() => {
                        try {
                            let s = document.getElementById('__vb_kindle_dark_fix');
                            if (s) s.remove();
                        } catch(e) {}
                    })();
                    """
                    await target_page.evaluate(kindle_light_js)
            except Exception as exc:
                logger.debug("Kindle dark mode evaluate error: %s", exc)

        elif is_twitch:
            # Native Twitch Dark Theme toggle (preserves video element, flawless dark UI)
            try:
                if is_dark:
                    tw_dark_js = """
                    (() => {
                        try {
                            if (typeof DarkReader !== 'undefined') DarkReader.disable();
                            let f = document.getElementById('__vb_dark_flash');
                            if (f) f.remove();
                            document.documentElement.classList.remove('tw-root--theme-light');
                            document.documentElement.classList.add('tw-root--theme-dark');
                            try { localStorage.setItem('twilight.theme', '1'); } catch(e) {}
                            let s = document.getElementById('__vb_tw_dark_fix');
                            if (!s && document.head) {
                                s = document.createElement('style');
                                s.id = '__vb_tw_dark_fix';
                                document.head.appendChild(s);
                            }
                            if (s) {
                                s.textContent = `
                                    .video-player, .video-player__container, .video-player__default-player, video {
                                        background-color: #000000 !important;
                                        filter: none !important;
                                    }
                                `;
                            }
                        } catch(e) {}
                    })();
                    """
                    await target_page.evaluate(tw_dark_js)
                else:
                    tw_light_js = """
                    (() => {
                        try {
                            document.documentElement.classList.remove('tw-root--theme-dark');
                            document.documentElement.classList.add('tw-root--theme-light');
                            try { localStorage.setItem('twilight.theme', '0'); } catch(e) {}
                            let s = document.getElementById('__vb_tw_dark_fix');
                            if (s) s.remove();
                        } catch(e) {}
                    })();
                    """
                    await target_page.evaluate(tw_light_js)
            except Exception as exc:
                logger.debug("Twitch native theme evaluate error: %s", exc)

        elif DARKREADER_JS:
            try:
                if is_dark:
                    has_dr = False
                    try:
                        has_dr = bool(await asyncio.wait_for(
                            target_page.evaluate("typeof DarkReader !== 'undefined'"),
                            timeout=0.5,
                        ))
                    except Exception:
                        has_dr = False
                    prefix = "" if has_dr else (DARKREADER_JS + "\n")
                    js = (
                        "(() => {"
                        "try {"
                        + prefix +
                        "if (typeof DarkReader !== 'undefined') {"
                        "DarkReader.enable({ brightness: 100, contrast: 90, sepia: 10 });"
                        "}"
                        "let s = document.getElementById('__vb_dark_flash');"
                        "if (!s && document.head) {"
                        "s = document.createElement('style');"
                        "s.id = '__vb_dark_flash';"
                        "document.head.appendChild(s);"
                        "}"
                        "if (s) s.textContent = 'html, body { background-color: #18181b !important; color: #f4f4f5 !important; }';"
                        "} catch (e) {}"
                        "})();"
                    )
                    await target_page.evaluate(js)
                else:
                    js = """
                    (() => {
                        try {
                            if (typeof DarkReader !== 'undefined') {
                                DarkReader.disable();
                            }
                            let s = document.getElementById('__vb_dark_flash');
                            if (s) s.remove();
                        } catch (e) {}
                    })();
                    """
                    await target_page.evaluate(js)
            except Exception as exc:
                logger.debug("DarkReader evaluate error: %s", exc)

        await self._apply_web_styling(target_page)
        try:
            setattr(target_page, "_vb_applied_dark_mode", self.dark_mode)
        except Exception:
            pass

    async def _apply_web_styling(self, page=None) -> None:
        target_page = page or self.page
        if not target_page:
            return
        try:
            css_font = self.web_font_family if self.web_font_family in ("serif", "monospace") else "sans-serif"
            fsize = max(10, min(36, int(getattr(self, "web_font_size", 16) or 16)))
            base_zoom = max(50, min(300, int(self.web_zoom_pct or 100)))

            if self.cdp is not None and self.is_chromium_engine:
                try:
                    await self.cdp.send(
                        "Page.setFontSizes",
                        {
                            "fontSizes": {
                                "standard": fsize,
                                "fixed": max(10, fsize - 2),
                            }
                        },
                    )
                except Exception:
                    pass

            page_url = ""
            try:
                page_url = (target_page.url or "").lower()
            except Exception:
                pass
            is_kindle = ("read.amazon." in page_url) or ("lesen.amazon." in page_url)

            dark_css = ""
            if not is_kindle:
                if self.dark_mode == 1:
                    dark_css = ":root, html { color-scheme: dark !important; } html, body { background-color: #18181b !important; color: #f4f4f5 !important; }"
                elif self.dark_mode == 0:
                    dark_css = ":root, html { color-scheme: light !important; }"

            zoom_css_val = "" if base_zoom == 100 else f"{base_zoom}%"
            js = f"""
            (() => {{
                try {{
                    if (document.documentElement) {{
                        document.documentElement.style.zoom = '{zoom_css_val}';
                        void document.documentElement.offsetHeight;
                    }}
                    let style = document.getElementById('__vb_font_override');
                    if (!style && document.head) {{
                        style = document.createElement('style');
                        style.id = '__vb_font_override';
                        document.head.appendChild(style);
                    }}
                    if (style) {{
                        style.textContent = 'html {{ scroll-behavior: auto !important; }} body, input, select, textarea {{ font-family: {css_font}; }} {dark_css}';
                    }}
                }} catch (e) {{}}
            }})();
            """
            await target_page.evaluate(js)
            try:
                setattr(target_page, "_vb_applied_zoom", base_zoom)
            except Exception:
                pass
        except Exception:
            pass

    def _on_page_updated(self) -> None:
        self._trigger_full_refresh()
        if self.page and self.running:
            t = asyncio.create_task(self._apply_dark_mode(self.page))
            self.background_tasks.add(t)
            t.add_done_callback(self.background_tasks.discard)

    async def _handle_navigation(self, raw_cmd: str) -> None:
        if not self.page or not raw_cmd:
            return
        cmd = raw_cmd.strip()
        if not cmd:
            return

        if cmd.upper().startswith("@AUTH:"):
            # Authentication is handled once at connect time (see _admit_client); never log the token.
            return

        if cmd.upper() == "@PAUSE":
            # Sent by the client before modal dialogs and on iconify (protocol extension, old servers ignore it)
            self.client_paused = True
            logger.info("Client paused streaming (modal dialog / iconified)")
            return

        if cmd.upper() == "@PAUSE_VIDEO":
            self.client_video_paused = True
            logger.info("Client paused video frames (iconified)")
            return

        if cmd.upper() in ("@RESUME", "@RESUME_VIDEO"):
            if cmd.upper() == "@RESUME":
                self.client_paused = False
            self.client_video_paused = False
            logger.info("Client resumed streaming (%s)", cmd.upper())
            self.force_full_frame = True
            self._trigger_full_refresh(True)
            return

        if cmd.upper() == "@CAP:YUV_RECT":
            self.allow_yuv_rect = True
            logger.info("Client enabled 2D YUV420P dirty-rect streaming (CODEC_LZ4_RECT)")
            return

        if cmd.upper().startswith("@STREAM_MODE:"):
            m = cmd.split(":", 1)[1].strip().lower()
            if m in ("h264", "video"):
                self.stream_mode = "h264"
                logger.info("Client requested STREAM_MODE: H.264 continuous video stream")
            elif m in ("dirtyrect", "lz4"):
                self.stream_mode = "lz4"
                if self._h264_encoder:
                    self._h264_encoder.stop()
                    self._h264_encoder = None
                logger.info("Client requested STREAM_MODE: LZ4 dirty-rect (classic)")
            elif m in ("auto", "adaptive"):
                self.stream_mode = "auto"
                logger.info("Client requested STREAM_MODE: Auto (adaptive H.264 for video, LZ4 for browsing)")
            self._trigger_full_refresh(True)
            return

        if cmd.upper().startswith("@VIDEO_BITRATE:"):
            try:
                br = int(cmd.split(":", 1)[1].strip())
                self.video_bitrate_k = max(500, min(50000, br))
                if self._h264_encoder:
                    self._h264_encoder.stop()
                    self._h264_encoder = None
                logger.info("Client set H.264 video stream bitrate to %d kbps", self.video_bitrate_k)
            except Exception:
                pass
            return

        if cmd.upper().startswith("@CODEC:"):
            c = cmd.split(":", 1)[1].strip().lower()
            if c in ("mjpeg", "jpeg"):
                self.codec_mode = "jpeg"
                logger.info("Switched streaming codec to Motion-JPEG (CODEC_JPEG)")
            elif c == "lz4":
                self.codec_mode = "lz4"
                logger.info("Switched streaming codec to LZ4 (CODEC_LZ4)")
            elif c in ("h264", "vaapi"):
                self.codec_mode = "h264"
                logger.info("Switched streaming codec to H.264 (CODEC_H264)")
            elif c == "auto":
                self.codec_mode = "auto"
                logger.info("Switched streaming codec to Auto")
            self._trigger_full_refresh(True)
            return

        if cmd.upper().startswith("@FORMAT:"):
            f = cmd.split(":", 1)[1].strip().lower()
            # VORTEX_PAGE_FORMAT=argb32|rgb565|yuv420 overrides the client's wire format for page
            # frames (video still goes H.264). argb32 = full colour resolution, ~2.7x the bytes of yuv420.
            forced = os.environ.get("VORTEX_PAGE_FORMAT", "").strip().lower()
            if forced:
                if forced != f:
                    logger.info("Client asked for pixel format %s, VORTEX_PAGE_FORMAT forces %s", f, forced)
                f = forced
            new_fmt = None
            if f in ("rgb565", "16", "16bit"):
                new_fmt = FMT_RGB565
            elif f in ("argb32", "32", "32bit"):
                new_fmt = FMT_ARGB32
            elif f in ("yuv", "yuv420", "yuv420p", "12", "12bit"):
                new_fmt = FMT_YUV420P
            if new_fmt is not None and new_fmt != self.pixel_format:
                self.pixel_format = new_fmt
                if new_fmt == FMT_YUV420P:
                    fmt_name = "Planar YUV420p (12-bit)"
                elif new_fmt == FMT_RGB565:
                    fmt_name = "RGB565 (16-bit)"
                else:
                    fmt_name = "ARGB32 (32-bit)"
                logger.info("Client requested pixel format switch to %s", fmt_name)
                self._ensure_work_buffers(self.width, self.height, new_fmt)
                self._trigger_full_refresh(True)
            return

        if cmd.upper().startswith("@JPEG_QUALITY:"):
            try:
                q = int(cmd.split(":", 1)[1].strip())
                fhd_cap = _fullhd_jpeg_cap()
                if self.width * self.height >= 1500000 and q > fhd_cap:
                    logger.info("1080p Full HD mode active: clamping requested JPEG quality %d -> %d (VORTEX_FULLHD_JPEG_CAP)", q, fhd_cap)
                    q = fhd_cap
                self.base_jpeg_quality = max(20, min(100, q))
                self.video_jpeg_quality = min(self.base_jpeg_quality, 75)
                target_q = self.video_jpeg_quality if self.is_video_mode else self.base_jpeg_quality
                await self._set_screencast_quality(target_q)
                logger.info("Set JPEG/MJPEG base quality to %d (current=%d)", self.base_jpeg_quality, self.jpeg_quality)
            except Exception:
                pass
            return

        if cmd.upper().startswith("@FPS:"):
            try:
                fps = int(cmd.split(":", 1)[1].strip())
                self.target_fps = max(1, min(60, fps))
                logger.info("Set target streaming FPS to %d", self.target_fps)
            except Exception:
                pass
            return

        if cmd.upper().startswith("@EXTPLAY_AUTO:"):
            val = cmd.split(":", 1)[1].strip().lower()
            self.ext_play_auto_youtube = val not in ("0", "false", "off", "no")
            logger.info("Client set automatic external player for YouTube clicks: %s", self.ext_play_auto_youtube)
            return

        if cmd.upper().startswith("@HEADED:"):
            global _server_headed_override
            val = cmd.split(":", 1)[1].strip().lower()
            _server_headed_override = val not in ("0", "false", "off", "no")
            _save_headed_override(_server_headed_override)
            logger.info("Client set server headed browser mode (saved, applies on next connect): %s", _server_headed_override)
            return

        if cmd.upper().startswith("@CORE:"):
            global _server_core_override
            val = cmd.split(":", 1)[1].strip().lower()
            if val not in _VALID_CORES:
                logger.warning("Ignoring unknown automation core from client: %r", val[:20])
                return
            _server_core_override = val
            _save_core_override(val)
            logger.info("Client set browser automation core (saved, applies on next connect): %s", val)
            return

        if cmd.startswith("@EXTPLAY:"):
            raw_target = cmd.split(":", 1)[1].strip()
            self._spawn_bg(self._launch_external_player(raw_target))
            return

        if cmd.upper() == "@FIND":
            if self.page:
                await self._safe_eval("() => window.__vortexFindInPage && window.__vortexFindInPage.open()", timeout=0.6)
                self._trigger_full_refresh(True)
                self._schedule_delayed_frames()
            return

        if cmd.upper() == "@FIND_NEXT":
            if self.page:
                await self._safe_eval("() => window.__vortexFindInPage && window.__vortexFindInPage.next()", timeout=0.6)
                self._trigger_full_refresh(True)
                self._schedule_delayed_frames()
            return

        if cmd.upper() == "@FIND_PREV":
            if self.page:
                await self._safe_eval("() => window.__vortexFindInPage && window.__vortexFindInPage.prev()", timeout=0.6)
                self._trigger_full_refresh(True)
                self._schedule_delayed_frames()
            return

        if cmd.upper() in ("@REFRESH", "@REDRAW"):
            logger.info("Client requested immediate frame refresh")
            self._trigger_full_refresh(True)
            return

        if cmd.upper().startswith("@RESIZE:"):
            try:
                dims = cmd.split(":", 1)[1].lower().split("x")
                new_w = max(320, min(1920, int(dims[0]) & ~1))
                new_h = max(200, min(1080, int(dims[1]) & ~1))
                self._last_client_resize = time.monotonic()
                self._viewport_resync_count = 0
                if (new_w, new_h) != (self.width, self.height):
                    logger.info("Syncing browser viewport 1:1 to Amiga window: %dx%d", new_w, new_h)
                    self.width = new_w
                    self.height = new_h
                    fhd_cap = _fullhd_jpeg_cap()
                    if new_w * new_h >= 1500000 and self.base_jpeg_quality > fhd_cap:
                        self.base_jpeg_quality = fhd_cap
                        if not self.is_video_mode:
                            self.jpeg_quality = fhd_cap
                            self.current_screencast_quality = fhd_cap
                    self._trigger_full_refresh(True)
                    if getattr(self, "_x11_display_bytes", None) and _FAST_PIXCONV is not None and _HAS_X11_CAPTURE:
                        _FAST_PIXCONV.x11_resize_main_window(self._x11_display_bytes, new_w, new_h)
                    elif getattr(self, "_win32_desktop", None) is not None:
                        self._win32_desktop.resize_window(new_w, new_h)
                    else:
                        await self._cancel_mobile_metrics_check()
                        await self._set_viewport(self.page, new_w, new_h)
                        if self.is_chromium_engine:
                            if self.cdp is not None and self._current_spoof_spec().get("is_mobile"):
                                await self._apply_spoof_cdp_to_session(self.cdp, target_page=self.page)
                            await self._stop_screencast()
                            await self._start_screencast()
                            await self._schedule_mobile_metrics_check(self.page)
                    self._trigger_full_refresh(True)
                else:
                    self._trigger_full_refresh(True)
            except Exception as exc:
                logger.warning("Viewport resize error: %s", exc)
            return

        if cmd.upper().startswith("@ZOOM:"):
            try:
                zoom_val = int(cmd.split(":", 1)[1].strip())
                self.web_zoom_pct = max(50, min(300, zoom_val))
                logger.info("Setting web zoom to %d%%", self.web_zoom_pct)
                await self._apply_web_styling()
                self.last_frame_hash = None
                self.force_full_frame = True
                self._trigger_full_refresh(True)
                self._schedule_delayed_frames()
            except Exception as exc:
                logger.warning("Zoom error: %s", exc)
            return

        if cmd.upper().startswith("@FONTSIZE:"):
            try:
                fs_val = int(cmd.split(":", 1)[1].strip())
                self.web_font_size = max(10, min(36, fs_val))
                logger.info("Setting headless browser font size to %dpx", self.web_font_size)
                await self._apply_web_styling()
                self._trigger_full_refresh(True)
            except Exception as exc:
                logger.warning("Fontsize error: %s", exc)
            return

        if cmd.upper().startswith("@FONT:"):
            try:
                self.web_font_family = cmd.split(":", 1)[1].strip().lower()
                logger.info("Setting web font family to %s", self.web_font_family)
                await self._apply_web_styling()
                self._trigger_full_refresh(True)
            except Exception as exc:
                logger.warning("Font error: %s", exc)
            return

        if cmd.upper().startswith("@CHARSET:"):
            try:
                raw_cs = cmd.split(":", 1)[1].strip().lower()
                if not re.fullmatch(r"[a-z0-9._:-]{1,40}", raw_cs):
                    logger.warning("Ignoring invalid charset value from client")
                    return
                self.web_charset = raw_cs
                logger.info("Setting web charset to %s", self.web_charset)
                js = """
                (cs) => {
                    try {
                        let meta = document.querySelector('meta[charset]');
                        if (meta) {
                            meta.setAttribute('charset', cs);
                        } else if (document.head) {
                            meta = document.createElement('meta');
                            meta.setAttribute('charset', cs);
                            document.head.prepend(meta);
                        }
                    } catch (e) {}
                }
                """
                await self.page.evaluate(js, self.web_charset)
                self._trigger_full_refresh(True)
            except Exception as exc:
                logger.warning("Charset error: %s", exc)
            return

        if cmd.upper().startswith("@LANG:"):
            raw_lang = cmd.split(":", 1)[1].strip()
            if self.locale_explicit:
                logger.info("Ignoring client @LANG:%s (server --locale=%s explicitly set)", raw_lang, self.browser_locale)
                return
            norm = normalize_bcp47_locale(raw_lang)
            if not norm:
                logger.warning("Ignoring invalid @LANG locale: %r", raw_lang)
                return
            if norm != self.browser_locale:
                self.browser_locale = norm
                accept_lang = build_accept_language(norm)
                nav_langs_json = json.dumps(build_navigator_languages(norm))
                if self.context:
                    try:
                        await self.context.set_extra_http_headers({"Accept-Language": accept_lang})
                    except Exception:
                        pass
                    try:
                        await self.context.add_init_script(f"window.__vortex_languages = {nav_langs_json};")
                    except Exception:
                        pass
                if self.cdp and self.is_chromium_engine:
                    try:
                        await self.cdp.send("Emulation.setLocaleOverride", {"locale": norm})
                    except Exception:
                        pass
                    try:
                        await self.cdp.send("Network.setExtraHTTPHeaders", {"headers": {"Accept-Language": accept_lang}})
                    except Exception:
                        pass
                if self.page:
                    try:
                        await self.page.evaluate(f"window.__vortex_languages = {nav_langs_json};")
                    except Exception:
                        pass
                if self.spoof_profile != "default" and self.cdp and self.is_chromium_engine:
                    await self._apply_spoof_cdp_to_session(self.cdp, target_page=self.page)
                logger.info("Applied Amiga client locale: %s (Accept-Language: %s)", norm, accept_lang)
            return

        if cmd.upper().startswith("@SPOOF_RELOAD:"):
            raw_prof = cmd.split(":", 1)[1].strip()
            await self._apply_spoof_profile(raw_prof, reload_active=True)
            return

        if cmd.upper().startswith("@SPOOF:") or cmd.upper().startswith("@PROFILE:"):
            raw_prof = cmd.split(":", 1)[1].strip()
            await self._apply_spoof_profile(raw_prof, reload_active=False)
            return

        if cmd.upper().startswith("@DARKMODE:") or cmd.upper().startswith("@THEME:"):
            try:
                val = cmd.split(":", 1)[1].strip()
                if val in ("1", "dark", "dunkel", "true"):
                    self.dark_mode = 1
                elif val in ("2", "auto"):
                    self.dark_mode = 2
                else:
                    self.dark_mode = 0
                logger.info("Setting Dark Mode to %d (0=Light, 1=Dark, 2=Auto)", self.dark_mode)
                await self._apply_dark_mode()
                self._trigger_full_refresh(True)
            except Exception as exc:
                logger.warning("DarkMode error: %s", exc)
            return

        if cmd.upper().startswith("@DOWNLOAD:"):
            dl_url = cmd.split(":", 1)[1].strip()
            if dl_url:
                t = asyncio.create_task(self._direct_download_url(dl_url))
                self.background_tasks.add(t)
                t.add_done_callback(self.background_tasks.discard)
            return

        if cmd.upper().startswith("@SOFTSCROLL:"):
            val = cmd.split(":", 1)[1].strip()
            self.soft_scroll = (val == "1" or val.lower() == "true")
            logger.info("Softscrolling set to %s", self.soft_scroll)
            return

        if cmd.upper().startswith("@PAUSE_BG_MEDIA:"):
            val = cmd.split(":", 1)[1].strip()
            self.pause_bg_media = (val == "1" or val.lower() == "true")
            logger.info("Pause background media set to %s", self.pause_bg_media)
            return

        if cmd.upper().startswith("@NEWTAB"):
            self._client_nav_received.set()
            parts = cmd.split(":", 1)
            target = parts[1].strip() if len(parts) > 1 else ""
            if is_startpage_url(target, self.portal_url):
                target = self.portal_url
            elif is_blocked_client_url(target):
                logger.warning("Blocked @NEWTAB to disallowed URL scheme: %s", target[:80])
                self._send_progress(100, "URL-Schema nicht erlaubt")
                target = self.portal_url
            elif not (target.startswith("http://") or target.startswith("https://")):
                target = "https://" + target
            if self.context:
                # Do NOT cancel other tabs' background navigations (e.g. Tab 0 restoring on startup)
                try:
                    self._creating_tab = True
                    self._tab_generation += 1
                    self._switching_tab = True
                    old_page = self.page
                    if old_page and not self._is_page_closed(old_page):
                        try:
                            await asyncio.wait_for(self._pause_page_media(old_page), timeout=0.6)
                        except Exception:
                            pass
                    await self._gc_current_cdp_page()
                    await self._stop_screencast()
                    await self._detach_cdp()
                    new_page = await self.context.new_page()
                    self.tabs.append(new_page)
                    self.active_tab_idx = len(self.tabs) - 1
                    self.page = new_page
                    self._video_element_playing = False
                    self._last_video_eval_time = 0.0
                    if self.is_video_mode and self.stream_mode != "h264" and self.codec_mode != "h264":
                        self.is_video_mode = False
                        self.jpeg_quality = self.base_jpeg_quality
                        self.current_screencast_quality = self.base_jpeg_quality
                    self.last_frame_hash = None
                    self.force_full_frame = True
                    self._setup_page_listeners(new_page)
                    try:
                        await self._set_viewport(new_page, self.width, self.height)
                    except Exception:
                        pass
                    if self.is_chromium_engine:
                        await self._attach_direct_cdp(new_page)
                        await self._start_screencast()
                    else:
                        self.cdp = None
                    self._switching_tab = False
                    await self._apply_dark_mode(new_page)
                    self._send_progress(20, f"Lade {target}...")
                    self._get_tab_history(new_page)["force_push"] = True
                    new_page = await self._safe_page_goto(new_page, target, wait_until="commit", timeout=15000)
                    nav_u = (new_page.url or "").strip()
                    if not nav_u or nav_u.startswith("about:"):
                        nav_u = target
                    self._record_tab_history(new_page, nav_u)
                    self._send_nav_update(nav_u)
                except Exception as exc:
                    logger.warning("New tab creation error: %s", exc)
                finally:
                    self._switching_tab = False
                    self._creating_tab = False
                self.last_frame_hash = None
                self.force_full_frame = True
                self._trigger_full_refresh(True)
                self._schedule_delayed_frames()
            return

        if cmd.upper().startswith("@SWITCHTAB:"):
            self._client_nav_received.set()
            try:
                tidx = int(cmd.split(":", 1)[1].strip())
                if 0 <= tidx < len(self.tabs):
                    cdp_ok = (
                        not self.is_chromium_engine
                        or (
                            self.cdp is not None
                            and (not isinstance(self.cdp, DirectCDPSession) or self.cdp.connected)
                        )
                    )
                    target_tab = self.tabs[tidx]
                    same_tab = (
                        tidx == self.active_tab_idx
                        and self.page is not None
                        and self._page_identity(self.page) == self._page_identity(target_tab)
                        and not self._is_page_closed(target_tab)
                        and cdp_ok
                    )
                    if same_tab:
                        self._trigger_full_refresh(True)
                        return
                    old_page = self.page if tidx != self.active_tab_idx else None
                    await self._activate_tab(tidx, old_page=old_page)
            except Exception as exc:
                logger.warning("Switch tab error: %s", exc)
            return

        if cmd.upper().startswith("@CLOSETAB:"):
            try:
                tidx = int(cmd.split(":", 1)[1].strip())
                if 0 <= tidx < len(self.tabs) and len(self.tabs) > 1:
                    p_to_close = self.tabs.pop(tidx)
                    self._cancel_nav_task(p_to_close)
                    was_active = (
                        self.page is not None
                        and self._page_identity(p_to_close) == self._page_identity(self.page)
                    )
                    if was_active:
                        self._tab_generation += 1
                        self._switching_tab = True
                        try:
                            await self._stop_screencast()
                            await self._detach_cdp()
                        except Exception:
                            self._switching_tab = False
                    await self._force_close_page(p_to_close)
                    if tidx < self.active_tab_idx:
                        self.active_tab_idx -= 1
                    elif self.active_tab_idx >= len(self.tabs):
                        self.active_tab_idx = len(self.tabs) - 1
                    if was_active:
                        try:
                            await self._activate_tab(self.active_tab_idx)
                        finally:
                            self._switching_tab = False
                    _reclaim_python_memory()
            except Exception as exc:
                self._switching_tab = False
                logger.warning("Close tab error: %s", exc)
            return

        if cmd.upper().startswith("@TWITCH_TOKEN:"):
            token = cmd.split(":", 1)[1].strip()
            if token:
                try:
                    await _cdp_set_cookies(self.context, [{
                        "name": "auth-token",
                        "value": token,
                        "domain": ".twitch.tv",
                        "path": "/",
                        "expires": time.time() + 180 * 86400.0,
                    }])
                    token_path = os.path.join(get_vortex_config_dir(), "twitch_token.txt")
                    tmp_tok = f"{token_path}.tmp.{os.getpid()}"
                    with open(tmp_tok, "w", encoding="utf-8") as f:
                        f.write(token)
                    try:
                        os.chmod(tmp_tok, 0o600)
                    except Exception:
                        pass
                    os.replace(tmp_tok, token_path)
                    _mark_login_imported(token_path)
                    logger.info("Saved Twitch auth-token to %s and active cookie jar", token_path)
                    self._schedule_storage_save(delay=0.5)
                    t = asyncio.create_task(self.page.goto("https://www.twitch.tv", wait_until="commit", timeout=15000))
                    self.background_tasks.add(t)
                    t.add_done_callback(self.background_tasks.discard)
                except Exception as exc:
                    logger.warning("Error applying twitch token: %s", exc)
            return

        if cmd.upper().startswith("@AUTOLOGIN_FILL:"):
            payload = cmd.split(":", 1)[1]
            user, pwd = (payload.split("\t", 1) if "\t" in payload else (payload.split(" ", 1) if " " in payload else (payload, "")))
            await self._perform_auto_login(user, pwd, submit=False)
            return

        if cmd.upper().startswith("@AUTOLOGIN:"):
            payload = cmd.split(":", 1)[1]
            user, pwd = (payload.split("\t", 1) if "\t" in payload else (payload.split(" ", 1) if " " in payload else (payload, "")))
            await self._perform_auto_login(user, pwd, submit=True)
            return

        if cmd.startswith("@"):
            upper_cmd = cmd.upper()
            known_nav = ("@BACK", "@FORWARD", "@RELOAD", "@STOP", "@HOME")
            if upper_cmd not in known_nav:
                logger.warning("Ignoring unhandled internal '@' command: %s", cmd.split(":", 1)[0])
                return

        self._client_nav_received.set()
        cur_hist = self._get_tab_history(self.page) if self.page else {"history": [], "idx": -1}
        logger.info(
            "INPUT_GOTO_URL: %s (tab[%d] history idx=%d/%d)",
            cmd,
            self.active_tab_idx,
            cur_hist["idx"],
            len(cur_hist["history"]),
        )
        self._cancel_nav_task(self.page)
        self._trigger_full_refresh()
        self._schedule_delayed_frames()

        nav_page_init = self.page
        nav_page_key = self._page_identity(nav_page_init) if nav_page_init is not None else None
        nav_tab_gen = self._tab_generation

        async def _nav_bg():
            nav_page = nav_page_init
            resolved_target = ""
            cmd_upper = cmd.upper()
            try:
                if nav_page is None:
                    return
                self._send_progress(25, f"Lade {cmd[:30]}...")
                if cmd_upper == "@BACK":
                    hist = self._get_tab_history(nav_page)
                    if hist["idx"] > 0:
                        hist["idx"] -= 1
                        target_url = hist["history"][hist["idx"]]
                        resolved_target = target_url
                        logger.info(
                            "Navigating tab[%d] @BACK to history[%d]: %s",
                            self._find_tab_index(nav_page),
                            hist["idx"],
                            target_url,
                        )
                        hist["jumping"] = True
                        try:
                            nav_page = await self._safe_page_goto(nav_page, target_url, wait_until="commit", timeout=12000)
                        finally:
                            hist["jumping"] = False
                    elif not is_startpage_url(nav_page.url or "", self.portal_url):
                        resolved_target = self.portal_url
                        logger.info(
                            "Navigating tab[%d] @BACK fallback to portal: %s",
                            self._find_tab_index(nav_page),
                            self.portal_url,
                        )
                        if not hist["history"] or hist["history"][0] != self.portal_url:
                            hist["history"].insert(0, self.portal_url)
                            hist["times"].insert(0, time.monotonic())
                        hist["idx"] = 0
                        hist["jumping"] = True
                        try:
                            nav_page = await self._safe_page_goto(nav_page, self.portal_url, wait_until="commit", timeout=10000)
                        finally:
                            hist["jumping"] = False
                elif cmd_upper == "@FORWARD":
                    hist = self._get_tab_history(nav_page)
                    if hist["idx"] + 1 < len(hist["history"]):
                        hist["idx"] += 1
                        target_url = hist["history"][hist["idx"]]
                        resolved_target = target_url
                        logger.info(
                            "Navigating tab[%d] @FORWARD to history[%d]: %s",
                            self._find_tab_index(nav_page),
                            hist["idx"],
                            target_url,
                        )
                        hist["jumping"] = True
                        try:
                            nav_page = await self._safe_page_goto(nav_page, target_url, wait_until="commit", timeout=12000)
                        finally:
                            hist["jumping"] = False
                elif cmd_upper == "@RELOAD":
                    try:
                        if self._is_page_closed(nav_page):
                            raise RuntimeError("Target page is closed")
                        await nav_page.reload(wait_until="commit", timeout=15000)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        reload_url = (nav_page.url or "") if not self._is_page_closed(nav_page) else ""
                        if not reload_url or reload_url.startswith("about:"):
                            reload_url = self._cached_page_url or self.portal_url
                        resolved_target = reload_url
                        nav_page = await self._safe_page_goto(nav_page, reload_url, wait_until="commit", timeout=15000)
                elif cmd_upper == "@STOP":
                    await self._stop_page_loading(nav_page)
                elif cmd_upper == "@HOME":
                    resolved_target = self.portal_url
                    self._get_tab_history(nav_page)["force_push"] = True
                    nav_page = await self._safe_page_goto(nav_page, self.portal_url, wait_until="commit", timeout=10000)
                else:
                    target = cmd
                    if is_startpage_url(target, self.portal_url):
                        logger.info("Redirecting startpage request '%s' to '%s'", target, self.portal_url)
                        target = self.portal_url
                    elif is_blocked_client_url(target):
                        logger.warning("Blocked navigation to disallowed URL scheme: %s", target[:80])
                        self._send_progress(100, "URL-Schema nicht erlaubt")
                        return
                    elif not (
                        target.startswith("http://")
                        or target.startswith("https://")
                        or (_ALLOW_FILE_URLS and target.startswith("file://"))
                        or target.startswith("about:")
                    ):
                        if target.startswith("/search?q="):
                            q_raw = unquote(target.split("/search?q=", 1)[1])
                            target = f"https://duckduckgo.com/?q={quote_plus(q_raw)}"
                        elif " " in target or "." not in target:
                            target = f"https://duckduckgo.com/?q={quote_plus(target)}"
                        else:
                            target = "https://" + target
                    resolved_target = target
                    self._get_tab_history(nav_page)["force_push"] = True
                    nav_page = await self._safe_page_goto(nav_page, target, wait_until="commit", timeout=15000)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                logger.warning("Navigation warning for '%s': %s", cmd, exc)
            finally:
                if self._nav_task is asyncio.current_task():
                    self._nav_task = None
                if nav_page_key is not None and self._tab_nav_tasks.get(nav_page_key) is asyncio.current_task():
                    self._tab_nav_tasks.pop(nav_page_key, None)
                cur_u = ""
                try:
                    cur_u = (nav_page.url or "").strip() if (nav_page is not None and not self._is_page_closed(nav_page)) else ""
                except Exception:
                    cur_u = ""
                if (not cur_u or cur_u.startswith("about:")) and resolved_target:
                    cur_u = resolved_target
                if nav_page is not None and cur_u and cmd_upper not in ("@BACK", "@FORWARD", "@STOP", "@RELOAD"):
                    self._record_tab_history(nav_page, cur_u)
                still_active = (
                    self.running
                    and self.page is not None
                    and nav_page is not None
                    and (
                        self._page_identity(self.page) == self._page_identity(nav_page)
                        or self._tab_generation == nav_tab_gen
                    )
                )
                if still_active:
                    self._send_progress(100, "Fertig")
                    if cur_u:
                        self._send_nav_update(cur_u)
                    self.active_until = time.monotonic() + 3.0
                    self._trigger_full_refresh(True)
                    self._schedule_delayed_frames()

        t = asyncio.create_task(_nav_bg())
        self._nav_task = t
        if nav_page_key is not None:
            self._tab_nav_tasks[nav_page_key] = t
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    async def _perform_auto_login(self, username: str, password: str, submit: bool = True) -> None:
        if not self.page:
            return
        if not submit:
            # The client picks saved credentials by the URL we last announced. If the page has
            # moved to another host since (redirect, quick click), never fill them in there.
            def _host(u: str) -> str:
                h = (urlparse(u or "").hostname or "").lower().rstrip(".")
                return h[4:] if h.startswith("www.") else h
            announced = _host(getattr(self, "_cached_page_url", "") or "")
            current = _host(self.page.url or "")
            if not current or (announced and announced != current):
                logger.warning("Auto-fill skipped: page host changed (%s -> %s)", announced, current)
                return
        logger.info("Executing Auto-Login for user: %r (submit=%s)", username, submit)
        if submit:
            self._send_progress(50, f"Auto-Login fuer '{username}'...")
        else:
            self._send_progress(50, "Zugangsdaten einfuellen...")

        js_script = """
        ([user, pass, shouldSubmit]) => {
            function isVisible(el) {
                if (!el) return false;
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
                const rect = el.getBoundingClientRect();
                return rect.width > 0 && rect.height > 0;
            }

            function setVal(elem, val) {
                if (!elem) return false;
                elem.focus();
                const valueSetter = Object.getOwnPropertyDescriptor(elem, 'value')?.set;
                const prototype = Object.getPrototypeOf(elem);
                const protoSetter = Object.getOwnPropertyDescriptor(prototype, 'value')?.set;
                if (protoSetter && valueSetter !== protoSetter) {
                    protoSetter.call(elem, val);
                } else if (valueSetter) {
                    valueSetter.call(elem, val);
                } else {
                    elem.value = val;
                }
                elem.dispatchEvent(new Event('focus', { bubbles: true }));
                elem.dispatchEvent(new Event('input', { bubbles: true }));
                elem.dispatchEvent(new Event('change', { bubbles: true }));
                elem.dispatchEvent(new Event('blur', { bubbles: true }));
                return true;
            }

            const doc = document;
            let pwInputs = Array.from(doc.querySelectorAll('input[type="password"]')).filter(isVisible);
            if (pwInputs.length === 0) {
                pwInputs = Array.from(doc.querySelectorAll('input[name*="pass" i], input[id*="pass" i]')).filter(isVisible);
            }
            const pwInput = pwInputs[0] || null;

            let userInputs = Array.from(doc.querySelectorAll(
                'input[autocomplete="username"], input[autocomplete="email"], input[type="email"], ' +
                'input[name*="user" i], input[name*="login" i], input[name*="email" i], input[name*="account" i], ' +
                'input[id*="user" i], input[id*="login" i], input[id*="email" i], input[id*="account" i], ' +
                'input[placeholder*="user" i], input[placeholder*="benutzer" i], input[placeholder*="login" i], ' +
                'input[placeholder*="e-mail" i], input[placeholder*="email" i], ' +
                'input[aria-label*="user" i], input[aria-label*="benutzer" i], input[aria-label*="login" i], input[aria-label*="email" i]'
            )).filter(isVisible);

            let userInput = userInputs[0] || null;
            if (!userInput && pwInput) {
                const form = pwInput.closest('form') || doc;
                const textInputs = Array.from(form.querySelectorAll('input[type="text"], input:not([type])')).filter(isVisible);
                if (textInputs.length > 0) {
                    userInput = textInputs[0];
                }
            }

            /* Never pre-fill non-login inputs (like search bars) when no login/password field exists */
            if (!pwInput && (!shouldSubmit || !userInput)) {
                return { userFilled: false, passFilled: false, submitted: false, foundUser: !!userInput, foundPass: false, foundSubmit: false };
            }

            let userFilled = false;
            let passFilled = false;
            if (userInput && user) {
                userFilled = setVal(userInput, user);
            }
            if (pwInput && pass) {
                passFilled = setVal(pwInput, pass);
            }

            let submitBtn = null;
            const form = (pwInput && pwInput.closest('form')) || (userInput && userInput.closest('form'));
            if (form) {
                submitBtn = form.querySelector('button[type="submit"], input[type="submit"]');
            }
            if (!submitBtn && shouldSubmit) {
                const allButtons = Array.from(doc.querySelectorAll('button, input[type="submit"], input[type="button"], a[role="button"]')).filter(isVisible);
                for (const btn of allButtons) {
                    const txt = (btn.innerText || btn.value || btn.getAttribute('aria-label') || '').trim().toLowerCase();
                    if (txt.includes('login') || txt.includes('log in') || txt.includes('sign in') || txt.includes('signin') ||
                        txt.includes('anmelden') || txt.includes('einloggen') || txt.includes('weiter') || txt.includes('next')) {
                        submitBtn = btn;
                        break;
                    }
                }
            }

            let submitted = false;
            if (shouldSubmit) {
                if (submitBtn) {
                    try { submitBtn.click(); submitted = true; } catch (e) {}
                } else if (form && (userFilled || passFilled)) {
                    try { form.submit(); submitted = true; } catch (e) {}
                }
            }
            return { userFilled, passFilled, submitted, foundUser: !!userInput, foundPass: !!pwInput, foundSubmit: !!submitBtn };
        }
        """
        try:
            # Only fill frames of the same origin as the top-level page: cross-origin iframes
            # (ads, trackers, embedded third-party widgets) must never receive stored credentials.
            def _origin(u: str) -> Tuple[str, str, Optional[int]]:
                try:
                    pu = urlparse(u or "")
                    return (pu.scheme.lower(), (pu.hostname or "").lower(), pu.port)
                except Exception:
                    return ("", "", None)

            main_origin = _origin(self.page.url or "")
            if main_origin[0] not in ("http", "https") or not main_origin[1]:
                self._send_progress(100, "Bereit")
                return
            frames = [self.page]
            for fr in list(self.page.frames):
                try:
                    if _origin(fr.url) == main_origin:
                        frames.append(fr)
                except Exception:
                    continue
            res = None
            for frame in frames:
                try:
                    res = await frame.evaluate(js_script, [username, password, submit])
                    if res and (res.get("userFilled") or res.get("passFilled")):
                        break
                except Exception:
                    continue

            if submit and res and not res.get("submitted") and (res.get("userFilled") or res.get("passFilled")):
                try:
                    await self.page.keyboard.press("Enter")
                except Exception:
                    pass

            if res and (res.get("userFilled") or res.get("passFilled")):
                self._send_progress(100, f"Auto-Login ausgefuehrt ({username})" if submit else f"Zugangsdaten eingefuellt ({username})")
                self.active_until = time.monotonic() + 2.0
                self._trigger_full_refresh(True)
                self._schedule_delayed_frames()
            else:
                self._send_progress(100, "Kein Login-Feld gefunden" if submit else "Bereit")
        except Exception as exc:
            logger.warning("Auto-Login error: %s", exc)
            self._send_progress(100, "Auto-Login Fehler")

    # ------------------------------------------------------------------------
    # Instant Browser-CDP Download Interceptor & Live Streamer (Server -> Amiga)
    # ------------------------------------------------------------------------
    async def _start_browser_download_monitor(self) -> None:
        """Subscribes to Chromium Browser.downloadWillBegin / Browser.downloadProgress via
        a browser-level CDP WebSocket so the Amiga ASL requester pops up within milliseconds
        of clicking any download link, instead of waiting for Chromium to finish downloading
        the entire file first."""
        if not self.is_chromium_engine or not _HAS_WEBSOCKETS or websockets is None:
            return
        await self._stop_browser_download_monitor()
        try:
            def _get_browser_ws_url() -> Optional[str]:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.cdp_port}/json/version", timeout=2.0) as resp:
                    info = json.loads(resp.read().decode("utf-8", errors="ignore"))
                    return info.get("webSocketDebuggerUrl")

            ws_url = await asyncio.get_running_loop().run_in_executor(None, _get_browser_ws_url)
            if not ws_url:
                return
            dl_dir = tempfile.mkdtemp(prefix="vb_cdp_dl_")
            ws = await websockets.connect(ws_url, max_size=4 * 1024 * 1024, open_timeout=3.0)
            self._browser_dl_dir = dl_dir
            self._browser_dl_ws = ws
            self._browser_dl_cmd_id = 1
            await ws.send(json.dumps({
                "id": 1,
                "method": "Browser.setDownloadBehavior",
                "params": {
                    "behavior": "allowAndName",
                    "downloadPath": dl_dir,
                    "eventsEnabled": True,
                },
            }))

            async def _reader_loop() -> None:
                try:
                    async for raw in ws:
                        if not self.running:
                            break
                        try:
                            msg = json.loads(raw)
                        except Exception:
                            continue
                        meth = msg.get("method")
                        if not meth:
                            continue
                        params = msg.get("params") or {}
                        if meth == "Browser.downloadWillBegin":
                            guid = str(params.get("guid") or "")
                            if not guid or guid in self._cdp_downloads:
                                continue
                            self._last_download_time = time.monotonic()
                            url = str(params.get("url") or "")
                            suggested = str(params.get("suggestedFilename") or "").strip()
                            if not suggested and url:
                                parsed = urlparse(url)
                                suggested = unquote(os.path.basename(parsed.path)).strip()
                            entry = {
                                "guid": guid,
                                "url": url,
                                "suggested": suggested,
                                "total_bytes": 0,
                                "received_bytes": 0,
                                "state": "inProgress",
                                "file_path": "",
                                "got_total_event": asyncio.Event(),
                                "progress_event": asyncio.Event(),
                                "done_event": asyncio.Event(),
                            }
                            self._cdp_downloads[guid] = entry
                            self._cdp_handled_guids.add(guid)
                            self._cdp_handled_keys[(url, suggested)] = time.monotonic()
                            t = asyncio.create_task(self._process_cdp_download(entry))
                            self.background_tasks.add(t)
                            t.add_done_callback(self.background_tasks.discard)
                        elif meth == "Browser.downloadProgress":
                            guid = str(params.get("guid") or "")
                            entry = self._cdp_downloads.get(guid)
                            if not entry:
                                continue
                            tb = params.get("totalBytes")
                            if isinstance(tb, (int, float)) and tb > 0:
                                entry["total_bytes"] = int(tb)
                            rb = params.get("receivedBytes")
                            if isinstance(rb, (int, float)) and rb >= 0:
                                entry["received_bytes"] = int(rb)
                            fp = params.get("filePath")
                            if fp:
                                entry["file_path"] = str(fp)
                            st = str(params.get("state") or "inProgress")
                            entry["state"] = st
                            if entry["total_bytes"] > 0 or st in ("completed", "canceled"):
                                entry["got_total_event"].set()
                            entry["progress_event"].set()
                            if st in ("completed", "canceled"):
                                entry["done_event"].set()
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    logger.debug("Browser CDP download monitor loop ended: %s", exc)

            self._browser_dl_task = asyncio.create_task(_reader_loop())
            logger.info("Instant Browser-CDP download monitor active (dir=%s)", dl_dir)
        except Exception as exc:
            logger.debug("Browser-CDP download monitor unavailable (%s); using Playwright fallback", exc)
            await self._stop_browser_download_monitor()

    async def _stop_browser_download_monitor(self) -> None:
        task = self._browser_dl_task
        self._browser_dl_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except Exception:
                pass
        ws = self._browser_dl_ws
        self._browser_dl_ws = None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        for entry in self._cdp_downloads.values():
            entry["done_event"].set()
            entry["got_total_event"].set()
            entry["progress_event"].set()
        self._cdp_downloads.clear()
        dl_dir = self._browser_dl_dir
        self._browser_dl_dir = ""
        if dl_dir and os.path.isdir(dl_dir):
            try:
                shutil.rmtree(dl_dir, ignore_errors=True)
            except Exception:
                pass

    async def _cdp_cancel_download(self, guid: str) -> None:
        ws = self._browser_dl_ws
        if ws is None or not guid:
            return
        try:
            self._browser_dl_cmd_id += 1
            await ws.send(json.dumps({
                "id": self._browser_dl_cmd_id,
                "method": "Browser.cancelDownload",
                "params": {"guid": guid},
            }))
        except Exception:
            pass

    @staticmethod
    def _find_partial_download(guid: str) -> str:
        """Locates the file Chromium is writing for this download. Rustwright, Patchright and
        Playwright set their own download folder after ours and Chromium uses the last one, so the
        growing file is usually in the driver's temp folder and not in self._browser_dl_dir."""
        base = glob.escape(tempfile.gettempdir())
        for name in (guid, f"{guid}.crdownload"):
            hits = glob.glob(os.path.join(base, "*", glob.escape(name)))
            if hits:
                return hits[0]
        return ""

    async def _process_cdp_download(self, entry: Dict[str, Any]) -> None:
        """Immediately opens the Amiga ASL FileRequester upon Browser.downloadWillBegin,
        then live-streams chunks as Chromium writes them (or cancels Chromium if rejected)."""
        guid = entry["guid"]
        download_id = self.next_download_id
        self.next_download_id += 1
        suggested = entry["suggested"] or f"download_{download_id}.bin"
        dl_dir = self._browser_dl_dir
        cr_path = os.path.join(dl_dir, f"{guid}.crdownload") if dl_dir else ""
        final_path = os.path.join(dl_dir, guid) if dl_dir else ""
        cancel_ev = asyncio.Event()
        self._active_download_cancels[download_id] = cancel_ev

        try:
            # Wait briefly (max 150ms) for the first Browser.downloadProgress event carrying Content-Length
            try:
                await asyncio.wait_for(entry["got_total_event"].wait(), timeout=0.15)
            except asyncio.TimeoutError:
                pass

            total_size = int(entry.get("total_bytes") or 0)
            if total_size == 0 and entry.get("state") == "completed":
                fp = entry.get("file_path") or final_path
                if fp and os.path.isfile(fp):
                    try:
                        total_size = os.path.getsize(fp)
                    except Exception:
                        pass

            logger.info(
                "Instant Download id=%d ready for Amiga ASL: '%s' (%d bytes, state=%s)",
                download_id, suggested, total_size, entry.get("state"),
            )
            self._send_progress(100, f"Download: {suggested[:40]}")

            loop = asyncio.get_running_loop()
            resp_future = loop.create_future()
            self.pending_downloads[download_id] = resp_future

            fname_bytes = suggested.encode("utf-8", errors="replace")[:255]
            fname_padded = fname_bytes.ljust(256, b"\x00")
            start_pkt = STRUCT_MSG_DL_START.pack(
                MSG_DOWNLOAD_START,
                download_id,
                total_size,
                fname_padded,
            )
            if not await self.send_packet(start_pkt):
                await self._cdp_cancel_download(guid)
                return

            try:
                accepted = await asyncio.wait_for(resp_future, timeout=300.0)
            finally:
                self.pending_downloads.pop(download_id, None)

            if not accepted:
                logger.info("Download id=%d rejected/cancelled by Amiga user; cancelling browser transfer.", download_id)
                await self._cdp_cancel_download(guid)
                return

            # Stream chunks live from the growing .crdownload file -> final completed file!
            sent_bytes = 0
            f_handle = None
            try:
                while self.running and not cancel_ev.is_set():
                    state = entry.get("state", "inProgress")
                    target_final = entry.get("file_path") or final_path

                    # Determine readable source file
                    if f_handle is None and not any(p and os.path.isfile(p) for p in (target_final, cr_path)):
                        cr_path = self._find_partial_download(guid) or cr_path
                    if _IS_WINDOWS:
                        # On Windows avoid holding an open handle across awaits so Chromium can rename .crdownload -> final
                        src_path = target_final if (target_final and os.path.isfile(target_final)) else (cr_path if (cr_path and os.path.isfile(cr_path)) else "")
                        chunk = b""
                        if src_path:
                            try:
                                with open(src_path, "rb") as wf:
                                    wf.seek(sent_bytes)
                                    chunk = wf.read(DOWNLOAD_CHUNK_SIZE)
                            except OSError:
                                chunk = b""
                    else:
                        if f_handle is None:
                            open_path = target_final if (target_final and os.path.isfile(target_final)) else (cr_path if (cr_path and os.path.isfile(cr_path)) else "")
                            if open_path:
                                try:
                                    f_handle = open(open_path, "rb")
                                    if sent_bytes > 0:
                                        f_handle.seek(sent_bytes)
                                except OSError:
                                    f_handle = None
                        chunk = f_handle.read(DOWNLOAD_CHUNK_SIZE) if f_handle is not None else b""

                    if chunk:
                        chunk_hdr = STRUCT_MSG_DL_CHUNK.pack(MSG_DOWNLOAD_CHUNK, download_id, len(chunk))
                        if not await self.send_packet(chunk_hdr + chunk):
                            await self._cdp_cancel_download(guid)
                            return
                        sent_bytes += len(chunk)
                        await asyncio.sleep(0.001)
                        continue

                    # Caught up to current EOF on disk
                    if state == "completed":
                        # Verify final renamed file has no unread tail bytes
                        if f_handle is not None:
                            try:
                                f_handle.close()
                            except Exception:
                                pass
                            f_handle = None
                        if target_final and os.path.isfile(target_final):
                            final_size = os.path.getsize(target_final)
                            if sent_bytes < final_size:
                                with open(target_final, "rb") as tf:
                                    tf.seek(sent_bytes)
                                    while self.running and not cancel_ev.is_set():
                                        tail = tf.read(DOWNLOAD_CHUNK_SIZE)
                                        if not tail:
                                            break
                                        chunk_hdr = STRUCT_MSG_DL_CHUNK.pack(MSG_DOWNLOAD_CHUNK, download_id, len(tail))
                                        if not await self.send_packet(chunk_hdr + tail):
                                            return
                                        sent_bytes += len(tail)
                                        await asyncio.sleep(0.001)
                        break

                    if state == "canceled":
                        logger.warning("Browser download id=%d was canceled before completion (%d bytes sent).", download_id, sent_bytes)
                        return

                    # Wait for more bytes from Chromium (or poll every 50ms since Chromium batches progress events)
                    entry["progress_event"].clear()
                    try:
                        await asyncio.wait_for(entry["progress_event"].wait(), timeout=0.05)
                    except asyncio.TimeoutError:
                        pass
            finally:
                if f_handle is not None:
                    try:
                        f_handle.close()
                    except Exception:
                        pass

            if cancel_ev.is_set():
                await self._cdp_cancel_download(guid)
                logger.info("Download id=%d stopped mid-transfer by Amiga user (%d bytes sent).", download_id, sent_bytes)
                return

            comp_pkt = STRUCT_MSG_DL_COMPLETE.pack(MSG_DOWNLOAD_COMPLETE, download_id)
            await self.send_packet(comp_pkt)
            logger.info("Instant Download id=%d completed (%d bytes streamed live to Amiga).", download_id, sent_bytes)
        except asyncio.TimeoutError:
            logger.warning("Download id=%d timed out waiting for Amiga ASL response.", download_id)
            await self._cdp_cancel_download(guid)
        except asyncio.CancelledError:
            await self._cdp_cancel_download(guid)
            raise
        except Exception as exc:
            logger.error("Error in instant CDP download id=%d: %s", download_id, exc)
        finally:
            self.pending_downloads.pop(download_id, None)
            self._active_download_cancels.pop(download_id, None)
            self._cdp_downloads.pop(guid, None)
            for p in {entry.get("file_path") or "", final_path, cr_path}:
                if p and os.path.isfile(p):
                    try:
                        os.remove(p)
                    except Exception:
                        pass

    def _is_cdp_handled_download(self, download: Download) -> bool:
        """True if the Browser-CDP download monitor already intercepted this download."""
        try:
            raw_sync = getattr(download, "_sync", download)
            dl_path = str(getattr(raw_sync, "_path", "") or "")
            if dl_path and os.path.basename(dl_path) in self._cdp_handled_guids:
                logger.debug("Skipping duplicate page.on(download) already handled via Browser-CDP (%s)", os.path.basename(dl_path))
                return True
            key = (str(getattr(download, "url", "") or ""), str(getattr(download, "suggested_filename", "") or "").strip())
            ts = self._cdp_handled_keys.get(key)
            if ts is not None and (time.monotonic() - ts) < 600.0:
                logger.debug("Skipping duplicate page.on(download) for %s (already handled via Browser-CDP)", key[1])
                return True
        except Exception:
            pass
        return False

    async def _process_download_unless_handled(self, download: Download) -> None:
        # The driver's event can overtake the monitor's WebSocket. Without this grace period the
        # same download was offered to the Amiga twice, once as an empty file.
        if self._browser_dl_task is not None and not self._browser_dl_task.done():
            await asyncio.sleep(0.5)
            if self._is_cdp_handled_download(download):
                return
        await self._process_download(download)

    def _on_download_event(self, download: Download) -> None:
        self._last_download_time = time.monotonic()
        if self._is_cdp_handled_download(download):
            return
        t = asyncio.create_task(self._process_download_unless_handled(download))
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    async def _direct_download_url(self, url: str) -> None:
        """
        Triggered from the Right-Click Context Menu ('Ziel speichern unter (ASL Download)...').
        Fast & responsive: retrieves HTTP headers within milliseconds, immediately prompts the Amiga
        user with the ASL FileRequester, and streams chunks in real-time as they are downloaded.
        """
        if not url:
            return
        download_id = self.next_download_id
        self.next_download_id += 1

        if url.startswith("/") and self.page and self.page.url:
            url = urljoin(self.page.url, url)

        parsed = urlparse(url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            # urllib also opens file:// and ftp://: a client could otherwise fetch any file of
            # the server host (e.g. @DOWNLOAD:file:///etc/shadow) through the download channel.
            logger.warning("Blocked direct download of non-HTTP URL: %s", url[:80])
            self._send_progress(100, "URL-Schema nicht erlaubt")
            return
        raw_name = unquote(os.path.basename(parsed.path)).strip()
        if not raw_name or raw_name in ("/", "download.php", "index.php"):
            # Check query string for ?file=... (e.g. OS4Depot download.php?file=video/media/v-mplayer.lha)
            if "file=" in parsed.query:
                qpart = parsed.query.split("file=", 1)[1].split("&", 1)[0]
                raw_name = os.path.basename(unquote(qpart))
        suggested = raw_name or f"download_{download_id}.bin"

        # Extract browser session cookies to forward
        cookie_header = ""
        if self.context:
            try:
                # Only the cookies the browser itself would send to this URL. All cookies of
                # every site used to go to the download host, leaking logins to any linked site.
                cookies = await self.context.cookies([url])
                cookie_header = "; ".join(f"{c['name']}={c['value']}" for c in cookies if c.get("name") and c.get("value"))
            except Exception:
                pass

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept": "*/*",
            "Referer": self.page.url if self.page else url,
        }
        if cookie_header:
            headers["Cookie"] = cookie_header

        def _fetch_headers_sync():
            req = urllib.request.Request(url, headers=headers)
            return urllib.request.urlopen(req, timeout=30)

        logger.info("Direct Download id=%d fast connect for '%s'...", download_id, url)
        resp = None
        try:
            resp = await asyncio.to_thread(_fetch_headers_sync)
        except Exception as exc:
            logger.warning("Fast urllib connect failed for '%s' (%s), falling back to Playwright request...", url, exc)
            if self.context:
                try:
                    resp_pw = await self.context.request.get(url, timeout=30000)
                    cd = resp_pw.headers.get("content-disposition", "")
                    if "filename=" in cd:
                        fn = cd.split("filename=", 1)[1].strip().strip('"').strip("'")
                        if fn:
                            suggested = os.path.basename(fn)
                    body = await resp_pw.body()
                    tmp_fd, tmp_path = tempfile.mkstemp(prefix=f"vb_direct_dl_{download_id}_")
                    with os.fdopen(tmp_fd, "wb") as f:
                        f.write(body)
                    await self._stream_cached_file_to_amiga(download_id, tmp_path, suggested)
                except Exception as e2:
                    logger.error("Download fallback failed: %s", e2)
            return

        try:
            # 1. Extract metadata from headers immediately
            cd = resp.headers.get("content-disposition", "")
            if "filename=" in cd:
                fn = cd.split("filename=", 1)[1].strip().strip('"').strip("'")
                if fn:
                    suggested = os.path.basename(fn)
            elif resp.geturl():
                final_path = urlparse(resp.geturl()).path
                base = unquote(os.path.basename(final_path)).strip()
                if base and "." in base:
                    suggested = base

            try:
                total_size = int(resp.headers.get("content-length", 0))
            except Exception:
                total_size = 0

            logger.info("Direct Download id=%d ready for ASL: '%s' (%d bytes)", download_id, suggested, total_size)

            # 2. Immediately send MSG_DOWNLOAD_START to open ASL Requester on Amiga!
            loop = asyncio.get_running_loop()
            resp_future = loop.create_future()
            self.pending_downloads[download_id] = resp_future

            fname_bytes = suggested.encode("utf-8", errors="replace")[:255]
            fname_padded = fname_bytes.ljust(256, b"\x00")
            start_pkt = STRUCT_MSG_DL_START.pack(
                MSG_DOWNLOAD_START,
                download_id,
                total_size,
                fname_padded,
            )
            if not await self.send_packet(start_pkt):
                resp.close()
                return

            # 3. Wait for user response from ASL requester
            try:
                accepted = await asyncio.wait_for(resp_future, timeout=300.0)
            finally:
                self.pending_downloads.pop(download_id, None)
            if not accepted:
                logger.info("Download id=%d cancelled by Amiga user.", download_id)
                resp.close()
                return

            # 4. Stream chunks directly from HTTP response to Amiga socket!
            total_sent = 0
            while self.running:
                chunk = await asyncio.to_thread(resp.read, DOWNLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                chunk_len = len(chunk)
                chunk_hdr = STRUCT_MSG_DL_CHUNK.pack(MSG_DOWNLOAD_CHUNK, download_id, chunk_len)
                if not await self.send_packet(chunk_hdr + chunk):
                    logger.warning("Socket disconnected during streaming of download id=%d", download_id)
                    resp.close()
                    return
                total_sent += chunk_len
                await asyncio.sleep(0.002)

            logger.info("Direct Download id=%d streaming complete (%d bytes sent).", download_id, total_sent)
            complete_pkt = STRUCT_MSG_DL_COMPLETE.pack(MSG_DOWNLOAD_COMPLETE, download_id)
            await self.send_packet(complete_pkt)

        except Exception as exc:
            logger.error("Direct download streaming error for '%s': %s", url, exc)
        finally:
            try:
                if resp:
                    resp.close()
            except Exception:
                pass
            self.pending_downloads.pop(download_id, None)

    async def _process_download(self, download: Download) -> None:
        """Fallback download handler (Firefox / non-CDP): opens the Amiga ASL requester
        immediately while saving the browser download concurrently in the background."""
        download_id = self.next_download_id
        self.next_download_id += 1

        suggested = download.suggested_filename or f"download_{download_id}.bin"
        logger.info("Intercepted browser download id=%d: '%s' (url=%s)", download_id, suggested, download.url)

        tmp_fd, tmp_path = tempfile.mkstemp(prefix=f"vb_dl_{download_id}_")
        os.close(tmp_fd)

        save_task = asyncio.create_task(download.save_as(tmp_path))
        try:
            # Open Amiga ASL immediately while download.save_as runs in background
            loop = asyncio.get_running_loop()
            resp_future = loop.create_future()
            self.pending_downloads[download_id] = resp_future

            fname_bytes = suggested.encode("utf-8", errors="replace")[:255]
            fname_padded = fname_bytes.ljust(256, b"\x00")
            total_size = 0
            if save_task.done() and not save_task.exception() and os.path.isfile(tmp_path):
                total_size = os.path.getsize(tmp_path)

            start_pkt = STRUCT_MSG_DL_START.pack(
                MSG_DOWNLOAD_START,
                download_id,
                total_size,
                fname_padded,
            )
            if not await self.send_packet(start_pkt):
                save_task.cancel()
                return

            try:
                accepted = await asyncio.wait_for(resp_future, timeout=300.0)
            finally:
                self.pending_downloads.pop(download_id, None)

            if not accepted:
                logger.info("Download id=%d rejected/cancelled by Amiga user.", download_id)
                try:
                    await download.cancel()
                except Exception:
                    pass
                save_task.cancel()
                return

            await save_task
            total_size = os.path.getsize(tmp_path)
            logger.info("Download id=%d accepted! Streaming %d bytes in 64KB chunks...", download_id, total_size)
            sent_bytes = 0
            with open(tmp_path, "rb") as f:
                while self.running:
                    chunk = f.read(DOWNLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    chunk_hdr = STRUCT_MSG_DL_CHUNK.pack(MSG_DOWNLOAD_CHUNK, download_id, len(chunk))
                    if not await self.send_packet(chunk_hdr + chunk):
                        return
                    sent_bytes += len(chunk)
                    await asyncio.sleep(0.002)

            comp_pkt = STRUCT_MSG_DL_COMPLETE.pack(MSG_DOWNLOAD_COMPLETE, download_id)
            await self.send_packet(comp_pkt)
            logger.info("Download id=%d completed (%d bytes streamed to Amiga).", download_id, sent_bytes)
        except asyncio.TimeoutError:
            logger.warning("Download id=%d timed out waiting for Amiga ASL response.", download_id)
            save_task.cancel()
        except Exception as exc:
            logger.error("Error processing browser download id=%d: %s", download_id, exc)
            if not save_task.done():
                save_task.cancel()
        finally:
            self.pending_downloads.pop(download_id, None)
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass

    async def _stream_cached_file_to_amiga(self, download_id: int, tmp_path: str, suggested: str) -> None:
        try:
            total_size = os.path.getsize(tmp_path)
            logger.info("Download id=%d cached on server (%d bytes). Waiting for Amiga ASL response...", download_id, total_size)

            loop = asyncio.get_running_loop()
            resp_future = loop.create_future()
            self.pending_downloads[download_id] = resp_future

            fname_bytes = suggested.encode("utf-8", errors="replace")[:255]
            fname_padded = fname_bytes.ljust(256, b"\x00")

            start_pkt = STRUCT_MSG_DL_START.pack(
                MSG_DOWNLOAD_START,
                download_id,
                total_size,
                fname_padded,
            )
            if not await self.send_packet(start_pkt):
                return

            try:
                accepted = await asyncio.wait_for(resp_future, timeout=300.0)
            finally:
                self.pending_downloads.pop(download_id, None)
            if not accepted:
                logger.info("Download id=%d rejected/cancelled by Amiga user.", download_id)
                return

            logger.info("Download id=%d accepted! Streaming %d bytes in 64KB chunks...", download_id, total_size)
            sent_bytes = 0
            with open(tmp_path, "rb") as f:
                while self.running:
                    chunk = f.read(DOWNLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    chunk_hdr = STRUCT_MSG_DL_CHUNK.pack(
                        MSG_DOWNLOAD_CHUNK,
                        download_id,
                        len(chunk),
                    )
                    if not await self.send_packet(chunk_hdr + chunk):
                        return
                    sent_bytes += len(chunk)
                    await asyncio.sleep(0.002)

            comp_pkt = STRUCT_MSG_DL_COMPLETE.pack(MSG_DOWNLOAD_COMPLETE, download_id)
            await self.send_packet(comp_pkt)
            logger.info("Download id=%d completed (%d bytes streamed to Amiga).", download_id, sent_bytes)

        except asyncio.TimeoutError:
            logger.warning("Download id=%d timed out waiting for Amiga ASL response.", download_id)
        except Exception as exc:
            logger.error("Error processing download id=%d: %s", download_id, exc)
        finally:
            self.pending_downloads.pop(download_id, None)
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass

    def _on_cdp_drag_intercepted(self, params: dict) -> None:
        """Triggered by Chromium CDP Input.dragIntercepted when user drags a draggable HTML5 element."""
        data = params.get("data") if isinstance(params, dict) else None
        if data:
            self._active_drag_data = data
            self._drag_entered = False
            self._send_progress(100, "Ziehe Element (Drag & Drop)...")
            logger.info("DirectCDP Input.dragIntercepted: items=%d", len(data.get("items") or []))

    # ------------------------------------------------------------------------
    # File Upload Interceptor (Amiga ASL FileRequester -> Server -> Browser)
    # ------------------------------------------------------------------------
    def _on_cdp_file_chooser_opened(self, params: dict) -> None:
        """Triggered directly by Chromium CDP Page.fileChooserOpened."""
        logger.info("DirectCDP Page.fileChooserOpened received: %r", params)
        now = time.monotonic()
        if self.pending_uploads:
            logger.info("Ignoring duplicate Page.fileChooserOpened: upload already in progress (%r)", list(self.pending_uploads.keys()))
            return
        if (now - self.last_upload_intercept_time) < 3.0:
            logger.info("Ignoring duplicate Page.fileChooserOpened: cooldown active (%.2fs)", now - self.last_upload_intercept_time)
            return
        self.last_upload_intercept_time = now

        backend_node_id = params.get("backendNodeId")
        frame_id = params.get("frameId")
        mode = params.get("mode", "selectSingle")
        t = asyncio.create_task(self._process_cdp_filechooser(backend_node_id, mode))
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    async def _process_cdp_filechooser(self, backend_node_id: Optional[int], mode: str) -> None:
        upload_id = self.next_upload_id
        self.next_upload_id += 1

        logger.info("Intercepted CDP file upload chooser id=%d (backendNodeId=%s, mode=%s, page=%s)",
                    upload_id, backend_node_id, mode, self.page.url if self.page else "")

        loop = asyncio.get_running_loop()
        resp_future = loop.create_future()
        chunk_queue = asyncio.Queue()
        self.pending_uploads[upload_id] = (None, resp_future, chunk_queue)

        tmp_path = None
        try:
            # 1. Send MSG_UPLOAD_REQUEST to Amiga to open ASL FileRequester
            accept_bytes = b"".ljust(256, b"\x00")
            req_pkt = STRUCT_MSG_UPLOAD_REQ.pack(
                MSG_UPLOAD_REQUEST,
                upload_id,
                0,  # max_size (0 = unconstrained)
                accept_bytes,
            )
            if not await self.send_packet(req_pkt):
                logger.warning("Could not send MSG_UPLOAD_REQUEST id=%d to Amiga", upload_id)
                return

            # 2. Wait up to 5 minutes for Amiga user to select a file in ASL FileRequester
            try:
                accepted, file_size, filename = await asyncio.wait_for(resp_future, timeout=300.0)
            except asyncio.TimeoutError:
                logger.warning("Upload id=%d timed out waiting for Amiga ASL selection", upload_id)
                return

            if not accepted or file_size == 0:
                logger.info("Upload id=%d cancelled by Amiga user or empty file", upload_id)
                return

            logger.info("Upload id=%d confirmed by Amiga: '%s' (%d bytes). Receiving chunks...",
                        upload_id, filename, file_size)

            # 3. Create temporary file on server to receive uploaded chunks
            safe_fname = re.sub(r'[^a-zA-Z0-9_.-]', '_', filename) or f"upload_{upload_id}.bin"
            tmp_fd, tmp_path = tempfile.mkstemp(prefix=f"vb_up_{upload_id}_", suffix=f"_{safe_fname}")

            received_bytes = 0
            with os.fdopen(tmp_fd, "wb") as f:
                while received_bytes < file_size and self.running:
                    try:
                        chunk_data = await asyncio.wait_for(chunk_queue.get(), timeout=30.0)
                    except asyncio.TimeoutError:
                        logger.warning("Upload id=%d timed out waiting for chunk from queue", upload_id)
                        break
                    f.write(chunk_data)
                    received_bytes += len(chunk_data)

            if received_bytes >= file_size:
                abs_tmp_path = os.path.abspath(tmp_path)
                logger.info("Upload id=%d fully received (%d bytes). Setting files in browser (%s)!",
                            upload_id, received_bytes, abs_tmp_path)
                set_ok = False
                if self.cdp and isinstance(self.cdp, DirectCDPSession) and backend_node_id:
                    try:
                        await self.cdp.send("DOM.setFileInputFiles", {
                            "files": [abs_tmp_path],
                            "backendNodeId": backend_node_id
                        })
                        set_ok = True
                        logger.info("Upload id=%d: successfully set files via DirectCDP DOM.setFileInputFiles", upload_id)
                    except Exception as cdp_err:
                        logger.warning("Upload id=%d: DOM.setFileInputFiles failed: %s", upload_id, cdp_err)

                if not set_ok and self.page:
                    for selector in [
                        '.moxie-shim input[type="file"]',
                        '.moxie-shim-html5 input[type="file"]',
                        '#add_files_container input[type="file"]',
                        'input[type="file"]'
                    ]:
                        try:
                            el = await self.page.query_selector(selector)
                            if el:
                                await self.page.set_input_files(selector, [abs_tmp_path])
                                set_ok = True
                                logger.info("Upload id=%d: set files via fallback selector '%s'", upload_id, selector)
                                break
                        except Exception:
                            pass

                self._trigger_full_refresh(True)
                self._schedule_delayed_frames()
            else:
                logger.warning("Upload id=%d incomplete: received %d of %d bytes",
                               upload_id, received_bytes, file_size)

        except Exception as exc:
            logger.error("Error processing CDP file upload id=%d: %s", upload_id, exc)
        finally:
            self.pending_uploads.pop(upload_id, None)
            if tmp_path:
                self._schedule_upload_cleanup(tmp_path)

    def _spawn_bg(self, coro: Any) -> "asyncio.Task":
        """create_task() with a strong reference: un-referenced tasks may be garbage-collected mid-run."""
        t = asyncio.create_task(coro)
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)
        return t

    def _schedule_upload_cleanup(self, tmp_path: str) -> None:
        """Deletes an uploaded temp file later. Chromium reads the file only when the form is
        submitted, so it must outlive the upload by far more than the old 60 s; the finally
        clause also removes it when the session ends and the task is cancelled."""
        async def _delayed_unlink(p: str) -> None:
            try:
                await asyncio.sleep(UPLOAD_TEMP_KEEP_SECONDS)
            finally:
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass
        try:
            t_del = asyncio.create_task(_delayed_unlink(tmp_path))
            self.background_tasks.add(t_del)
            t_del.add_done_callback(self.background_tasks.discard)
        except Exception:
            pass

    def _on_filechooser_event(self, file_chooser: FileChooser) -> None:
        """Triggered whenever a website clicks an HTML <input type="file">."""
        now = time.monotonic()
        if self.pending_uploads:
            logger.info("Ignoring duplicate filechooser event: upload already in progress (%r)", list(self.pending_uploads.keys()))
            return
        if (now - self.last_upload_intercept_time) < 3.0:
            logger.info("Ignoring duplicate filechooser event: cooldown active (%.2fs)", now - self.last_upload_intercept_time)
            return
        self.last_upload_intercept_time = now

        t = asyncio.create_task(self._process_filechooser(file_chooser))
        self.background_tasks.add(t)
        t.add_done_callback(self.background_tasks.discard)

    async def _process_filechooser(self, file_chooser: FileChooser) -> None:
        upload_id = self.next_upload_id
        self.next_upload_id += 1

        element = file_chooser.element
        accept_types = ""
        try:
            if element:
                accept_types = (await element.get_attribute("accept")) or ""
        except Exception:
            pass

        logger.info("Intercepted file upload chooser id=%d (page=%s, accept='%s')",
                    upload_id, self.page.url if self.page else "", accept_types)

        loop = asyncio.get_running_loop()
        resp_future = loop.create_future()
        chunk_queue = asyncio.Queue()
        self.pending_uploads[upload_id] = (file_chooser, resp_future, chunk_queue)

        tmp_path = None
        try:
            # 1. Send MSG_UPLOAD_REQUEST to Amiga to open ASL FileRequester
            accept_bytes = accept_types.encode("utf-8", errors="replace")[:255].ljust(256, b"\x00")
            req_pkt = STRUCT_MSG_UPLOAD_REQ.pack(
                MSG_UPLOAD_REQUEST,
                upload_id,
                0,  # max_size (0 = unconstrained)
                accept_bytes,
            )
            if not await self.send_packet(req_pkt):
                logger.warning("Could not send MSG_UPLOAD_REQUEST id=%d to Amiga", upload_id)
                return

            # 2. Wait up to 5 minutes for Amiga user to select a file in ASL FileRequester
            try:
                accepted, file_size, filename = await asyncio.wait_for(resp_future, timeout=300.0)
            except asyncio.TimeoutError:
                logger.warning("Upload id=%d timed out waiting for Amiga ASL selection", upload_id)
                return

            if not accepted or file_size == 0:
                logger.info("Upload id=%d cancelled by Amiga user or empty file", upload_id)
                return

            logger.info("Upload id=%d confirmed by Amiga: '%s' (%d bytes). Receiving chunks...",
                        upload_id, filename, file_size)

            # 3. Create temporary file on server to receive uploaded chunks
            safe_fname = re.sub(r'[^a-zA-Z0-9_.-]', '_', filename) or f"upload_{upload_id}.bin"
            tmp_fd, tmp_path = tempfile.mkstemp(prefix=f"vb_up_{upload_id}_", suffix=f"_{safe_fname}")

            received_bytes = 0

            with os.fdopen(tmp_fd, "wb") as f:
                while received_bytes < file_size and self.running:
                    try:
                        chunk_data = await asyncio.wait_for(chunk_queue.get(), timeout=30.0)
                    except asyncio.TimeoutError:
                        logger.warning("Upload id=%d timed out waiting for chunk from queue", upload_id)
                        break
                    f.write(chunk_data)
                    received_bytes += len(chunk_data)

            if received_bytes >= file_size:
                logger.info("Upload id=%d fully received (%d bytes). Setting files in browser!",
                            upload_id, received_bytes)
                await file_chooser.set_files(tmp_path)
                self._trigger_full_refresh(True)
                self._schedule_delayed_frames()
            else:
                logger.warning("Upload id=%d incomplete: received %d of %d bytes",
                               upload_id, received_bytes, file_size)

        except Exception as exc:
            logger.error("Error processing file upload id=%d: %s", upload_id, exc)
        finally:
            self.pending_uploads.pop(upload_id, None)
            if tmp_path:
                self._schedule_upload_cleanup(tmp_path)


# ============================================================================
# Hardware Detection & GPU Acceleration Helper
# ============================================================================
def detect_hardware_profile() -> dict:
    """
    Detects CPU architecture, CPU vendor/model, core count, GPU vendor (Intel/AMD/NVIDIA/Broadcom),
    and available hardware acceleration devices (/dev/dri, VA-API, etc.).
    """
    profile = {
        "arch": platform.machine().lower(),
        "cpu_vendor": "Unknown",
        "cpu_model": "Unknown",
        "cpu_cores": os.cpu_count() or 4,
        "is_low_power": False,
        "has_intel_gpu": False,
        "has_amd_gpu": False,
        "has_nvidia_gpu": False,
        "has_dri": False,
        "dri_render_nodes": [],
        "drm_drivers": [],
        "recommended_driver": None,
    }

    # 1. Inspect /proc/cpuinfo on Linux or platform.processor() on Windows/macOS
    if _IS_WINDOWS:
        proc_str = (platform.processor() or os.environ.get("PROCESSOR_IDENTIFIER", "")).strip()
        if proc_str:
            profile["cpu_model"] = proc_str
            low_p = proc_str.lower()
            if "intel" in low_p:
                profile["cpu_vendor"] = "Intel"
            elif "amd" in low_p:
                profile["cpu_vendor"] = "AMD"
        profile["has_dri"] = True
        profile["drm_drivers"] = ["d3d11"]
    elif os.path.exists("/proc/cpuinfo"):
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
                for line in content.splitlines():
                    if "vendor_id" in line and profile["cpu_vendor"] == "Unknown":
                        val = line.split(":", 1)[1].strip()
                        if "GenuineIntel" in val:
                            profile["cpu_vendor"] = "Intel"
                        elif "AuthenticAMD" in val:
                            profile["cpu_vendor"] = "AMD"
                    elif "model name" in line and profile["cpu_model"] == "Unknown":
                        profile["cpu_model"] = line.split(":", 1)[1].strip()
                    elif "Hardware" in line and profile["cpu_model"] == "Unknown":
                        profile["cpu_model"] = line.split(":", 1)[1].strip()
        except Exception:
            pass

    # Check for Raspberry Pi and low-power CPUs (Intel Atom, Celeron, Pentium, older chips with <= 4 low-IPC cores)
    model_lower = profile["cpu_model"].lower()
    if os.path.exists("/sys/firmware/devicetree/base/model"):
        try:
            with open("/sys/firmware/devicetree/base/model", "r", encoding="utf-8", errors="ignore") as f:
                dt_model = f.read().lower()
                if "raspberry pi" in dt_model:
                    profile["is_rpi"] = True
                    profile["is_low_power"] = True
                    profile["cpu_vendor"] = "Broadcom"
        except Exception:
            pass

    if any(k in model_lower for k in ["raspberry", "bcm2711", "bcm2712", "bcm2837", "cortex-a72", "cortex-a76"]):
        profile["is_rpi"] = True
        profile["is_low_power"] = True
        if profile["cpu_vendor"] == "Unknown":
            profile["cpu_vendor"] = "Broadcom"
    elif any(k in model_lower for k in ["atom", "x5-", "x7-", "celeron", "pentium", "j1900", "n3450", "n4000", "n5000", "silvermont", "airmont", "goldmont"]):
        profile["is_low_power"] = True
    elif profile["cpu_vendor"] == "Intel" and profile["cpu_cores"] <= 4 and ("core" not in model_lower and "xeon" not in model_lower):
        profile["is_low_power"] = True

    # 2. Check DRM / GPU nodes
    if os.path.exists("/dev/dri"):
        render_nodes = sorted(glob.glob("/dev/dri/renderD*"))
        card_nodes = sorted(glob.glob("/dev/dri/card*"))
        profile["has_dri"] = bool(render_nodes or card_nodes)
        profile["dri_render_nodes"] = render_nodes

        # Check vendor IDs in sysfs
        for vpath in glob.glob("/sys/class/drm/card*/device/vendor"):
            try:
                with open(vpath, "r", encoding="utf-8", errors="ignore") as f:
                    vendor_id = f.read().strip().lower()
                    if vendor_id == "0x8086":
                        profile["has_intel_gpu"] = True
                    elif vendor_id in ("0x1002", "0x1022"):
                        profile["has_amd_gpu"] = True
                    elif vendor_id == "0x10de":
                        profile["has_nvidia_gpu"] = True
            except Exception:
                pass

        # Detect active DRM kernel driver names (e.g. 'radeon' vs 'amdgpu', 'i915', 'vc4', 'v3d')
        drm_drivers = []
        for dpath in sorted(glob.glob("/sys/class/drm/card*/device/driver")):
            try:
                drv_name = os.path.basename(os.path.realpath(dpath))
                if drv_name and drv_name not in drm_drivers:
                    drm_drivers.append(drv_name)
            except Exception:
                pass
        profile["drm_drivers"] = drm_drivers

    # Fallback vendor detection from cpu_vendor if integrated graphics
    if profile["has_dri"] and not (profile["has_intel_gpu"] or profile["has_amd_gpu"] or profile["has_nvidia_gpu"]):
        if profile["cpu_vendor"] == "Intel":
            profile["has_intel_gpu"] = True
        elif profile["cpu_vendor"] == "AMD":
            profile["has_amd_gpu"] = True

    # Check VA-API driver recommendation for Intel
    if profile["has_intel_gpu"]:
        # Atom x5/x7 (Cherry Trail / Braswell, Gen 8) and older Haswell/Broadwell run best with i965
        if profile["is_low_power"] or any(k in model_lower for k in ["z8350", "z8300", "z8500", "z8700", "n3000", "n3050", "n3150", "n3700", "cherryview", "braswell"]):
            profile["recommended_driver"] = "i965"
        else:
            profile["recommended_driver"] = "iHD"

    return profile


def get_gpu_launch_flags(disable_gpu: bool = False, hw_profile: Optional[dict] = None) -> Tuple[List[str], bool]:
    """
    Determines optimal Chromium GPU hardware acceleration flags for headless streaming.
    Returns (flags_list, is_gpu_detected).
    """
    if disable_gpu:
        return ["--disable-gpu", "--disable-software-rasterizer"], False

    if hw_profile is None:
        hw_profile = detect_hardware_profile()

    if _IS_WINDOWS:
        return [
            "--enable-gpu",
            "--ignore-gpu-blocklist",
            "--enable-gpu-rasterization",
            "--use-gl=angle",
            "--use-angle=d3d11",
            "--enable-unsafe-swiftshader",
            "--enable-features=CanvasOopRasterization",
        ], True

    has_dri = hw_profile.get("has_dri", False)
    drm_drivers = hw_profile.get("drm_drivers", [])

    # Legacy AMD radeon DRM (e.g. FirePro D500 / Tahiti GCN 1.0): --ignore-gpu-blocklist,
    # --enable-zero-copy and VA-API flags trigger Viz/DRM ring lockups that freeze the
    # entire Chromium browser process. Use stable CPU rasterization unless explicitly overridden.
    is_legacy_radeon = (
        hw_profile.get("has_amd_gpu", False)
        and not hw_profile.get("has_intel_gpu", False)
        and not hw_profile.get("has_nvidia_gpu", False)
        and ("radeon" in drm_drivers)
        and ("amdgpu" not in drm_drivers)
    )
    if is_legacy_radeon:
        if os.environ.get("VORTEX_FORCE_LEGACY_RADEON_GPU", "0") == "1":
            return ["--enable-gpu", "--use-gl=angle", "--use-angle=gles-egl", "--disable-accelerated-video-decode", "--enable-unsafe-swiftshader"], has_dri
        return ["--disable-gpu", "--disable-software-rasterizer"], False

    # Under Linux --ozone-platform=headless, Chromium's VaapiVideoDecoder + --enable-zero-copy
    # crashes gpu-process on H.264 video playback (after 3 crashes Chromium falls back to
    # --use-gl=disabled, breaking WebGL 1 & WebGL 2). Keeping hardware ANGLE GPU rasterization
    # & WebGL 1/2 active while disabling in-browser VA-API video decode prevents GPU crashes
    # (FFmpeg H.264 stream encoding still uses /dev/dri VA-API independently).
    enable_chrome_vaapi = (os.environ.get("VORTEX_ENABLE_CHROME_VAAPI", "0").strip() == "1")
    gpu_flags = [
        "--enable-gpu",
        "--ignore-gpu-blocklist",
        "--enable-gpu-rasterization",
        "--enable-unsafe-swiftshader",
    ]
    if not enable_chrome_vaapi:
        gpu_flags.append("--disable-accelerated-video-decode")

    if hw_profile.get("is_rpi"):
        # Raspberry Pi (Broadcom VC4 / V3D GPU): ANGLE on OpenGL ES / EGL (no VA-API on Pi)
        gpu_flags.extend([
            "--use-gl=angle",
            "--use-angle=gles-egl",
            "--enable-features=CanvasOopRasterization",
        ])
    elif hw_profile.get("has_intel_gpu") and not hw_profile.get("has_amd_gpu") and not hw_profile.get("has_nvidia_gpu"):
        # Intel GPU: ANGLE GLES/EGL backend (WebGL 1/2 + hardware rasterization)
        feats = "CanvasOopRasterization,VaapiVideoDecoder,VaapiVideoEncoder" if enable_chrome_vaapi else "CanvasOopRasterization"
        gpu_flags.extend([
            "--use-gl=angle",
            "--use-angle=gles-egl",
            f"--enable-features={feats}",
            "--disable-features=UseChromeOSDirectVideoDecoder",
        ])
    elif hw_profile.get("has_amd_gpu"):
        if "radeon" in drm_drivers and "amdgpu" not in drm_drivers:
            # Legacy AMD radeon DRM (e.g. hybrid setups): use Mesa radeonsi via ANGLE GLES/EGL.
            gpu_flags.extend([
                "--use-gl=angle",
                "--use-angle=gles-egl",
                "--enable-features=CanvasOopRasterization",
            ])
        else:
            # Modern AMD amdgpu DRM: ANGLE Vulkan (RADV) for WebGL 1/2 & GPU rasterization
            feats = "CanvasOopRasterization,Vulkan,VaapiVideoDecoder" if enable_chrome_vaapi else "CanvasOopRasterization"
            gpu_flags.extend([
                "--use-gl=angle",
                "--use-angle=vulkan",
                f"--enable-features={feats}",
            ])
    else:
        # Generic Mesa / NVIDIA / ARM GPU: ANGLE GLES/EGL
        feats = "CanvasOopRasterization,VaapiVideoDecoder" if enable_chrome_vaapi else "CanvasOopRasterization"
        gpu_flags.extend([
            "--use-gl=angle",
            "--use-angle=gles-egl",
            f"--enable-features={feats}",
        ])

    return gpu_flags, has_dri


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if _IS_WINDOWS:
        try:
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h:
                return False
            try:
                code = ctypes.c_ulong(0)
                if ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return code.value == STILL_ACTIVE
                return False
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception:
            return False
    return os.path.exists(f"/proc/{pid}")


def _wait_pids_exit(pids: List[int], timeout: float) -> List[int]:
    """Polls until all PIDs exit or timeout elapses; returns remaining alive PIDs."""
    deadline = time.monotonic() + timeout
    remaining = list(pids)
    while remaining and time.monotonic() < deadline:
        remaining = [pid for pid in remaining if _is_pid_alive(pid)]
        if not remaining:
            break
        time.sleep(0.1)
    return [pid for pid in remaining if _is_pid_alive(pid)]


def _find_proc_pids_matching(predicate) -> List[int]:
    if _IS_WINDOWS or not os.path.isdir("/proc"):
        return []
    my_pid = os.getpid()
    parent_pid = os.getppid()
    matches: List[int] = []
    try:
        entries = os.listdir("/proc")
    except Exception:
        return matches
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid in (my_pid, parent_pid):
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                raw = f.read()
            if not raw:
                continue
            argv = [part.decode("utf-8", errors="ignore") for part in raw.split(b"\x00") if part]
            if argv and predicate(pid, argv):
                matches.append(pid)
        except Exception:
            continue
    return matches


def _extract_cli_port(argv: List[str], default_port: int = 7788) -> int:
    for idx, arg in enumerate(argv):
        if arg == "--port" and idx + 1 < len(argv):
            if argv[idx + 1].isdigit():
                return int(argv[idx + 1])
        elif arg.startswith("--port="):
            val = arg.split("=", 1)[1]
            if val.isdigit():
                return int(val)
    return default_port


def _reap_child_zombies() -> None:
    """Reaps any terminated direct child processes on POSIX so zero <defunct> zombies remain."""
    if _IS_WINDOWS or not hasattr(os, "waitpid"):
        return
    for _ in range(64):
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
            if pid <= 0:
                break
        except ChildProcessError:
            break
        except Exception:
            break


def _get_direct_child_pids(parent_pid: int) -> List[int]:
    """Returns live direct child PIDs of parent_pid on Linux via /proc."""
    if _IS_WINDOWS or not os.path.isdir("/proc"):
        return []
    children: List[int] = []
    try:
        entries = os.listdir("/proc")
    except Exception:
        return children
    ppid_prefix = f"PPid:\t{parent_pid}\n"
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == parent_pid:
            continue
        try:
            with open(f"/proc/{pid}/status", "r", encoding="utf-8", errors="ignore") as f:
                st = f.read(1024)
            if ppid_prefix in st:
                children.append(pid)
        except Exception:
            continue
    return children


def _cleanup_browser_processes_and_locks(profile_dir: str, engine: str = "chromium") -> None:
    """Terminates any lingering browser, crashpad, Playwright driver, ffmpeg, or parec processes and clears lock files."""
    _reap_child_zombies()
    sig_kill = getattr(signal, "SIGKILL", signal.SIGTERM)

    if not _IS_WINDOWS and os.path.isdir("/proc"):
        real_profile = os.path.realpath(profile_dir)
        user_data_flags = {f"--user-data-dir={profile_dir}", f"--user-data-dir={real_profile}"}
        crashpad_pids: Set[int] = set()

        def _matches_profile_proc(pid: int, argv: List[str], main_only: bool) -> bool:
            matched = False
            if any(a in user_data_flags for a in argv):
                matched = True
            elif engine in ("firefox", "camoufox", "webkit") and (profile_dir in argv or real_profile in argv):
                matched = True
            if not matched:
                return False
            for a in argv:
                if a.startswith("--crashpad-handler-pid="):
                    val = a.split("=", 1)[1].strip()
                    if val.isdigit():
                        crashpad_pids.add(int(val))
            if main_only and any(a.startswith("--type=") for a in argv):
                return False
            return True

        # 1. Gracefully stop main browser processes bound to our profile first
        main_pids = _find_proc_pids_matching(lambda pid, argv: _matches_profile_proc(pid, argv, True))
        if main_pids:
            logger.info("Stopping lingering browser main process(es) %s for %s...", main_pids, profile_dir)
            for pid in main_pids:
                try:
                    os.kill(pid, signal.SIGTERM)
                except Exception:
                    pass
            _wait_pids_exit(main_pids, timeout=2.0)

        # 2. Collect all remaining profile processes, referenced crashpad handlers, and direct leaked helper children
        stray_pids: List[int] = _find_proc_pids_matching(lambda pid, argv: _matches_profile_proc(pid, argv, False))
        for cpid in list(crashpad_pids):
            if _is_pid_alive(cpid) and cpid not in stray_pids:
                stray_pids.append(cpid)
            for gchild in _get_direct_child_pids(cpid):
                if gchild not in stray_pids:
                    stray_pids.append(gchild)

        helper_names = ("chromium", "chrome", "firefox", "camoufox", "ffmpeg", "parec", "node", "chrome_crashpad_handler")
        for cpid in _get_direct_child_pids(os.getpid()):
            if cpid in stray_pids:
                continue
            try:
                with open(f"/proc/{cpid}/cmdline", "rb") as f:
                    raw = f.read()
                if not raw:
                    continue
                argv0 = raw.split(b"\x00", 1)[0].decode("utf-8", errors="ignore")
                base = os.path.basename(argv0).lower()
                if any(h in base for h in helper_names):
                    stray_pids.append(cpid)
            except Exception:
                continue

        if stray_pids:
            logger.info("Cleaning up remaining browser/helper process(es): %s", stray_pids)
            for pid in stray_pids:
                try:
                    os.kill(pid, signal.SIGTERM)
                except Exception:
                    pass
            remaining = _wait_pids_exit(stray_pids, timeout=1.5)
            for pid in remaining:
                try:
                    os.kill(pid, sig_kill)
                except Exception:
                    pass
            if remaining:
                _wait_pids_exit(remaining, timeout=0.5)

        # 3. If no Chromium process remains for this UID at all, clean any orphaned chrome_crashpad_handler daemons
        my_uid = os.getuid() if hasattr(os, "getuid") else -1
        if my_uid >= 0:
            def _same_uid(pid: int) -> bool:
                try:
                    return os.stat(f"/proc/{pid}").st_uid == my_uid
                except Exception:
                    return False

            any_user_chrome = _find_proc_pids_matching(
                lambda pid, argv: _same_uid(pid)
                and os.path.basename(argv[0]).lower() in ("chromium", "chrome", "ungoogled-chromium", "chromium-browser")
            )
            if not any_user_chrome:
                orphan_cp = _find_proc_pids_matching(
                    lambda pid, argv: _same_uid(pid)
                    and "chrome_crashpad_handler" in os.path.basename(argv[0]).lower()
                )
                for pid in orphan_cp:
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except Exception:
                        pass
                if orphan_cp:
                    rem_cp = _wait_pids_exit(orphan_cp, timeout=0.8)
                    for pid in rem_cp:
                        try:
                            os.kill(pid, sig_kill)
                        except Exception:
                            pass

        _reap_child_zombies()

    # Clean stale Chromium/Firefox lock files
    for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile", "parent.lock", ".parentlock"):
        lp = os.path.join(profile_dir, lock_name)
        if os.path.lexists(lp):
            try:
                os.remove(lp)
            except Exception:
                pass


def _cleanup_existing_server_and_locks(port: int, profile_dir: str, config_dir: str) -> None:
    """Gracefully stops older matching server.py or orphaned browser locks without corrupting SQLite."""
    pid_file = os.path.join(config_dir, "server.pid")
    other_pids: List[int] = []
    sig_kill = getattr(signal, "SIGKILL", signal.SIGTERM)

    if os.path.isfile(pid_file):
        try:
            with open(pid_file, "r", encoding="utf-8") as f:
                recorded_pid = int(f.read().strip())
            if recorded_pid != os.getpid() and _is_pid_alive(recorded_pid):
                if _IS_WINDOWS:
                    other_pids.append(recorded_pid)
                else:
                    with open(f"/proc/{recorded_pid}/cmdline", "rb") as cf:
                        argv = [p.decode("utf-8", errors="ignore") for p in cf.read().split(b"\x00") if p]
                    if any(os.path.basename(a) == "server.py" for a in argv):
                        other_pids.append(recorded_pid)
        except Exception:
            pass

    proc_matches = _find_proc_pids_matching(
        lambda pid, argv: any(os.path.basename(a) == "server.py" for a in argv)
        and _extract_cli_port(argv) == port
    )
    for pid in proc_matches:
        if pid not in other_pids:
            other_pids.append(pid)

    if other_pids:
        logger.info("Gracefully stopping previous VortexRemoteBrowser server instance(s) %s...", other_pids)
        for pid in other_pids:
            try:
                if _IS_WINDOWS:
                    subprocess.run(
                        ["taskkill", "/PID", str(pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=4,
                        creationflags=_SUBPROC_NO_WINDOW,
                    )
                else:
                    os.kill(pid, signal.SIGTERM)
            except Exception:
                pass
        remaining = _wait_pids_exit(other_pids, timeout=5.0)
        for pid in remaining:
            logger.warning("Previous server PID %d did not exit after SIGTERM timeout; forcing exit", pid)
            try:
                os.kill(pid, sig_kill)
            except Exception:
                pass
        if remaining:
            _wait_pids_exit(remaining, timeout=1.0)

    _cleanup_browser_processes_and_locks(profile_dir)


def _write_server_pid(pid_file: str) -> None:
    try:
        tmp_pid = f"{pid_file}.tmp.{os.getpid()}"
        with open(tmp_pid, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        try:
            os.chmod(tmp_pid, 0o600)
        except Exception:
            pass
        os.replace(tmp_pid, pid_file)
    except Exception:
        pass


def _remove_server_pid(pid_file: str) -> None:
    try:
        if os.path.isfile(pid_file):
            with open(pid_file, "r", encoding="utf-8") as f:
                if f.read().strip() == str(os.getpid()):
                    os.unlink(pid_file)
    except Exception:
        pass


async def _close_browser_gracefully(browser: BrowserContext, use_rustwright: bool, cdp_port: int = 9222) -> None:
    """Sends CDP Browser.close when needed and waits cleanly so SQLite/LevelDB flush to disk."""
    if not browser:
        return
    if use_rustwright and _HAS_WEBSOCKETS and websockets is not None:
        try:
            def _fetch_ws_url() -> Optional[str]:
                with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/version", timeout=1.5) as resp:
                    info = json.loads(resp.read().decode("utf-8", errors="ignore"))
                    return info.get("webSocketDebuggerUrl")

            ws_url = await asyncio.get_running_loop().run_in_executor(None, _fetch_ws_url)
            if ws_url:
                async with websockets.connect(ws_url, open_timeout=1.5, close_timeout=1.5) as ws:
                    await ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
                    await asyncio.sleep(0.5)
        except Exception as exc:
            logger.debug("Rustwright CDP Browser.close notice: %s", exc)
    try:
        await asyncio.wait_for(browser.close(), timeout=6.0)
    except Exception as exc:
        logger.debug("browser.close notice: %s", exc)


# ============================================================================
# Main Server Entrypoint
# ============================================================================
async def run_server(args: argparse.Namespace) -> None:
    if hasattr(args, "log_level") and args.log_level:
        lvl = getattr(logging, str(args.log_level).upper(), logging.CRITICAL)
        logger.setLevel(lvl)
        logging.getLogger().setLevel(lvl)
    global _SERVER_LOCALE, _LOCALE_EXPLICIT
    auth_token = str(getattr(args, "auth_token", "") or "").strip()
    server_locale, locale_explicit = detect_system_locale(getattr(args, "locale", ""))
    _SERVER_LOCALE = server_locale
    _LOCALE_EXPLICIT = locale_explicit
    logger.info(
        "Browser Locale: %s (%s)",
        server_locale,
        "explicit --locale / VORTEX_LOCALE" if locale_explicit else "system auto-detect; Amiga @LANG override enabled",
    )
    engine = getattr(args, "engine", "chromium").lower()
    if engine == "webkit" and platform.system() == "Linux" and not os.path.exists("/etc/debian_version"):
        # Playwright's Ubuntu host validator checks apt package names (libicu74) and blocks launch on Arch/CachyOS/Fedora
        os.environ.setdefault("PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS", "1")
    config_dir = get_vortex_config_dir()
    pid_file = os.path.join(config_dir, "server.pid")
    profile_dir = get_vortex_profile_dir(engine)
    state_file = get_vortex_storage_state_path(engine)
    is_fallback_profile = False
    try:
        os.makedirs(profile_dir, mode=0o700, exist_ok=True)
        test_file = os.path.join(profile_dir, ".write_test")
        with open(test_file, "w") as f:
            f.write("ok")
        os.unlink(test_file)
    except Exception as e:
        user_tag = str(os.getuid()) if hasattr(os, "getuid") else re.sub(r"[^a-zA-Z0-9_-]", "_", getpass.getuser() or "user")
        fallback_dir = os.path.join(tempfile.gettempdir(), f"vortexremotebrowser_{engine}_profile_{user_tag}")
        logger.warning("Profile directory '%s' is not writable (%s). Falling back to temporary directory '%s'", profile_dir, e, fallback_dir)
        profile_dir = _ensure_private_dir(fallback_dir, f"vortexremotebrowser_{engine}_profile_")
        is_fallback_profile = True

    _cleanup_existing_server_and_locks(args.port, profile_dir, config_dir)
    _write_server_pid(pid_file)
    needs_recovery = check_profile_needs_recovery(profile_dir, state_file, engine, is_fallback_profile)

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()
    registered_signals = []
    win_prev_sig_handlers: Dict[int, Any] = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
            registered_signals.append(sig)
        except NotImplementedError:
            try:
                def _win_sig_handler(_signum, _frame):
                    loop.call_soon_threadsafe(stop_event.set)
                win_prev_sig_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, _win_sig_handler)
            except Exception:
                pass
    if _IS_WINDOWS and hasattr(signal, "SIGBREAK"):
        try:
            sig_brk = signal.SIGBREAK
            def _win_brk_handler(_signum, _frame):
                loop.call_soon_threadsafe(stop_event.set)
            win_prev_sig_handlers[sig_brk] = signal.getsignal(sig_brk)
            signal.signal(sig_brk, _win_brk_handler)
        except Exception:
            pass

    if getattr(args, "exit_on_stdin_eof", False):
        def _watch_stdin_eof() -> None:
            try:
                while True:
                    chunk = sys.stdin.buffer.read(1) if hasattr(sys.stdin, "buffer") else sys.stdin.read(1)
                    if not chunk:
                        break
            except Exception:
                pass
            try:
                loop.call_soon_threadsafe(stop_event.set)
            except Exception:
                pass

        threading.Thread(target=_watch_stdin_eof, daemon=True, name="vb_stdin_eof").start()

    audio_device = getattr(args, "audio_device", "") or ""
    tab_audio_bridge: Optional[SilentTabAudioBridge] = None
    if getattr(args, "no_audio", False):
        audio_ready = False
        logger.info("Audio streaming disabled by --no-audio / VORTEX_NO_AUDIO.")
    else:
        if _should_use_tabcapture_audio(engine, audio_device, no_audio=False):
            bridge = SilentTabAudioBridge()
            if await bridge.start():
                tab_audio_bridge = bridge
        audio_ready = ensure_audio_sink(audio_device, tabcapture_active=(tab_audio_bridge is not None))
    portal_url = resolve_startpage_url()

    if args.format.lower() in ("yuv", "yuv420", "yuv420p", "12", "12bit"):
        pixel_fmt = FMT_YUV420P
    elif args.format.lower() == "argb32":
        pixel_fmt = FMT_ARGB32
    elif args.format.lower() == "rgb565":
        pixel_fmt = FMT_RGB565
    else:
        # Default: YUV420P — most bandwidth-efficient (1.5 bpp) and the AmigaOS 4
        # GPU handles YUV→RGB conversion natively in CompositeTags (PIXF_YUV420P),
        # matching the V-MPlayer vaPutSurface approach of keeping pixel data in
        # GPU-native formats with zero CPU-side color conversion.
        pixel_fmt = FMT_YUV420P

    browser_env = dict(os.environ)
    if audio_ready and tab_audio_bridge is None and platform.system() == "Linux":
        browser_env["PULSE_SINK"] = AUDIO_SINK_NAME
        browser_env["PIPEWIRE_NODE"] = AUDIO_SINK_NAME

    global _server_headed_override
    if _server_headed_override is None and not getattr(args, "headed", False):
        _server_headed_override = _load_saved_headed_override()
    use_headed = bool(getattr(args, "headed", False)) or (_server_headed_override is True)
    if use_headed and platform.system() == "Linux":
        if not browser_env.get("DISPLAY"):
            xvfb_disp = _start_managed_xvfb(max(args.width, 1920), max(args.height, 1080))
            if xvfb_disp:
                browser_env["DISPLAY"] = xvfb_disp
                browser_env.pop("WAYLAND_DISPLAY", None)
            else:
                use_headed = False
        else:
            logger.info("Headed mode enabled using existing DISPLAY=%s", browser_env.get("DISPLAY"))

    cdp_port = 9222 if args.port == 7788 else (9222 + (args.port % 1000))
    is_chromium_family = _is_chromium_engine(engine)
    if is_chromium_family:
        custom_bin = getattr(args, "browser_bin", None)
        if engine == "brave":
            full_chrome = find_brave_executable(custom_bin)
            if not full_chrome:
                logger.error(
                    "Brave Browser executable not found! Install 'brave-bin' (Arch/CachyOS) or 'brave-browser' (Debian/Ubuntu), "
                    "or pass --browser-bin /path/to/brave. Falling back to default Chromium."
                )
                full_chrome = find_full_chromium_executable(None)
        else:
            full_chrome = find_full_chromium_executable(custom_bin)
        enable_exts = getattr(args, "enable_extensions", False)
        all_exts = list(find_all_extension_paths()) if enable_exts else []
        if tab_audio_bridge is not None and tab_audio_bridge.ext_dir:
            all_exts.append(tab_audio_bridge.ext_dir)

        # Clean up stale SingletonLock/Socket/Cookie from prior crashes or killed processes
        for lock_file in ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile"):
            lp = os.path.join(profile_dir, lock_file)
            if os.path.exists(lp) or os.path.islink(lp):
                try:
                    os.unlink(lp)
                    logger.info("Cleaned up stale lock file: %s", lp)
                except Exception as e:
                    logger.warning("Could not remove lock file %s: %s", lp, e)

        if hasattr(os, "getuid") and os.getuid() == 0:
            logger.warning("=" * 68)
            logger.warning(" HINWEIS: Der VortexRemoteBrowser Server laeuft als ROOT (UID 0)!")
            logger.warning(" Es wird dringend empfohlen, den Server als normaler Benutzer")
            logger.warning(" (OHNE sudo) auszufuehren, um Berechtigungskonflikte zu vermeiden.")
            logger.warning("=" * 68)

        hw = detect_hardware_profile()
        drm_list = hw.get("drm_drivers", [])
        drm_str = f" ({','.join(drm_list)})" if drm_list else ""
        logger.info(
            "Hardware Profile: %s | CPU: %s (%s, %d cores%s) | DRI: %s%s",
            hw.get("arch", "x86_64"),
            hw.get("cpu_model", "Unknown"),
            hw.get("cpu_vendor", "Unknown"),
            hw.get("cpu_cores", 4),
            ", Low-Power Atom/Celeron" if hw.get("is_low_power") else "",
            "Yes" if hw.get("has_dri") else "No",
            drm_str,
        )

        # Setup Intel VA-API driver if recommended and installed
        if hw.get("has_intel_gpu") and hw.get("recommended_driver") and "LIBVA_DRIVER_NAME" not in os.environ:
            rec = hw["recommended_driver"]
            for cand in [
                f"/usr/lib/dri/{rec}_drv_video.so",
                f"/usr/lib/x86_64-linux-gnu/dri/{rec}_drv_video.so",
                f"/usr/lib64/dri/{rec}_drv_video.so",
            ]:
                if os.path.exists(cand):
                    os.environ["LIBVA_DRIVER_NAME"] = rec
                    logger.info("Intel VA-API Driver configured: LIBVA_DRIVER_NAME=%s", rec)
                    break

        gpu_flags, has_dri = get_gpu_launch_flags(
            disable_gpu=getattr(args, "disable_gpu", False),
            hw_profile=hw,
        )
        if getattr(args, "disable_gpu", False):
            logger.info("GPU Hardware Acceleration: DISABLED by user flag (--disable-gpu)")
        elif (
            not has_dri
            and hw.get("has_amd_gpu")
            and "radeon" in hw.get("drm_drivers", [])
            and "amdgpu" not in hw.get("drm_drivers", [])
        ):
            logger.info(
                "GPU Hardware Acceleration: DISABLED (Legacy AMD 'radeon' DRM detected e.g. FirePro D500/Tahiti — using stable CPU rasterization to prevent GPU/Chromium lockups; set VORTEX_FORCE_LEGACY_RADEON_GPU=1 to override)"
            )
        elif hw.get("is_rpi"):
            logger.info("GPU Hardware Acceleration: ENABLED (Raspberry Pi Broadcom V3D ANGLE GLES/EGL active)")
        elif hw.get("has_intel_gpu"):
            logger.info("GPU Hardware Acceleration: ENABLED (Intel VA-API & ANGLE GLES/EGL hardware rasterization active)")
        elif has_dri:
            logger.info("GPU Hardware Acceleration: ENABLED (Vulkan / ANGLE / VA-API / /dev/dri render node detected)")
        else:
            logger.info("GPU Hardware Acceleration: ENABLED (ANGLE Vulkan requested, fallback to SwiftShader if no DRM)")

        # On Atom / Celeron 4-core chips, dedicate 2 threads to raster and preserve 2 threads
        # for Python asyncio loop, screencast frame grab, and SIMD compression.
        is_low_mem = bool(hw.get("is_low_power") or hw.get("is_rpi"))
        js_heap_mb = 512 if is_low_mem else 1536
        renderer_limit = 2 if is_low_mem else 4

        if hw.get("is_low_power") or hw.get("cpu_cores", 4) <= 4:
            raster_threads = 2
            logger.info("Low-power CPU detected: Adjusted raster threads to 2 (preserves cores for stream encoding)")
        else:
            raster_threads = 4

        if platform.system() == "Linux":
            if use_headed:
                ozone_flags = ["--ozone-platform=x11", f"--window-size={args.width},{args.height}"]
            else:
                ozone_flags = ["--ozone-platform=headless"]
        elif _IS_WINDOWS and not use_headed and os.environ.get("VORTEX_SHOW_BROWSER", "0") != "1":
            # Full Chromium headless=new on Windows: supports extensions, D3D11 GPU & WASAPI audio with zero visible window
            ozone_flags = ["--headless=new"]
        else:
            ozone_flags = []
        launch_args = _merge_chromium_feature_flags(ozone_flags + [
            f"--lang={server_locale}",
            f"--remote-debugging-port={cdp_port}",
            *_chromium_security_flags(cdp_port),
            "--disable-dev-shm-usage",
            "--disable-crash-reporter",
            "--disable-breakpad",
            "--font-render-hinting=medium",
            "--enable-font-antialiasing",
            "--enable-smooth-scrolling",
            "--autoplay-policy=no-user-gesture-required",
            "--disable-blink-features=AutomationControlled",
            f"--num-raster-threads={raster_threads}",
            "--enable-low-res-tiling",
            f"--js-flags=--max-old-space-size={js_heap_mb}",
            f"--renderer-process-limit={renderer_limit}",
            "--process-per-site",
            "--disk-cache-size=67108864",
            "--media-cache-size=33554432",
            "--disable-features=Translate,OptimizationHints,MediaRouter,DialMediaRouteProvider",
        ] + gpu_flags)
        if all_exts:
            ext_list = ",".join(all_exts)
            logger.info("Enabling unpacked Chrome extensions (%d): %s", len(all_exts), ext_list)
            launch_args.append(f"--disable-extensions-except={ext_list}")
            launch_args.append(f"--load-extension={ext_list}")
            if tab_audio_bridge is not None:
                launch_args.append(tab_audio_bridge.allowlist_flag)
        else:
            logger.info("Browser extensions (uBlock Origin, h264ify): DISABLED as requested")
            launch_args.append("--disable-extensions")

    env_want_patchright = getattr(args, "patchright", False) or (
        os.environ.get("VORTEX_USE_PATCHRIGHT", "").strip().lower() in ("1", "true", "yes")
    )
    env_disable_rustwright = getattr(args, "no_rustwright", False) or (
        os.environ.get("VORTEX_DISABLE_RUSTWRIGHT", "").strip().lower() in ("1", "true", "yes")
    )
    patchright_available = bool(_HAS_PATCHRIGHT and _patchright_async is not None and is_chromium_family)
    rustwright_available = bool(_HAS_RUSTWRIGHT and _rustwright_async is not None and is_chromium_family)
    if env_want_patchright and not _HAS_PATCHRIGHT:
        logger.warning("--patchright / VORTEX_USE_PATCHRIGHT requested, but 'patchright' is not installed (run: pip install patchright). Falling back.")

    global _server_core_override
    if _server_core_override is None:
        _server_core_override = _load_saved_core_override()

    def _resolve_automation_core() -> Tuple[Any, bool, bool]:
        """Picks the automation core for the next browser launch.

        A core chosen by the Amiga client (@CORE, saved in core_mode.txt) wins over the
        server's start options; 'auto' (or no client choice) keeps the server's options.
        Returns (factory, use_rustwright, use_patchright).
        """
        choice = _server_core_override if _server_core_override in _VALID_CORES else "auto"
        if choice == "auto":
            want_pr = env_want_patchright
            want_rw = not env_disable_rustwright
        else:
            want_pr = choice == "patchright"
            want_rw = choice == "rustwright"
        if want_pr and not patchright_available:
            if choice == "patchright":
                logger.warning("Client requested Patchright, but it is not available for engine %s. Falling back.", engine)
            want_pr = False
        if want_rw and not rustwright_available:
            if choice == "rustwright":
                logger.warning("Client requested Rustwright, but it is not available for engine %s. Falling back to Playwright.", engine)
            want_rw = False
        if want_pr:
            logger.info("Browser Automation Core: Patchright (Stealth Anti-Detection Chromium) [%s, choice=%s]", engine, choice)
            return _patchright_async, False, True
        if want_rw:
            logger.info("Browser Automation Core: Rustwright (native Rust PyO3 + DirectCDP) [%s, choice=%s]", engine, choice)
            return _rustwright_async, True, False
        logger.info("Browser Automation Core: Playwright (%s, choice=%s)", engine, choice)
        return _playwright_async, False, False

    pw_factory, use_rustwright, use_patchright = _resolve_automation_core()

    full_chrome = full_chrome if is_chromium_family else None
    all_exts = all_exts if is_chromium_family else []
    launch_args = launch_args if is_chromium_family else []
    gpu_flags = gpu_flags if is_chromium_family else []
    raster_threads = raster_threads if is_chromium_family else 2
    js_heap_mb = js_heap_mb if is_chromium_family else 1024
    renderer_limit = renderer_limit if is_chromium_family else 4

    async def _launch_browser_runtime() -> Tuple[Any, BrowserContext, Dict[str, Any]]:
        """Launches a fresh browser instance on-demand when an Amiga client connects."""
        nonlocal pw_factory, use_rustwright, use_patchright
        pw_factory, use_rustwright, use_patchright = _resolve_automation_core()
        await loop.run_in_executor(None, _cleanup_browser_processes_and_locks, profile_dir, engine)
        local_needs_recovery = check_profile_needs_recovery(profile_dir, state_file, engine, is_fallback_profile)

        cur_headed = _server_headed_override if _server_headed_override is not None else use_headed
        cur_env = dict(browser_env)
        if cur_headed and platform.system() == "Linux":
            if not cur_env.get("DISPLAY"):
                xvfb_disp = _start_managed_xvfb(max(args.width, 1920), max(args.height, 1080))
                if xvfb_disp:
                    cur_env["DISPLAY"] = xvfb_disp
                    cur_env.pop("WAYLAND_DISPLAY", None)
                else:
                    cur_headed = False
        # Headless with a hidden X11 window: on Twitch and similar the CDP screencast drops out for
        # ~270 ms every few seconds, while the X11 picture does not. So when headless is chosen and
        # Xvfb is available, Chromium runs headed under Xvfb in kiosk mode (no tab strip or address
        # bar, the page keeps its emulated viewport at 0,0). Normal pages still go through the
        # screencast and CDP input exactly as headless; only video is taken from X11 as H.264.
        hidden_x11 = False
        if (
            not cur_headed
            and is_chromium_family
            and platform.system() == "Linux"
            and _FAST_PIXCONV is not None
            and _HAS_X11_YUV_CAPTURE
            and os.environ.get("VORTEX_HIDDEN_X11", "1").strip().lower() not in ("0", "false", "no", "off")
        ):
            xvfb_disp = cur_env.get("DISPLAY") if os.environ.get("VORTEX_HIDDEN_X11_USE_DISPLAY") == "1" else None
            # A GPU-backed X server (Xorg on the graphics card, e.g. vortexremotebrowser-gpu-display.service)
            # lets Chromium composite on the GPU: every frame of 60 fps video, where Xvfb gets ~48.
            xvfb_disp = xvfb_disp or _find_gpu_x_display(args.width, args.height)
            xvfb_disp = xvfb_disp or _start_managed_xvfb(max(args.width, 1920), max(args.height, 1080), exact=True)
            if xvfb_disp:
                cur_env["DISPLAY"] = xvfb_disp
                cur_env.pop("WAYLAND_DISPLAY", None)
                hidden_x11 = True
        cur_launch_args = list(launch_args)
        if is_chromium_family:
            cur_launch_args = [
                a for a in cur_launch_args
                if not a.startswith("--ozone-platform=")
                and a != "--headless=new"
                and not a.startswith("--window-size=")
                and not a.startswith("--window-position=")
            ]
            if platform.system() == "Linux":
                if cur_headed:
                    cur_launch_args = [
                        "--ozone-platform=x11",
                        "--window-position=0,0",
                        f"--window-size={args.width},{args.height}",
                    ] + cur_launch_args
                elif hidden_x11:
                    cur_launch_args = [
                        "--ozone-platform=x11",
                        "--kiosk",
                        "--disable-infobars",  # an info bar would cover the top of the page
                        "--window-position=0,0",
                        f"--window-size={args.width},{args.height}",
                    ] + cur_launch_args
                else:
                    cur_launch_args = ["--ozone-platform=headless"] + cur_launch_args
            elif _IS_WINDOWS:
                if cur_headed or os.environ.get("VORTEX_SHOW_BROWSER", "0") == "1":
                    cur_launch_args = [
                        "--force-device-scale-factor=1",
                        "--window-position=0,0",
                        f"--window-size={args.width},{args.height}",
                    ] + [a for a in cur_launch_args if not a.startswith("--force-device-scale-factor=")]
                else:
                    cur_launch_args = ["--headless=new"] + cur_launch_args

        use_x11_desktop = bool(
            cur_headed
            and platform.system() == "Linux"
            and cur_env.get("DISPLAY")
            and _FAST_PIXCONV is not None
            and _HAS_X11_CAPTURE
        )
        use_win32_desktop = bool(_IS_WINDOWS and (cur_headed or os.environ.get("VORTEX_SHOW_BROWSER", "0") == "1"))
        use_full_desktop = use_x11_desktop or use_win32_desktop
        win32_pre_hwnds = _list_win32_browser_hwnds() if use_win32_desktop else set()

        pw_cm = pw_factory()
        pw = await pw_cm.__aenter__()
        saved_spoof_id = _load_saved_spoof_profile()
        detected_ua: Optional[str] = None
        chrome_major = "134"
        try:
            if engine == "camoufox" and _HAS_CAMOUFOX and _camoufox_new_browser is not None:
                logger.info("Launching Camoufox persistent context at %s (headed=%s)...", profile_dir, cur_headed)
                if not cur_headed:
                    logger.warning("Camoufox runs best headed (VORTEX_HEADED=1 → Xvfb + real X11 input); headless is easier for Cloudflare to detect.")
                cfx_kwargs: Dict[str, Any] = {
                    "persistent_context": True,
                    "user_data_dir": profile_dir,
                    "headless": not cur_headed,
                    "env": cur_env,
                    "locale": server_locale,
                    "window": (int(args.width), int(args.height)),
                    "ignore_default_args": ["--mute-audio"],
                    "accept_downloads": True,
                    "firefox_user_prefs": {
                        "browser.startup.page": 0,
                        "browser.sessionstore.resume_from_crash": False,
                        "browser.sessionstore.max_tabs_undo": 0,
                        "browser.sessionstore.max_resumed_crashes": 0,
                        "browser.tabs.warnOnClose": False,
                        "media.autoplay.default": 0,
                        "media.autoplay.blocking_policy": 0,
                        "media.ffmpeg.vaapi.enabled": True,
                    },
                }
                if use_full_desktop:
                    cfx_kwargs["no_viewport"] = True
                else:
                    cfx_kwargs["viewport"] = {"width": args.width, "height": args.height}
                cfx_bin = os.environ.get("VORTEX_CAMOUFOX_BIN", "").strip()
                if cfx_bin:
                    cfx_kwargs["executable_path"] = cfx_bin
                cfx_fp = await loop.run_in_executor(None, _load_or_create_camoufox_fingerprint, args.width, args.height)
                if cfx_fp:
                    cfx_kwargs["fingerprint"] = cfx_fp
                    cfx_kwargs["i_know_what_im_doing"] = True
                else:
                    cfx_kwargs["os"] = "windows" if _IS_WINDOWS else ("macos" if platform.system() == "Darwin" else "linux")
                br = await _camoufox_new_browser(pw, **cfx_kwargs)
            elif _is_firefox_engine(engine):
                if engine == "camoufox":
                    logger.warning("VORTEX_ENGINE=camoufox requested, but the 'camoufox' package is not installed (pip install camoufox && python -m camoufox fetch). Falling back to Playwright Firefox.")
                logger.info("Launching Playwright Firefox persistent context at %s (spoof=%s)...", profile_dir, saved_spoof_id)
                init_spoof = build_spoof_profile_spec(saved_spoof_id, chrome_major="134", locale=server_locale)
                firefox_user_agent = init_spoof["firefox_ua"]
                br = await pw.firefox.launch_persistent_context(
                    user_data_dir=profile_dir,
                    headless=not cur_headed,
                    ignore_default_args=["--mute-audio"],
                    env=cur_env,
                    no_viewport=True if use_full_desktop else False,
                    viewport=None if use_full_desktop else {"width": args.width, "height": args.height},
                    accept_downloads=True,
                    locale=server_locale,
                    timezone_id=init_spoof["timezone_id"],
                    user_agent=firefox_user_agent,
                    has_touch=bool(init_spoof["has_touch"]),
                    is_mobile=bool(init_spoof["is_mobile"]),
                    firefox_user_prefs={
                        "browser.startup.page": 0,
                        "browser.sessionstore.resume_from_crash": False,
                        "browser.sessionstore.max_tabs_undo": 0,
                        "browser.sessionstore.max_resumed_crashes": 0,
                        "browser.tabs.warnOnClose": False,
                        "intl.accept_languages": build_accept_language(server_locale),
                        "media.autoplay.default": 0,
                        "media.autoplay.blocking_policy": 0,
                        "media.ffmpeg.vaapi.enabled": True,
                    },
                )
            elif engine == "webkit":
                logger.info("Launching Playwright WebKit persistent context at %s (headed=%s, spoof=%s)...", profile_dir, cur_headed, saved_spoof_id)
                init_spoof = build_spoof_profile_spec(saved_spoof_id, chrome_major="134", locale=server_locale)
                webkit_kwargs: Dict[str, Any] = {
                    "user_data_dir": profile_dir,
                    "headless": not cur_headed,
                    "env": cur_env,
                    "no_viewport": True if use_full_desktop else False,
                    "viewport": None if use_full_desktop else {"width": args.width, "height": args.height},
                    "accept_downloads": True,
                    "locale": server_locale,
                    "timezone_id": init_spoof["timezone_id"],
                    "has_touch": bool(init_spoof["has_touch"]),
                    "is_mobile": bool(init_spoof["is_mobile"]),
                }
                if saved_spoof_id != "default":
                    webkit_kwargs["user_agent"] = init_spoof["webkit_ua"]
                br = await pw.webkit.launch_persistent_context(**webkit_kwargs)
            elif full_chrome:
                if engine == "brave" or "brave" in full_chrome.lower():
                    browser_name = "Brave"
                elif "ungoogled" in full_chrome.lower():
                    browser_name = "Ungoogled-Chromium"
                else:
                    browser_name = "Chromium"
                detected_ua = _detect_chromium_ua(full_chrome)
                chrome_major = _extract_chrome_major(detected_ua)
                init_spoof = build_spoof_profile_spec(
                    saved_spoof_id,
                    chrome_major=chrome_major,
                    locale=server_locale,
                    default_ua=detected_ua or "",
                )
                logger.info("Launching %s (%s) persistent context at %s (headed=%s, spoof=%s)...", browser_name, full_chrome, profile_dir, cur_headed, saved_spoof_id)
                launch_kwargs: Dict[str, Any] = {
                    "user_data_dir": profile_dir,
                    "executable_path": full_chrome,
                    "headless": False,
                    "ignore_default_args": ["--mute-audio", "--enable-automation"],
                    "env": cur_env,
                    "args": cur_launch_args,
                    "accept_downloads": True,
                }
                if use_full_desktop:
                    launch_kwargs["no_viewport"] = True
                else:
                    launch_kwargs["viewport"] = {"width": args.width, "height": args.height}
                stealth_native = bool(use_patchright and saved_spoof_id == "default")
                if use_rustwright:
                    # Avoid Rustwright calling Emulation.setLocaleOverride per popup (--process-per-site shares renderers)
                    launch_kwargs["extra_http_headers"] = {"Accept-Language": build_accept_language(server_locale)}
                elif stealth_native:
                    # Patchright stealth: no UA/timezone emulation, it would drop the native Sec-CH-UA brands
                    launch_kwargs["locale"] = server_locale
                else:
                    launch_kwargs["locale"] = server_locale
                    launch_kwargs["timezone_id"] = init_spoof["timezone_id"]
                    launch_kwargs["has_touch"] = bool(init_spoof["has_touch"])
                    launch_kwargs["is_mobile"] = bool(init_spoof["is_mobile"])
                if init_spoof["user_agent"] and not stealth_native:
                    launch_kwargs["user_agent"] = init_spoof["user_agent"]
                br = await pw.chromium.launch_persistent_context(**launch_kwargs)
            else:
                detected_ua = _detect_chromium_ua(getattr(pw.chromium, "executable_path", None))
                chrome_major = _extract_chrome_major(detected_ua)
                init_spoof = build_spoof_profile_spec(
                    saved_spoof_id,
                    chrome_major=chrome_major,
                    locale=server_locale,
                    default_ua=detected_ua or "",
                )
                logger.info("Launching Headless Chromium fallback persistent context at %s (spoof=%s)...", profile_dir, saved_spoof_id)
                fallback_args = _merge_chromium_feature_flags([
                    f"--lang={server_locale}",
                    f"--remote-debugging-port={cdp_port}",
                    *_chromium_security_flags(cdp_port),
                    "--disable-dev-shm-usage",
                    "--disable-crash-reporter",
                    "--disable-breakpad",
                    "--font-render-hinting=medium",
                    "--enable-font-antialiasing",
                    "--enable-smooth-scrolling",
                    "--autoplay-policy=no-user-gesture-required",
                    "--disable-blink-features=AutomationControlled",
                    f"--num-raster-threads={raster_threads}",
                    "--enable-low-res-tiling",
                    f"--js-flags=--max-old-space-size={js_heap_mb}",
                    f"--renderer-process-limit={renderer_limit}",
                    "--disk-cache-size=67108864",
                    "--media-cache-size=33554432",
                    "--disable-features=Translate,OptimizationHints,MediaRouter,DialMediaRouteProvider",
                ] + gpu_flags)
                if all_exts:
                    ext_list = ",".join(all_exts)
                    fallback_args.append(f"--disable-extensions-except={ext_list}")
                    fallback_args.append(f"--load-extension={ext_list}")
                    if tab_audio_bridge is not None:
                        fallback_args.append(tab_audio_bridge.allowlist_flag)
                else:
                    fallback_args.append("--disable-extensions")
                if use_full_desktop:
                    fallback_args = [
                        "--force-device-scale-factor=1",
                        "--window-position=0,0",
                        f"--window-size={args.width},{args.height}",
                    ] + fallback_args
                hidden_x11 = False  # the fallback runs truly headless
                fallback_kwargs: Dict[str, Any] = {
                    "user_data_dir": profile_dir,
                    "headless": not cur_headed,
                    "ignore_default_args": ["--mute-audio", "--enable-automation"],
                    "env": cur_env,
                    "args": fallback_args,
                    "accept_downloads": True,
                }
                if use_full_desktop:
                    fallback_kwargs["no_viewport"] = True
                else:
                    fallback_kwargs["viewport"] = {"width": args.width, "height": args.height}
                stealth_native = bool(use_patchright and saved_spoof_id == "default" and cur_headed)
                if use_rustwright:
                    fallback_kwargs["extra_http_headers"] = {"Accept-Language": build_accept_language(server_locale)}
                elif stealth_native:
                    fallback_kwargs["locale"] = server_locale
                else:
                    fallback_kwargs["locale"] = server_locale
                    fallback_kwargs["timezone_id"] = init_spoof["timezone_id"]
                    fallback_kwargs["has_touch"] = bool(init_spoof["has_touch"])
                    fallback_kwargs["is_mobile"] = bool(init_spoof["is_mobile"])
                if init_spoof["user_agent"] and not stealth_native:
                    fallback_kwargs["user_agent"] = init_spoof["user_agent"]
                br = await pw.chromium.launch_persistent_context(**fallback_kwargs)

            if local_needs_recovery:
                await recover_profile_storage_state(br, state_file)
            await deduplicate_context_cookies(br)

            # Cloudflare clearance is tied to the fingerprint: drop it when core/headed/spoof changed
            core_name = "patchright" if use_patchright else ("rustwright" if use_rustwright else "playwright")
            fp_key = f"{engine}|{core_name}|{'headed' if cur_headed else 'headless'}|{saved_spoof_id}"
            last_fp_key = _load_last_fingerprint_key()
            if last_fp_key and last_fp_key != fp_key:
                dropped = await drop_cloudflare_clearance_cookies(br)
                if dropped:
                    logger.warning(
                        "Browser fingerprint changed (%s -> %s): dropped %d Cloudflare clearance cookie(s)",
                        last_fp_key, fp_key, dropped,
                    )
            if last_fp_key != fp_key:
                _save_last_fingerprint_key(fp_key)

            ctx_state: Dict[str, Any] = {
                "scripts_initialized": False,
                "active_session": None,
                "x11_display": cur_env.get("DISPLAY") if use_x11_desktop else None,
                "x11_video_display": cur_env.get("DISPLAY") if hidden_x11 else None,
                "win32_desktop": _Win32DesktopBridge(win32_pre_hwnds) if use_win32_desktop else None,
                "headed": bool(cur_headed),
                "initial_spoof_profile": saved_spoof_id,
                "chrome_major": chrome_major,
                "default_user_agent": detected_ua or "",
            }
            return pw_cm, br, ctx_state
        except Exception:
            try:
                await asyncio.wait_for(pw_cm.__aexit__(None, None, None), timeout=3.0)
            except Exception:
                pass
            await loop.run_in_executor(None, _cleanup_browser_processes_and_locks, profile_dir, engine)
            raise

    async def _teardown_browser_runtime(
        pw_cm: Any,
        br: Optional[BrowserContext],
        skip_storage_export: bool = False,
    ) -> None:
        """Completely closes the browser, driver, and any lingering processes and returns RAM to OS."""
        logger.info("Client disconnected: shutting down browser instance and reclaiming memory...")
        if br is not None and not skip_storage_export:
            try:
                await asyncio.wait_for(export_merged_storage_state(br, state_file), timeout=4.0)
            except Exception:
                pass
        if br is not None:
            try:
                await _close_browser_gracefully(br, use_rustwright, cdp_port=cdp_port)
            except Exception as exc:
                logger.debug("Browser close notice: %s", exc)
        if pw_cm is not None:
            try:
                await asyncio.wait_for(pw_cm.__aexit__(None, None, None), timeout=4.0)
            except Exception as exc:
                logger.debug("Playwright/Rustwright exit notice: %s", exc)
        br = None
        pw_cm = None
        await loop.run_in_executor(None, _cleanup_browser_processes_and_locks, profile_dir, engine)
        if not use_headed and _server_headed_override is not True:
            _cleanup_managed_xvfb()
        _reclaim_python_memory()
        logger.info("Browser instance fully stopped; server is now idle with zero browser processes.")

    try:
        global cpu_gov_global
        cpu_gov = CPUGovernorManager(enabled=not getattr(args, "no_cpu_governor", False))
        cpu_gov_global = cpu_gov

        active_session: Optional[AmigaClientSession] = None
        browser_lock = asyncio.Lock()

        async def _close_quietly(w: asyncio.StreamWriter) -> None:
            try:
                w.close()
                await asyncio.wait_for(w.wait_closed(), timeout=0.5)
            except Exception:
                pass

        async def _admit_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
            """Gatekeeper run before a new connection may replace the active session.

            Without this, any TCP connect (even a port scan) killed the running session and
            launched a fresh browser. A client must now send data first; when an auth token is
            configured, the very first packet must be INPUT_GOTO_URL "@AUTH:<token>".
            """
            peer = writer.get_extra_info("peername")
            if auth_token:
                try:
                    pkt = await asyncio.wait_for(
                        reader.readexactly(1 + STRUCT_MSG_INPUT_BODY.size), timeout=CLIENT_ADMIT_TIMEOUT
                    )
                except Exception:
                    logger.warning("Rejected client %s: no authentication packet", peer)
                    return False
                ok = False
                if pkt[0] == MSG_INPUT:
                    ev, _x, _y, _dy, _kc, raw = STRUCT_MSG_INPUT_BODY.unpack(pkt[1:])
                    text = raw.split(b"\x00", 1)[0]
                    expected = b"@AUTH:" + auth_token.encode("utf-8")
                    ok = ev == INPUT_GOTO_URL and hmac.compare_digest(text, expected)
                if not ok:
                    logger.warning("Rejected client %s: invalid authentication token", peer)
                    return False
                return True
            # No token configured: at least require that the peer actually speaks first.
            deadline = time.monotonic() + CLIENT_ADMIT_TIMEOUT
            while not getattr(reader, "_buffer", None):
                if reader.at_eof() or time.monotonic() > deadline or stop_event.is_set():
                    logger.info("Dropping idle connection from %s (sent no data)", peer)
                    return False
                await asyncio.sleep(0.05)
            return True

        async def _prime_launch_settings_from_client(reader: asyncio.StreamReader) -> None:
            """Apply the client's @HEADED / @CORE choice before the browser is launched.

            The client sends its settings right after connecting, but the browser used to be
            launched before they were read, so a change only took effect one connect later
            (headless stayed headless, Patchright was not used). Peek at the bytes already
            received, without consuming them; the session still handles the commands normally.
            """
            global _server_headed_override, _server_core_override
            deadline = time.monotonic() + 1.0
            buf = b""
            while time.monotonic() < deadline and not reader.at_eof():
                buf = bytes(getattr(reader, "_buffer", b"") or b"")
                if b"@SPOOF:" in buf or b"@PROFILE:" in buf:
                    break
                await asyncio.sleep(0.05)
            m = re.search(rb"@HEADED:([A-Za-z0-9]+)", buf)
            if m:
                val = m.group(1).decode("ascii", "ignore").lower()
                headed = val not in ("0", "false", "off", "no")
                if headed != _server_headed_override:
                    _server_headed_override = headed
                    _save_headed_override(headed)
                    logger.info("Client handshake: headed browser mode = %s (applied to this launch)", headed)
            m = re.search(rb"@CORE:([A-Za-z]+)", buf)
            if m:
                val = m.group(1).decode("ascii", "ignore").lower()
                if val in _VALID_CORES and val != _server_core_override:
                    _server_core_override = val
                    _save_core_override(val)
                    logger.info("Client handshake: automation core = %s (applied to this launch)", val)

        async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal active_session
            if not await _admit_client(reader, writer):
                await _close_quietly(writer)
                return
            # Ask any previous active session to stop before waiting on browser_lock
            prev_sess = active_session
            if prev_sess is not None:
                logger.info("New client connected: closing previous session before launching fresh browser")
                prev_sess.running = False
                try:
                    prev_sess.writer.close()
                except Exception:
                    pass

            await cpu_gov.client_connected()
            pw_cm = None
            browser: Optional[BrowserContext] = None
            session: Optional[AmigaClientSession] = None
            try:
                async with browser_lock:
                    if not getattr(reader, "_buffer", None):
                        await asyncio.sleep(0.05)
                    if reader.at_eof() or stop_event.is_set():
                        try:
                            writer.close()
                            await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
                        except Exception:
                            pass
                        return

                    try:
                        await _prime_launch_settings_from_client(reader)
                    except Exception as exc:
                        logger.debug("Could not read client launch settings early: %s", exc)

                    # Send immediate status hint to Amiga while browser starts on-demand
                    try:
                        msg_b = "Starte Browser...".encode("latin-1", errors="replace")[:63].ljust(64, b"\x00")
                        writer.write(STRUCT_MSG_PROGRESS.pack(MSG_PAGE_PROGRESS, 10, msg_b))
                        await asyncio.wait_for(writer.drain(), timeout=1.0)
                    except Exception:
                        pass

                    try:
                        pw_cm, browser, context_state = await _launch_browser_runtime()
                    except Exception as launch_exc:
                        logger.error("Failed to launch browser on client connect: %s", launch_exc)
                        try:
                            writer.close()
                            await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
                        except Exception:
                            pass
                        return

                    if reader.at_eof() or stop_event.is_set():
                        await _teardown_browser_runtime(pw_cm, browser, skip_storage_export=True)
                        pw_cm = None
                        browser = None
                        try:
                            writer.close()
                            await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
                        except Exception:
                            pass
                        return

                    session = AmigaClientSession(
                        reader=reader,
                        writer=writer,
                        browser=browser,
                        width=args.width,
                        height=args.height,
                        pixel_format=pixel_fmt,
                        target_fps=args.fps,
                        start_url=args.url,
                        portal_url=portal_url,
                        audio_enabled=audio_ready,
                        jpeg_quality=getattr(args, "jpeg_quality", 100),
                        codec_mode=getattr(args, "codec", "auto"),
                        engine=engine,
                        stream_mode=getattr(args, "stream_mode", "auto"),
                        video_bitrate=getattr(args, "video_bitrate", 8000),
                        storage_state_file=state_file,
                        context_state=context_state,
                        browser_locale=server_locale,
                        locale_explicit=locale_explicit,
                        use_rustwright=use_rustwright,
                        use_patchright=use_patchright,
                        audio_device=audio_device,
                        tab_audio_bridge=tab_audio_bridge,
                        close_browser_on_exit=True,
                    )
                    session.cdp_port = cdp_port
                    active_session = session

                    storage_already_saved = False
                    try:
                        await session.run()
                    finally:
                        storage_already_saved = bool(getattr(session, "_storage_saved_on_exit", False))
                        if active_session is session:
                            active_session = None
                        session = None
                        context_state = None
                        await _teardown_browser_runtime(
                            pw_cm,
                            browser,
                            skip_storage_export=storage_already_saved,
                        )
                        pw_cm = None
                        browser = None
                        _reclaim_python_memory()
            finally:
                await cpu_gov.client_disconnected()

        if not auth_token and args.host in ("0.0.0.0", "::", ""):
            logger.warning(
                "SECURITY: listening on all interfaces without authentication. Anyone on the network can "
                "control the browser and its logged-in sessions. Set --auth-token / VORTEX_AUTH_TOKEN "
                "(and the same token in the Amiga client prefs) or bind with --host to a trusted interface."
            )
        server = await asyncio.start_server(handle_client, args.host, args.port)
        extra_servers = []
        if args.port != 9757:
            try:
                srv_lan = await asyncio.start_server(handle_client, args.host, 9757)
                extra_servers.append(srv_lan)
            except OSError as exc:
                logger.warning("Could not bind secondary LAN port 9757: %s", exc)

        stream_port = int(os.environ.get("VORTEX_STREAM_PORT", "7779"))
        try:
            srv_stream = await asyncio.start_server(_handle_ext_video_stream_client, args.host, stream_port)
            extra_servers.append(srv_stream)
            logger.info("External Video Player HTTP Relay listening on %s:%d", args.host, stream_port)
        except OSError as exc:
            logger.warning("Could not bind external video player HTTP relay port %d: %s", stream_port, exc)

        all_socks = list(server.sockets or [])
        for s in extra_servers:
            all_socks.extend(s.sockets or [])
        addrs = ", ".join(str(sock.getsockname()) for sock in all_socks)
        if audio_ready:
            if tab_audio_bridge is not None:
                audio_desc = "ON (Silent Browser TabCapture -> AHI; Host Speakers Muted)"
            elif _IS_WINDOWS:
                audio_desc = "ON (Windows WASAPI/DirectShow -> AHI)"
            elif platform.system() == "Darwin":
                audio_desc = "ON (macOS AVFoundation -> AHI)"
            else:
                audio_desc = "ON (Full Browser -> PipeWire -> AHI)"
        else:
            audio_desc = "OFF"
        logger.info(
            "VortexRemoteBrowser Server ready on %s (On-Demand Browser) | Engine: %s | Viewport: %dx%d (1:1 Auto-Sync) | Format: %s | Codec: LZ4+DirtySlice | Audio: %s",
            addrs,
            engine.upper(),
            args.width,
            args.height,
            "YUV420P" if pixel_fmt == FMT_YUV420P else ("RGB565" if pixel_fmt == FMT_RGB565 else "ARGB32"),
            audio_desc,
        )
        _reclaim_python_memory()

        try:
            async with server:
                if not stop_event.is_set():
                    serve_task = asyncio.create_task(server.serve_forever())
                    stop_wait_task = asyncio.create_task(stop_event.wait())
                    try:
                        await asyncio.wait(
                            {serve_task, stop_wait_task},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                    finally:
                        for t in (serve_task, stop_wait_task):
                            if not t.done():
                                t.cancel()
                                try:
                                    await t
                                except asyncio.CancelledError:
                                    pass
        finally:
            logger.info("Shutting down VortexRemoteBrowser Server cleanly...")
            sess = active_session
            if sess is not None:
                sess.running = False
                try:
                    sess.writer.close()
                except Exception:
                    pass
            # Wait briefly for any active handle_client() to finish browser teardown cleanly
            try:
                await asyncio.wait_for(browser_lock.acquire(), timeout=8.0)
                browser_lock.release()
            except Exception:
                pass
            cpu_gov.restore()
            for s in extra_servers:
                s.close()
                await s.wait_closed()
            await loop.run_in_executor(None, _cleanup_browser_processes_and_locks, profile_dir, engine)
            _reclaim_python_memory()
    finally:
        for sig in registered_signals:
            try:
                loop.remove_signal_handler(sig)
            except Exception:
                pass
        for sig, prev_h in win_prev_sig_handlers.items():
            try:
                signal.signal(sig, prev_h)
            except Exception:
                pass
        if tab_audio_bridge is not None:
            await tab_audio_bridge.stop()
        _remove_server_pid(pid_file)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="VortexRemoteBrowser Universal Companion Server (Linux / Raspberry Pi / macOS / Windows)")
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=7788, help="TCP port (default: 7788, plus 9757 for LAN)")
    parser.add_argument(
        "--auth-token",
        default=os.environ.get("VORTEX_AUTH_TOKEN", ""),
        help="Shared secret the Amiga client must send as its first packet (@AUTH:<token>). "
             "Empty = no authentication (old clients keep working) [env: VORTEX_AUTH_TOKEN]",
    )
    parser.add_argument("--portal-port", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--width", type=int, default=1920, help="Initial browser width (default: 1920 Full HD)")
    parser.add_argument("--height", type=int, default=1080, help="Initial browser height (default: 1080 Full HD)")
    parser.add_argument("--format", choices=["argb32", "rgb565", "yuv420p", "yuv"], default="yuv420p", help="Wire pixel format (default: yuv420p — GPU-native YUV, lowest bandwidth)")
    parser.add_argument("--fps", type=int, default=60, help="Max target FPS (default: 60)")
    parser.add_argument("--url", default="", help="Optional initial URL (default: built-in Amiga portal)")
    parser.add_argument("--browser-bin", default=None, help="Explicit path to Chromium or Ungoogled-Chromium executable")
    parser.add_argument("--codec", choices=["auto", "jpeg", "lz4", "h264"], default="auto", help="Streaming codec (default: auto)")
    parser.add_argument("--stream-mode", choices=["auto", "lz4", "h264"], default="auto", help="Video streaming mode (default: auto = adaptive H.264 on video, LZ4 otherwise)")
    parser.add_argument("--video-bitrate", type=int, default=8000, help="H.264 video stream bitrate in kbps (default: 8000 kbps)")
    parser.add_argument("--log-level", default=os.environ.get("VORTEX_LOG_LEVEL", "CRITICAL"), help="Log level (default: CRITICAL)")
    parser.add_argument("--jpeg-quality", type=int, default=82, help="JPEG capture quality 20-100 (default: 82 for Full HD 1080p@25fps)")
    parser.add_argument("--enable-extensions", dest="enable_extensions", action="store_true", default=True, help="Enable browser extensions (uBlock, h264ify) [default: enabled]")
    parser.add_argument("--disable-extensions", dest="enable_extensions", action="store_false", help="Disable all browser extensions")
    parser.add_argument("--disable-gpu", action="store_true", help="Disable GPU hardware acceleration (forces CPU software rasterization)")
    parser.add_argument("--no-cpu-governor", action="store_true", help="Disable automatic switching of CPU governor to performance during client sessions")
    parser.add_argument(
        "--no-audio",
        action="store_true",
        default=os.environ.get("VORTEX_NO_AUDIO", "").strip().lower() in ("1", "true", "yes"),
        help="Disable audio streaming [env: VORTEX_NO_AUDIO=1]",
    )
    parser.add_argument(
        "--audio-device",
        default=os.environ.get("VORTEX_AUDIO_DEVICE", ""),
        help="Optional audio backend/device override: 'tabcapture' (silent browser-only audio, Windows default), 'wasapi' (Windows system loopback), or DirectShow device name [env: VORTEX_AUDIO_DEVICE]",
    )
    parser.add_argument(
        "--no-rustwright",
        dest="no_rustwright",
        action="store_true",
        default=os.environ.get("VORTEX_DISABLE_RUSTWRIGHT", "").strip().lower() in ("1", "true", "yes"),
        help="Disable Rustwright and use standard Playwright for Chromium [env: VORTEX_DISABLE_RUSTWRIGHT=1]",
    )
    parser.add_argument(
        "--patchright",
        dest="patchright",
        action="store_true",
        default=os.environ.get("VORTEX_USE_PATCHRIGHT", "").strip().lower() in ("1", "true", "yes"),
        help="Use Patchright (stealth anti-detection Chromium driver) instead of Rustwright/Playwright [env: VORTEX_USE_PATCHRIGHT=1]",
    )
    parser.add_argument(
        "--locale",
        default=os.environ.get("VORTEX_LOCALE", ""),
        help="Browser & website language locale (e.g. en-US, fr-FR, de-DE; default: auto-detect from system/Amiga) [env: VORTEX_LOCALE]",
    )
    parser.add_argument(
        "--engine",
        choices=["chromium", "brave", "firefox", "camoufox", "webkit"],
        default=os.environ.get("VORTEX_ENGINE", "chromium"),
        help="Browser engine: 'chromium' (default, CDP-accelerated), 'brave' (Brave CDP-accelerated), 'firefox' (Playwright Firefox), 'camoufox' (anti-detection Firefox, pip install camoufox), or 'webkit' (Playwright WebKit) [env: VORTEX_ENGINE]",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        default=os.environ.get("VORTEX_HEADED", "").strip().lower() in ("1", "true", "yes"),
        help="Run browser in headed (non-headless) mode; on Linux automatically starts a virtual X11 framebuffer (Xvfb) if DISPLAY is unset [env: VORTEX_HEADED=1]",
    )
    parser.add_argument(
        "--exit-on-stdin-eof",
        action="store_true",
        default=False,
        help=argparse.SUPPRESS,
    )
    return parser.parse_args()


if __name__ == "__main__":
    try:
        asyncio.run(run_server(parse_args()))
    except KeyboardInterrupt:
        logger.info("VortexRemoteBrowser Server stopped.")
