/*
 * kfoot_sys.c — Thin Wayland + xdg-shell + xkbcommon + FreeType2 + PTY C shim for `kfoot`.
 *
 * Strictly handles OS/Wayland/font structs and syscalls; contains ZERO terminal emulation,
 * ZERO VT100/ANSI parsing, ZERO cell grid state, and ZERO color/pixel blending (all of that
 * lives in Karyon inside `kfoot.krn`).
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <fontconfig/fontconfig.h>
#include <ft2build.h>
#include FT_FREETYPE_H
#include <png.h>
#include <poll.h>
#include <pty.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon.h>

#include "xdg-shell-client-protocol.h"

/* ---- Time ---- */
int64_t kfs_time_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* ---- FreeType2 + Fontconfig Glyph Cache ---- */
static FT_Library g_ft = NULL;
static FT_Face g_face_reg = NULL;
static FT_Face g_face_bold = NULL;
static int64_t g_cell_w = 9;
static int64_t g_cell_h = 18;
static int64_t g_ascender = 14;

#define GLYPH_CACHE_CAP 4096
typedef struct {
    uint64_t key; /* (cp << 1) | bold, 0 = empty (we bias key by +1) */
    uint8_t *alpha;
} GlyphEntry;
static GlyphEntry g_gcache[GLYPH_CACHE_CAP];

static char *find_font_file(const char *pattern_str) {
    FcPattern *pat = FcNameParse((const FcChar8 *)pattern_str);
    if (!pat) return NULL;
    FcConfigSubstitute(NULL, pat, FcMatchPattern);
    FcDefaultSubstitute(pat);
    FcResult res;
    FcPattern *match = FcFontMatch(NULL, pat, &res);
    char *out = NULL;
    if (match) {
        FcChar8 *file = NULL;
        if (FcPatternGetString(match, FC_FILE, 0, &file) == FcResultMatch && file) {
            out = strdup((const char *)file);
        }
        FcPatternDestroy(match);
    }
    FcPatternDestroy(pat);
    return out;
}

int64_t kfs_font_init(int64_t size_pt) {
    if (size_pt < 6 || size_pt > 48) size_pt = 11;
    FcInit();
    if (FT_Init_FreeType(&g_ft) != 0) return 0;

    char *reg_path = find_font_file("JetBrainsMono Nerd Font:style=Regular");
    if (!reg_path) reg_path = find_font_file("monospace:style=Regular");
    char *bold_path = find_font_file("JetBrainsMono Nerd Font:style=Bold");
    if (!bold_path) bold_path = find_font_file("monospace:style=Bold");

    if (!reg_path || FT_New_Face(g_ft, reg_path, 0, &g_face_reg) != 0) {
        free(reg_path);
        free(bold_path);
        return 0;
    }
    FT_Set_Char_Size(g_face_reg, 0, (FT_F26Dot6)(size_pt * 64), 96, 96);

    if (bold_path && FT_New_Face(g_ft, bold_path, 0, &g_face_bold) == 0) {
        FT_Set_Char_Size(g_face_bold, 0, (FT_F26Dot6)(size_pt * 64), 96, 96);
    } else {
        g_face_bold = g_face_reg;
    }
    free(reg_path);
    free(bold_path);

    if (FT_Load_Char(g_face_reg, 'M', FT_LOAD_DEFAULT) == 0) {
        int64_t adv = (g_face_reg->glyph->advance.x + 32) >> 6;
        if (adv > 4) g_cell_w = adv;
    }
    int64_t asc = (g_face_reg->size->metrics.ascender + 32) >> 6;
    int64_t desc = (-g_face_reg->size->metrics.descender + 32) >> 6;
    int64_t h = (g_face_reg->size->metrics.height + 32) >> 6;
    if (asc + desc > h) h = asc + desc;
    if (h < 10) h = 18;
    g_ascender = asc > 0 ? asc : (h * 3) / 4;
    g_cell_h = h;
    return 1;
}

int64_t kfs_cell_w(void) { return g_cell_w; }
int64_t kfs_cell_h(void) { return g_cell_h; }

uint8_t *kfs_glyph_alpha(int64_t cp, int64_t bold) {
    if (cp < 0 || cp > 0x10FFFF) cp = ' ';
    uint64_t key = (((uint64_t)cp << 1) | (bold ? 1ULL : 0ULL)) + 1ULL;
    size_t idx = (size_t)((key * 2654435761ULL) & (GLYPH_CACHE_CAP - 1));
    for (size_t probe = 0; probe < 32; probe++) {
        size_t slot = (idx + probe) & (GLYPH_CACHE_CAP - 1);
        if (g_gcache[slot].key == key) return g_gcache[slot].alpha;
        if (g_gcache[slot].key == 0) {
            idx = slot;
            break;
        }
    }

    size_t sz = (size_t)(g_cell_w * g_cell_h);
    uint8_t *buf = (uint8_t *)calloc(sz, 1);
    FT_Face face = (bold && g_face_bold) ? g_face_bold : g_face_reg;
    if (face && cp != ' ' && cp != 0) {
        FT_UInt gi = FT_Get_Char_Index(face, (FT_ULong)cp);
        if (gi == 0 && face != g_face_reg) {
            face = g_face_reg;
            gi = FT_Get_Char_Index(face, (FT_ULong)cp);
        }
        if (gi != 0 && FT_Load_Glyph(face, gi, FT_LOAD_RENDER) == 0) {
            FT_GlyphSlot gs = face->glyph;
            FT_Bitmap *bm = &gs->bitmap;
            int64_t x0 = gs->bitmap_left;
            int64_t y0 = g_ascender - gs->bitmap_top;
            for (unsigned r = 0; r < bm->rows; r++) {
                int64_t dy = y0 + (int64_t)r;
                if (dy < 0 || dy >= g_cell_h) continue;
                for (unsigned c = 0; c < bm->width; c++) {
                    int64_t dx = x0 + (int64_t)c;
                    if (dx < 0 || dx >= g_cell_w) continue;
                    buf[dy * g_cell_w + dx] = bm->buffer[r * (unsigned)bm->pitch + c];
                }
            }
        }
    }
    if (g_gcache[idx].alpha) free(g_gcache[idx].alpha);
    g_gcache[idx].key = key;
    g_gcache[idx].alpha = buf;
    return buf;
}

/* ---- Keyboard Event Queue ---- */
#define KEYQ_CAP 128
typedef struct {
    int64_t keysym;
    int64_t mods;
    int64_t utf8_len;
    uint8_t utf8[8];
} KeyEvent;

static KeyEvent g_keyq[KEYQ_CAP];
static int g_keyq_head = 0, g_keyq_tail = 0;

static void keyq_push(int64_t sym, int64_t mods, const char *u8, int u8len) {
    int nxt = (g_keyq_tail + 1) % KEYQ_CAP;
    if (nxt == g_keyq_head) return;
    KeyEvent *e = &g_keyq[g_keyq_tail];
    e->keysym = sym;
    e->mods = mods;
    e->utf8_len = u8len > 4 ? 4 : (u8len < 0 ? 0 : u8len);
    memset(e->utf8, 0, sizeof(e->utf8));
    if (e->utf8_len > 0) memcpy(e->utf8, u8, (size_t)e->utf8_len);
    g_keyq_tail = nxt;
}

int64_t kfs_key_pop(int64_t *out_ev) {
    if (g_keyq_head == g_keyq_tail) return 0;
    KeyEvent *e = &g_keyq[g_keyq_head];
    g_keyq_head = (g_keyq_head + 1) % KEYQ_CAP;
    out_ev[0] = e->keysym;
    out_ev[1] = e->mods;
    out_ev[2] = e->utf8_len;
    out_ev[3] = e->utf8[0];
    out_ev[4] = e->utf8[1];
    out_ev[5] = e->utf8[2];
    out_ev[6] = e->utf8[3];
    return 1;
}

/* ---- Wayland + xdg-shell + wl_shm ---- */
static bool g_headless = false;
static struct wl_display *g_dpy = NULL;
static struct wl_registry *g_reg = NULL;
static struct wl_compositor *g_comp = NULL;
static struct wl_shm *g_shm = NULL;
static struct xdg_wm_base *g_wm = NULL;
static struct wl_seat *g_seat = NULL;
static struct wl_keyboard *g_kbd = NULL;
static struct wl_surface *g_surf = NULL;
static struct xdg_surface *g_xdg_surf = NULL;
static struct xdg_toplevel *g_toplevel = NULL;

static struct xkb_context *g_xkb_ctx = NULL;
static struct xkb_keymap *g_xkb_map = NULL;
static struct xkb_state *g_xkb_st = NULL;
static int64_t g_mods = 0;

/* Key repeat state */
static int g_rep_rate = 35;
static int g_rep_delay = 300;
static bool g_rep_active = false;
static KeyEvent g_rep_ev;
static int64_t g_rep_next_ms = 0;

/* Framebuffer */
static int64_t g_win_w = 900;
static int64_t g_win_h = 560;
static int64_t g_pending_w = 0;
static int64_t g_pending_h = 0;
static bool g_configured = false;
static bool g_resized = false;
static bool g_should_close = false;

static struct wl_buffer *g_wl_buf = NULL;
static uint8_t *g_fb = NULL;
static size_t g_fb_size = 0;
static int g_shm_fd = -1;

static void alloc_fb(int64_t w, int64_t h) {
    if (w < 64) w = 64;
    if (h < 64) h = 64;
    size_t sz = (size_t)(w * h * 4);
    if (g_headless) {
        free(g_fb);
        g_fb = (uint8_t *)calloc(sz, 1);
        g_fb_size = sz;
        g_win_w = w;
        g_win_h = h;
        return;
    }
    if (g_wl_buf) { wl_buffer_destroy(g_wl_buf); g_wl_buf = NULL; }
    if (g_fb) { munmap(g_fb, g_fb_size); g_fb = NULL; }
    if (g_shm_fd >= 0) { close(g_shm_fd); g_shm_fd = -1; }

    g_shm_fd = memfd_create("kfoot-shm", MFD_CLOEXEC);
    if (g_shm_fd < 0 || ftruncate(g_shm_fd, (off_t)sz) < 0) return;
    g_fb = (uint8_t *)mmap(NULL, sz, PROT_READ | PROT_WRITE, MAP_SHARED, g_shm_fd, 0);
    if (g_fb == MAP_FAILED) { g_fb = NULL; return; }
    memset(g_fb, 0, sz);
    g_fb_size = sz;

    struct wl_shm_pool *pool = wl_shm_create_pool(g_shm, g_shm_fd, (int32_t)sz);
    g_wl_buf = wl_shm_pool_create_buffer(pool, 0, (int32_t)w, (int32_t)h, (int32_t)(w * 4), WL_SHM_FORMAT_XRGB8888);
    wl_shm_pool_destroy(pool);
    g_win_w = w;
    g_win_h = h;
}

static void kbd_keymap(void *d, struct wl_keyboard *k, uint32_t fmt, int32_t fd, uint32_t sz) {
    (void)d; (void)k;
    if (fmt != WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1) { close(fd); return; }
    char *map_s = (char *)mmap(NULL, sz, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (map_s == MAP_FAILED) return;
    if (g_xkb_st) xkb_state_unref(g_xkb_st);
    if (g_xkb_map) xkb_keymap_unref(g_xkb_map);
    g_xkb_map = xkb_keymap_new_from_string(g_xkb_ctx, map_s, XKB_KEYMAP_FORMAT_TEXT_V1, XKB_KEYMAP_COMPILE_NO_FLAGS);
    munmap(map_s, sz);
    if (g_xkb_map) g_xkb_st = xkb_state_new(g_xkb_map);
}
static void kbd_enter(void *d, struct wl_keyboard *k, uint32_t s, struct wl_surface *sf, struct wl_array *keys) {
    (void)d; (void)k; (void)s; (void)sf; (void)keys;
}
static void kbd_leave(void *d, struct wl_keyboard *k, uint32_t s, struct wl_surface *sf) {
    (void)d; (void)k; (void)s; (void)sf;
    g_rep_active = false;
}
static void kbd_key(void *d, struct wl_keyboard *k, uint32_t ser, uint32_t tm, uint32_t key, uint32_t state) {
    (void)d; (void)k; (void)ser; (void)tm;
    if (!g_xkb_st) return;
    xkb_keycode_t kc = key + 8;
    if (state == WL_KEYBOARD_KEY_STATE_PRESSED) {
        xkb_keysym_t sym = xkb_state_key_get_one_sym(g_xkb_st, kc);
        char u8[8] = {0};
        int n = xkb_state_key_get_utf8(g_xkb_st, kc, u8, sizeof(u8));
        keyq_push((int64_t)sym, g_mods, u8, n);
        if (g_rep_rate > 0 && xkb_keymap_key_repeats(g_xkb_map, kc)) {
            g_rep_active = true;
            g_rep_ev.keysym = (int64_t)sym;
            g_rep_ev.mods = g_mods;
            g_rep_ev.utf8_len = n > 4 ? 4 : (n < 0 ? 0 : n);
            memcpy(g_rep_ev.utf8, u8, (size_t)g_rep_ev.utf8_len);
            g_rep_next_ms = kfs_time_ms() + g_rep_delay;
        }
    } else {
        g_rep_active = false;
    }
}
static void kbd_mods(void *d, struct wl_keyboard *k, uint32_t ser, uint32_t dep, uint32_t lat, uint32_t lck, uint32_t grp) {
    (void)d; (void)k; (void)ser;
    if (!g_xkb_st) return;
    xkb_state_update_mask(g_xkb_st, dep, lat, lck, 0, 0, grp);
    int64_t m = 0;
    if (xkb_state_mod_name_is_active(g_xkb_st, XKB_MOD_NAME_SHIFT, XKB_STATE_MODS_EFFECTIVE) > 0) m |= 1;
    if (xkb_state_mod_name_is_active(g_xkb_st, XKB_MOD_NAME_CTRL,  XKB_STATE_MODS_EFFECTIVE) > 0) m |= 2;
    if (xkb_state_mod_name_is_active(g_xkb_st, XKB_MOD_NAME_ALT,   XKB_STATE_MODS_EFFECTIVE) > 0) m |= 4;
    g_mods = m;
}
static void kbd_repeat(void *d, struct wl_keyboard *k, int32_t rate, int32_t delay) {
    (void)d; (void)k;
    g_rep_rate = rate;
    g_rep_delay = delay;
}
static const struct wl_keyboard_listener g_kbd_l = { kbd_keymap, kbd_enter, kbd_leave, kbd_key, kbd_mods, kbd_repeat };

static void seat_caps(void *d, struct wl_seat *s, uint32_t caps) {
    (void)d;
    if ((caps & WL_SEAT_CAPABILITY_KEYBOARD) && !g_kbd) {
        g_kbd = wl_seat_get_keyboard(s);
        wl_keyboard_add_listener(g_kbd, &g_kbd_l, NULL);
    }
}
static void seat_name(void *d, struct wl_seat *s, const char *n) { (void)d; (void)s; (void)n; }
static const struct wl_seat_listener g_seat_l = { seat_caps, seat_name };

static void wm_ping(void *d, struct xdg_wm_base *wm, uint32_t ser) { (void)d; xdg_wm_base_pong(wm, ser); }
static const struct xdg_wm_base_listener g_wm_l = { wm_ping };

static void xdg_surf_cfg(void *d, struct xdg_surface *xs, uint32_t ser) {
    (void)d;
    xdg_surface_ack_configure(xs, ser);
    if (g_pending_w > 0 && g_pending_h > 0 && (g_pending_w != g_win_w || g_pending_h != g_win_h)) {
        alloc_fb(g_pending_w, g_pending_h);
        g_resized = true;
    } else if (!g_fb) {
        alloc_fb(g_win_w, g_win_h);
    }
    g_configured = true;
}
static const struct xdg_surface_listener g_xdg_surf_l = { xdg_surf_cfg };

static void top_cfg(void *d, struct xdg_toplevel *tl, int32_t w, int32_t h, struct wl_array *st) {
    (void)d; (void)tl; (void)st;
    if (w > 0 && h > 0) { g_pending_w = w; g_pending_h = h; }
}
static void top_close(void *d, struct xdg_toplevel *tl) { (void)d; (void)tl; g_should_close = true; }
static const struct xdg_toplevel_listener g_top_l = { top_cfg, top_close, NULL, NULL };

static void reg_global(void *d, struct wl_registry *r, uint32_t name, const char *iface, uint32_t ver) {
    (void)d; (void)ver;
    if (strcmp(iface, wl_compositor_interface.name) == 0)
        g_comp = wl_registry_bind(r, name, &wl_compositor_interface, 4);
    else if (strcmp(iface, wl_shm_interface.name) == 0)
        g_shm = wl_registry_bind(r, name, &wl_shm_interface, 1);
    else if (strcmp(iface, xdg_wm_base_interface.name) == 0) {
        g_wm = wl_registry_bind(r, name, &xdg_wm_base_interface, 1);
        xdg_wm_base_add_listener(g_wm, &g_wm_l, NULL);
    } else if (strcmp(iface, wl_seat_interface.name) == 0) {
        g_seat = wl_registry_bind(r, name, &wl_seat_interface, 5);
        wl_seat_add_listener(g_seat, &g_seat_l, NULL);
    }
}
static void reg_remove(void *d, struct wl_registry *r, uint32_t n) { (void)d; (void)r; (void)n; }
static const struct wl_registry_listener g_reg_l = { reg_global, reg_remove };

int64_t kfs_is_headless(void) {
    const char *e = getenv("KFOOT_HEADLESS");
    return (e && e[0] == '1') ? 1 : 0;
}

const char *kfs_headless_out(void) {
    const char *e = getenv("KFOOT_HEADLESS_OUT");
    return (e && e[0]) ? e : "kfoot_headless.png";
}

int64_t kfs_win_init(int64_t width, int64_t height, const char *title) {
    g_win_w = width;
    g_win_h = height;
    g_headless = kfs_is_headless() != 0;
    if (g_headless) {
        alloc_fb(width, height);
        return g_fb ? 1 : 0;
    }
    g_dpy = wl_display_connect(NULL);
    if (!g_dpy) return 0;
    g_xkb_ctx = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    g_reg = wl_display_get_registry(g_dpy);
    wl_registry_add_listener(g_reg, &g_reg_l, NULL);
    wl_display_roundtrip(g_dpy);
    if (!g_comp || !g_shm || !g_wm) return 0;

    g_surf = wl_compositor_create_surface(g_comp);
    g_xdg_surf = xdg_wm_base_get_xdg_surface(g_wm, g_surf);
    xdg_surface_add_listener(g_xdg_surf, &g_xdg_surf_l, NULL);
    g_toplevel = xdg_surface_get_toplevel(g_xdg_surf);
    xdg_toplevel_add_listener(g_toplevel, &g_top_l, NULL);
    xdg_toplevel_set_app_id(g_toplevel, "kfoot");
    xdg_toplevel_set_title(g_toplevel, title ? title : "kfoot");
    wl_surface_commit(g_surf);

    while (!g_configured && wl_display_dispatch(g_dpy) != -1) {}
    if (!g_fb) alloc_fb(g_win_w, g_win_h);
    return g_fb ? 1 : 0;
}

int64_t kfs_win_w(void) { return g_win_w; }
int64_t kfs_win_h(void) { return g_win_h; }
uint8_t *kfs_fb_ptr(void) { return g_fb; }
int64_t kfs_win_should_close(void) { return g_should_close ? 1 : 0; }
int64_t kfs_win_resized(void) {
    if (!g_resized) return 0;
    g_resized = false;
    return 1;
}

void kfs_present(int64_t x, int64_t y, int64_t w, int64_t h) {
    if (g_headless || !g_surf || !g_wl_buf) return;
    wl_surface_attach(g_surf, g_wl_buf, 0, 0);
    wl_surface_damage_buffer(g_surf, (int32_t)x, (int32_t)y, (int32_t)w, (int32_t)h);
    wl_surface_commit(g_surf);
    wl_display_flush(g_dpy);
}

int64_t kfs_save_png(const char *path) {
    if (!g_fb || !path) return 0;
    FILE *fp = fopen(path, "wb");
    if (!fp) return 0;
    png_structp png = png_create_write_struct(PNG_LIBPNG_VER_STRING, NULL, NULL, NULL);
    png_infop info = png ? png_create_info_struct(png) : NULL;
    if (!png || !info || setjmp(png_jmpbuf(png))) {
        if (png) png_destroy_write_struct(&png, info ? &info : NULL);
        fclose(fp);
        return 0;
    }
    png_init_io(png, fp);
    png_set_IHDR(png, info, (png_uint_32)g_win_w, (png_uint_32)g_win_h, 8,
                 PNG_COLOR_TYPE_RGB, PNG_INTERLACE_NONE, PNG_COMPRESSION_TYPE_DEFAULT, PNG_FILTER_TYPE_DEFAULT);
    png_write_info(png, info);
    uint8_t *row = (uint8_t *)malloc((size_t)(g_win_w * 3));
    for (int64_t y = 0; y < g_win_h; y++) {
        const uint8_t *src = g_fb + y * g_win_w * 4;
        for (int64_t x = 0; x < g_win_w; x++) {
            row[x * 3 + 0] = src[x * 4 + 2]; /* R */
            row[x * 3 + 1] = src[x * 4 + 1]; /* G */
            row[x * 3 + 2] = src[x * 4 + 0]; /* B */
        }
        png_write_row(png, row);
    }
    free(row);
    png_write_end(png, NULL);
    png_destroy_write_struct(&png, &info);
    fclose(fp);
    return 1;
}

/* ---- Linux PTY ---- */
static int g_pty_fd = -1;
static pid_t g_child_pid = -1;

int64_t kfs_pty_spawn(int64_t cols, int64_t rows) {
    struct winsize ws = { .ws_row = (unsigned short)rows, .ws_col = (unsigned short)cols,
                          .ws_xpixel = (unsigned short)g_win_w, .ws_ypixel = (unsigned short)g_win_h };
    pid_t pid = forkpty(&g_pty_fd, NULL, NULL, &ws);
    if (pid < 0) return 0;
    if (pid == 0) {
        setenv("TERM", "xterm-256color", 1);
        setenv("COLORTERM", "truecolor", 1);
        const char *cmd = getenv("KFOOT_CMD");
        if (cmd && cmd[0]) {
            execl("/bin/sh", "sh", "-c", cmd, (char *)NULL);
        } else {
            const char *sh = getenv("SHELL");
            if (!sh || !sh[0]) sh = "/bin/bash";
            execl(sh, sh, (char *)NULL);
        }
        _exit(127);
    }
    g_child_pid = pid;
    int fl = fcntl(g_pty_fd, F_GETFL, 0);
    fcntl(g_pty_fd, F_SETFL, fl | O_NONBLOCK);
    return 1;
}

void kfs_pty_resize(int64_t cols, int64_t rows) {
    if (g_pty_fd < 0) return;
    struct winsize ws = { .ws_row = (unsigned short)rows, .ws_col = (unsigned short)cols,
                          .ws_xpixel = (unsigned short)g_win_w, .ws_ypixel = (unsigned short)g_win_h };
    ioctl(g_pty_fd, TIOCSWINSZ, &ws);
}

int64_t kfs_pty_read(uint8_t *buf, int64_t cap) {
    if (g_pty_fd < 0) return -1;
    ssize_t n = read(g_pty_fd, buf, (size_t)cap);
    if (n > 0) return (int64_t)n;
    if (n == 0) return -1;
    if (errno == EAGAIN || errno == EWOULDBLOCK) return 0;
    return -1;
}

int64_t kfs_pty_write(const uint8_t *buf, int64_t len) {
    if (g_pty_fd < 0 || len <= 0) return 0;
    ssize_t n = write(g_pty_fd, buf, (size_t)len);
    return n > 0 ? (int64_t)n : 0;
}

int64_t kfs_pty_alive(void) {
    if (g_child_pid <= 0) return 0;
    int st = 0;
    pid_t r = waitpid(g_child_pid, &st, WNOHANG);
    if (r == g_child_pid) { g_child_pid = -1; return 0; }
    return 1;
}

int64_t kfs_poll(int64_t timeout_ms) {
    if (!g_headless && g_dpy) {
        while (wl_display_prepare_read(g_dpy) != 0)
            wl_display_dispatch_pending(g_dpy);
        wl_display_flush(g_dpy);
    }

    if (g_rep_active && g_rep_rate > 0) {
        int64_t rem = g_rep_next_ms - kfs_time_ms();
        if (rem < 0) rem = 0;
        if (rem < timeout_ms) timeout_ms = rem;
    }

    struct pollfd fds[2];
    nfds_t nf = 0;
    int wl_idx = -1, pty_idx = -1;
    if (!g_headless && g_dpy) {
        wl_idx = (int)nf;
        fds[nf].fd = wl_display_get_fd(g_dpy);
        fds[nf].events = POLLIN;
        nf++;
    }
    if (g_pty_fd >= 0) {
        pty_idx = (int)nf;
        fds[nf].fd = g_pty_fd;
        fds[nf].events = POLLIN;
        nf++;
    }

    int rc = poll(fds, nf, (int)timeout_ms);
    if (!g_headless && g_dpy) {
        if (rc > 0 && wl_idx >= 0 && (fds[wl_idx].revents & POLLIN)) {
            wl_display_read_events(g_dpy);
            wl_display_dispatch_pending(g_dpy);
        } else {
            wl_display_cancel_read(g_dpy);
        }
        if (g_rep_active && g_rep_rate > 0 && kfs_time_ms() >= g_rep_next_ms) {
            keyq_push(g_rep_ev.keysym, g_rep_ev.mods, (const char *)g_rep_ev.utf8, (int)g_rep_ev.utf8_len);
            g_rep_next_ms = kfs_time_ms() + (1000 / g_rep_rate);
        }
    }
    if (rc > 0 && pty_idx >= 0 && (fds[pty_idx].revents & (POLLIN | POLLHUP))) return 1;
    return rc > 0 ? 2 : 0;
}

void kfs_cleanup(void) {
    if (g_pty_fd >= 0) { close(g_pty_fd); g_pty_fd = -1; }
    if (g_child_pid > 0) { kill(g_child_pid, SIGHUP); waitpid(g_child_pid, NULL, WNOHANG); g_child_pid = -1; }
    if (!g_headless && g_dpy) {
        if (g_wl_buf) wl_buffer_destroy(g_wl_buf);
        if (g_fb) munmap(g_fb, g_fb_size);
        if (g_shm_fd >= 0) close(g_shm_fd);
        if (g_toplevel) xdg_toplevel_destroy(g_toplevel);
        if (g_xdg_surf) xdg_surface_destroy(g_xdg_surf);
        if (g_surf) wl_surface_destroy(g_surf);
        if (g_kbd) wl_keyboard_destroy(g_kbd);
        if (g_seat) wl_seat_destroy(g_seat);
        if (g_wm) xdg_wm_base_destroy(g_wm);
        if (g_shm) wl_shm_destroy(g_shm);
        if (g_comp) wl_compositor_destroy(g_comp);
        if (g_reg) wl_registry_destroy(g_reg);
        if (g_xkb_st) xkb_state_unref(g_xkb_st);
        if (g_xkb_map) xkb_keymap_unref(g_xkb_map);
        if (g_xkb_ctx) xkb_context_unref(g_xkb_ctx);
        wl_display_disconnect(g_dpy);
    } else if (g_fb) {
        free(g_fb);
    }
    for (int i = 0; i < GLYPH_CACHE_CAP; i++) free(g_gcache[i].alpha);
    if (g_face_bold && g_face_bold != g_face_reg) FT_Done_Face(g_face_bold);
    if (g_face_reg) FT_Done_Face(g_face_reg);
    if (g_ft) FT_Done_FreeType(g_ft);
}
