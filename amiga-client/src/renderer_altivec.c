#include "renderer_altivec.h"
#include <altivec.h>
#include <stdint.h>
#include <string.h>

void altivec_fast_memcpy(void * restrict dst, const void * restrict src, size_t n)
{
    uint8_t * restrict d = (uint8_t *)dst;
    const uint8_t * restrict s = (const uint8_t *)src;
    if (n < 64) {
        memcpy(d, s, n);
        return;
    }

    uintptr_t mis_d = (uintptr_t)d & 15U;
    if (mis_d) {
        size_t pre = 16U - mis_d;
        memcpy(d, s, pre);
        d += pre;
        s += pre;
        n -= pre;
    }

    if (((uintptr_t)s & 15U) == 0U) {
        while (n >= 64) {
            __builtin_prefetch(s + 128, 0, 0);
            vector unsigned char v0 = vec_ld(0,  s);
            vector unsigned char v1 = vec_ld(16, s);
            vector unsigned char v2 = vec_ld(32, s);
            vector unsigned char v3 = vec_ld(48, s);
            vec_st(v0, 0,  d);
            vec_st(v1, 16, d);
            vec_st(v2, 32, d);
            vec_st(v3, 48, d);
            s += 64;
            d += 64;
            n -= 64;
        }
        while (n >= 16) {
            vector unsigned char v = vec_ld(0, s);
            vec_st(v, 0, d);
            s += 16;
            d += 16;
            n -= 16;
        }
    } else if (n >= 32) {
        /* d is 16-byte aligned, s is unaligned: permute across adjacent loads.
         * Stop before the final 16 bytes so vec_ld never reads past s + n - 1. */
        vector unsigned char perm = vec_lvsl(0, s);
        vector unsigned char v0   = vec_ld(0, s);
        while (n >= 80) {
            __builtin_prefetch(s + 128, 0, 0);
            vector unsigned char v1 = vec_ld(16, s);
            vector unsigned char v2 = vec_ld(32, s);
            vector unsigned char v3 = vec_ld(48, s);
            vector unsigned char v4 = vec_ld(64, s);
            vec_st(vec_perm(v0, v1, perm), 0,  d);
            vec_st(vec_perm(v1, v2, perm), 16, d);
            vec_st(vec_perm(v2, v3, perm), 32, d);
            vec_st(vec_perm(v3, v4, perm), 48, d);
            v0 = v4;
            s += 64;
            d += 64;
            n -= 64;
        }
        while (n >= 32) {
            vector unsigned char v1 = vec_ld(16, s);
            vec_st(vec_perm(v0, v1, perm), 0, d);
            v0 = v1;
            s += 16;
            d += 16;
            n -= 16;
        }
    }

    if (n) {
        memcpy(d, s, n);
    }
}

static inline uint32_t scalar_rgb565_to_argb32(uint16_t v)
{
    uint32_t r = (v >> 11) & 0x1FU;
    uint32_t g = (v >> 5)  & 0x3FU;
    uint32_t b =  v        & 0x1FU;
    uint32_t r8 = (r << 3) | (r >> 2);
    uint32_t g8 = (g << 2) | (g >> 4);
    uint32_t b8 = (b << 3) | (b >> 2);
    return 0xFF000000U | (r8 << 16) | (g8 << 8) | b8;
}

void altivec_convert_rgb565_to_argb32(
    const uint16_t * restrict src16,
    uint32_t       * restrict dst32,
    uint16_t                  w
)
{
    uint16_t i = 0;

    /* Align dst32 to 16-byte boundary (at most 3 scalar pixels) */
    while (i < w && (((uintptr_t)(dst32 + i) & 15U) != 0U)) {
        dst32[i] = scalar_rgb565_to_argb32(src16[i]);
        i++;
    }

    if ((uint16_t)(w - i) >= 16) {
        const vector unsigned short sh11  = (vector unsigned short){11,11,11,11,11,11,11,11};
        const vector unsigned short sh8   = (vector unsigned short){8,8,8,8,8,8,8,8};
        const vector unsigned short sh5   = (vector unsigned short){5,5,5,5,5,5,5,5};
        const vector unsigned short sh4   = (vector unsigned short){4,4,4,4,4,4,4,4};
        const vector unsigned short sh3   = (vector unsigned short){3,3,3,3,3,3,3,3};
        const vector unsigned short sh2   = (vector unsigned short){2,2,2,2,2,2,2,2};
        const vector unsigned short m3f   = (vector unsigned short){0x3F,0x3F,0x3F,0x3F,0x3F,0x3F,0x3F,0x3F};
        const vector unsigned short m1f   = (vector unsigned short){0x1F,0x1F,0x1F,0x1F,0x1F,0x1F,0x1F,0x1F};
        const vector unsigned short ff00  = (vector unsigned short){0xFF00,0xFF00,0xFF00,0xFF00,0xFF00,0xFF00,0xFF00,0xFF00};

        const uint16_t *s_ptr = src16 + i;
        uint32_t       *d_ptr = dst32 + i;

        if (((uintptr_t)s_ptr & 15U) == 0U) {
            while ((uint16_t)(w - i) >= 8) {
                vector unsigned short v16 = vec_ld(0, s_ptr);
                vector unsigned short r5  = vec_sr(v16, sh11);
                vector unsigned short g6  = vec_and(vec_sr(v16, sh5), m3f);
                vector unsigned short b5  = vec_and(v16, m1f);

                vector unsigned short r8  = vec_or(vec_sl(r5, sh3), vec_sr(r5, sh2));
                vector unsigned short g8  = vec_or(vec_sl(g6, sh2), vec_sr(g6, sh4));
                vector unsigned short b8  = vec_or(vec_sl(b5, sh3), vec_sr(b5, sh2));

                vector unsigned short hi16 = vec_or(ff00, r8);
                vector unsigned short lo16 = vec_or(vec_sl(g8, sh8), b8);

                vec_st((vector unsigned int)vec_mergeh(hi16, lo16), 0,  d_ptr);
                vec_st((vector unsigned int)vec_mergel(hi16, lo16), 16, d_ptr);

                s_ptr += 8;
                d_ptr += 8;
                i     += 8;
            }
        } else {
            /* Unaligned src16: stop 8 pixels early so vec_ld(16, ...) stays strictly inside row */
            vector unsigned char perm = vec_lvsl(0, (const unsigned char *)s_ptr);
            vector unsigned char raw0 = vec_ld(0, (const unsigned char *)s_ptr);
            while ((uint16_t)(w - i) >= 16) {
                vector unsigned char raw1 = vec_ld(16, (const unsigned char *)s_ptr);
                vector unsigned short v16 = (vector unsigned short)vec_perm(raw0, raw1, perm);
                raw0 = raw1;

                vector unsigned short r5  = vec_sr(v16, sh11);
                vector unsigned short g6  = vec_and(vec_sr(v16, sh5), m3f);
                vector unsigned short b5  = vec_and(v16, m1f);

                vector unsigned short r8  = vec_or(vec_sl(r5, sh3), vec_sr(r5, sh2));
                vector unsigned short g8  = vec_or(vec_sl(g6, sh2), vec_sr(g6, sh4));
                vector unsigned short b8  = vec_or(vec_sl(b5, sh3), vec_sr(b5, sh2));

                vector unsigned short hi16 = vec_or(ff00, r8);
                vector unsigned short lo16 = vec_or(vec_sl(g8, sh8), b8);

                vec_st((vector unsigned int)vec_mergeh(hi16, lo16), 0,  d_ptr);
                vec_st((vector unsigned int)vec_mergel(hi16, lo16), 16, d_ptr);

                s_ptr += 8;
                d_ptr += 8;
                i     += 8;
            }
        }
    }

    for (; i < w; i++) {
        dst32[i] = scalar_rgb565_to_argb32(src16[i]);
    }
}

void altivec_convert_argb32_to_rgb565(
    const uint32_t * restrict src32,
    uint16_t       * restrict dst16,
    uint16_t                  w
)
{
    uint16_t x = 0;

    /* Align dst16 to 16-byte boundary (at most 7 scalar pixels) */
    while (x < w && (((uintptr_t)(dst16 + x) & 15U) != 0U)) {
        uint32_t c = src32[x];
        uint16_t r5 = (uint16_t)((c >> 19) & 0x1FU);
        uint16_t g6 = (uint16_t)((c >> 10) & 0x3FU);
        uint16_t b5 = (uint16_t)((c >> 3)  & 0x1FU);
        dst16[x] = (uint16_t)((r5 << 11) | (g6 << 5) | b5);
        x++;
    }

    if ((uint16_t)(w - x) >= 12) {
        const vector unsigned int sh19 = (vector unsigned int){19,19,19,19};
        const vector unsigned int sh11 = (vector unsigned int){11,11,11,11};
        const vector unsigned int sh10 = (vector unsigned int){10,10,10,10};
        const vector unsigned int sh5  = (vector unsigned int){5,5,5,5};
        const vector unsigned int sh3  = (vector unsigned int){3,3,3,3};
        const vector unsigned int m1f  = (vector unsigned int){0x1F,0x1F,0x1F,0x1F};
        const vector unsigned int m3f  = (vector unsigned int){0x3F,0x3F,0x3F,0x3F};

        const uint32_t *s_ptr = src32 + x;
        uint16_t       *d_ptr = dst16 + x;

        if (((uintptr_t)s_ptr & 15U) == 0U) {
            while ((uint16_t)(w - x) >= 8) {
                vector unsigned int a0 = vec_ld(0,  s_ptr);
                vector unsigned int a1 = vec_ld(16, s_ptr);

                vector unsigned int p0 = vec_or(
                    vec_or(vec_sl(vec_and(vec_sr(a0, sh19), m1f), sh11),
                           vec_sl(vec_and(vec_sr(a0, sh10), m3f), sh5)),
                    vec_and(vec_sr(a0, sh3), m1f));

                vector unsigned int p1 = vec_or(
                    vec_or(vec_sl(vec_and(vec_sr(a1, sh19), m1f), sh11),
                           vec_sl(vec_and(vec_sr(a1, sh10), m3f), sh5)),
                    vec_and(vec_sr(a1, sh3), m1f));

                vec_st(vec_pack(p0, p1), 0, d_ptr);

                s_ptr += 8;
                d_ptr += 8;
                x     += 8;
            }
        } else {
            vector unsigned char perm = vec_lvsl(0, (const unsigned char *)s_ptr);
            vector unsigned char raw0 = vec_ld(0, (const unsigned char *)s_ptr);
            while ((uint16_t)(w - x) >= 12) {
                vector unsigned char raw1 = vec_ld(16, (const unsigned char *)s_ptr);
                vector unsigned char raw2 = vec_ld(32, (const unsigned char *)s_ptr);
                vector unsigned int  a0   = (vector unsigned int)vec_perm(raw0, raw1, perm);
                vector unsigned int  a1   = (vector unsigned int)vec_perm(raw1, raw2, perm);
                raw0 = raw2;

                vector unsigned int p0 = vec_or(
                    vec_or(vec_sl(vec_and(vec_sr(a0, sh19), m1f), sh11),
                           vec_sl(vec_and(vec_sr(a0, sh10), m3f), sh5)),
                    vec_and(vec_sr(a0, sh3), m1f));

                vector unsigned int p1 = vec_or(
                    vec_or(vec_sl(vec_and(vec_sr(a1, sh19), m1f), sh11),
                           vec_sl(vec_and(vec_sr(a1, sh10), m3f), sh5)),
                    vec_and(vec_sr(a1, sh3), m1f));

                vec_st(vec_pack(p0, p1), 0, d_ptr);

                s_ptr += 8;
                d_ptr += 8;
                x     += 8;
            }
        }
    }

    for (; x < w; x++) {
        uint32_t c = src32[x];
        uint16_t r5 = (uint16_t)((c >> 19) & 0x1FU);
        uint16_t g6 = (uint16_t)((c >> 10) & 0x3FU);
        uint16_t b5 = (uint16_t)((c >> 3)  & 0x1FU);
        dst16[x] = (uint16_t)((r5 << 11) | (g6 << 5) | b5);
    }
}
