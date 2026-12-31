#include "efi_defs.h"
#include "cartridge_abi.h"

int _fltused = 1;

void *memcpy(void *dst, const void *src, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    while (n--) *d++ = *s++;
    return dst;
}

void *memset(void *dst, int c, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    while (n--) *d++ = (uint8_t)c;
    return dst;
}

/* Cooperative loop watchdog fuel counter (reset by Supervisor before every call) */
int64_t g_krn_fuel = 50000000LL;
static HostApi *g_host = NULL;

/* Runtime callbacks invoked by Karyon LLVM IR */
void *krn_rt_calloc(int64_t n, int64_t es) { return g_host ? g_host->calloc_fn(n, es) : NULL; }
void krn_rt_free(void *p) { if (g_host) g_host->free_fn(p); }
void krn_rt_print_i64(int64_t v) { if (g_host) g_host->log_i64(v); }
void krn_rt_print_f64(double v) { if (g_host) g_host->log_f64(v); }
void krn_rt_trap(const char *kind, const char *fn, const char *expr) {
    if (g_host) g_host->on_contract_trap(kind, fn, expr);
    for (;;) {}
}
void krn_rt_timeout(void) {
    if (g_host) g_host->on_timeout();
    for (;;) {}
}

/* Host extern helpers callable from Karyon */
void host_log_str(const char *s) { if (g_host) g_host->log_str(s); }
int64_t host_time_ms(void) { return g_host ? g_host->time_ms() : 0; }
int64_t host_glyph_row(int64_t ch, int64_t row) { return g_host ? g_host->glyph_row(ch, row) : 0; }
int64_t host_stat(int64_t id) { return g_host ? g_host->get_stat(id) : 0; }
int64_t host_merkle_char(int64_t idx) { return g_host ? g_host->get_merkle_char(idx) : 63; }
void host_reboot(void) { if (g_host) g_host->reboot(); }
void host_shutdown(void) { if (g_host) g_host->shutdown(); }
void host_open_tool(int64_t id) { if (g_host) g_host->open_tool(id); }

/* Drawing primitives delegated to Supervisor's kernel scissor-clipped compositor! */
void host_fill_rect(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                    int64_t x, int64_t y, int64_t rw, int64_t rh, int64_t rgb) {
    if (g_host && g_host->fill_rect) g_host->fill_rect(fb, stride, w, h, x, y, rw, rh, rgb);
}
void host_draw_rect(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                    int64_t x, int64_t y, int64_t rw, int64_t rh, int64_t rgb) {
    if (g_host && g_host->draw_rect) g_host->draw_rect(fb, stride, w, h, x, y, rw, rh, rgb);
}
void host_draw_line(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                    int64_t x0, int64_t y0, int64_t x1, int64_t y1, int64_t rgb) {
    if (g_host && g_host->draw_line) g_host->draw_line(fb, stride, w, h, x0, y0, x1, y1, rgb);
}
void host_fill_circle(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                      int64_t cx, int64_t cy, int64_t r, int64_t rgb) {
    if (g_host && g_host->fill_circle) g_host->fill_circle(fb, stride, w, h, cx, cy, r, rgb);
}
void host_draw_char(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                    int64_t x, int64_t y, int64_t ch, int64_t fg_rgb, int64_t bg_rgb) {
    if (g_host && g_host->draw_char) g_host->draw_char(fb, stride, w, h, x, y, ch, fg_rgb, bg_rgb);
}
void host_draw_str(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                   int64_t x, int64_t y, const char *s, int64_t fg_rgb, int64_t bg_rgb) {
    if (g_host && g_host->draw_str) g_host->draw_str(fb, stride, w, h, x, y, s, fg_rgb, bg_rgb);
}
void host_draw_int(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                   int64_t x, int64_t y, int64_t val, int64_t fg_rgb, int64_t bg_rgb) {
    if (g_host && g_host->draw_int) g_host->draw_int(fb, stride, w, h, x, y, val, fg_rgb, bg_rgb);
}
void host_draw_button(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                      int64_t x, int64_t y, int64_t bw, int64_t bh,
                      const char *label, int64_t bg_rgb, int64_t fg_rgb) {
    if (g_host && g_host->draw_button) g_host->draw_button(fb, stride, w, h, x, y, bw, bh, label, bg_rgb, fg_rgb);
}

#ifdef KRN_BUILD_APP
extern void krn_app_init(int64_t *state, int64_t ww, int64_t wh);
extern void krn_app_tick(int64_t *state, int64_t dt_ms, int64_t frame_num);
extern void krn_app_render(int64_t *state, uint8_t *fb, int64_t stride, int64_t fb_w, int64_t fb_h,
                           int64_t wx, int64_t wy, int64_t ww, int64_t wh);
extern void krn_app_on_key(int64_t *state, int64_t ch, int64_t scan);
extern void krn_app_on_mouse(int64_t *state, int64_t lx, int64_t ly, int64_t btn, int64_t clicked);

static CartridgeVTable g_vtable = {
    KRN_ABI_VERSION,
    KRN_KIND_APP,
    &g_krn_fuel,
    NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
    krn_app_init,
    krn_app_tick,
    krn_app_render,
    krn_app_on_key,
    krn_app_on_mouse,
};
#else
extern void krn_cart_init(int64_t *state, int64_t w, int64_t h);
extern void krn_cart_tick(int64_t *state, int64_t dt_ms, int64_t frame_num);
extern void krn_cart_render(int64_t *state, uint8_t *fb, int64_t w, int64_t h, int64_t stride_px);
extern void krn_cart_on_key(int64_t *state, int64_t ch, int64_t scan);
extern void krn_cart_on_mouse(int64_t *state, int64_t mx, int64_t my, int64_t btn, int64_t clicked);
extern int64_t krn_theme_color(int64_t id);
extern int64_t krn_wm_mode(int64_t *state);
extern int64_t krn_wm_tile_rect(int64_t idx, int64_t total, int64_t dw, int64_t dh, int64_t field);

static CartridgeVTable g_vtable = {
    KRN_ABI_VERSION,
    KRN_KIND_DESKTOP,
    &g_krn_fuel,
    krn_cart_init,
    krn_cart_tick,
    krn_cart_render,
    krn_cart_on_key,
    krn_cart_on_mouse,
    krn_theme_color,
    krn_wm_mode,
    krn_wm_tile_rect,
    NULL, NULL, NULL, NULL, NULL,
};
#endif

static EFI_STATUS EFIAPI cartridge_unload(EFI_HANDLE ImageHandle) {
    (void)ImageHandle;
    g_host = NULL;
    return EFI_SUCCESS;
}

EFI_STATUS EFIAPI EfiMain(EFI_HANDLE ImageHandle, EFI_SYSTEM_TABLE *SystemTable) {
    EFI_LOADED_IMAGE_PROTOCOL *li = NULL;
    EFI_STATUS st = SystemTable->BootServices->HandleProtocol(
        ImageHandle, &gEfiLoadedImageProtocolGuid, (void **)&li);
    if (EFI_ERROR(st) || !li || !li->LoadOptions || li->LoadOptionsSize < sizeof(CartridgeBootBlock)) {
        return EFI_INVALID_PARAMETER;
    }
    CartridgeBootBlock *bb = (CartridgeBootBlock *)li->LoadOptions;
    if (bb->magic != KRN_BOOT_MAGIC || !bb->host || bb->host->abi_version != KRN_ABI_VERSION) {
        return EFI_INVALID_PARAMETER;
    }
    g_host = bb->host;
    li->Unload = cartridge_unload;
    bb->vtable = &g_vtable;
    return EFI_SUCCESS;
}
