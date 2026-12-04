#ifndef VORTEXREMOTEBROWSER_RENDERER_ALTIVEC_H
#define VORTEXREMOTEBROWSER_RENDERER_ALTIVEC_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <exec/types.h>

#ifdef __ALTIVEC__
void altivec_fast_memcpy(void * restrict dst, const void * restrict src, size_t n);
void altivec_convert_rgb565_to_argb32(const uint16_t * restrict src16, uint32_t * restrict dst32, uint16_t w);
void altivec_convert_argb32_to_rgb565(const uint32_t * restrict src32, uint16_t * restrict dst16, uint16_t w);
#else
static inline void altivec_fast_memcpy(void * restrict dst, const void * restrict src, size_t n) { memcpy(dst, src, n); }
static inline void altivec_convert_rgb565_to_argb32(const uint16_t * restrict src16, uint32_t * restrict dst32, uint16_t w) { (void)src16; (void)dst32; (void)w; }
static inline void altivec_convert_argb32_to_rgb565(const uint32_t * restrict src32, uint16_t * restrict dst16, uint16_t w) { (void)src32; (void)dst16; (void)w; }
#endif

#endif /* VORTEXREMOTEBROWSER_RENDERER_ALTIVEC_H */
