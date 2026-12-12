# ==============================================================================
# VortexRemoteBrowser Universal Companion Server - Multi-Arch Dockerfile
# Supports:
#   - linux/amd64 (Linux Desktop/Server: Intel QuickSync/VA-API, AMD Vulkan/VA-API)
#   - linux/arm64 (Raspberry Pi 4 / Raspberry Pi 5 64-bit OS: Broadcom V3D + NEON)
# ==============================================================================
FROM python:3.11-slim-bookworm

ARG TARGETARCH
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=4

# 1. Install system dependencies, Chromium, FFmpeg, PulseAudio, TurboJPEG, LZ4 & GPU drivers
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    libc6-dev \
    libturbojpeg0-dev \
    liblz4-dev \
    libx11-dev \
    libxext-dev \
    libxtst-dev \
    xvfb \
    chromium \
    ffmpeg \
    pulseaudio \
    pulseaudio-utils \
    dbus \
    dbus-x11 \
    procps \
    curl \
    ca-certificates \
    fonts-liberation \
    fonts-dejavu-core \
    mesa-va-drivers \
    mesa-vulkan-drivers \
    libgl1-mesa-dri \
    libgles2 \
    libegl1 \
    && if [ "$TARGETARCH" = "amd64" ]; then \
        apt-get install -y --no-install-recommends \
            intel-media-va-driver \
            i965-va-driver \
            va-driver-all || true; \
    fi \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 2. Install Deno JS runtime (required by yt-dlp EJS for YouTube n-challenge solving)
#    Reproducible builds: --build-arg DENO_VERSION=v2.x.y and DENO_SHA256=<sha256 of the zip>
ARG DENO_VERSION=latest
ARG DENO_SHA256=
RUN DENO_ARCH="$( ([ "$TARGETARCH" = "arm64" ] || [ "$(uname -m)" = "aarch64" ]) && echo "aarch64-unknown-linux-gnu" || echo "x86_64-unknown-linux-gnu" )" && \
    if [ "$DENO_VERSION" = "latest" ]; then DENO_URL="https://github.com/denoland/deno/releases/latest/download/deno-${DENO_ARCH}.zip"; \
    else DENO_URL="https://github.com/denoland/deno/releases/download/${DENO_VERSION}/deno-${DENO_ARCH}.zip"; fi && \
    curl -fsSL "$DENO_URL" -o /tmp/deno.zip && \
    if [ -n "$DENO_SHA256" ]; then echo "${DENO_SHA256}  /tmp/deno.zip" | sha256sum -c -; fi && \
    python3 -c "import zipfile; zipfile.ZipFile('/tmp/deno.zip').extract('deno', '/usr/local/bin')" && \
    chmod +x /usr/local/bin/deno && \
    rm -f /tmp/deno.zip

# 3. Install Python dependencies
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r /app/requirements.txt

# 3. Copy server files
COPY server.py startpage.html darkreader.js fast_pixconv.c sync_twitch_login.py sync_twitch_login.sh /app/
COPY extensions /app/extensions
COPY docker-entrypoint.sh /app/docker-entrypoint.sh
RUN chmod +x /app/docker-entrypoint.sh /app/sync_twitch_login.sh

ARG VORTEX_TARGET=linux
ENV VORTEX_TARGET=${VORTEX_TARGET}

# 4. Compile native C-SIMD pixel pipeline + X11 MIT-SHM capture (SSE4.1/4.2 on amd64, ARMv8/8.2 NEON on arm64)
RUN if [ "$TARGETARCH" = "amd64" ]; then \
        SSE_FLAG="-msse4.1"; \
        if [ "$VORTEX_TARGET" = "macos" ]; then SSE_FLAG="-msse4.2"; fi; \
        gcc -O3 $SSE_FLAG -fopenmp -DHAVE_TURBOJPEG_LZ4 -DHAVE_X11_CAPTURE -shared -fPIC \
            /app/fast_pixconv.c -lturbojpeg -llz4 -lX11 -lXext -lXtst -o /app/fast_pixconv.so || \
        gcc -O3 -msse4.1 -DHAVE_TURBOJPEG_LZ4 -shared -fPIC \
            /app/fast_pixconv.c -lturbojpeg -llz4 -o /app/fast_pixconv.so; \
        gcc -O3 -mavx2 -mfma -fopenmp -DHAVE_TURBOJPEG_LZ4 -DHAVE_X11_CAPTURE -shared -fPIC \
            /app/fast_pixconv.c -lturbojpeg -llz4 -lX11 -lXext -lXtst -o /app/fast_pixconv_avx2.so || true; \
    else \
        ARM_ARCH="-march=armv8-a+simd"; \
        if [ "$VORTEX_TARGET" = "macos" ]; then ARM_ARCH="-march=armv8.2-a+simd"; fi; \
        gcc -O3 $ARM_ARCH -fopenmp -DHAVE_TURBOJPEG_LZ4 -DHAVE_X11_CAPTURE -shared -fPIC \
            /app/fast_pixconv.c -lturbojpeg -llz4 -lX11 -lXext -lXtst -o /app/fast_pixconv.so || \
        gcc -O3 -march=armv8-a+simd -fopenmp -DHAVE_TURBOJPEG_LZ4 -shared -fPIC \
            /app/fast_pixconv.c -lturbojpeg -llz4 -o /app/fast_pixconv.so || \
        gcc -O3 -DHAVE_TURBOJPEG_LZ4 -shared -fPIC \
            /app/fast_pixconv.c -lturbojpeg -llz4 -o /app/fast_pixconv.so; \
    fi

# 7788: Main Video/Control/Audio Stream | 9757: Secondary port for the same protocol | 7779: External Video Player HTTP Relay
EXPOSE 7788 9757 7779

ENTRYPOINT ["/app/docker-entrypoint.sh"]
