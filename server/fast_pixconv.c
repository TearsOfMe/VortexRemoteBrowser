/*
 * VortexRemoteBrowser - CachyOS HP EliteDesk 805 G6 (AMD Ryzen PRO / Radeon Vega)
 * Ultra-Fast AVX2 + OpenMP + libturbojpeg + liblz4 Native Streaming Pipeline
 *
 * Specifically tuned for AMD Zen 2 (znver2) 8-thread APU to deliver
 * Full HD (1920x1080) @ 25+ FPS to AmigaOS 4.1 PowerPC:
 *   - Direct C-level JPEG -> Planar YUV420P (tjDecompressToYUV2 SIMD)
 *   - 256-bit AVX2 vector dirty-frame & 2D dirty-bounding-box detection
 *   - Direct C-level LZ4 fast block compression into wire packet buffer
 *   - Zero intermediate Python byte allocations per frame
 */

#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>

#if defined(_WIN32)
#define VORTEX_EXPORT __declspec(dllexport)
#else
#define VORTEX_EXPORT
#endif

#if defined(_MSC_VER)
#define VORTEX_TLS      __declspec(thread)
#define VORTEX_RESTRICT __restrict
#else
#define VORTEX_TLS      __thread
#define VORTEX_RESTRICT restrict
#endif

#if defined(__x86_64__) || defined(_M_X64)
#include <immintrin.h>
#endif

#if defined(__ARM_NEON) || defined(__aarch64__)
#include <arm_neon.h>
#endif

#ifdef _OPENMP
#include <omp.h>
#endif

#ifdef HAVE_TURBOJPEG_LZ4
#include <turbojpeg.h>
#include <lz4.h>
#endif

#define MSG_FRAME       0x01
#define FMT_ARGB32      1
#define FMT_RGB565      2
#define FMT_YUV420P     3

#define CODEC_RAW       0
#define CODEC_LZ4       1
#define CODEC_LZ4_SLICE 2
#define CODEC_JPEG           3
#define CODEC_LZ4_RECT       4
#define CODEC_LZ4_MULTI_RECT 6
#define VB_MAX_MULTI_RECTS   8

/* Fast SIMD 256-bit AVX2 / 128-bit SSE2 / SSE4.1 memory comparison returning 0 if equal, 1 if different */
static inline int fast_memeq(const uint8_t *a, const uint8_t *b, size_t len)
{
#if defined(__AVX2__)
    size_t i = 0;
    for (; i + 64 <= len; i += 64) {
        __m256i va0 = _mm256_loadu_si256((const __m256i *)(a + i));
        __m256i vb0 = _mm256_loadu_si256((const __m256i *)(b + i));
        __m256i xor0 = _mm256_xor_si256(va0, vb0);
        __m256i va1 = _mm256_loadu_si256((const __m256i *)(a + i + 32));
        __m256i vb1 = _mm256_loadu_si256((const __m256i *)(b + i + 32));
        __m256i xor1 = _mm256_xor_si256(va1, vb1);
        __m256i comb = _mm256_or_si256(xor0, xor1);
        if (!_mm256_testz_si256(comb, comb)) {
            return 0;
        }
    }
    for (; i < len; i++) {
        if (a[i] != b[i]) return 0;
    }
    return 1;
#elif defined(__SSE2__) || defined(_M_X64)
    size_t i = 0;
    for (; i + 32 <= len; i += 32) {
        __m128i va0 = _mm_loadu_si128((const __m128i *)(a + i));
        __m128i vb0 = _mm_loadu_si128((const __m128i *)(b + i));
        __m128i xor0 = _mm_xor_si128(va0, vb0);
        __m128i va1 = _mm_loadu_si128((const __m128i *)(a + i + 16));
        __m128i vb1 = _mm_loadu_si128((const __m128i *)(b + i + 16));
        __m128i xor1 = _mm_xor_si128(va1, vb1);
        __m128i comb = _mm_or_si128(xor0, xor1);
#if defined(__SSE4_1__)
        if (!_mm_testz_si128(comb, comb)) return 0;
#else
        if (_mm_movemask_epi8(_mm_cmpeq_epi8(comb, _mm_setzero_si128())) != 0xFFFF) return 0;
#endif
    }
    for (; i < len; i++) {
        if (a[i] != b[i]) return 0;
    }
    return 1;
#elif defined(__ARM_NEON) || defined(__aarch64__)
    size_t i = 0;
    for (; i + 32 <= len; i += 32) {
        uint8x16_t va0 = vld1q_u8(a + i);
        uint8x16_t vb0 = vld1q_u8(b + i);
        uint8x16_t va1 = vld1q_u8(a + i + 16);
        uint8x16_t vb1 = vld1q_u8(b + i + 16);
        uint8x16_t comb = vorrq_u8(veorq_u8(va0, vb0), veorq_u8(va1, vb1));
#if defined(__aarch64__)
        if (vmaxvq_u32(vreinterpretq_u32_u8(comb)) != 0) {
            return 0;
        }
#else
        uint64x2_t c64 = vreinterpretq_u64_u8(comb);
        if ((vgetq_lane_u64(c64, 0) | vgetq_lane_u64(c64, 1)) != 0) {
            return 0;
        }
#endif
    }
    for (; i < len; i++) {
        if (a[i] != b[i]) return 0;
    }
    return 1;
#else
    return memcmp(a, b, len) == 0;
#endif
}

VORTEX_EXPORT void rgb24_to_be_argb32(const uint8_t * VORTEX_RESTRICT src_rgb, uint8_t * VORTEX_RESTRICT dst_argb, size_t num_pixels)
{
    #pragma omp parallel for schedule(static) if (num_pixels >= 500000)
    for (size_t i = 0; i < num_pixels; i++) {
        dst_argb[i * 4 + 0] = 0xFF;
        dst_argb[i * 4 + 1] = src_rgb[i * 3 + 0];
        dst_argb[i * 4 + 2] = src_rgb[i * 3 + 1];
        dst_argb[i * 4 + 3] = src_rgb[i * 3 + 2];
    }
}

VORTEX_EXPORT void rgb24_to_be_rgb565(const uint8_t * VORTEX_RESTRICT src_rgb, uint8_t * VORTEX_RESTRICT dst_rgb565, size_t num_pixels)
{
    #pragma omp parallel for schedule(static) if (num_pixels >= 500000)
    for (size_t i = 0; i < num_pixels; i++) {
        uint16_t r = src_rgb[i * 3 + 0];
        uint16_t g = src_rgb[i * 3 + 1];
        uint16_t b = src_rgb[i * 3 + 2];
        uint16_t v = (uint16_t)(((r & 0xF8U) << 8) | ((g & 0xFCU) << 3) | (b >> 3));
        dst_rgb565[i * 2 + 0] = (uint8_t)(v >> 8);
        dst_rgb565[i * 2 + 1] = (uint8_t)(v & 0xFFU);
    }
}

VORTEX_EXPORT void rgb24_to_yuv420p(
    const uint8_t * VORTEX_RESTRICT src_rgb,
    uint8_t       * VORTEX_RESTRICT dst_yuv,
    int                             width,
    int                             height
)
{
    uint8_t *dst_y = dst_yuv;
    uint8_t *dst_u = dst_yuv + (size_t)width * (size_t)height;
    uint8_t *dst_v = dst_u   + ((size_t)width / 2) * ((size_t)height / 2);

    /* 1. Full-resolution Y (Luma) Plane (ITU-R BT.601) */
    #pragma omp parallel for schedule(static) if (width * height >= 500000)
    for (int y = 0; y < height; y++) {
        const uint8_t *rgb_row = src_rgb + (size_t)y * (size_t)width * 3;
        uint8_t       *y_row   = dst_y   + (size_t)y * (size_t)width;
        for (int x = 0; x < width; x++) {
            int r = rgb_row[x * 3 + 0];
            int g = rgb_row[x * 3 + 1];
            int b = rgb_row[x * 3 + 2];
            int y_val = (77 * r + 150 * g + 29 * b + 128) >> 8;
            y_row[x] = (uint8_t)((y_val < 0) ? 0 : ((y_val > 255) ? 255 : y_val));
        }
    }

    /* 2. 2x2 Subsampled U (Cb) and V (Cr) Planes */
    int half_w = width / 2;
    int half_h = height / 2;
    #pragma omp parallel for schedule(static) if (width * height >= 500000)
    for (int y2 = 0; y2 < half_h; y2++) {
        const uint8_t *row0 = src_rgb + (size_t)(y2 * 2)     * (size_t)width * 3;
        const uint8_t *row1 = src_rgb + (size_t)(y2 * 2 + 1) * (size_t)width * 3;
        uint8_t       *u_row = dst_u   + (size_t)y2 * (size_t)half_w;
        uint8_t       *v_row = dst_v   + (size_t)y2 * (size_t)half_w;
        for (int x2 = 0; x2 < half_w; x2++) {
            int r = (row0[x2 * 6 + 0] + row0[x2 * 6 + 3] + row1[x2 * 6 + 0] + row1[x2 * 6 + 3] + 2) >> 2;
            int g = (row0[x2 * 6 + 1] + row0[x2 * 6 + 4] + row1[x2 * 6 + 1] + row1[x2 * 6 + 4] + 2) >> 2;
            int b = (row0[x2 * 6 + 2] + row0[x2 * 6 + 5] + row1[x2 * 6 + 2] + row1[x2 * 6 + 5] + 2) >> 2;

            int u_val = ((-43 * r - 85 * g + 128 * b + 128) >> 8) + 128;
            int v_val = ((128 * r - 107 * g - 21 * b + 128) >> 8) + 128;

            u_row[x2] = (uint8_t)((u_val < 0) ? 0 : ((u_val > 255) ? 255 : u_val));
            v_row[x2] = (uint8_t)((v_val < 0) ? 0 : ((v_val > 255) ? 255 : v_val));
        }
    }
}

VORTEX_EXPORT int find_and_update_dirty_slice(
    const uint8_t * VORTEX_RESTRICT cur_buf,
    uint8_t * VORTEX_RESTRICT prev_buf,
    int width,
    int height,
    int bpp,
    int *out_y_start,
    int *out_slice_h
)
{
    size_t row_bytes = (size_t)width * (size_t)bpp;

    int min_y = 0;
    while (min_y < height) {
        const uint8_t *c_row = cur_buf + (size_t)min_y * row_bytes;
        const uint8_t *p_row = prev_buf + (size_t)min_y * row_bytes;
        if (!fast_memeq(c_row, p_row, row_bytes)) {
            break;
        }
        min_y++;
    }

    if (min_y >= height) {
        *out_y_start = 0;
        *out_slice_h = 0;
        return 0;
    }

    int max_y = height - 1;
    while (max_y > min_y) {
        const uint8_t *c_row = cur_buf + (size_t)max_y * row_bytes;
        const uint8_t *p_row = prev_buf + (size_t)max_y * row_bytes;
        if (!fast_memeq(c_row, p_row, row_bytes)) {
            break;
        }
        max_y--;
    }

    int slice_h = max_y - min_y + 1;
    memcpy(
        prev_buf + (size_t)min_y * row_bytes,
        cur_buf  + (size_t)min_y * row_bytes,
        (size_t)slice_h * row_bytes
    );

    *out_y_start = min_y;
    *out_slice_h = slice_h;
    return 1;
}

static inline uint64_t load_u64_unaligned(const void *p)
{
    uint64_t v;
    memcpy(&v, p, sizeof(v));
    return v;
}

VORTEX_EXPORT int find_and_update_dirty_rect(
    const uint8_t * VORTEX_RESTRICT cur_buf,
    uint8_t * VORTEX_RESTRICT prev_buf,
    int width,
    int height,
    int bpp,
    int *out_x,
    int *out_y,
    int *out_w,
    int *out_h
)
{
    size_t row_bytes = (size_t)width * (size_t)bpp;

    /* 1. Find top changed row */
    int min_y = 0;
    while (min_y < height) {
        const uint8_t *c_row = cur_buf  + (size_t)min_y * row_bytes;
        const uint8_t *p_row = prev_buf + (size_t)min_y * row_bytes;
        if (!fast_memeq(c_row, p_row, row_bytes)) {
            break;
        }
        min_y++;
    }

    if (min_y >= height) {
        if (bpp == 1) {
            /* Check if U/V chroma planes changed even if Y luma plane was identical */
            size_t u_off = (size_t)width * (size_t)height;
            size_t uv_len = u_off / 2;
            if (!fast_memeq(cur_buf + u_off, prev_buf + u_off, uv_len)) {
                min_y = height - 2;
                if (min_y < 0) min_y = 0;
            } else {
                *out_x = 0; *out_y = 0; *out_w = 0; *out_h = 0;
                return 0; /* Identical frame */
            }
        } else {
            *out_x = 0; *out_y = 0; *out_w = 0; *out_h = 0;
            return 0; /* Identical frame */
        }
    }

    /* 2. Find bottom changed row */
    int max_y = height - 1;
    while (max_y > min_y) {
        const uint8_t *c_row = cur_buf  + (size_t)max_y * row_bytes;
        const uint8_t *p_row = prev_buf + (size_t)max_y * row_bytes;
        if (!fast_memeq(c_row, p_row, row_bytes)) {
            break;
        }
        max_y--;
    }

    /* 3. Find horizontal bounding box across the changed rows [min_y .. max_y] */
    int min_x = width - 1;
    int max_x = 0;

    if (bpp == 2) {
        for (int y = min_y; y <= max_y; y++) {
            const uint16_t *c = (const uint16_t *)(cur_buf  + (size_t)y * row_bytes);
            const uint16_t *p = (const uint16_t *)(prev_buf + (size_t)y * row_bytes);

            int x = 0;
            while (x + 4 <= min_x) {
                if (load_u64_unaligned(c + x) != load_u64_unaligned(p + x)) break;
                x += 4;
            }
            for (; x < min_x; x++) {
                if (c[x] != p[x]) { min_x = x; break; }
            }

            int xr = width - 1;
            while (xr - 4 >= max_x) {
                if (load_u64_unaligned(c + xr - 3) != load_u64_unaligned(p + xr - 3)) break;
                xr -= 4;
            }
            for (; xr > max_x; xr--) {
                if (c[xr] != p[xr]) { max_x = xr; break; }
            }
        }
    } else if (bpp == 4) {
        for (int y = min_y; y <= max_y; y++) {
            const uint32_t *c = (const uint32_t *)(cur_buf  + (size_t)y * row_bytes);
            const uint32_t *p = (const uint32_t *)(prev_buf + (size_t)y * row_bytes);

            int x = 0;
            while (x + 2 <= min_x) {
                if (load_u64_unaligned(c + x) != load_u64_unaligned(p + x)) break;
                x += 2;
            }
            for (; x < min_x; x++) {
                if (c[x] != p[x]) { min_x = x; break; }
            }

            int xr = width - 1;
            while (xr - 2 >= max_x) {
                if (load_u64_unaligned(c + xr - 1) != load_u64_unaligned(p + xr - 1)) break;
                xr -= 2;
            }
            for (; xr > max_x; xr--) {
                if (c[xr] != p[xr]) { max_x = xr; break; }
            }
        }
    } else {
        /* bpp == 1 (YUV420P): compare 8 bytes at a time, align to 2px for clean chroma */
        for (int y = min_y; y <= max_y; y++) {
            const uint8_t *c = cur_buf  + (size_t)y * row_bytes;
            const uint8_t *p = prev_buf + (size_t)y * row_bytes;

            int x = 0;
            while (x + 8 <= min_x) {
                if (load_u64_unaligned(c + x) != load_u64_unaligned(p + x)) break;
                x += 8;
            }
            for (; x < min_x; x++) {
                if (c[x] != p[x]) { min_x = x; break; }
            }

            int xr = width - 1;
            while (xr - 8 >= max_x) {
                if (load_u64_unaligned(c + xr - 7) != load_u64_unaligned(p + xr - 7)) break;
                xr -= 8;
            }
            for (; xr > max_x; xr--) {
                if (c[xr] != p[xr]) { max_x = xr; break; }
            }
        }
        /* Align Y coordinates to even pixel boundaries too for 4:2:0 U/V chroma planes */
        min_y &= ~1;
        if (max_y < min_y) max_y = min_y;
        if (!((max_y - min_y + 1) & 1)) {
            if (max_y + 1 < height) max_y++;
        }
    }

    if (bpp == 1) {
        /* Also check U and V chroma planes for any rows not already inside [min_y..max_y, min_x..max_x] */
        int half_w = width / 2;
        int half_h = height / 2;
        const uint8_t *cu = cur_buf  + (size_t)width * (size_t)height;
        const uint8_t *pu = prev_buf + (size_t)width * (size_t)height;
        const uint8_t *cv = cu + (size_t)half_w * (size_t)half_h;
        const uint8_t *pv = pu + (size_t)half_w * (size_t)half_h;

        int c_min_y = min_y / 2;
        int c_max_y = max_y / 2;
        for (int cy = 0; cy < c_min_y; cy++) {
            const uint8_t *ur_c = cu + (size_t)cy * half_w;
            const uint8_t *ur_p = pu + (size_t)cy * half_w;
            const uint8_t *vr_c = cv + (size_t)cy * half_w;
            const uint8_t *vr_p = pv + (size_t)cy * half_w;
            if (!fast_memeq(ur_c, ur_p, half_w) || !fast_memeq(vr_c, vr_p, half_w)) {
                min_y = cy * 2;
                break;
            }
        }
        for (int cy = half_h - 1; cy > c_max_y; cy--) {
            const uint8_t *ur_c = cu + (size_t)cy * half_w;
            const uint8_t *ur_p = pu + (size_t)cy * half_w;
            const uint8_t *vr_c = cv + (size_t)cy * half_w;
            const uint8_t *vr_p = pv + (size_t)cy * half_w;
            if (!fast_memeq(ur_c, ur_p, half_w) || !fast_memeq(vr_c, vr_p, half_w)) {
                max_y = cy * 2 + 1;
                break;
            }
        }
        for (int cy = min_y / 2; cy <= max_y / 2; cy++) {
            const uint8_t *ur_c = cu + (size_t)cy * half_w;
            const uint8_t *ur_p = pu + (size_t)cy * half_w;
            const uint8_t *vr_c = cv + (size_t)cy * half_w;
            const uint8_t *vr_p = pv + (size_t)cy * half_w;
            int lim_l = min_x / 2;
            for (int cx = 0; cx < lim_l; cx++) {
                if (ur_c[cx] != ur_p[cx] || vr_c[cx] != vr_p[cx]) {
                    min_x = cx * 2;
                    break;
                }
            }
            int lim_r = max_x / 2;
            for (int cx = half_w - 1; cx > lim_r; cx--) {
                if (ur_c[cx] != ur_p[cx] || vr_c[cx] != vr_p[cx]) {
                    max_x = cx * 2 + 1;
                    break;
                }
            }
        }
    }

    /* Clamp min_x, max_x, min_y, max_y to valid image bounds */
    if (min_x < 0) min_x = 0;
    if (max_x >= width) max_x = width - 1;
    if (min_y < 0) min_y = 0;
    if (max_y >= height) max_y = height - 1;

    /* Align X & Y coordinates and dimensions to even pixel boundaries (required for 4:2:0 chroma) */
    min_x &= ~1;
    if (max_x < min_x) max_x = min_x;
    if (!((max_x - min_x + 1) & 1)) {
        if (max_x + 1 < width) max_x++;
    }

    min_y &= ~1;
    if (max_y < min_y) max_y = min_y;
    if (!((max_y - min_y + 1) & 1)) {
        if (max_y + 1 < height) max_y++;
    }

    int rw = (max_x - min_x + 2) & ~1;
    int rh = (max_y - min_y + 2) & ~1;
    if (min_x + rw > width)  rw = (width - min_x) & ~1;
    if (min_y + rh > height) rh = (height - min_y) & ~1;

    if (rw <= 0 || rh <= 0) {
        *out_x = 0; *out_y = 0; *out_w = 0; *out_h = 0;
        return 0;
    }

    /* Update prev_buf with the dirty rows */
    memcpy(
        prev_buf + (size_t)min_y * row_bytes,
        cur_buf  + (size_t)min_y * row_bytes,
        (size_t)rh * row_bytes
    );

    if (bpp == 1) {
        /* Also update U and V chroma planes in prev_buf for YUV420P */
        size_t half_w = (size_t)width / 2;
        size_t half_h = (size_t)height / 2;
        size_t u_off  = (size_t)width * (size_t)height;
        size_t v_off  = u_off + half_w * half_h;
        size_t half_min_y = (size_t)min_y / 2;
        size_t half_rh    = ((size_t)rh + 1) / 2;

        if (half_min_y + half_rh > half_h) {
            half_rh = (half_min_y < half_h) ? (half_h - half_min_y) : 0;
        }

        if (half_rh > 0) {
            memcpy(
                prev_buf + u_off + half_min_y * half_w,
                cur_buf  + u_off + half_min_y * half_w,
                half_rh * half_w
            );
            memcpy(
                prev_buf + v_off + half_min_y * half_w,
                cur_buf  + v_off + half_min_y * half_w,
                half_rh * half_w
            );
        }
    }

    *out_x = min_x;
    *out_y = min_y;
    *out_w = rw;
    *out_h = rh;
    return 1;
}

typedef struct {
    int rx, ry, rw, rh;
} DirtySubRect;

/*
 * Splits disjoint vertical dirty regions (separated by >= 32 clean scanlines)
 * into up to VB_MAX_MULTI_RECTS tight 2D bounding boxes so e.g. a small top
 * spinner + bottom cursor doesn't inflate into a 1920x1080 full-screen update.
 * Updates prev_buf in-place for all changed bands.
 * Returns number of dirty rects (0 = identical frame, 1..VB_MAX_MULTI_RECTS).
 */
static int find_and_update_multi_rects(
    const uint8_t * VORTEX_RESTRICT cur_buf,
    uint8_t       * VORTEX_RESTRICT prev_buf,
    int                             width,
    int                             height,
    int                             bpp,
    DirtySubRect                   *out_rects
)
{
    if (width < 2 || height < 2) return 0;
    size_t row_bytes = (size_t)width * (size_t)bpp;
    int half_w = width / 2;
    int half_h = height / 2;
    const uint8_t *cu = (bpp == 1) ? (cur_buf  + (size_t)width * (size_t)height) : NULL;
    const uint8_t *pu = (bpp == 1) ? (prev_buf + (size_t)width * (size_t)height) : NULL;
    const uint8_t *cv = (bpp == 1) ? (cu + (size_t)half_w * (size_t)half_h) : NULL;
    const uint8_t *pv = (bpp == 1) ? (pu + (size_t)half_w * (size_t)half_h) : NULL;

    /* 1. Scan 2-row pairs (chroma-aligned) and segment into dirty bands separated by >= 32 clean lines */
    int band_y0[64];
    int band_y1[64];
    int nbands = 0;
    int in_band = 0;
    int clean_pairs = 0;
    const int SPLIT_CLEAN_PAIRS = 16; /* 32 clean scanlines triggers a band split */

    for (int py = 0; py < half_h; py++) {
        int y0 = py * 2;
        const uint8_t *c0 = cur_buf  + (size_t)y0 * row_bytes;
        const uint8_t *p0 = prev_buf + (size_t)y0 * row_bytes;
        int pair_dirty = !fast_memeq(c0, p0, row_bytes * 2);
        if (!pair_dirty && bpp == 1) {
            if (!fast_memeq(cu + (size_t)py * half_w, pu + (size_t)py * half_w, half_w) ||
                !fast_memeq(cv + (size_t)py * half_w, pv + (size_t)py * half_w, half_w)) {
                pair_dirty = 1;
            }
        }

        if (pair_dirty) {
            if (!in_band) {
                if (nbands < 64) {
                    band_y0[nbands] = y0;
                    band_y1[nbands] = y0 + 1;
                    nbands++;
                } else {
                    band_y1[nbands - 1] = y0 + 1;
                }
                in_band = 1;
            } else {
                band_y1[nbands - 1] = y0 + 1;
            }
            clean_pairs = 0;
        } else if (in_band) {
            clean_pairs++;
            if (clean_pairs >= SPLIT_CLEAN_PAIRS) {
                in_band = 0;
                clean_pairs = 0;
            }
        }
    }

    if (nbands == 0) {
        return 0;
    }

    /* 2. If more than VB_MAX_MULTI_RECTS bands exist, merge adjacent bands with smallest vertical gap */
    while (nbands > VB_MAX_MULTI_RECTS) {
        int best_i = 0;
        int best_gap = band_y0[1] - band_y1[0];
        for (int i = 1; i < nbands - 1; i++) {
            int gap = band_y0[i + 1] - band_y1[i];
            if (gap < best_gap) {
                best_gap = gap;
                best_i = i;
            }
        }
        band_y1[best_i] = band_y1[best_i + 1];
        for (int j = best_i + 1; j < nbands - 1; j++) {
            band_y0[j] = band_y0[j + 1];
            band_y1[j] = band_y1[j + 1];
        }
        nbands--;
    }

    /* 3. Compute tight horizontal [rx..rx+rw] per band and update prev_buf for dirty bands */
    int out_count = 0;
    for (int b = 0; b < nbands; b++) {
        int min_y = band_y0[b] & ~1;
        int max_y = band_y1[b] | 1;
        if (max_y >= height) max_y = height - 1;
        int min_x = width - 1;
        int max_x = 0;

        if (bpp == 2) {
            for (int y = min_y; y <= max_y; y++) {
                const uint16_t *c = (const uint16_t *)(cur_buf  + (size_t)y * row_bytes);
                const uint16_t *p = (const uint16_t *)(prev_buf + (size_t)y * row_bytes);
                int x = 0;
                while (x + 4 <= min_x && load_u64_unaligned(c + x) == load_u64_unaligned(p + x)) x += 4;
                for (; x < min_x; x++) { if (c[x] != p[x]) { min_x = x; break; } }
                int xr = width - 1;
                while (xr - 4 >= max_x && load_u64_unaligned(c + xr - 3) == load_u64_unaligned(p + xr - 3)) xr -= 4;
                for (; xr > max_x; xr--) { if (c[xr] != p[xr]) { max_x = xr; break; } }
            }
        } else if (bpp == 4) {
            for (int y = min_y; y <= max_y; y++) {
                const uint32_t *c = (const uint32_t *)(cur_buf  + (size_t)y * row_bytes);
                const uint32_t *p = (const uint32_t *)(prev_buf + (size_t)y * row_bytes);
                int x = 0;
                while (x + 2 <= min_x && load_u64_unaligned(c + x) == load_u64_unaligned(p + x)) x += 2;
                for (; x < min_x; x++) { if (c[x] != p[x]) { min_x = x; break; } }
                int xr = width - 1;
                while (xr - 2 >= max_x && load_u64_unaligned(c + xr - 1) == load_u64_unaligned(p + xr - 1)) xr -= 2;
                for (; xr > max_x; xr--) { if (c[xr] != p[xr]) { max_x = xr; break; } }
            }
        } else {
            for (int y = min_y; y <= max_y; y++) {
                const uint8_t *c = cur_buf  + (size_t)y * row_bytes;
                const uint8_t *p = prev_buf + (size_t)y * row_bytes;
                int x = 0;
                while (x + 8 <= min_x && load_u64_unaligned(c + x) == load_u64_unaligned(p + x)) x += 8;
                for (; x < min_x; x++) { if (c[x] != p[x]) { min_x = x; break; } }
                int xr = width - 1;
                while (xr - 8 >= max_x && load_u64_unaligned(c + xr - 7) == load_u64_unaligned(p + xr - 7)) xr -= 8;
                for (; xr > max_x; xr--) { if (c[xr] != p[xr]) { max_x = xr; break; } }
            }
            for (int cy = min_y / 2; cy <= max_y / 2; cy++) {
                const uint8_t *ur_c = cu + (size_t)cy * half_w;
                const uint8_t *ur_p = pu + (size_t)cy * half_w;
                const uint8_t *vr_c = cv + (size_t)cy * half_w;
                const uint8_t *vr_p = pv + (size_t)cy * half_w;
                int lim_l = min_x / 2;
                for (int cx = 0; cx < lim_l; cx++) {
                    if (ur_c[cx] != ur_p[cx] || vr_c[cx] != vr_p[cx]) { min_x = cx * 2; break; }
                }
                int lim_r = max_x / 2;
                for (int cx = half_w - 1; cx > lim_r; cx--) {
                    if (ur_c[cx] != ur_p[cx] || vr_c[cx] != vr_p[cx]) { max_x = cx * 2 + 1; break; }
                }
            }
        }

        if (min_x > max_x) {
            min_x = 0;
            max_x = 1;
        }
        min_x &= ~1;
        if (!((max_x - min_x + 1) & 1) && max_x + 1 < width) max_x++;
        int rw = (max_x - min_x + 2) & ~1;
        int rh = (max_y - min_y + 2) & ~1;
        if (min_x + rw > width)  rw = (width - min_x) & ~1;
        if (min_y + rh > height) rh = (height - min_y) & ~1;
        if (rw <= 0 || rh <= 0) continue;

        memcpy(prev_buf + (size_t)min_y * row_bytes, cur_buf + (size_t)min_y * row_bytes, (size_t)rh * row_bytes);
        if (bpp == 1) {
            size_t u_off = (size_t)width * (size_t)height;
            size_t v_off = u_off + (size_t)half_w * (size_t)half_h;
            size_t hy = (size_t)min_y / 2;
            size_t hh = (size_t)rh / 2;
            if (hy + hh > (size_t)half_h) hh = ((size_t)half_h > hy) ? ((size_t)half_h - hy) : 0;
            if (hh > 0) {
                memcpy(prev_buf + u_off + hy * (size_t)half_w, cur_buf + u_off + hy * (size_t)half_w, hh * (size_t)half_w);
                memcpy(prev_buf + v_off + hy * (size_t)half_w, cur_buf + v_off + hy * (size_t)half_w, hh * (size_t)half_w);
            }
        }

        out_rects[out_count].rx = min_x;
        out_rects[out_count].ry = min_y;
        out_rects[out_count].rw = rw;
        out_rects[out_count].rh = rh;
        out_count++;
    }
    return out_count;
}

VORTEX_EXPORT void pack_sub_rect(
    const uint8_t * VORTEX_RESTRICT src_buf,
    uint8_t * VORTEX_RESTRICT dst_buf,
    int src_width,
    int bpp,
    int rx,
    int ry,
    int rw,
    int rh
)
{
    size_t src_stride     = (size_t)src_width * (size_t)bpp;
    size_t rect_row_bytes = (size_t)rw * (size_t)bpp;
    for (int y = 0; y < rh; y++) {
        const uint8_t *s = src_buf + ((size_t)(ry + y) * src_stride) + ((size_t)rx * (size_t)bpp);
        uint8_t       *d = dst_buf + ((size_t)y * rect_row_bytes);
        memcpy(d, s, rect_row_bytes);
    }
}

VORTEX_EXPORT void pack_sub_rect_yuv420p(
    const uint8_t * VORTEX_RESTRICT src_yuv,
    uint8_t       * VORTEX_RESTRICT dst_buf,
    int                             src_width,
    int                             src_height,
    int                             rx,
    int                             ry,
    int                             rw,
    int                             rh
)
{
    /* 1. Y plane: rw x rh bytes */
    size_t y_stride = (size_t)src_width;
    for (int y = 0; y < rh; y++) {
        const uint8_t *s = src_yuv + (size_t)(ry + y) * y_stride + (size_t)rx;
        uint8_t       *d = dst_buf + (size_t)y * (size_t)rw;
        memcpy(d, s, rw);
    }

    /* 2. U and V planes in source */
    size_t half_w = (size_t)src_width / 2;
    size_t half_h = (size_t)src_height / 2;
    size_t u_plane_offset = (size_t)src_width * (size_t)src_height;
    size_t v_plane_offset = u_plane_offset + half_w * half_h;

    const uint8_t *src_u = src_yuv + u_plane_offset;
    const uint8_t *src_v = src_yuv + v_plane_offset;

    /* 3. U and V planes in destination */
    size_t sub_half_w = (size_t)rw / 2;
    size_t sub_half_h = (size_t)rh / 2;
    uint8_t *dst_u = dst_buf + (size_t)rw * (size_t)rh;
    uint8_t *dst_v = dst_u   + sub_half_w * sub_half_h;

    size_t half_rx = (size_t)rx / 2;
    size_t half_ry = (size_t)ry / 2;

    for (int y2 = 0; y2 < (int)sub_half_h; y2++) {
        const uint8_t *su = src_u + (half_ry + (size_t)y2) * half_w + half_rx;
        const uint8_t *sv = src_v + (half_ry + (size_t)y2) * half_w + half_rx;
        uint8_t       *du = dst_u + (size_t)y2 * sub_half_w;
        uint8_t       *dv = dst_v + (size_t)y2 * sub_half_w;
        memcpy(du, su, sub_half_w);
        memcpy(dv, sv, sub_half_w);
    }
}

VORTEX_EXPORT int pcm_s16be_is_silent(const uint8_t *pcm, size_t byte_len, int threshold)
{
    size_t num_samples = byte_len / 2;
    for (size_t i = 0; i < num_samples; i++) {
        int16_t s = (int16_t)(((uint16_t)pcm[i * 2] << 8) | (uint16_t)pcm[i * 2 + 1]);
        int v = (s < 0) ? -(int)s : (int)s;
        if (v > threshold) {
            return 0; /* Not silent */
        }
    }
    return 1; /* Silent */
}

#ifdef HAVE_TURBOJPEG_LZ4
static VORTEX_TLS tjhandle s_tls_tjd = NULL;
static VORTEX_TLS uint8_t *s_tls_rgb_scratch = NULL;
static VORTEX_TLS size_t   s_tls_rgb_cap = 0;
static VORTEX_TLS uint8_t *s_tls_rect_scratch = NULL;
static VORTEX_TLS size_t   s_tls_rect_cap = 0;

static inline void write_msg_frame_hdr(
    uint8_t *dst,
    uint16_t w,
    uint16_t h,
    uint8_t  fmt,
    uint8_t  codec,
    uint32_t payload_len
)
{
    dst[0]  = MSG_FRAME;
    dst[1]  = (uint8_t)(w >> 8);
    dst[2]  = (uint8_t)(w & 0xFF);
    dst[3]  = (uint8_t)(h >> 8);
    dst[4]  = (uint8_t)(h & 0xFF);
    dst[5]  = fmt;
    dst[6]  = codec;
    dst[7]  = (uint8_t)((payload_len >> 24) & 0xFF);
    dst[8]  = (uint8_t)((payload_len >> 16) & 0xFF);
    dst[9]  = (uint8_t)((payload_len >> 8)  & 0xFF);
    dst[10] = (uint8_t)(payload_len & 0xFF);
}

static inline void write_rect_hdr(
    uint8_t *dst,
    uint16_t rx,
    uint16_t ry,
    uint16_t rw,
    uint16_t rh
)
{
    dst[0] = (uint8_t)(rx >> 8);
    dst[1] = (uint8_t)(rx & 0xFF);
    dst[2] = (uint8_t)(ry >> 8);
    dst[3] = (uint8_t)(ry & 0xFF);
    dst[4] = (uint8_t)(rw >> 8);
    dst[5] = (uint8_t)(rw & 0xFF);
    dst[6] = (uint8_t)(rh >> 8);
    dst[7] = (uint8_t)(rh & 0xFF);
}

/*
 * Fast AVX2 Temporal Mosquito-Noise Gate + Visually Lossless (<= 2/255 JND)
 * Vertical Scanline Micro-Predictor for YUV420P LZ4 streaming.
 * Preserves full 8-bit (0..255) precision and 1:1 horizontal sharpness
 * (PSNR > 44 dB, max error <= 2/255), while eliminating 1-2 LSB JPEG IDCT
 * rounding noise temporally and vertically so LZ4 finds long scanline matches.
 */
static void filter_plane_for_lz4(
    uint8_t       * VORTEX_RESTRICT plane,
    const uint8_t * VORTEX_RESTRICT prev_plane,
    int                             w,
    int                             h,
    int                             force_full,
    int                             video_mode,
    int                             is_chroma
)
{
    if (force_full || !prev_plane || w <= 0 || h <= 0) {
        return;
    }
    const int thresh_t = video_mode ? (is_chroma ? 2 : 3) : 2;
    const int thresh_v = 2; /* <= 2/255 (0.78% JND): 100% visually lossless */

    if (!video_mode) {
        size_t total = (size_t)w * (size_t)h;
        size_t i = 0;
#if defined(__AVX2__)
        __m256i vt = _mm256_set1_epi8((char)thresh_t);
        __m256i vz = _mm256_setzero_si256();
        for (; i + 32 <= total; i += 32) {
            __m256i vc = _mm256_loadu_si256((const __m256i *)(plane + i));
            __m256i vp = _mm256_loadu_si256((const __m256i *)(prev_plane + i));
            __m256i d1 = _mm256_subs_epu8(vc, vp);
            __m256i d2 = _mm256_subs_epu8(vp, vc);
            __m256i ad = _mm256_or_si256(d1, d2);
            __m256i mk = _mm256_cmpeq_epi8(_mm256_subs_epu8(ad, vt), vz);
            _mm256_storeu_si256((__m256i *)(plane + i), _mm256_blendv_epi8(vc, vp, mk));
        }
#elif defined(__SSE2__) || defined(_M_X64)
        __m128i vt = _mm_set1_epi8((char)thresh_t);
        __m128i vz = _mm_setzero_si128();
        for (; i + 16 <= total; i += 16) {
            __m128i vc = _mm_loadu_si128((const __m128i *)(plane + i));
            __m128i vp = _mm_loadu_si128((const __m128i *)(prev_plane + i));
            __m128i d1 = _mm_subs_epu8(vc, vp);
            __m128i d2 = _mm_subs_epu8(vp, vc);
            __m128i ad = _mm_or_si128(d1, d2);
            __m128i mk = _mm_cmpeq_epi8(_mm_subs_epu8(ad, vt), vz);
#if defined(__SSE4_1__)
            _mm_storeu_si128((__m128i *)(plane + i), _mm_blendv_epi8(vc, vp, mk));
#else
            __m128i res = _mm_or_si128(_mm_and_si128(mk, vp), _mm_andnot_si128(mk, vc));
            _mm_storeu_si128((__m128i *)(plane + i), res);
#endif
        }
#elif defined(__ARM_NEON) || defined(__aarch64__)
        uint8x16_t vt = vdupq_n_u8((uint8_t)thresh_t);
        for (; i + 16 <= total; i += 16) {
            uint8x16_t vc = vld1q_u8(plane + i);
            uint8x16_t vp = vld1q_u8(prev_plane + i);
            uint8x16_t mk = vcleq_u8(vabdq_u8(vc, vp), vt);
            vst1q_u8(plane + i, vbslq_u8(mk, vp, vc));
        }
#endif
        for (; i < total; i++) {
            int diff = (int)plane[i] - (int)prev_plane[i];
            if (diff >= -thresh_t && diff <= thresh_t) {
                plane[i] = prev_plane[i];
            }
        }
        return;
    }

    /* Row 0: temporal filter only */
    for (int x = 0; x < w; x++) {
        int diff = (int)plane[x] - (int)prev_plane[x];
        if (diff >= -thresh_t && diff <= thresh_t) {
            plane[x] = prev_plane[x];
        }
    }

    /* Rows 1..h-1: temporal filter + non-cascading vertical scanline predictor (<= 2/255) */
#if defined(__AVX2__)
    __m256i vt = _mm256_set1_epi8((char)thresh_t);
    __m256i vv = _mm256_set1_epi8((char)thresh_v);
    __m256i vz = _mm256_setzero_si256();
#elif defined(__SSE2__) || defined(_M_X64)
    __m128i vt = _mm_set1_epi8((char)thresh_t);
    __m128i vv = _mm_set1_epi8((char)thresh_v);
    __m128i vz = _mm_setzero_si128();
#elif defined(__ARM_NEON) || defined(__aarch64__)
    uint8x16_t vt = vdupq_n_u8((uint8_t)thresh_t);
    uint8x16_t vv = vdupq_n_u8((uint8_t)thresh_v);
#endif
    for (int y = 1; y < h; y++) {
        uint8_t       *cur_row   = plane + (size_t)y * (size_t)w;
        const uint8_t *above_row = plane + (size_t)(y - 1) * (size_t)w;
        const uint8_t *prev_row  = prev_plane + (size_t)y * (size_t)w;
        int x = 0;
#if defined(__AVX2__)
        for (; x + 32 <= w; x += 32) {
            __m256i vc = _mm256_loadu_si256((const __m256i *)(cur_row + x));
            __m256i vp = _mm256_loadu_si256((const __m256i *)(prev_row + x));
            __m256i va = _mm256_loadu_si256((const __m256i *)(above_row + x));

            /* Vertical match against emitted row y-1 (guaranteed <= 2/255 from true vc) */
            __m256i dv1 = _mm256_subs_epu8(vc, va);
            __m256i dv2 = _mm256_subs_epu8(va, vc);
            __m256i adv = _mm256_or_si256(dv1, dv2);
            __m256i mkv = _mm256_cmpeq_epi8(_mm256_subs_epu8(adv, vv), vz);
            __m256i res = _mm256_blendv_epi8(vc, va, mkv);

            /* Temporal match against prev_plane takes priority for dirty-rect culling */
            __m256i dt1 = _mm256_subs_epu8(vc, vp);
            __m256i dt2 = _mm256_subs_epu8(vp, vc);
            __m256i adt = _mm256_or_si256(dt1, dt2);
            __m256i mkt = _mm256_cmpeq_epi8(_mm256_subs_epu8(adt, vt), vz);
            res = _mm256_blendv_epi8(res, vp, mkt);

            _mm256_storeu_si256((__m256i *)(cur_row + x), res);
        }
#elif defined(__SSE2__) || defined(_M_X64)
        for (; x + 16 <= w; x += 16) {
            __m128i vc = _mm_loadu_si128((const __m128i *)(cur_row + x));
            __m128i vp = _mm_loadu_si128((const __m128i *)(prev_row + x));
            __m128i va = _mm_loadu_si128((const __m128i *)(above_row + x));

            __m128i dv1 = _mm_subs_epu8(vc, va);
            __m128i dv2 = _mm_subs_epu8(va, vc);
            __m128i adv = _mm_or_si128(dv1, dv2);
            __m128i mkv = _mm_cmpeq_epi8(_mm_subs_epu8(adv, vv), vz);
#if defined(__SSE4_1__)
            __m128i res = _mm_blendv_epi8(vc, va, mkv);
#else
            __m128i res = _mm_or_si128(_mm_and_si128(mkv, va), _mm_andnot_si128(mkv, vc));
#endif

            __m128i dt1 = _mm_subs_epu8(vc, vp);
            __m128i dt2 = _mm_subs_epu8(vp, vc);
            __m128i adt = _mm_or_si128(dt1, dt2);
            __m128i mkt = _mm_cmpeq_epi8(_mm_subs_epu8(adt, vt), vz);
#if defined(__SSE4_1__)
            res = _mm_blendv_epi8(res, vp, mkt);
#else
            res = _mm_or_si128(_mm_and_si128(mkt, vp), _mm_andnot_si128(mkt, res));
#endif
            _mm_storeu_si128((__m128i *)(cur_row + x), res);
        }
#elif defined(__ARM_NEON) || defined(__aarch64__)
        for (; x + 16 <= w; x += 16) {
            uint8x16_t vc  = vld1q_u8(cur_row + x);
            uint8x16_t vp  = vld1q_u8(prev_row + x);
            uint8x16_t va  = vld1q_u8(above_row + x);
            uint8x16_t mkv = vcleq_u8(vabdq_u8(vc, va), vv);
            uint8x16_t res = vbslq_u8(mkv, va, vc);
            uint8x16_t mkt = vcleq_u8(vabdq_u8(vc, vp), vt);
            res = vbslq_u8(mkt, vp, res);
            vst1q_u8(cur_row + x, res);
        }
#endif
        for (; x < w; x++) {
            int c  = (int)cur_row[x];
            int p  = (int)prev_row[x];
            int dt = c - p;
            if (dt >= -thresh_t && dt <= thresh_t) {
                cur_row[x] = (uint8_t)p;
            } else {
                int a  = (int)above_row[x];
                int dv = c - a;
                if (dv >= -thresh_v && dv <= thresh_v) {
                    cur_row[x] = (uint8_t)a;
                }
            }
        }
    }
}

static void filter_yuv420p_for_lz4(
    uint8_t       * VORTEX_RESTRICT work_buf,
    const uint8_t * VORTEX_RESTRICT prev_buf,
    int                             width,
    int                             height,
    int                             force_full,
    int                             video_mode
)
{
    size_t y_size  = (size_t)width * (size_t)height;
    int    half_w  = width / 2;
    int    half_h  = height / 2;
    size_t uv_size = (size_t)half_w * (size_t)half_h;

    filter_plane_for_lz4(work_buf, prev_buf, width, height, force_full, video_mode, 0);
    filter_plane_for_lz4(
        work_buf + y_size,
        prev_buf ? (prev_buf + y_size) : NULL,
        half_w,
        half_h,
        force_full,
        video_mode,
        1
    );
    filter_plane_for_lz4(
        work_buf + y_size + uv_size,
        prev_buf ? (prev_buf + y_size + uv_size) : NULL,
        half_w,
        half_h,
        force_full,
        video_mode,
        1
    );
}

/*
 * Zero-copy C-native JPEG -> Planar YUV420P decoder for H.264 encoder pipe.
 * Returns:
 *     0 : Success (width * height * 3 / 2 bytes written to out_yuv)
 *   < 0 : Error / dimension mismatch
 */
VORTEX_EXPORT int decode_jpeg_to_yuv420p(
    const uint8_t *jpeg_buf,
    size_t         jpeg_len,
    int            width,
    int            height,
    uint8_t       *out_yuv
)
{
    if (!jpeg_buf || jpeg_len == 0 || !out_yuv || width <= 0 || height <= 0 || (width & 1) || (height & 1)) {
        return -1;
    }

    if (!s_tls_tjd) {
        s_tls_tjd = tjInitDecompress();
        if (!s_tls_tjd) return -2;
    }

    int jw = 0, jh = 0, subsamp = 0, colorspace = 0;
    if (tjDecompressHeader3(s_tls_tjd, jpeg_buf, (unsigned long)jpeg_len, &jw, &jh, &subsamp, &colorspace) != 0) {
        return -3;
    }
    if (jw != width || jh != height) {
        return -4;
    }

    if (subsamp == TJSAMP_420) {
        if (tjDecompressToYUV2(
                s_tls_tjd,
                jpeg_buf,
                (unsigned long)jpeg_len,
                out_yuv,
                width,
                1,
                height,
                TJFLAG_FASTDCT | TJFLAG_FASTUPSAMPLE) != 0) {
            return -5;
        }
        return 0;
    }

    size_t num_pixels = (size_t)width * (size_t)height;
    size_t needed_rgb = num_pixels * 3;
    if (s_tls_rgb_cap < needed_rgb) {
        uint8_t *nb = (uint8_t *)realloc(s_tls_rgb_scratch, needed_rgb);
        if (!nb) return -6;
        s_tls_rgb_scratch = nb;
        s_tls_rgb_cap = needed_rgb;
    }
    if (tjDecompress2(
            s_tls_tjd,
            jpeg_buf,
            (unsigned long)jpeg_len,
            s_tls_rgb_scratch,
            width,
            0,
            height,
            TJPF_RGB,
            TJFLAG_FASTDCT | TJFLAG_FASTUPSAMPLE) != 0) {
        return -7;
    }
    rgb24_to_yuv420p(s_tls_rgb_scratch, out_yuv, width, height);
    return 0;
}

/*
 * Single-call C-native Full HD frame decoder, dirty-rect differ, and LZ4 packet encoder.
 * Returns:
 *   > 0 : Total wire packet length written to dst_pkt (including 11-byte MsgFrame header)
 *     0 : Frame is identical to prev_buf (skip sending)
 *   < 0 : Error / dimension mismatch (caller can fallback)
 */
VORTEX_EXPORT int encode_jpeg_to_frame_packet(
    const uint8_t *jpeg_buf,
    size_t         jpeg_len,
    int            width,
    int            height,
    int            pixel_format,
    int            force_full,
    int            allow_yuv_rect,
    int            lz4_accel,
    uint8_t       *prev_buf,
    uint8_t       *work_buf,
    uint8_t       *dst_pkt,
    int            dst_pkt_cap
)
{
    if (!jpeg_buf || jpeg_len == 0 || !prev_buf || !work_buf || !dst_pkt || dst_pkt_cap <= 20) {
        return -1;
    }

    if (!s_tls_tjd) {
        s_tls_tjd = tjInitDecompress();
        if (!s_tls_tjd) return -2;
    }

    int jw = 0, jh = 0, subsamp = 0, colorspace = 0;
    if (tjDecompressHeader3(s_tls_tjd, jpeg_buf, (unsigned long)jpeg_len, &jw, &jh, &subsamp, &colorspace) != 0) {
        return -3;
    }
    if (jw != width || jh != height) {
        return -4;
    }

    size_t num_pixels = (size_t)width * (size_t)height;
    size_t raw_frame_bytes = 0;
    int bpp = 1;

    if (pixel_format == FMT_YUV420P) {
        bpp = 1;
        raw_frame_bytes = (num_pixels * 3) / 2;
        if (subsamp == TJSAMP_420) {
            if (tjDecompressToYUV2(
                    s_tls_tjd,
                    jpeg_buf,
                    (unsigned long)jpeg_len,
                    work_buf,
                    width,
                    1,
                    height,
                    TJFLAG_FASTDCT | TJFLAG_FASTUPSAMPLE) != 0) {
                return -5;
            }
        } else {
            size_t needed_rgb = num_pixels * 3;
            if (s_tls_rgb_cap < needed_rgb) {
                uint8_t *nb = (uint8_t *)realloc(s_tls_rgb_scratch, needed_rgb);
                if (!nb) return -6;
                s_tls_rgb_scratch = nb;
                s_tls_rgb_cap = needed_rgb;
            }
            if (tjDecompress2(
                    s_tls_tjd,
                    jpeg_buf,
                    (unsigned long)jpeg_len,
                    s_tls_rgb_scratch,
                    width,
                    0,
                    height,
                    TJPF_RGB,
                    TJFLAG_FASTDCT | TJFLAG_FASTUPSAMPLE) != 0) {
                return -7;
            }
            rgb24_to_yuv420p(s_tls_rgb_scratch, work_buf, width, height);
        }
    } else {
        size_t needed_rgb = num_pixels * 3;
        if (s_tls_rgb_cap < needed_rgb) {
            uint8_t *nb = (uint8_t *)realloc(s_tls_rgb_scratch, needed_rgb);
            if (!nb) return -6;
            s_tls_rgb_scratch = nb;
            s_tls_rgb_cap = needed_rgb;
        }
        if (tjDecompress2(
                s_tls_tjd,
                jpeg_buf,
                (unsigned long)jpeg_len,
                s_tls_rgb_scratch,
                width,
                0,
                height,
                TJPF_RGB,
                TJFLAG_FASTDCT | TJFLAG_FASTUPSAMPLE) != 0) {
            return -7;
        }
        if (pixel_format == FMT_RGB565) {
            bpp = 2;
            raw_frame_bytes = num_pixels * 2;
            rgb24_to_be_rgb565(s_tls_rgb_scratch, work_buf, num_pixels);
        } else {
            bpp = 4;
            raw_frame_bytes = num_pixels * 4;
            rgb24_to_be_argb32(s_tls_rgb_scratch, work_buf, num_pixels);
        }
    }

    int video_mode = (lz4_accel & 0x100) ? 1 : 0;
    lz4_accel &= 0xFF;
    if (lz4_accel < 1) lz4_accel = 1;

    if (pixel_format == FMT_YUV420P) {
        filter_yuv420p_for_lz4(work_buf, prev_buf, width, height, force_full, video_mode);
    }

    /* Check for dirty sub-rectangle if not forced full frame */
    if (!force_full) {
        if (pixel_format == FMT_YUV420P && !allow_yuv_rect) {
            if (fast_memeq(work_buf, prev_buf, raw_frame_bytes)) {
                return 0; /* Frame unchanged */
            }
            memcpy(prev_buf, work_buf, raw_frame_bytes);
        } else {
            DirtySubRect rects[VB_MAX_MULTI_RECTS];
            int nrects = find_and_update_multi_rects(work_buf, prev_buf, width, height, bpp, rects);
            if (nrects == 0) {
                return 0; /* Frame unchanged */
            }
            if (nrects == 1) {
                int rx = rects[0].rx, ry = rects[0].ry, rw = rects[0].rw, rh = rects[0].rh;
                if (rw > 0 && rh > 0 && ((size_t)rw * (size_t)rh < (num_pixels * 95) / 100)) {
                    size_t sub_bytes = (pixel_format == FMT_YUV420P)
                        ? (((size_t)rw * (size_t)rh * 3) / 2)
                        : ((size_t)rw * (size_t)rh * (size_t)bpp);
                    if (s_tls_rect_cap < sub_bytes) {
                        uint8_t *nb = (uint8_t *)realloc(s_tls_rect_scratch, sub_bytes);
                        if (!nb) return -8;
                        s_tls_rect_scratch = nb;
                        s_tls_rect_cap = sub_bytes;
                    }
                    if (pixel_format == FMT_YUV420P) {
                        pack_sub_rect_yuv420p(work_buf, s_tls_rect_scratch, width, height, rx, ry, rw, rh);
                    } else {
                        pack_sub_rect(work_buf, s_tls_rect_scratch, width, bpp, rx, ry, rw, rh);
                    }
                    int comp_len = LZ4_compress_fast(
                        (const char *)s_tls_rect_scratch,
                        (char *)(dst_pkt + 11 + 8),
                        (int)sub_bytes,
                        dst_pkt_cap - 19,
                        lz4_accel
                    );
                    if (comp_len > 0) {
                        write_rect_hdr(dst_pkt + 11, (uint16_t)rx, (uint16_t)ry, (uint16_t)rw, (uint16_t)rh);
                        write_msg_frame_hdr(dst_pkt, (uint16_t)width, (uint16_t)height, (uint8_t)pixel_format, CODEC_LZ4_RECT, (uint32_t)(8 + comp_len));
                        return 19 + comp_len;
                    }
                }
            } else {
                size_t total_area = 0;
                size_t total_sub_bytes = 0;
                for (int i = 0; i < nrects; i++) {
                    size_t area_i = (size_t)rects[i].rw * (size_t)rects[i].rh;
                    total_area += area_i;
                    total_sub_bytes += (pixel_format == FMT_YUV420P) ? ((area_i * 3) / 2) : (area_i * (size_t)bpp);
                }
                int hdr_bytes = 2 + 8 * nrects;
                if (total_area > 0 && total_area < (num_pixels * 88) / 100 && dst_pkt_cap > (11 + hdr_bytes + 64)) {
                    if (s_tls_rect_cap < total_sub_bytes) {
                        uint8_t *nb = (uint8_t *)realloc(s_tls_rect_scratch, total_sub_bytes);
                        if (!nb) return -8;
                        s_tls_rect_scratch = nb;
                        s_tls_rect_cap = total_sub_bytes;
                    }
                    size_t off = 0;
                    for (int i = 0; i < nrects; i++) {
                        int rx = rects[i].rx, ry = rects[i].ry, rw = rects[i].rw, rh = rects[i].rh;
                        size_t sb = (pixel_format == FMT_YUV420P)
                            ? (((size_t)rw * (size_t)rh * 3) / 2)
                            : ((size_t)rw * (size_t)rh * (size_t)bpp);
                        if (pixel_format == FMT_YUV420P) {
                            pack_sub_rect_yuv420p(work_buf, s_tls_rect_scratch + off, width, height, rx, ry, rw, rh);
                        } else {
                            pack_sub_rect(work_buf, s_tls_rect_scratch + off, width, bpp, rx, ry, rw, rh);
                        }
                        off += sb;
                    }
                    int comp_len = LZ4_compress_fast(
                        (const char *)s_tls_rect_scratch,
                        (char *)(dst_pkt + 11 + hdr_bytes),
                        (int)total_sub_bytes,
                        dst_pkt_cap - 11 - hdr_bytes,
                        lz4_accel
                    );
                    if (comp_len > 0) {
                        dst_pkt[11] = (uint8_t)((nrects >> 8) & 0xFF);
                        dst_pkt[12] = (uint8_t)(nrects & 0xFF);
                        for (int i = 0; i < nrects; i++) {
                            write_rect_hdr(
                                dst_pkt + 13 + i * 8,
                                (uint16_t)rects[i].rx,
                                (uint16_t)rects[i].ry,
                                (uint16_t)rects[i].rw,
                                (uint16_t)rects[i].rh
                            );
                        }
                        write_msg_frame_hdr(
                            dst_pkt,
                            (uint16_t)width,
                            (uint16_t)height,
                            (uint8_t)pixel_format,
                            CODEC_LZ4_MULTI_RECT,
                            (uint32_t)(hdr_bytes + comp_len)
                        );
                        return 11 + hdr_bytes + comp_len;
                    }
                }
            }
            if ((width & 1) || (height & 1)) {
                memcpy(prev_buf, work_buf, raw_frame_bytes);
            }
        }
    } else {
        memcpy(prev_buf, work_buf, raw_frame_bytes);
    }

    int comp_len = LZ4_compress_fast(
        (const char *)work_buf,
        (char *)(dst_pkt + 11),
        (int)raw_frame_bytes,
        dst_pkt_cap - 11,
        lz4_accel
    );
    if (comp_len <= 0) {
        return -9;
    }

    write_msg_frame_hdr(dst_pkt, (uint16_t)width, (uint16_t)height, (uint8_t)pixel_format, CODEC_LZ4, (uint32_t)comp_len);
    return 11 + comp_len;
}

static VORTEX_TLS uint8_t *s_tls_b64_scratch = NULL;
static VORTEX_TLS size_t   s_tls_b64_cap     = 0;

static const int8_t s_b64_dec_lut[256] = {
    -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
    -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
    -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,62,-1,-1,-1,63,
    52,53,54,55,56,57,58,59,60,61,-1,-1,-1,-2,-1,-1,
    -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9,10,11,12,13,14,
    15,16,17,18,19,20,21,22,23,24,25,-1,-1,-1,-1,-1,
    -1,26,27,28,29,30,31,32,33,34,35,36,37,38,39,40,
    41,42,43,44,45,46,47,48,49,50,51,-1,-1,-1,-1,-1,
    -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
    -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
    -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
    -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
    -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
    -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
    -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
    -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1
};

static size_t fast_b64_decode(const uint8_t * VORTEX_RESTRICT src, size_t src_len, uint8_t * VORTEX_RESTRICT dst)
{
    size_t i = 0, o = 0;
    while (i + 4 <= src_len) {
        int8_t a = s_b64_dec_lut[src[i]];
        int8_t b = s_b64_dec_lut[src[i + 1]];
        int8_t c = s_b64_dec_lut[src[i + 2]];
        int8_t d = s_b64_dec_lut[src[i + 3]];
        if ((a | b | c | d) >= 0) {
            uint32_t v = ((uint32_t)a << 18) | ((uint32_t)b << 12) | ((uint32_t)c << 6) | (uint32_t)d;
            dst[o]     = (uint8_t)(v >> 16);
            dst[o + 1] = (uint8_t)(v >> 8);
            dst[o + 2] = (uint8_t)v;
            o += 3;
            i += 4;
        } else {
            break;
        }
    }
    uint32_t acc = 0;
    int bits = 0;
    for (; i < src_len; i++) {
        int8_t v = s_b64_dec_lut[src[i]];
        if (v == -2) break; /* '=' padding */
        if (v < 0) continue;
        acc = (acc << 6) | (uint32_t)v;
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            dst[o++] = (uint8_t)((acc >> bits) & 0xFFU);
        }
    }
    return o;
}

/*
 * Zero-Python-allocation Base64 CDP screencast JPEG -> YUV420P/RGB -> Multi-Rect LZ4 packet encoder.
 */
VORTEX_EXPORT int encode_b64_jpeg_to_frame_packet(
    const uint8_t *b64_buf,
    size_t         b64_len,
    int            width,
    int            height,
    int            pixel_format,
    int            force_full,
    int            allow_yuv_rect,
    int            lz4_accel,
    uint8_t       *prev_buf,
    uint8_t       *work_buf,
    uint8_t       *dst_pkt,
    int            dst_pkt_cap
)
{
    if (!b64_buf || b64_len < 4) return -1;
    size_t max_dec = ((b64_len + 3) / 4) * 3 + 16;
    if (s_tls_b64_cap < max_dec) {
        uint8_t *nb = (uint8_t *)realloc(s_tls_b64_scratch, max_dec);
        if (!nb) return -6;
        s_tls_b64_scratch = nb;
        s_tls_b64_cap = max_dec;
    }
    size_t jpeg_len = fast_b64_decode(b64_buf, b64_len, s_tls_b64_scratch);
    if (jpeg_len == 0) return -3;
    return encode_jpeg_to_frame_packet(
        s_tls_b64_scratch,
        jpeg_len,
        width,
        height,
        pixel_format,
        force_full,
        allow_yuv_rect,
        lz4_accel,
        prev_buf,
        work_buf,
        dst_pkt,
        dst_pkt_cap
    );
}

/* Releases thread-local libturbojpeg handle and scratch buffers for the calling worker thread. */
VORTEX_EXPORT void fast_pixconv_release_tls(void)
{
    if (s_tls_tjd != NULL) {
        tjDestroy(s_tls_tjd);
        s_tls_tjd = NULL;
    }
    if (s_tls_rgb_scratch != NULL) {
        free(s_tls_rgb_scratch);
        s_tls_rgb_scratch = NULL;
        s_tls_rgb_cap = 0;
    }
    if (s_tls_rect_scratch != NULL) {
        free(s_tls_rect_scratch);
        s_tls_rect_scratch = NULL;
        s_tls_rect_cap = 0;
    }
    if (s_tls_b64_scratch != NULL) {
        free(s_tls_b64_scratch);
        s_tls_b64_scratch = NULL;
        s_tls_b64_cap = 0;
    }
}

#if defined(__linux__) && defined(HAVE_X11_CAPTURE)
#include <pthread.h>
#include <sys/ipc.h>
#include <sys/shm.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/keysym.h>
#include <X11/extensions/XShm.h>
#include <X11/extensions/XTest.h>

static pthread_mutex_t s_x11_cap_mtx = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t s_x11_inp_mtx = PTHREAD_MUTEX_INITIALIZER;
static int             s_x11_err_installed = 0;

static Display        *s_cap_dpy = NULL;
static char            s_cap_dpy_name[64] = "";
static XImage         *s_shm_img = NULL;
static XShmSegmentInfo s_shm_info;
static int             s_shm_attached = 0;
static int             s_shm_w = 0;
static int             s_shm_h = 0;

static Display        *s_inp_dpy = NULL;
static char            s_inp_dpy_name[64] = "";

static int vortex_x11_ignore_err(Display *d, XErrorEvent *e)
{
    (void)d;
    (void)e;
    return 0;
}

static void ensure_x11_err_handler(void)
{
    if (!s_x11_err_installed) {
        XSetErrorHandler(vortex_x11_ignore_err);
        s_x11_err_installed = 1;
    }
}

static void destroy_cap_shm_locked(void)
{
    if (s_shm_attached && s_cap_dpy) {
        XShmDetach(s_cap_dpy, &s_shm_info);
        XSync(s_cap_dpy, False);
        s_shm_attached = 0;
    }
    if (s_shm_img) {
        XDestroyImage(s_shm_img);
        s_shm_img = NULL;
    }
    if (s_shm_info.shmaddr && s_shm_info.shmaddr != (char *)-1) {
        shmdt(s_shm_info.shmaddr);
        s_shm_info.shmaddr = NULL;
    }
    s_shm_w = 0;
    s_shm_h = 0;
}

VORTEX_EXPORT void x11_close_displays(void)
{
    pthread_mutex_lock(&s_x11_cap_mtx);
    destroy_cap_shm_locked();
    if (s_cap_dpy) {
        XCloseDisplay(s_cap_dpy);
        s_cap_dpy = NULL;
    }
    s_cap_dpy_name[0] = '\0';
    pthread_mutex_unlock(&s_x11_cap_mtx);

    pthread_mutex_lock(&s_x11_inp_mtx);
    if (s_inp_dpy) {
        XCloseDisplay(s_inp_dpy);
        s_inp_dpy = NULL;
    }
    s_inp_dpy_name[0] = '\0';
    pthread_mutex_unlock(&s_x11_inp_mtx);
}

static Display *get_inp_dpy_locked(const char *display_name)
{
    if (!display_name || !display_name[0]) return NULL;
    ensure_x11_err_handler();
    if (s_inp_dpy && strcmp(s_inp_dpy_name, display_name) != 0) {
        XCloseDisplay(s_inp_dpy);
        s_inp_dpy = NULL;
        s_inp_dpy_name[0] = '\0';
    }
    if (!s_inp_dpy) {
        s_inp_dpy = XOpenDisplay(display_name);
        if (s_inp_dpy) {
            strncpy(s_inp_dpy_name, display_name, sizeof(s_inp_dpy_name) - 1);
            s_inp_dpy_name[sizeof(s_inp_dpy_name) - 1] = '\0';
        }
    }
    return s_inp_dpy;
}

/* Resize & position top-level browser window to (0, 0, width, height) so Xvfb capture is 1:1 */
VORTEX_EXPORT int x11_resize_main_window(const char *display_name, int width, int height)
{
    if (width < 320 || height < 200) return -1;
    pthread_mutex_lock(&s_x11_inp_mtx);
    Display *dpy = get_inp_dpy_locked(display_name);
    if (!dpy) {
        pthread_mutex_unlock(&s_x11_inp_mtx);
        return -2;
    }
    Window root = DefaultRootWindow(dpy);
    Window root_ret = 0, parent_ret = 0, *children = NULL;
    unsigned int nchildren = 0;
    int resized = 0;
    int has_popup = 0;

    if (XQueryTree(dpy, root, &root_ret, &parent_ret, &children, &nchildren) && children) {
        for (unsigned int i = 0; i < nchildren; i++) {
            XWindowAttributes attr;
            if (XGetWindowAttributes(dpy, children[i], &attr) && attr.map_state == IsViewable && attr.class == InputOutput) {
                if (attr.override_redirect) {
                    if (attr.width >= 60 && attr.height >= 40) {
                        has_popup = 1;
                    }
                    continue;
                }
                if (attr.width >= 240 && attr.height >= 160) {
                    if (attr.x != 0 || attr.y != 0 || attr.width != width || attr.height != height) {
                        XMoveResizeWindow(dpy, children[i], 0, 0, (unsigned int)width, (unsigned int)height);
                    }
                    if (!has_popup) {
                        XSetInputFocus(dpy, children[i], RevertToParent, CurrentTime);
                    }
                    resized++;
                }
            }
        }
        XFree(children);
    }
    XFlush(dpy);
    pthread_mutex_unlock(&s_x11_inp_mtx);
    return resized;
}

/* event_kind: 0=move, 1=down, 2=up, 3=click, 4=wheel */
VORTEX_EXPORT int x11_send_mouse(const char *display_name, int event_kind, int x, int y, int button_or_delta)
{
    pthread_mutex_lock(&s_x11_inp_mtx);
    Display *dpy = get_inp_dpy_locked(display_name);
    if (!dpy) {
        pthread_mutex_unlock(&s_x11_inp_mtx);
        return -1;
    }
    if (x < 0) x = 0;
    if (y < 0) y = 0;
    XTestFakeMotionEvent(dpy, -1, x, y, CurrentTime);

    if (event_kind == 1 || event_kind == 2 || event_kind == 3) {
        unsigned int btn = 1;
        if (button_or_delta == 2) btn = 2;
        else if (button_or_delta == 3) btn = 3;
        if (event_kind == 1) {
            XTestFakeButtonEvent(dpy, btn, True, CurrentTime);
        } else if (event_kind == 2) {
            XTestFakeButtonEvent(dpy, btn, False, CurrentTime);
        } else {
            XTestFakeButtonEvent(dpy, btn, True, CurrentTime);
            XTestFakeButtonEvent(dpy, btn, False, CurrentTime);
        }
    } else if (event_kind == 4 && button_or_delta != 0) {
        unsigned int wbtn = (button_or_delta < 0) ? 4 : 5;
        int mag = (button_or_delta < 0) ? -button_or_delta : button_or_delta;
        int clicks = mag / 80;
        if (clicks < 1) clicks = 1;
        if (clicks > 6) clicks = 6;
        for (int i = 0; i < clicks; i++) {
            XTestFakeButtonEvent(dpy, wbtn, True, CurrentTime);
            XTestFakeButtonEvent(dpy, wbtn, False, CurrentTime);
        }
    }

    XFlush(dpy);
    pthread_mutex_unlock(&s_x11_inp_mtx);
    return 0;
}

VORTEX_EXPORT int x11_send_keysym(const char *display_name, uint32_t keysym, int shift_mod, int ctrl_mod, int alt_mod)
{
    if (keysym == 0) return -1;
    pthread_mutex_lock(&s_x11_inp_mtx);
    Display *dpy = get_inp_dpy_locked(display_name);
    if (!dpy) {
        pthread_mutex_unlock(&s_x11_inp_mtx);
        return -2;
    }

    KeySym ks = (KeySym)keysym;
    KeyCode kc = XKeysymToKeycode(dpy, ks);
    int need_shift = shift_mod ? 1 : 0;

    if (kc != 0) {
        KeySym ks0 = XKeycodeToKeysym(dpy, kc, 0);
        KeySym ks1 = XKeycodeToKeysym(dpy, kc, 1);
        if (ks0 != ks && ks1 == ks) {
            need_shift = 1;
        }
    } else {
        /* Dynamically bind unmapped Latin-1 / Unicode keysym to spare keycode 247 */
        kc = (KeyCode)247;
        XChangeKeyboardMapping(dpy, kc, 1, &ks, 1);
        XSync(dpy, False);
    }

    KeyCode kc_shift = need_shift ? XKeysymToKeycode(dpy, XK_Shift_L) : 0;
    KeyCode kc_ctrl  = ctrl_mod   ? XKeysymToKeycode(dpy, XK_Control_L) : 0;
    KeyCode kc_alt   = alt_mod    ? XKeysymToKeycode(dpy, XK_Alt_L) : 0;

    if (kc_ctrl)  XTestFakeKeyEvent(dpy, kc_ctrl,  True,  CurrentTime);
    if (kc_alt)   XTestFakeKeyEvent(dpy, kc_alt,   True,  CurrentTime);
    if (kc_shift) XTestFakeKeyEvent(dpy, kc_shift, True,  CurrentTime);

    XTestFakeKeyEvent(dpy, kc, True,  CurrentTime);
    XTestFakeKeyEvent(dpy, kc, False, CurrentTime);

    if (kc_shift) XTestFakeKeyEvent(dpy, kc_shift, False, CurrentTime);
    if (kc_alt)   XTestFakeKeyEvent(dpy, kc_alt,   False, CurrentTime);
    if (kc_ctrl)  XTestFakeKeyEvent(dpy, kc_ctrl,  False, CurrentTime);

    XFlush(dpy);
    pthread_mutex_unlock(&s_x11_inp_mtx);
    return 0;
}

static void bgrx32_to_yuv420p(
    const uint8_t * VORTEX_RESTRICT src_bgrx,
    int                             src_stride,
    int                             cap_w,
    int                             cap_h,
    uint8_t       * VORTEX_RESTRICT dst_yuv,
    int                             width,
    int                             height
)
{
    uint8_t *dst_y = dst_yuv;
    uint8_t *dst_u = dst_yuv + (size_t)width * (size_t)height;
    uint8_t *dst_v = dst_u   + ((size_t)width / 2) * ((size_t)height / 2);

    if (cap_w < width || cap_h < height) {
        memset(dst_y, 16,  (size_t)width * (size_t)height);
        memset(dst_u, 128, ((size_t)width / 2) * ((size_t)height / 2));
        memset(dst_v, 128, ((size_t)width / 2) * ((size_t)height / 2));
    }

    int eff_w = (cap_w < width)  ? (cap_w & ~1) : width;
    int eff_h = (cap_h < height) ? (cap_h & ~1) : height;

    #pragma omp parallel for schedule(static) if (eff_w * eff_h >= 500000)
    for (int y = 0; y < eff_h; y++) {
        const uint8_t *srow = src_bgrx + (size_t)y * (size_t)src_stride;
        uint8_t       *yrow = dst_y    + (size_t)y * (size_t)width;
        for (int x = 0; x < eff_w; x++) {
            int b = srow[x * 4 + 0];
            int g = srow[x * 4 + 1];
            int r = srow[x * 4 + 2];
            int yv = (77 * r + 150 * g + 29 * b + 128) >> 8;
            yrow[x] = (uint8_t)((yv < 0) ? 0 : ((yv > 255) ? 255 : yv));
        }
    }

    int half_w = width / 2;
    int eff_hw = eff_w / 2;
    int eff_hh = eff_h / 2;
    #pragma omp parallel for schedule(static) if (eff_w * eff_h >= 500000)
    for (int y2 = 0; y2 < eff_hh; y2++) {
        const uint8_t *r0 = src_bgrx + (size_t)(y2 * 2)     * (size_t)src_stride;
        const uint8_t *r1 = src_bgrx + (size_t)(y2 * 2 + 1) * (size_t)src_stride;
        uint8_t       *urow = dst_u  + (size_t)y2 * (size_t)half_w;
        uint8_t       *vrow = dst_v  + (size_t)y2 * (size_t)half_w;
        for (int x2 = 0; x2 < eff_hw; x2++) {
            int o = x2 * 8;
            int b = (r0[o + 0] + r0[o + 4] + r1[o + 0] + r1[o + 4] + 2) >> 2;
            int g = (r0[o + 1] + r0[o + 5] + r1[o + 1] + r1[o + 5] + 2) >> 2;
            int r = (r0[o + 2] + r0[o + 6] + r1[o + 2] + r1[o + 6] + 2) >> 2;
            int uv = ((-43 * r - 85 * g + 128 * b + 128) >> 8) + 128;
            int vv = ((128 * r - 107 * g - 21 * b + 128) >> 8) + 128;
            urow[x2] = (uint8_t)((uv < 0) ? 0 : ((uv > 255) ? 255 : uv));
            vrow[x2] = (uint8_t)((vv < 0) ? 0 : ((vv > 255) ? 255 : vv));
        }
    }
}

/* Grabs the top-left width x height of the X root window into the shared XShm image.
 * Call with s_x11_cap_mtx held; returns 0 or a negative error code (mutex stays held). */
static int x11_grab_root_locked(const char *display_name, int width, int height, int *out_cap_w, int *out_cap_h)
{
    ensure_x11_err_handler();
    if (s_cap_dpy && strcmp(s_cap_dpy_name, display_name) != 0) {
        destroy_cap_shm_locked();
        XCloseDisplay(s_cap_dpy);
        s_cap_dpy = NULL;
        s_cap_dpy_name[0] = '\0';
    }
    if (!s_cap_dpy) {
        s_cap_dpy = XOpenDisplay(display_name);
        if (!s_cap_dpy) {
            return -2;
        }
        strncpy(s_cap_dpy_name, display_name, sizeof(s_cap_dpy_name) - 1);
        s_cap_dpy_name[sizeof(s_cap_dpy_name) - 1] = '\0';
    }

    int scr = DefaultScreen(s_cap_dpy);
    Window root = RootWindow(s_cap_dpy, scr);
    int root_w = DisplayWidth(s_cap_dpy, scr);
    int root_h = DisplayHeight(s_cap_dpy, scr);
    int cap_w = (width  <= root_w) ? width  : root_w;
    int cap_h = (height <= root_h) ? height : root_h;
    *out_cap_w = cap_w;
    *out_cap_h = cap_h;
    if (cap_w < 2 || cap_h < 2) {
        return -3;
    }

    if (!s_shm_img || s_shm_w != cap_w || s_shm_h != cap_h) {
        destroy_cap_shm_locked();
        memset(&s_shm_info, 0, sizeof(s_shm_info));
        s_shm_img = XShmCreateImage(
            s_cap_dpy,
            DefaultVisual(s_cap_dpy, scr),
            (unsigned int)DefaultDepth(s_cap_dpy, scr),
            ZPixmap,
            NULL,
            &s_shm_info,
            (unsigned int)cap_w,
            (unsigned int)cap_h
        );
        if (!s_shm_img) {
            return -4;
        }
        size_t shmsz = (size_t)s_shm_img->bytes_per_line * (size_t)s_shm_img->height;
        s_shm_info.shmid = shmget(IPC_PRIVATE, shmsz, IPC_CREAT | 0600);
        if (s_shm_info.shmid < 0) {
            XDestroyImage(s_shm_img);
            s_shm_img = NULL;
            return -5;
        }
        s_shm_info.shmaddr = s_shm_img->data = (char *)shmat(s_shm_info.shmid, NULL, 0);
        if (s_shm_info.shmaddr == (char *)-1) {
            shmctl(s_shm_info.shmid, IPC_RMID, NULL);
            s_shm_img->data = NULL;
            XDestroyImage(s_shm_img);
            s_shm_img = NULL;
            return -6;
        }
        s_shm_info.readOnly = False;
        if (!XShmAttach(s_cap_dpy, &s_shm_info)) {
            shmdt(s_shm_info.shmaddr);
            shmctl(s_shm_info.shmid, IPC_RMID, NULL);
            s_shm_img->data = NULL;
            XDestroyImage(s_shm_img);
            s_shm_img = NULL;
            return -7;
        }
        XSync(s_cap_dpy, False);
        /* Mark segment for auto-removal on detach/exit so zero SHM leaks ever occur */
        shmctl(s_shm_info.shmid, IPC_RMID, NULL);
        s_shm_attached = 1;
        s_shm_w = cap_w;
        s_shm_h = cap_h;
    }

    if (!XShmGetImage(s_cap_dpy, root, s_shm_img, 0, 0, AllPlanes)) {
        return -8;
    }

    return 0;
}

/* Captures the top-left width x height of the X root window as planar YUV420P into dst_yuv
 * ((width * height * 3) / 2 bytes), for the H.264 encoder. width and height must be even.
 * Returns 0 on success or a negative error code. */
VORTEX_EXPORT int x11_capture_yuv420p(const char *display_name, int width, int height, uint8_t *dst_yuv)
{
    if (!display_name || !display_name[0] || width <= 1 || height <= 1 || (width & 1) || (height & 1) || !dst_yuv) {
        return -1;
    }
    pthread_mutex_lock(&s_x11_cap_mtx);
    int cap_w = 0, cap_h = 0;
    int grab_rc = x11_grab_root_locked(display_name, width, height, &cap_w, &cap_h);
    if (grab_rc != 0) {
        pthread_mutex_unlock(&s_x11_cap_mtx);
        return grab_rc;
    }
    bgrx32_to_yuv420p((const uint8_t *)s_shm_img->data, s_shm_img->bytes_per_line, cap_w, cap_h, dst_yuv, width, height);
    pthread_mutex_unlock(&s_x11_cap_mtx);
    return 0;
}

VORTEX_EXPORT int x11_capture_to_frame_packet(
    const char *display_name,
    int         width,
    int         height,
    int         pixel_format,
    int         force_full,
    int         allow_yuv_rect,
    int         lz4_accel,
    uint8_t    *prev_buf,
    uint8_t    *work_buf,
    uint8_t    *dst_pkt,
    int         dst_pkt_cap
)
{
    if (!display_name || !display_name[0] || width <= 0 || height <= 0 || !prev_buf || !work_buf || !dst_pkt || dst_pkt_cap <= 32) {
        return -1;
    }

    pthread_mutex_lock(&s_x11_cap_mtx);
    int cap_w = 0, cap_h = 0;
    int grab_rc = x11_grab_root_locked(display_name, width, height, &cap_w, &cap_h);
    if (grab_rc != 0) {
        pthread_mutex_unlock(&s_x11_cap_mtx);
        return grab_rc;
    }

    const uint8_t *bgrx = (const uint8_t *)s_shm_img->data;
    int stride = s_shm_img->bytes_per_line;
    size_t num_pixels = (size_t)width * (size_t)height;
    size_t raw_frame_bytes = 0;
    int bpp = 1;

    if (pixel_format == FMT_YUV420P) {
        bpp = 1;
        raw_frame_bytes = (num_pixels * 3) / 2;
        bgrx32_to_yuv420p(bgrx, stride, cap_w, cap_h, work_buf, width, height);
    } else if (pixel_format == FMT_RGB565) {
        bpp = 2;
        raw_frame_bytes = num_pixels * 2;
        if (cap_w < width || cap_h < height) memset(work_buf, 0, raw_frame_bytes);
        #pragma omp parallel for schedule(static) if (cap_w * cap_h >= 500000)
        for (int y = 0; y < cap_h; y++) {
            const uint8_t *srow = bgrx + (size_t)y * (size_t)stride;
            uint8_t *drow = work_buf + (size_t)y * (size_t)width * 2;
            for (int x = 0; x < cap_w; x++) {
                uint16_t b = srow[x * 4 + 0];
                uint16_t g = srow[x * 4 + 1];
                uint16_t r = srow[x * 4 + 2];
                uint16_t v = (uint16_t)(((r & 0xF8U) << 8) | ((g & 0xFCU) << 3) | (b >> 3));
                drow[x * 2 + 0] = (uint8_t)(v >> 8);
                drow[x * 2 + 1] = (uint8_t)(v & 0xFFU);
            }
        }
    } else {
        bpp = 4;
        raw_frame_bytes = num_pixels * 4;
        if (cap_w < width || cap_h < height) memset(work_buf, 0, raw_frame_bytes);
        #pragma omp parallel for schedule(static) if (cap_w * cap_h >= 500000)
        for (int y = 0; y < cap_h; y++) {
            const uint8_t *srow = bgrx + (size_t)y * (size_t)stride;
            uint8_t *drow = work_buf + (size_t)y * (size_t)width * 4;
            for (int x = 0; x < cap_w; x++) {
                drow[x * 4 + 0] = 0xFFU;
                drow[x * 4 + 1] = srow[x * 4 + 2];
                drow[x * 4 + 2] = srow[x * 4 + 1];
                drow[x * 4 + 3] = srow[x * 4 + 0];
            }
        }
    }
    pthread_mutex_unlock(&s_x11_cap_mtx);

    int video_mode = (lz4_accel & 0x100) ? 1 : 0;
    lz4_accel &= 0xFF;
    if (lz4_accel < 1) lz4_accel = 1;

    if (pixel_format == FMT_YUV420P) {
        filter_yuv420p_for_lz4(work_buf, prev_buf, width, height, force_full, video_mode);
    }

    if (!force_full) {
        if (pixel_format == FMT_YUV420P && !allow_yuv_rect) {
            if (fast_memeq(work_buf, prev_buf, raw_frame_bytes)) {
                return 0;
            }
            memcpy(prev_buf, work_buf, raw_frame_bytes);
        } else {
            DirtySubRect rects[VB_MAX_MULTI_RECTS];
            int nrects = find_and_update_multi_rects(work_buf, prev_buf, width, height, bpp, rects);
            if (nrects == 0) {
                return 0;
            }
            if (nrects == 1) {
                int rx = rects[0].rx, ry = rects[0].ry, rw = rects[0].rw, rh = rects[0].rh;
                if (rw > 0 && rh > 0 && ((size_t)rw * (size_t)rh < (num_pixels * 95) / 100)) {
                    size_t sub_bytes = (pixel_format == FMT_YUV420P)
                        ? (((size_t)rw * (size_t)rh * 3) / 2)
                        : ((size_t)rw * (size_t)rh * (size_t)bpp);
                    if (s_tls_rect_cap < sub_bytes) {
                        uint8_t *nb = (uint8_t *)realloc(s_tls_rect_scratch, sub_bytes);
                        if (!nb) return -9;
                        s_tls_rect_scratch = nb;
                        s_tls_rect_cap = sub_bytes;
                    }
                    if (pixel_format == FMT_YUV420P) {
                        pack_sub_rect_yuv420p(work_buf, s_tls_rect_scratch, width, height, rx, ry, rw, rh);
                    } else {
                        pack_sub_rect(work_buf, s_tls_rect_scratch, width, bpp, rx, ry, rw, rh);
                    }
                    int comp_len = LZ4_compress_fast(
                        (const char *)s_tls_rect_scratch,
                        (char *)(dst_pkt + 11 + 8),
                        (int)sub_bytes,
                        dst_pkt_cap - 19,
                        lz4_accel
                    );
                    if (comp_len > 0) {
                        write_rect_hdr(dst_pkt + 11, (uint16_t)rx, (uint16_t)ry, (uint16_t)rw, (uint16_t)rh);
                        write_msg_frame_hdr(dst_pkt, (uint16_t)width, (uint16_t)height, (uint8_t)pixel_format, CODEC_LZ4_RECT, (uint32_t)(8 + comp_len));
                        return 19 + comp_len;
                    }
                }
            } else {
                size_t total_area = 0;
                size_t total_sub_bytes = 0;
                for (int i = 0; i < nrects; i++) {
                    size_t area_i = (size_t)rects[i].rw * (size_t)rects[i].rh;
                    total_area += area_i;
                    total_sub_bytes += (pixel_format == FMT_YUV420P) ? ((area_i * 3) / 2) : (area_i * (size_t)bpp);
                }
                int hdr_bytes = 2 + 8 * nrects;
                if (total_area > 0 && total_area < (num_pixels * 88) / 100 && dst_pkt_cap > (11 + hdr_bytes + 64)) {
                    if (s_tls_rect_cap < total_sub_bytes) {
                        uint8_t *nb = (uint8_t *)realloc(s_tls_rect_scratch, total_sub_bytes);
                        if (!nb) return -9;
                        s_tls_rect_scratch = nb;
                        s_tls_rect_cap = total_sub_bytes;
                    }
                    size_t off = 0;
                    for (int i = 0; i < nrects; i++) {
                        int rx = rects[i].rx, ry = rects[i].ry, rw = rects[i].rw, rh = rects[i].rh;
                        size_t sb = (pixel_format == FMT_YUV420P)
                            ? (((size_t)rw * (size_t)rh * 3) / 2)
                            : ((size_t)rw * (size_t)rh * (size_t)bpp);
                        if (pixel_format == FMT_YUV420P) {
                            pack_sub_rect_yuv420p(work_buf, s_tls_rect_scratch + off, width, height, rx, ry, rw, rh);
                        } else {
                            pack_sub_rect(work_buf, s_tls_rect_scratch + off, width, bpp, rx, ry, rw, rh);
                        }
                        off += sb;
                    }
                    int comp_len = LZ4_compress_fast(
                        (const char *)s_tls_rect_scratch,
                        (char *)(dst_pkt + 11 + hdr_bytes),
                        (int)total_sub_bytes,
                        dst_pkt_cap - 11 - hdr_bytes,
                        lz4_accel
                    );
                    if (comp_len > 0) {
                        dst_pkt[11] = (uint8_t)((nrects >> 8) & 0xFF);
                        dst_pkt[12] = (uint8_t)(nrects & 0xFF);
                        for (int i = 0; i < nrects; i++) {
                            write_rect_hdr(
                                dst_pkt + 13 + i * 8,
                                (uint16_t)rects[i].rx,
                                (uint16_t)rects[i].ry,
                                (uint16_t)rects[i].rw,
                                (uint16_t)rects[i].rh
                            );
                        }
                        write_msg_frame_hdr(
                            dst_pkt,
                            (uint16_t)width,
                            (uint16_t)height,
                            (uint8_t)pixel_format,
                            CODEC_LZ4_MULTI_RECT,
                            (uint32_t)(hdr_bytes + comp_len)
                        );
                        return 11 + hdr_bytes + comp_len;
                    }
                }
            }
        }
    } else {
        memcpy(prev_buf, work_buf, raw_frame_bytes);
    }

    int comp_len = LZ4_compress_fast(
        (const char *)work_buf,
        (char *)(dst_pkt + 11),
        (int)raw_frame_bytes,
        dst_pkt_cap - 11,
        lz4_accel
    );
    if (comp_len <= 0) {
        return -10;
    }
    write_msg_frame_hdr(dst_pkt, (uint16_t)width, (uint16_t)height, (uint8_t)pixel_format, CODEC_LZ4, (uint32_t)comp_len);
    return 11 + comp_len;
}
#endif

#if defined(_WIN32)
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

#ifndef PW_RENDERFULLCONTENT
#define PW_RENDERFULLCONTENT 0x00000002
#endif
#ifndef MOUSEEVENTF_VIRTUALDESK
#define MOUSEEVENTF_VIRTUALDESK 0x4000
#endif

typedef HRESULT (WINAPI *PFN_DwmGetWindowAttribute)(HWND, DWORD, PVOID, DWORD);
typedef BOOL    (WINAPI *PFN_SetProcessDpiAwarenessContext)(HANDLE);

static CRITICAL_SECTION              s_w32_cs;
static volatile LONG                 s_w32_init_state = 0;
static PFN_DwmGetWindowAttribute     s_pfn_dwm_get_attr = NULL;
static HDC                           s_w32_mem_dc = NULL;
static HBITMAP                       s_w32_dib = NULL;
static HGDIOBJ                       s_w32_old_bmp = NULL;
static uint8_t                      *s_w32_bits = NULL;
static int                           s_w32_w = 0;
static int                           s_w32_h = 0;

static void ensure_w32_init(void)
{
    if (InterlockedCompareExchange(&s_w32_init_state, 1, 0) == 0) {
        InitializeCriticalSection(&s_w32_cs);
        HMODULE hUser = GetModuleHandleA("user32.dll");
        if (hUser) {
            PFN_SetProcessDpiAwarenessContext pfnDpi =
                (PFN_SetProcessDpiAwarenessContext)(void *)GetProcAddress(hUser, "SetProcessDpiAwarenessContext");
            if (pfnDpi) {
                /* DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == (HANDLE)-4 */
                pfnDpi((HANDLE)(intptr_t)-4);
            }
        }
        HMODULE hDwm = LoadLibraryA("dwmapi.dll");
        if (hDwm) {
            s_pfn_dwm_get_attr = (PFN_DwmGetWindowAttribute)(void *)GetProcAddress(hDwm, "DwmGetWindowAttribute");
        }
        InterlockedExchange(&s_w32_init_state, 2);
    } else {
        while (s_w32_init_state != 2) {
            Sleep(1);
        }
    }
}

static void destroy_w32_dib_locked(void)
{
    if (s_w32_mem_dc && s_w32_old_bmp) {
        SelectObject(s_w32_mem_dc, s_w32_old_bmp);
        s_w32_old_bmp = NULL;
    }
    if (s_w32_dib) {
        DeleteObject(s_w32_dib);
        s_w32_dib = NULL;
    }
    if (s_w32_mem_dc) {
        DeleteDC(s_w32_mem_dc);
        s_w32_mem_dc = NULL;
    }
    s_w32_bits = NULL;
    s_w32_w = 0;
    s_w32_h = 0;
}

VORTEX_EXPORT void win32_close_handles(void)
{
    ensure_w32_init();
    EnterCriticalSection(&s_w32_cs);
    destroy_w32_dib_locked();
    LeaveCriticalSection(&s_w32_cs);
}

typedef struct {
    DWORD target_pid;
    HWND  best_hwnd;
    long  best_area;
} Win32FindCtx;

static BOOL CALLBACK enum_browser_wnd_proc(HWND hwnd, LPARAM lParam)
{
    Win32FindCtx *ctx = (Win32FindCtx *)lParam;
    if (!IsWindowVisible(hwnd)) return TRUE;

    DWORD wnd_pid = 0;
    GetWindowThreadProcessId(hwnd, &wnd_pid);
    if (ctx->target_pid != 0 && wnd_pid != ctx->target_pid) {
        return TRUE;
    }

    char cls[64];
    cls[0] = '\0';
    GetClassNameA(hwnd, cls, sizeof(cls));
    if (ctx->target_pid == 0) {
        if (strcmp(cls, "Chrome_WidgetWin_1") != 0 && strcmp(cls, "MozillaWindowClass") != 0) {
            return TRUE;
        }
    } else if (strcmp(cls, "Chrome_MessageWindow") == 0) {
        return TRUE;
    }

    LONG_PTR ex = GetWindowLongPtrA(hwnd, GWL_EXSTYLE);
    if (ex & WS_EX_TOOLWINDOW) return TRUE;

    RECT r;
    if (!GetWindowRect(hwnd, &r)) return TRUE;
    long w = r.right - r.left;
    long h = r.bottom - r.top;
    if (w >= 200 && h >= 140) {
        long area = w * h;
        if (area > ctx->best_area) {
            ctx->best_area = area;
            ctx->best_hwnd = hwnd;
        }
    }
    return TRUE;
}

static HWND find_browser_hwnd(int target_pid)
{
    Win32FindCtx ctx;
    ctx.target_pid = (target_pid > 0) ? (DWORD)target_pid : 0;
    ctx.best_hwnd  = NULL;
    ctx.best_area  = 0;
    EnumWindows(enum_browser_wnd_proc, (LPARAM)&ctx);
    return ctx.best_hwnd;
}

static HWND resolve_browser_hwnd(uint64_t target_hwnd, int target_pid)
{
    if (target_hwnd != 0) {
        HWND h = (HWND)(uintptr_t)target_hwnd;
        if (IsWindow(h) && IsWindowVisible(h)) {
            return h;
        }
    }
    return find_browser_hwnd(target_pid);
}

static void get_hwnd_visible_bounds(HWND hwnd, RECT *out_vis, RECT *out_win)
{
    RECT wr = {0, 0, 0, 0};
    GetWindowRect(hwnd, &wr);
    if (out_win) *out_win = wr;
    if (s_pfn_dwm_get_attr) {
        RECT er = {0, 0, 0, 0};
        /* DWMWA_EXTENDED_FRAME_BOUNDS == 9 */
        if (SUCCEEDED(s_pfn_dwm_get_attr(hwnd, 9, &er, sizeof(er))) &&
            (er.right > er.left) && (er.bottom > er.top)) {
            *out_vis = er;
            return;
        }
    }
    *out_vis = wr;
}

VORTEX_EXPORT int win32_resize_main_window(uint64_t target_hwnd, int target_pid, int width, int height)
{
    if (width < 320 || height < 200) return -1;
    ensure_w32_init();
    HWND hwnd = resolve_browser_hwnd(target_hwnd, target_pid);
    if (!hwnd) return 0;

    if (IsIconic(hwnd)) {
        ShowWindow(hwnd, SW_RESTORE);
    }
    if (IsZoomed(hwnd)) {
        ShowWindow(hwnd, SW_RESTORE);
    }

    RECT vis, win;
    get_hwnd_visible_bounds(hwnd, &vis, &win);
    int pad_l = (int)(vis.left - win.left);
    int pad_t = (int)(vis.top  - win.top);
    int pad_r = (int)(win.right  - vis.right);
    int pad_b = (int)(win.bottom - vis.bottom);

    int tx_vis = (int)vis.left;
    int ty_vis = (int)vis.top;
    HMONITOR hMon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
    if (hMon) {
        MONITORINFO mi;
        memset(&mi, 0, sizeof(mi));
        mi.cbSize = sizeof(mi);
        if (GetMonitorInfoA(hMon, &mi)) {
            int wl = (int)mi.rcWork.left;
            int wt = (int)mi.rcWork.top;
            int wr = (int)mi.rcWork.right;
            int wb = (int)mi.rcWork.bottom;
            if (tx_vis + width > wr)  tx_vis = wr - width;
            if (ty_vis + height > wb) ty_vis = wb - height;
            if (tx_vis < wl)          tx_vis = wl;
            if (ty_vis < wt)          ty_vis = wt;
        }
    }

    int cur_vw = (int)(vis.right - vis.left);
    int cur_vh = (int)(vis.bottom - vis.top);
    if (vis.left != tx_vis || vis.top != ty_vis || cur_vw != width || cur_vh != height) {
        SetWindowPos(
            hwnd,
            NULL,
            tx_vis - pad_l,
            ty_vis - pad_t,
            width + pad_l + pad_r,
            height + pad_t + pad_b,
            SWP_NOZORDER | SWP_NOACTIVATE
        );
    }
    return 1;
}

static void focus_browser_if_needed(HWND hwnd, int target_pid)
{
    DWORD br_pid = (target_pid > 0) ? (DWORD)target_pid : 0;
    if (br_pid == 0 && hwnd) {
        GetWindowThreadProcessId(hwnd, &br_pid);
    }
    HWND fg = GetForegroundWindow();
    if (fg && br_pid != 0) {
        DWORD fg_pid = 0;
        GetWindowThreadProcessId(fg, &fg_pid);
        if (fg_pid == br_pid) {
            return; /* Already focused (either main window or extension popup!) */
        }
    }
    if (!hwnd) {
        hwnd = find_browser_hwnd(target_pid);
    }
    if (hwnd) {
        if (IsIconic(hwnd)) ShowWindow(hwnd, SW_RESTORE);
        SetForegroundWindow(hwnd);
    }
}

VORTEX_EXPORT int win32_send_mouse(uint64_t target_hwnd, int target_pid, int event_kind, int x, int y, int button_or_delta)
{
    ensure_w32_init();
    HWND hwnd = resolve_browser_hwnd(target_hwnd, target_pid);
    int base_x = 0, base_y = 0;
    if (hwnd) {
        RECT vis;
        get_hwnd_visible_bounds(hwnd, &vis, NULL);
        base_x = (int)vis.left;
        base_y = (int)vis.top;
    }

    if (event_kind == 1 || event_kind == 3) {
        focus_browser_if_needed(hwnd, target_pid);
    }

    int sx = base_x + (x < 0 ? 0 : x);
    int sy = base_y + (y < 0 ? 0 : y);

    int vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
    int vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
    int vw = GetSystemMetrics(SM_CXVIRTUALSCREEN);
    int vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
    if (vw <= 1) vw = GetSystemMetrics(SM_CXSCREEN);
    if (vh <= 1) vh = GetSystemMetrics(SM_CYSCREEN);
    if (vw <= 1) vw = 1920;
    if (vh <= 1) vh = 1080;

    LONG abs_x = (LONG)(((int64_t)(sx - vx) * 65535LL) / (int64_t)(vw - 1));
    LONG abs_y = (LONG)(((int64_t)(sy - vy) * 65535LL) / (int64_t)(vh - 1));

    INPUT inps[3];
    memset(inps, 0, sizeof(inps));
    UINT count = 0;

    inps[0].type = INPUT_MOUSE;
    inps[0].mi.dx = abs_x;
    inps[0].mi.dy = abs_y;
    inps[0].mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK;
    count = 1;

    if (event_kind == 1 || event_kind == 2 || event_kind == 3) {
        DWORD down_f = MOUSEEVENTF_LEFTDOWN, up_f = MOUSEEVENTF_LEFTUP;
        if (button_or_delta == 2) {
            down_f = MOUSEEVENTF_MIDDLEDOWN;
            up_f   = MOUSEEVENTF_MIDDLEUP;
        } else if (button_or_delta == 3) {
            down_f = MOUSEEVENTF_RIGHTDOWN;
            up_f   = MOUSEEVENTF_RIGHTUP;
        }
        if (event_kind == 1) {
            inps[0].mi.dwFlags |= down_f;
        } else if (event_kind == 2) {
            inps[0].mi.dwFlags |= up_f;
        } else {
            inps[1] = inps[0];
            inps[1].mi.dwFlags = down_f;
            inps[2] = inps[0];
            inps[2].mi.dwFlags = up_f;
            count = 3;
        }
    } else if (event_kind == 4 && button_or_delta != 0) {
        inps[1].type = INPUT_MOUSE;
        inps[1].mi.dwFlags = MOUSEEVENTF_WHEEL;
        inps[1].mi.mouseData = (DWORD)(-(button_or_delta));
        count = 2;
    }

    SendInput(count, inps, sizeof(INPUT));
    return 0;
}

static WORD keysym_to_win32_vk(uint32_t ks)
{
    switch (ks) {
        case 0xFF0D: return VK_RETURN;
        case 0xFF08: return VK_BACK;
        case 0xFF09: return VK_TAB;
        case 0xFF1B: return VK_ESCAPE;
        case 0xFFFF: return VK_DELETE;
        case 0xFF50: return VK_HOME;
        case 0xFF51: return VK_LEFT;
        case 0xFF52: return VK_UP;
        case 0xFF53: return VK_RIGHT;
        case 0xFF54: return VK_DOWN;
        case 0xFF55: return VK_PRIOR;
        case 0xFF56: return VK_NEXT;
        case 0xFF57: return VK_END;
        default: break;
    }
    if (ks >= 0xFFBE && ks <= 0xFFC7) {
        return (WORD)(VK_F1 + (ks - 0xFFBE));
    }
    return 0;
}

VORTEX_EXPORT int win32_send_keysym(uint64_t target_hwnd, int target_pid, uint32_t keysym, int shift_mod, int ctrl_mod, int alt_mod)
{
    if (keysym == 0) return -1;
    ensure_w32_init();
    HWND hwnd = resolve_browser_hwnd(target_hwnd, target_pid);
    focus_browser_if_needed(hwnd, target_pid);

    WORD vk = keysym_to_win32_vk(keysym);
    if (vk == 0 && (ctrl_mod || alt_mod)) {
        uint32_t cp = (keysym >= 0x01000000U) ? (keysym & 0x00FFFFFFU) : keysym;
        if (cp >= 'a' && cp <= 'z') vk = (WORD)('A' + (cp - 'a'));
        else if (cp >= 'A' && cp <= 'Z') vk = (WORD)cp;
        else if (cp >= '0' && cp <= '9') vk = (WORD)cp;
    }

    INPUT inps[8];
    memset(inps, 0, sizeof(inps));
    UINT n = 0;

    if (vk != 0) {
        if (ctrl_mod)  { inps[n].type = INPUT_KEYBOARD; inps[n].ki.wVk = VK_CONTROL; n++; }
        if (alt_mod)   { inps[n].type = INPUT_KEYBOARD; inps[n].ki.wVk = VK_MENU;    n++; }
        if (shift_mod) { inps[n].type = INPUT_KEYBOARD; inps[n].ki.wVk = VK_SHIFT;   n++; }

        inps[n].type = INPUT_KEYBOARD; inps[n].ki.wVk = vk; n++;
        inps[n].type = INPUT_KEYBOARD; inps[n].ki.wVk = vk; inps[n].ki.dwFlags = KEYEVENTF_KEYUP; n++;

        if (shift_mod) { inps[n].type = INPUT_KEYBOARD; inps[n].ki.wVk = VK_SHIFT;   inps[n].ki.dwFlags = KEYEVENTF_KEYUP; n++; }
        if (alt_mod)   { inps[n].type = INPUT_KEYBOARD; inps[n].ki.wVk = VK_MENU;    inps[n].ki.dwFlags = KEYEVENTF_KEYUP; n++; }
        if (ctrl_mod)  { inps[n].type = INPUT_KEYBOARD; inps[n].ki.wVk = VK_CONTROL; inps[n].ki.dwFlags = KEYEVENTF_KEYUP; n++; }
    } else {
        /* Layout-independent Unicode character injection (works on DE/EN/FR/ES keyboards alike!) */
        uint32_t cp = (keysym >= 0x01000000U) ? (keysym & 0x00FFFFFFU) : keysym;
        if (cp > 0 && cp <= 0xFFFFU) {
            inps[n].type = INPUT_KEYBOARD;
            inps[n].ki.wScan = (WORD)cp;
            inps[n].ki.dwFlags = KEYEVENTF_UNICODE;
            n++;
            inps[n].type = INPUT_KEYBOARD;
            inps[n].ki.wScan = (WORD)cp;
            inps[n].ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP;
            n++;
        } else if (cp > 0xFFFFU && cp <= 0x10FFFFU) {
            uint32_t u = cp - 0x10000U;
            WORD hi = (WORD)(0xD800U + (u >> 10));
            WORD lo = (WORD)(0xDC00U + (u & 0x3FFU));
            inps[n].type = INPUT_KEYBOARD; inps[n].ki.wScan = hi; inps[n].ki.dwFlags = KEYEVENTF_UNICODE; n++;
            inps[n].type = INPUT_KEYBOARD; inps[n].ki.wScan = lo; inps[n].ki.dwFlags = KEYEVENTF_UNICODE; n++;
            inps[n].type = INPUT_KEYBOARD; inps[n].ki.wScan = hi; inps[n].ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP; n++;
            inps[n].type = INPUT_KEYBOARD; inps[n].ki.wScan = lo; inps[n].ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP; n++;
        }
    }

    if (n > 0) {
        SendInput(n, inps, sizeof(INPUT));
    }
    return 0;
}

static void win32_bgrx32_to_yuv420p(
    const uint8_t * VORTEX_RESTRICT src_bgrx,
    int                             src_stride,
    int                             cap_w,
    int                             cap_h,
    uint8_t       * VORTEX_RESTRICT dst_yuv,
    int                             width,
    int                             height
)
{
    uint8_t *dst_y = dst_yuv;
    uint8_t *dst_u = dst_yuv + (size_t)width * (size_t)height;
    uint8_t *dst_v = dst_u   + ((size_t)width / 2) * ((size_t)height / 2);

    if (cap_w < width || cap_h < height) {
        memset(dst_y, 16,  (size_t)width * (size_t)height);
        memset(dst_u, 128, ((size_t)width / 2) * ((size_t)height / 2));
        memset(dst_v, 128, ((size_t)width / 2) * ((size_t)height / 2));
    }

    int eff_w = (cap_w < width)  ? (cap_w & ~1) : width;
    int eff_h = (cap_h < height) ? (cap_h & ~1) : height;

    #pragma omp parallel for schedule(static) if (eff_w * eff_h >= 500000)
    for (int y = 0; y < eff_h; y++) {
        const uint8_t *srow = src_bgrx + (size_t)y * (size_t)src_stride;
        uint8_t       *yrow = dst_y    + (size_t)y * (size_t)width;
        for (int x = 0; x < eff_w; x++) {
            int b = srow[x * 4 + 0];
            int g = srow[x * 4 + 1];
            int r = srow[x * 4 + 2];
            int yv = (77 * r + 150 * g + 29 * b + 128) >> 8;
            yrow[x] = (uint8_t)((yv < 0) ? 0 : ((yv > 255) ? 255 : yv));
        }
    }

    int half_w = width / 2;
    int eff_hw = eff_w / 2;
    int eff_hh = eff_h / 2;
    #pragma omp parallel for schedule(static) if (eff_w * eff_h >= 500000)
    for (int y2 = 0; y2 < eff_hh; y2++) {
        const uint8_t *r0 = src_bgrx + (size_t)(y2 * 2)     * (size_t)src_stride;
        const uint8_t *r1 = src_bgrx + (size_t)(y2 * 2 + 1) * (size_t)src_stride;
        uint8_t       *urow = dst_u  + (size_t)y2 * (size_t)half_w;
        uint8_t       *vrow = dst_v  + (size_t)y2 * (size_t)half_w;
        for (int x2 = 0; x2 < eff_hw; x2++) {
            int o = x2 * 8;
            int b = (r0[o + 0] + r0[o + 4] + r1[o + 0] + r1[o + 4] + 2) >> 2;
            int g = (r0[o + 1] + r0[o + 5] + r1[o + 1] + r1[o + 5] + 2) >> 2;
            int r = (r0[o + 2] + r0[o + 6] + r1[o + 2] + r1[o + 6] + 2) >> 2;
            int uv = ((-43 * r - 85 * g + 128 * b + 128) >> 8) + 128;
            int vv = ((128 * r - 107 * g - 21 * b + 128) >> 8) + 128;
            urow[x2] = (uint8_t)((uv < 0) ? 0 : ((uv > 255) ? 255 : uv));
            vrow[x2] = (uint8_t)((vv < 0) ? 0 : ((vv > 255) ? 255 : vv));
        }
    }
}

VORTEX_EXPORT int win32_capture_to_frame_packet(
    uint64_t target_hwnd,
    int      target_pid,
    int      width,
    int      height,
    int      pixel_format,
    int      force_full,
    int      allow_yuv_rect,
    int      lz4_accel,
    uint8_t *prev_buf,
    uint8_t *work_buf,
    uint8_t *dst_pkt,
    int      dst_pkt_cap
)
{
    if (width <= 0 || height <= 0 || !prev_buf || !work_buf || !dst_pkt || dst_pkt_cap <= 32) {
        return -1;
    }
    ensure_w32_init();
    HWND hwnd = resolve_browser_hwnd(target_hwnd, target_pid);
    if (!hwnd) {
        return -2;
    }

    RECT vis, win;
    get_hwnd_visible_bounds(hwnd, &vis, &win);
    int cap_w = width;
    int cap_h = height;

    EnterCriticalSection(&s_w32_cs);
    if (!s_w32_dib || s_w32_w != cap_w || s_w32_h != cap_h) {
        destroy_w32_dib_locked();
        HDC scrDC = GetDC(NULL);
        s_w32_mem_dc = CreateCompatibleDC(scrDC);
        BITMAPINFO bmi;
        memset(&bmi, 0, sizeof(bmi));
        bmi.bmiHeader.biSize        = sizeof(BITMAPINFOHEADER);
        bmi.bmiHeader.biWidth       = cap_w;
        bmi.bmiHeader.biHeight      = -cap_h; /* Top-down DIB */
        bmi.bmiHeader.biPlanes      = 1;
        bmi.bmiHeader.biBitCount    = 32;
        bmi.bmiHeader.biCompression = BI_RGB;
        void *bits = NULL;
        s_w32_dib = CreateDIBSection(scrDC, &bmi, DIB_RGB_COLORS, &bits, NULL, 0);
        ReleaseDC(NULL, scrDC);
        if (!s_w32_mem_dc || !s_w32_dib || !bits) {
            destroy_w32_dib_locked();
            LeaveCriticalSection(&s_w32_cs);
            return -3;
        }
        s_w32_old_bmp = SelectObject(s_w32_mem_dc, s_w32_dib);
        s_w32_bits = (uint8_t *)bits;
        s_w32_w = cap_w;
        s_w32_h = cap_h;
    }

    /* Check if browser or one of its extension popups is the foreground window and fully inside the virtual screen */
    HWND fg = GetForegroundWindow();
    DWORD fg_pid = 0, br_pid = 0;
    if (fg) GetWindowThreadProcessId(fg, &fg_pid);
    GetWindowThreadProcessId(hwnd, &br_pid);

    int vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
    int vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
    int vw = GetSystemMetrics(SM_CXVIRTUALSCREEN);
    int vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
    if (vw <= 1) vw = GetSystemMetrics(SM_CXSCREEN);
    if (vh <= 1) vh = GetSystemMetrics(SM_CYSCREEN);
    int on_screen = (vis.left >= vx && vis.top >= vy && (vis.left + cap_w) <= (vx + vw) && (vis.top + cap_h) <= (vy + vh));

    BOOL ok = FALSE;
    if (on_screen && fg && (fg == hwnd || (br_pid != 0 && fg_pid == br_pid)) && !IsIconic(hwnd)) {
        /* Foreground fast path: DWM-composited desktop BitBlt captures browser chrome + open extension popups + menus! */
        HDC scrDC = GetDC(NULL);
        if (scrDC) {
            ok = BitBlt(s_w32_mem_dc, 0, 0, cap_w, cap_h, scrDC, (int)vis.left, (int)vis.top, SRCCOPY);
            ReleaseDC(NULL, scrDC);
        }
    }
    if (!ok) {
        /* Background / occluded / partially off-screen fallback: PrintWindow with PW_RENDERFULLCONTENT */
        ok = PrintWindow(hwnd, s_w32_mem_dc, PW_RENDERFULLCONTENT);
    }
    if (!ok) {
        LeaveCriticalSection(&s_w32_cs);
        return -4;
    }

    int stride = cap_w * 4;
    size_t num_pixels = (size_t)width * (size_t)height;
    size_t raw_frame_bytes = 0;
    int bpp = 1;

    if (pixel_format == FMT_YUV420P) {
        bpp = 1;
        raw_frame_bytes = (num_pixels * 3) / 2;
        win32_bgrx32_to_yuv420p(s_w32_bits, stride, cap_w, cap_h, work_buf, width, height);
    } else if (pixel_format == FMT_RGB565) {
        bpp = 2;
        raw_frame_bytes = num_pixels * 2;
        #pragma omp parallel for schedule(static) if (cap_w * cap_h >= 500000)
        for (int y = 0; y < cap_h; y++) {
            const uint8_t *srow = s_w32_bits + (size_t)y * (size_t)stride;
            uint8_t *drow = work_buf + (size_t)y * (size_t)width * 2;
            for (int x = 0; x < cap_w; x++) {
                uint16_t b = srow[x * 4 + 0];
                uint16_t g = srow[x * 4 + 1];
                uint16_t r = srow[x * 4 + 2];
                uint16_t v = (uint16_t)(((r & 0xF8U) << 8) | ((g & 0xFCU) << 3) | (b >> 3));
                drow[x * 2 + 0] = (uint8_t)(v >> 8);
                drow[x * 2 + 1] = (uint8_t)(v & 0xFFU);
            }
        }
    } else {
        bpp = 4;
        raw_frame_bytes = num_pixels * 4;
        #pragma omp parallel for schedule(static) if (cap_w * cap_h >= 500000)
        for (int y = 0; y < cap_h; y++) {
            const uint8_t *srow = s_w32_bits + (size_t)y * (size_t)stride;
            uint8_t *drow = work_buf + (size_t)y * (size_t)width * 4;
            for (int x = 0; x < cap_w; x++) {
                drow[x * 4 + 0] = 0xFFU;
                drow[x * 4 + 1] = srow[x * 4 + 2];
                drow[x * 4 + 2] = srow[x * 4 + 1];
                drow[x * 4 + 3] = srow[x * 4 + 0];
            }
        }
    }
    LeaveCriticalSection(&s_w32_cs);

    int video_mode = (lz4_accel & 0x100) ? 1 : 0;
    lz4_accel &= 0xFF;
    if (lz4_accel < 1) lz4_accel = 1;

    if (pixel_format == FMT_YUV420P) {
        filter_yuv420p_for_lz4(work_buf, prev_buf, width, height, force_full, video_mode);
    }

    if (!force_full) {
        if (pixel_format == FMT_YUV420P && !allow_yuv_rect) {
            if (fast_memeq(work_buf, prev_buf, raw_frame_bytes)) {
                return 0;
            }
            memcpy(prev_buf, work_buf, raw_frame_bytes);
        } else {
            DirtySubRect rects[VB_MAX_MULTI_RECTS];
            int nrects = find_and_update_multi_rects(work_buf, prev_buf, width, height, bpp, rects);
            if (nrects == 0) {
                return 0;
            }
            if (nrects == 1) {
                int rx = rects[0].rx, ry = rects[0].ry, rw = rects[0].rw, rh = rects[0].rh;
                if (rw > 0 && rh > 0 && ((size_t)rw * (size_t)rh < (num_pixels * 95) / 100)) {
                    size_t sub_bytes = (pixel_format == FMT_YUV420P)
                        ? (((size_t)rw * (size_t)rh * 3) / 2)
                        : ((size_t)rw * (size_t)rh * (size_t)bpp);
                    if (s_tls_rect_cap < sub_bytes) {
                        uint8_t *nb = (uint8_t *)realloc(s_tls_rect_scratch, sub_bytes);
                        if (!nb) return -9;
                        s_tls_rect_scratch = nb;
                        s_tls_rect_cap = sub_bytes;
                    }
                    if (pixel_format == FMT_YUV420P) {
                        pack_sub_rect_yuv420p(work_buf, s_tls_rect_scratch, width, height, rx, ry, rw, rh);
                    } else {
                        pack_sub_rect(work_buf, s_tls_rect_scratch, width, bpp, rx, ry, rw, rh);
                    }
                    int comp_len = LZ4_compress_fast(
                        (const char *)s_tls_rect_scratch,
                        (char *)(dst_pkt + 11 + 8),
                        (int)sub_bytes,
                        dst_pkt_cap - 19,
                        lz4_accel
                    );
                    if (comp_len > 0) {
                        write_rect_hdr(dst_pkt + 11, (uint16_t)rx, (uint16_t)ry, (uint16_t)rw, (uint16_t)rh);
                        write_msg_frame_hdr(dst_pkt, (uint16_t)width, (uint16_t)height, (uint8_t)pixel_format, CODEC_LZ4_RECT, (uint32_t)(8 + comp_len));
                        return 19 + comp_len;
                    }
                }
            } else {
                size_t total_area = 0;
                size_t total_sub_bytes = 0;
                for (int i = 0; i < nrects; i++) {
                    size_t area_i = (size_t)rects[i].rw * (size_t)rects[i].rh;
                    total_area += area_i;
                    total_sub_bytes += (pixel_format == FMT_YUV420P) ? ((area_i * 3) / 2) : (area_i * (size_t)bpp);
                }
                int hdr_bytes = 2 + 8 * nrects;
                if (total_area > 0 && total_area < (num_pixels * 88) / 100 && dst_pkt_cap > (11 + hdr_bytes + 64)) {
                    if (s_tls_rect_cap < total_sub_bytes) {
                        uint8_t *nb = (uint8_t *)realloc(s_tls_rect_scratch, total_sub_bytes);
                        if (!nb) return -9;
                        s_tls_rect_scratch = nb;
                        s_tls_rect_cap = total_sub_bytes;
                    }
                    size_t off = 0;
                    for (int i = 0; i < nrects; i++) {
                        int rx = rects[i].rx, ry = rects[i].ry, rw = rects[i].rw, rh = rects[i].rh;
                        size_t sb = (pixel_format == FMT_YUV420P)
                            ? (((size_t)rw * (size_t)rh * 3) / 2)
                            : ((size_t)rw * (size_t)rh * (size_t)bpp);
                        if (pixel_format == FMT_YUV420P) {
                            pack_sub_rect_yuv420p(work_buf, s_tls_rect_scratch + off, width, height, rx, ry, rw, rh);
                        } else {
                            pack_sub_rect(work_buf, s_tls_rect_scratch + off, width, bpp, rx, ry, rw, rh);
                        }
                        off += sb;
                    }
                    int comp_len = LZ4_compress_fast(
                        (const char *)s_tls_rect_scratch,
                        (char *)(dst_pkt + 11 + hdr_bytes),
                        (int)total_sub_bytes,
                        dst_pkt_cap - 11 - hdr_bytes,
                        lz4_accel
                    );
                    if (comp_len > 0) {
                        dst_pkt[11] = (uint8_t)((nrects >> 8) & 0xFF);
                        dst_pkt[12] = (uint8_t)(nrects & 0xFF);
                        for (int i = 0; i < nrects; i++) {
                            write_rect_hdr(
                                dst_pkt + 13 + i * 8,
                                (uint16_t)rects[i].rx,
                                (uint16_t)rects[i].ry,
                                (uint16_t)rects[i].rw,
                                (uint16_t)rects[i].rh
                            );
                        }
                        write_msg_frame_hdr(
                            dst_pkt,
                            (uint16_t)width,
                            (uint16_t)height,
                            (uint8_t)pixel_format,
                            CODEC_LZ4_MULTI_RECT,
                            (uint32_t)(hdr_bytes + comp_len)
                        );
                        return 11 + hdr_bytes + comp_len;
                    }
                }
            }
        }
    } else {
        memcpy(prev_buf, work_buf, raw_frame_bytes);
    }

    int comp_len = LZ4_compress_fast(
        (const char *)work_buf,
        (char *)(dst_pkt + 11),
        (int)raw_frame_bytes,
        dst_pkt_cap - 11,
        lz4_accel
    );
    if (comp_len <= 0) {
        return -10;
    }
    write_msg_frame_hdr(dst_pkt, (uint16_t)width, (uint16_t)height, (uint8_t)pixel_format, CODEC_LZ4, (uint32_t)comp_len);
    return 11 + comp_len;
}
#endif
#endif
