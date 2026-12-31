#ifndef KARYON_CARTRIDGE_ABI_H
#define KARYON_CARTRIDGE_ABI_H

#include <stdint.h>

#define KRN_ABI_VERSION  2ULL
#define KRN_BOOT_MAGIC   0x4B524E424F4F5432ULL  /* "KRNBOOT2" */

/* Cartridge kinds */
#define KRN_KIND_DESKTOP 0ULL
#define KRN_KIND_APP     1ULL
#define KRN_KIND_KERNEL  2ULL

/* Persistent state arena sizes */
#define KRN_STATE_SLOTS        4096   /* 32 KB for OS desktop cartridge */
#define KRN_APP_STATE_SLOTS    2048   /* 16 KB per floating app cartridge */
#define KRN_KERNEL_STATE_SLOTS 4096   /* 32 KB for hot-reloadable Karyon microkernel */

/* Host stat IDs queryable from Karyon via (host_stat id) */
#define KRN_STAT_GEN          0
#define KRN_STAT_RELOADS      1
#define KRN_STAT_ROLLBACKS    2
#define KRN_STAT_UPTIME_MS    3
#define KRN_STAT_FPS          4
#define KRN_STAT_PROBATION    5
#define KRN_STAT_LAST_FAULT   6
#define KRN_STAT_MERKLE_LO    7
#define KRN_STAT_MERKLE_HI    8
#define KRN_STAT_NUM_FNS      9
#define KRN_STAT_PE_BYTES     10
#define KRN_STAT_OVERLAY_B    11
#define KRN_STAT_RTC_HMS      12
#define KRN_STAT_MOUSE_X      13
#define KRN_STAT_MOUSE_Y      14
#define KRN_STAT_MOUSE_BTN    15
#define KRN_STAT_APP_COUNT    16

typedef struct {
    uint64_t abi_version;
    void*   (*calloc_fn)(int64_t count, int64_t elem_size);
    void    (*free_fn)(void *ptr);
    void    (*log_str)(const char *s);
    void    (*log_i64)(int64_t v);
    void    (*log_f64)(double v);
    void    (*on_contract_trap)(const char *kind, const char *fn, const char *expr);
    void    (*on_timeout)(void);
    int64_t (*time_ms)(void);
    void    (*reboot)(void);
    void    (*shutdown)(void);
    int64_t (*glyph_row)(int64_t ch, int64_t row);
    int64_t (*get_stat)(int64_t stat_id);
    int64_t (*get_merkle_char)(int64_t idx);
    void    (*open_tool)(int64_t tool_id);
    /* Kernel scissor-clipped drawing primitives (clips every pixel to active window client rect!) */
    void    (*fill_rect)(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                         int64_t x, int64_t y, int64_t rw, int64_t rh, int64_t rgb);
    void    (*draw_rect)(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                         int64_t x, int64_t y, int64_t rw, int64_t rh, int64_t rgb);
    void    (*draw_line)(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                         int64_t x0, int64_t y0, int64_t x1, int64_t y1, int64_t rgb);
    void    (*fill_circle)(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                           int64_t cx, int64_t cy, int64_t r, int64_t rgb);
    void    (*draw_char)(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                         int64_t x, int64_t y, int64_t ch, int64_t fg_rgb, int64_t bg_rgb);
    void    (*draw_str)(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                        int64_t x, int64_t y, const char *s, int64_t fg_rgb, int64_t bg_rgb);
    void    (*draw_int)(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                        int64_t x, int64_t y, int64_t val, int64_t fg_rgb, int64_t bg_rgb);
    void    (*draw_button)(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                           int64_t x, int64_t y, int64_t bw, int64_t bh,
                           const char *label, int64_t bg_rgb, int64_t fg_rgb);
    /* Real-time AST execution tracing & introspection (read-only for Karyon apps!) */
    int64_t *trace_frame_ptr;
    int64_t *trace_input_ptr;
    int64_t (*ast_info)(int64_t target, int64_t query, int64_t idx);
    void    (*draw_ast_str)(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                            int64_t x, int64_t y, int64_t packed_tki, int64_t fg_rgb, int64_t bg_rgb);
    /* Minimal Immutable UEFI HAL primitives called by pure-Karyon microkernel (kernel.krn) */
    void    (*hal_set_clip)(int64_t x, int64_t y, int64_t w, int64_t h);
    int64_t (*hal_run_desktop)(int64_t dt_ms, int64_t frame_num);
    int64_t (*hal_wm_tile_rect)(int64_t idx, int64_t total, int64_t dw, int64_t dh, int64_t field);
    int64_t (*hal_theme_color)(int64_t id);
    void    (*hal_render_win_body)(int64_t kind, int64_t app_slot, int64_t wx, int64_t wy,
                                   int64_t ww, int64_t wh, int64_t focused, int64_t frame_num);
    void    (*hal_draw_win_title)(uint8_t *fb, int64_t stride, int64_t fb_w, int64_t fb_h,
                                  int64_t x, int64_t y, int64_t packed_ks, int64_t max_chars, int64_t fg);
    void    (*hal_dispatch_mouse)(int64_t kind, int64_t app_slot, int64_t lx, int64_t ly,
                                  int64_t btn, int64_t clicked);
    void    (*hal_dispatch_key)(int64_t kind, int64_t app_slot, int64_t ch, int64_t scan);
    int64_t (*hal_fault_hud)(int64_t mode, int64_t bx, int64_t by);
    /* Minimal System I/O Bank & Compiler Syscalls (used by pure-Karyon agent.krn & editor.krn) */
    int64_t (*buf_byte)(int64_t bank, int64_t idx, int64_t val);
    int64_t (*buf_cstr)(int64_t bank, int64_t mode, int64_t pos, const char *s);
    int64_t (*sys_exec)(int64_t op, int64_t p1, int64_t p2);
} HostApi;

typedef struct {
    uint64_t abi_version;
    uint64_t kind;           /* KRN_KIND_DESKTOP or KRN_KIND_APP */
    int64_t *fuel_ptr;

    /* Desktop cartridge entrypoints (kind == KRN_KIND_DESKTOP) */
    void    (*init)(int64_t *state, int64_t w, int64_t h);
    void    (*tick)(int64_t *state, int64_t dt_ms, int64_t frame_num);
    void    (*render)(int64_t *state, uint8_t *fb_bytes, int64_t w, int64_t h, int64_t stride_px);
    void    (*on_key)(int64_t *state, int64_t key_char, int64_t scan_code);
    void    (*on_mouse)(int64_t *state, int64_t mx, int64_t my, int64_t btn, int64_t clicked);
    int64_t (*theme_color)(int64_t color_id);
    int64_t (*wm_mode)(int64_t *state);
    int64_t (*wm_tile_rect)(int64_t idx, int64_t total, int64_t dw, int64_t dh, int64_t field);

    /* Floating App cartridge entrypoints (kind == KRN_KIND_APP) */
    void    (*app_init)(int64_t *state, int64_t ww, int64_t wh);
    void    (*app_tick)(int64_t *state, int64_t dt_ms, int64_t frame_num);
    void    (*app_render)(int64_t *state, uint8_t *fb_bytes, int64_t stride_px,
                          int64_t fb_w, int64_t fb_h, int64_t wx, int64_t wy, int64_t ww, int64_t wh);
    void    (*app_on_key)(int64_t *state, int64_t key_char, int64_t scan_code);
    void    (*app_on_mouse)(int64_t *state, int64_t lx, int64_t ly, int64_t btn, int64_t clicked);

    /* Hot-Reloadable Pure-Karyon Microkernel entrypoints (kind == KRN_KIND_KERNEL) */
    void    (*kern_init)(int64_t *kstate, int64_t fb_w, int64_t fb_h);
    void    (*kern_on_mouse)(int64_t *kstate, int64_t mx, int64_t my, int64_t btn, int64_t clicked);
    void    (*kern_on_key)(int64_t *kstate, int64_t ch, int64_t scan);
    void    (*kern_render)(int64_t *kstate, uint8_t *fb_bytes, int64_t stride_px,
                           int64_t fb_w, int64_t fb_h, int64_t dt_ms, int64_t frame_num);
    int64_t (*kern_open_win)(int64_t *kstate, int64_t kind, int64_t app_slot, int64_t ww, int64_t wh);
    int64_t (*kern_win_info)(int64_t *kstate, int64_t kind, int64_t app_slot, int64_t field);
} CartridgeVTable;

typedef struct {
    uint64_t         magic;
    HostApi         *host;
    CartridgeVTable *vtable;
} CartridgeBootBlock;

#endif /* KARYON_CARTRIDGE_ABI_H */
