/*
 * supervisor.c — KaryonOS v2 Immutable UEFI Supervisor (BOOTX64.EFI)
 *
 * Picotron-style malleable UEFI fantasy workstation supervisor:
 *  - UEFI GOP 1024x768 double-buffered framebuffer
 *  - UEFI Absolute Pointer (USB tablet) + Simple Pointer mouse & crisp pixel cursor
 *  - Draggable floating Window Manager with Z-order, click-to-focus, close [x]
 *  - Slot 0: Malleable Karyon Desktop OS Cartridge (wallpaper, icons, tooltray, theme)
 *  - Slots 1..6: Up to 6 simultaneous hot-loadable Karyon Desktop App Cartridges
 *  - Built-in draggable OS Live Code Editor (browse/unfold/edit/patch OS from inside OS!)
 *  - Built-in draggable Karyon Agent Window (chat with DeepSeek v4.1 Flash to build apps!)
 *  - Full x86_64 IDT (#DE/#UD/#GP/#PF) + Contract + Watchdog + SHA-256 Safe Recovery
 *  - Bidirectional COM3 (0x3E8) bridge to host_bridge.py (KRNL / KMSG / @REQ)
 */

#include "efi_defs.h"
#include "cartridge_abi.h"
#include "sha256_min.h"
#include "kex.h"
#include "font8x16.h"

int _fltused = 1;

/* -------------------------------------------------------------------------
 * Freestanding memory & string primitives
 * ------------------------------------------------------------------------- */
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

int memcmp(const void *a, const void *b, size_t n) {
    const uint8_t *x = (const uint8_t *)a, *y = (const uint8_t *)b;
    for (size_t i = 0; i < n; i++) {
        if (x[i] != y[i]) return (int)x[i] - (int)y[i];
    }
    return 0;
}

static size_t k_strlen(const char *s) {
    size_t n = 0;
    while (s && s[n]) n++;
    return n;
}

static void k_strcpy_cap(char *dst, const char *src, size_t cap) {
    if (cap == 0) return;
    size_t i = 0;
    if (src) {
        while (src[i] && i + 1 < cap) { dst[i] = src[i]; i++; }
    }
    dst[i] = 0;
}

/* -------------------------------------------------------------------------
 * x86_64 Port I/O & 16550 UART (COM1=0x3F8 logs, COM3=0x3E8 bridge)
 * ------------------------------------------------------------------------- */
#define COM1_PORT 0x3F8
#define COM3_PORT 0x3E8

static inline void outb(uint16_t port, uint8_t val) {
    __asm__ volatile("outb %0, %1" : : "a"(val), "Nd"(port));
}
static inline uint8_t inb(uint16_t port) {
    uint8_t val;
    __asm__ volatile("inb %1, %0" : "=a"(val) : "Nd"(port));
    return val;
}

static void uart_init(uint16_t base) {
    outb(base + 1, 0x00);
    outb(base + 3, 0x80);
    outb(base + 0, 0x01);
    outb(base + 1, 0x00);
    outb(base + 3, 0x03);
    outb(base + 2, 0xC7);
    outb(base + 4, 0x0B);
}

static void uart_putc(uint16_t base, char c) {
    for (int i = 0; i < 100000; i++) {
        if (inb(base + 5) & 0x20) break;
    }
    outb(base, (uint8_t)c);
}

static void uart_puts(uint16_t base, const char *s) {
    if (!s) return;
    while (*s) {
        if (*s == '\n') uart_putc(base, '\r');
        uart_putc(base, *s++);
    }
}

static void uart_puts_json_escaped(uint16_t base, const char *s) {
    if (!s) return;
    while (*s) {
        char c = *s++;
        if (c == '"' || c == '\\') { uart_putc(base, '\\'); uart_putc(base, c); }
        else if (c == '\n') { uart_putc(base, '\\'); uart_putc(base, 'n'); }
        else if (c == '\r') { /* skip */ }
        else if (c == '\t') { uart_putc(base, ' '); uart_putc(base, ' '); }
        else if ((unsigned char)c >= 32) { uart_putc(base, c); }
    }
}

static void uart_put_i64(uint16_t base, int64_t v) {
    char buf[32];
    int i = 0;
    uint64_t u;
    if (v < 0) {
        uart_putc(base, '-');
        u = (uint64_t)(-(v + 1)) + 1ULL;
    } else {
        u = (uint64_t)v;
    }
    if (u == 0) { uart_putc(base, '0'); return; }
    while (u > 0) { buf[i++] = (char)('0' + (u % 10)); u /= 10; }
    while (i > 0) uart_putc(base, buf[--i]);
}

static int uart_try_getc(uint16_t base, uint8_t *out) {
    if (inb(base + 5) & 0x01) {
        *out = inb(base);
        return 1;
    }
    return 0;
}

static inline uint64_t rdtsc_now(void) {
    uint32_t lo, hi;
    __asm__ volatile("rdtsc" : "=a"(lo), "=d"(hi));
    return ((uint64_t)hi << 32) | lo;
}

/* -------------------------------------------------------------------------
 * x86_64 Recovery Context (setjmp / longjmp) + IDT Exception Hooks
 * ------------------------------------------------------------------------- */
#define FAULT_NONE          0
#define FAULT_CONTRACT      1
#define FAULT_CPU_EXCEPTION 2
#define FAULT_TIMEOUT       3
#define FAULT_VERIFY        4
#define FAULT_STORE         5

typedef struct {
    uint64_t rbx, rbp, rdi, rsi, r12, r13, r14, r15, rsp, rip;
} KrnJmpBuf;

__attribute__((naked))
static int krn_setjmp(KrnJmpBuf *buf) {
    __asm__ volatile(
        "movq %rbx,  0(%rcx)\n"
        "movq %rbp,  8(%rcx)\n"
        "movq %rdi, 16(%rcx)\n"
        "movq %rsi, 24(%rcx)\n"
        "movq %r12, 32(%rcx)\n"
        "movq %r13, 40(%rcx)\n"
        "movq %r14, 48(%rcx)\n"
        "movq %r15, 56(%rcx)\n"
        "leaq 8(%rsp), %rax\n"
        "movq %rax, 64(%rcx)\n"
        "movq (%rsp), %rax\n"
        "movq %rax, 72(%rcx)\n"
        "xorl %eax, %eax\n"
        "ret\n"
    );
}

__attribute__((naked, noreturn, used))
void krn_longjmp(KrnJmpBuf *buf, int val) {
    __asm__ volatile(
        "movl %edx, %eax\n"
        "testl %eax, %eax\n"
        "jnz 1f\n"
        "movl $1, %eax\n"
        "1:\n"
        "movq  0(%rcx), %rbx\n"
        "movq  8(%rcx), %rbp\n"
        "movq 16(%rcx), %rdi\n"
        "movq 24(%rcx), %rsi\n"
        "movq 32(%rcx), %r12\n"
        "movq 40(%rcx), %r13\n"
        "movq 48(%rcx), %r14\n"
        "movq 56(%rcx), %r15\n"
        "movq 64(%rcx), %rsp\n"
        "jmpq *72(%rcx)\n"
    );
}

typedef struct __attribute__((packed)) {
    uint16_t offset_low;
    uint16_t selector;
    uint8_t  ist;
    uint8_t  type_attr;
    uint16_t offset_mid;
    uint32_t offset_high;
    uint32_t zero;
} IdtEntry64;

typedef struct __attribute__((packed)) {
    uint16_t limit;
    uint64_t base;
} IdtPtr64;

static IdtEntry64 g_custom_idt[256] __attribute__((aligned(4096)));
static IdtPtr64   g_orig_idtr;
volatile uint64_t g_orig_isr_de = 0;
volatile uint64_t g_orig_isr_ud = 0;
volatile uint64_t g_orig_isr_gp = 0;
volatile uint64_t g_orig_isr_pf = 0;

volatile uint64_t g_in_cartridge = 0;
volatile uint64_t g_in_kernel = 0;
volatile uint64_t g_exc_from_kernel = 0;
volatile uint64_t g_exc_vector = 0;
volatile uint64_t g_exc_err = 0;
volatile uint64_t g_exc_rip = 0;
volatile uint64_t g_exc_cr2 = 0;
KrnJmpBuf         g_recovery_jmp;
KrnJmpBuf         g_kernel_jmp;

__attribute__((naked, used))
void supervisor_exc_landing(void) {
    __asm__ volatile(
        "cmpq $0, g_exc_from_kernel(%rip)\n"
        "jne 1f\n"
        "leaq g_recovery_jmp(%rip), %rcx\n"
        "movl $2, %edx\n"
        "jmp krn_longjmp\n"
        "1:\n"
        "leaq g_kernel_jmp(%rip), %rcx\n"
        "movl $2, %edx\n"
        "jmp krn_longjmp\n"
    );
}

__attribute__((naked))
static void isr_de(void) {
    __asm__ volatile(
        "cmpq $0, g_in_cartridge(%rip)\n"
        "jne 2f\n"
        "cmpq $0, g_in_kernel(%rip)\n"
        "je 1f\n"
        "movq $1, g_exc_from_kernel(%rip)\n"
        "movq $0, g_in_kernel(%rip)\n"
        "jmp 3f\n"
        "2:\n"
        "movq $0, g_exc_from_kernel(%rip)\n"
        "movq $0, g_in_cartridge(%rip)\n"
        "3:\n"
        "movq $0, g_exc_vector(%rip)\n"
        "movq $0, g_exc_err(%rip)\n"
        "movq (%rsp), %rax\n"
        "movq %rax, g_exc_rip(%rip)\n"
        "leaq supervisor_exc_landing(%rip), %rax\n"
        "movq %rax, (%rsp)\n"
        "iretq\n"
        "1:\n"
        "jmpq *g_orig_isr_de(%rip)\n"
    );
}

__attribute__((naked))
static void isr_ud(void) {
    __asm__ volatile(
        "cmpq $0, g_in_cartridge(%rip)\n"
        "jne 2f\n"
        "cmpq $0, g_in_kernel(%rip)\n"
        "je 1f\n"
        "movq $1, g_exc_from_kernel(%rip)\n"
        "movq $0, g_in_kernel(%rip)\n"
        "jmp 3f\n"
        "2:\n"
        "movq $0, g_exc_from_kernel(%rip)\n"
        "movq $0, g_in_cartridge(%rip)\n"
        "3:\n"
        "movq $6, g_exc_vector(%rip)\n"
        "movq $0, g_exc_err(%rip)\n"
        "movq (%rsp), %rax\n"
        "movq %rax, g_exc_rip(%rip)\n"
        "leaq supervisor_exc_landing(%rip), %rax\n"
        "movq %rax, (%rsp)\n"
        "iretq\n"
        "1:\n"
        "jmpq *g_orig_isr_ud(%rip)\n"
    );
}

__attribute__((naked))
static void isr_gp(void) {
    __asm__ volatile(
        "cmpq $0, g_in_cartridge(%rip)\n"
        "jne 2f\n"
        "cmpq $0, g_in_kernel(%rip)\n"
        "je 1f\n"
        "movq $1, g_exc_from_kernel(%rip)\n"
        "movq $0, g_in_kernel(%rip)\n"
        "jmp 3f\n"
        "2:\n"
        "movq $0, g_exc_from_kernel(%rip)\n"
        "movq $0, g_in_cartridge(%rip)\n"
        "3:\n"
        "movq $13, g_exc_vector(%rip)\n"
        "popq %rax\n"
        "movq %rax, g_exc_err(%rip)\n"
        "movq (%rsp), %rax\n"
        "movq %rax, g_exc_rip(%rip)\n"
        "leaq supervisor_exc_landing(%rip), %rax\n"
        "movq %rax, (%rsp)\n"
        "iretq\n"
        "1:\n"
        "jmpq *g_orig_isr_gp(%rip)\n"
    );
}

__attribute__((naked))
static void isr_pf(void) {
    __asm__ volatile(
        "cmpq $0, g_in_cartridge(%rip)\n"
        "jne 2f\n"
        "cmpq $0, g_in_kernel(%rip)\n"
        "je 1f\n"
        "movq $1, g_exc_from_kernel(%rip)\n"
        "movq $0, g_in_kernel(%rip)\n"
        "jmp 3f\n"
        "2:\n"
        "movq $0, g_exc_from_kernel(%rip)\n"
        "movq $0, g_in_cartridge(%rip)\n"
        "3:\n"
        "movq $14, g_exc_vector(%rip)\n"
        "popq %rax\n"
        "movq %rax, g_exc_err(%rip)\n"
        "movq %cr2, %rax\n"
        "movq %rax, g_exc_cr2(%rip)\n"
        "movq (%rsp), %rax\n"
        "movq %rax, g_exc_rip(%rip)\n"
        "leaq supervisor_exc_landing(%rip), %rax\n"
        "movq %rax, (%rsp)\n"
        "iretq\n"
        "1:\n"
        "jmpq *g_orig_isr_pf(%rip)\n"
    );
}

static uint64_t idt_get_addr(const IdtEntry64 *e) {
    return ((uint64_t)e->offset_low) |
           ((uint64_t)e->offset_mid << 16) |
           ((uint64_t)e->offset_high << 32);
}

static void idt_set_addr(IdtEntry64 *e, uint64_t addr) {
    e->offset_low  = (uint16_t)(addr & 0xFFFF);
    e->offset_mid  = (uint16_t)((addr >> 16) & 0xFFFF);
    e->offset_high = (uint32_t)((addr >> 32) & 0xFFFFFFFF);
}

static void install_idt_hooks(void) {
    __asm__ volatile("sidt %0" : "=m"(g_orig_idtr));
    size_t copy_bytes = (size_t)g_orig_idtr.limit + 1;
    if (copy_bytes > sizeof(g_custom_idt)) copy_bytes = sizeof(g_custom_idt);
    memset(g_custom_idt, 0, sizeof(g_custom_idt));
    memcpy(g_custom_idt, (const void *)g_orig_idtr.base, copy_bytes);

    g_orig_isr_de = idt_get_addr(&g_custom_idt[0]);
    g_orig_isr_ud = idt_get_addr(&g_custom_idt[6]);
    g_orig_isr_gp = idt_get_addr(&g_custom_idt[13]);
    g_orig_isr_pf = idt_get_addr(&g_custom_idt[14]);

    idt_set_addr(&g_custom_idt[0],  (uint64_t)(uintptr_t)isr_de);
    idt_set_addr(&g_custom_idt[6],  (uint64_t)(uintptr_t)isr_ud);
    idt_set_addr(&g_custom_idt[13], (uint64_t)(uintptr_t)isr_gp);
    idt_set_addr(&g_custom_idt[14], (uint64_t)(uintptr_t)isr_pf);

    IdtPtr64 new_idtr;
    new_idtr.limit = sizeof(g_custom_idt) - 1;
    new_idtr.base  = (uint64_t)(uintptr_t)g_custom_idt;
    __asm__ volatile("lidt %0" : : "m"(new_idtr));
}

/* -------------------------------------------------------------------------
 * Global Supervisor, Pointer, Multi-App & Window Manager State
 * ------------------------------------------------------------------------- */
static EFI_HANDLE        g_image_handle = NULL;
static EFI_SYSTEM_TABLE *g_st = NULL;
static EFI_BOOT_SERVICES *g_bs = NULL;
static EFI_GRAPHICS_OUTPUT_PROTOCOL  *g_gop = NULL;
static EFI_ABSOLUTE_POINTER_PROTOCOL *g_abs_ptr = NULL;
static EFI_SIMPLE_POINTER_PROTOCOL   *g_rel_ptr = NULL;

static uint32_t *g_fb_hw = NULL;
static uint32_t *g_fb_back = NULL;
static int64_t   g_fb_w = 0;
static int64_t   g_fb_h = 0;
static int64_t   g_fb_stride = 0;

/* Mouse state (hardware USB-tablet/PS2 + optional synthetic demo channel) */
static int64_t g_mx = 512, g_my = 384;
static int64_t g_mbtn = 0, g_prev_mbtn = 0;
static int     g_mclicked = 0, g_mreleased = 0;
static int     g_syn_mouse_pending = 0;
static int64_t g_syn_mx = 512, g_syn_my = 384, g_syn_mbtn = 0;

/* Desktop OS Persistent State Arena + Backup */
static int64_t g_live_state[KRN_STATE_SLOTS];
static int64_t g_backup_state[KRN_STATE_SLOTS];

typedef struct {
    EFI_HANDLE       handle;
    KrnModule       *krn_mod;      /* A self-carrying KEX module, or NULL for legacy PE */
    CartridgeVTable *vtable;
    uint8_t         *pe_buf;
    size_t           pe_size;
    char             merkle[65];
    char             module[48];
    int64_t          num_fns;
    int64_t          pe_bytes;
    int64_t          overlay_bytes;
} LoadedCartridge;

static int cart_valid(const LoadedCartridge *c) { return c && c->vtable != NULL; }
static int cart_same(const LoadedCartridge *a, const LoadedCartridge *b) { return a->vtable == b->vtable; }

static LoadedCartridge g_active        = {0};
static LoadedCartridge g_good          = {0};
static LoadedCartridge g_kernel_active = {0};
static LoadedCartridge g_kernel_good   = {0};
static int64_t         g_kstate[KRN_KERNEL_STATE_SLOTS];
static int64_t         g_kbackup[KRN_KERNEL_STATE_SLOTS];
static int64_t         g_kernel_probation = 0;

/* Dynamic Floating Karyon App Slots (0..5 user apps, 6=Agent.krn, 7=Editor.krn) */
#define MAX_APPS        8
#define APP_SLOT_AGENT  6
#define APP_SLOT_EDITOR 7
typedef struct {
    int             in_use;
    int             probation;
    LoadedCartridge active;
    LoadedCartridge good;
    int64_t         state[KRN_APP_STATE_SLOTS];
    int64_t         backup[KRN_APP_STATE_SLOTS];
    char            name[24];      /* canonical lowercase app key: calc, paint, agent, editor, ... */
    char            title[32];
} AppSlot;

static AppSlot g_apps[MAX_APPS];

/* Window kind IDs shared with pure-Karyon kernel.krn (NO C window table!) */
#define WIN_APP     3
#define TITLE_H     24

/* Live Theme Colors queried from desktop.krn (Cedar & Sage Dusk defaults) */
static uint32_t g_th_title_act = 0x3D7A6E;
static uint32_t g_th_title_in  = 0x7A8F87;
static uint32_t g_th_win_bg    = 0xF7F2E7;
static uint32_t g_th_ink       = 0x202F2B;
static uint32_t g_th_code_bg   = 0x1A2623;
static uint32_t g_th_code_fg   = 0xF2ECE1;
static uint32_t g_th_accent    = 0xD96B43;

/* Minimal Supervisor I/O Byte Banks (bounds-checked; parsed 100% by pure-Karyon agent.krn / editor.krn!) */
typedef struct {
    uint8_t *data;
    size_t   cap;
    size_t   len;
    int      ready;
} IoBank;

static uint8_t g_bank0_rx[65536];
static uint8_t g_bank1_tx[65536];
static uint8_t g_bank2_code[KRNC_SRC_CAP];
static uint8_t g_bank3_arg1[64];
static uint8_t g_bank4_arg2[64];
static uint8_t g_bank5_res[16384];
static uint8_t g_bank6_log[4096];
static uint8_t g_bank7_str[256];
/* Keep the editor's unsaved draft and labels separate from agent commands. */
static uint8_t g_bank8_draft[KRNC_SRC_CAP], g_bank9_label[48];
static char g_draft_hash[65], g_draft_stem[9];

static IoBank g_io_banks[] = {
    { g_bank0_rx,   sizeof(g_bank0_rx),   0, 0 },
    { g_bank1_tx,   sizeof(g_bank1_tx),   0, 0 },
    { g_bank2_code, sizeof(g_bank2_code), 0, 0 },
    { g_bank3_arg1, sizeof(g_bank3_arg1), 0, 0 },
    { g_bank4_arg2, sizeof(g_bank4_arg2), 0, 0 },
    { g_bank5_res,  sizeof(g_bank5_res),  0, 0 },
    { g_bank6_log,  sizeof(g_bank6_log),  0, 0 },
    { g_bank7_str,  sizeof(g_bank7_str),  0, 0 },
    { g_bank8_draft, sizeof(g_bank8_draft), 0, 0 },
    { g_bank9_label, sizeof(g_bank9_label), 0, 0 },
};

/* Stats & Fault HUD */
static int64_t  g_gen = 0;
static int64_t  g_reloads = 0;
static int64_t  g_rollbacks = 0;
static int64_t  g_probation_frames = 0;
static int64_t  g_fps = 30;
static int64_t  g_uptime_ms = 0;
static uint64_t g_boot_tsc = 0;
static uint64_t g_tsc_per_ms = 2000000ULL;

static int64_t g_last_fault_code = FAULT_NONE;
static char    g_fault_title[96] = "";
static char    g_fault_detail[160] = "";
static int64_t g_fault_banner_frames = 0;

static char g_trap_kind[24] = "";
static char g_trap_fn[64] = "";
static char g_trap_expr[128] = "";

#define SCRATCH_POOL_BYTES (256 * 1024)
static uint8_t g_scratch_pool[SCRATCH_POOL_BYTES];
static size_t  g_scratch_off = 0;

/* Forward declarations */
static void    send_host_req_simple(const char *op, const char *arg1, const char *arg2);
static void    win_open_tool(int64_t tool_id);
static int64_t kernel_open_win(int64_t kind, int64_t slot, int64_t ww, int64_t wh);
static int64_t kernel_win_info(int64_t kind, int64_t slot, int64_t field);
static void    rollback_desktop(int fault_code);
static void    rollback_app(int slot, int fault_code);
static void    rollback_kernel(int fault_code);
static int     uefi_find_app_slot(const char *name);
static void    uefi_lower_copy(char *dst, const char *src, size_t cap);
static void    uefi_open_disk_app(int slot, const char *name, const char *title, int64_t ww, int64_t wh, int visible);
static int     commit_cartridge(LoadedCartridge *c);
static int     uefi_patch_os_fn(const char *fn_name, const char *code, char *msg_out, size_t msg_cap);
static int     uefi_patch_kernel_fn(const char *fn_name, const char *code, char *msg_out, size_t msg_cap);
static int     uefi_patch_app_fn(const char *raw_name, const char *fn_name, const char *code, char *msg_out, size_t msg_cap);
static int     uefi_spawn_or_replace_app(const char *raw_name, const char *title, int64_t ww, int64_t wh,
                                         const char *patch_fn,
                                         const char *code, size_t code_len, char *msg_out, size_t msg_cap);
static void    sup_draw_str(int64_t x, int64_t y, const char *s, uint32_t fg);
static void    emit_telemetry_event(const char *ev, const char *detail);
static void    unload_cartridge(LoadedCartridge *c);

/* -------------------------------------------------------------------------
 * Minimal System Log Queue (drained by pure-Karyon apps/agent.krn!)
 * ------------------------------------------------------------------------- */
static void sys_log_push(char color_tag, const char *txt) {
    if (!txt || !txt[0]) return;
    IoBank *b = &g_io_banks[6];
    size_t n = k_strlen(txt);
    if (b->len + n + 3 >= b->cap) { b->len = 0; }
    if (b->len + n + 3 >= b->cap) return;
    b->data[b->len++] = (uint8_t)color_tag;
    memcpy(b->data + b->len, txt, n);
    b->len += n;
    b->data[b->len++] = '\n';
    b->data[b->len] = 0;
    b->ready = 1;
}

static void agent_push_line(const char *txt, uint32_t col) {
    char tag = (col == 0xFF77A8 || col == 0xFFCCAA || col == 0xF09070) ? '2'
             : ((col == 0xF2ECE1 || col == 0xFAF6EC) ? '3'
             : ((col == 0xF0C060 || col == 0xE2A84B) ? '4' : '1'));
    sys_log_push(tag, txt);
}

/* -------------------------------------------------------------------------
 * HostApi Callbacks Exposed to Desktop & App Cartridges
 * ------------------------------------------------------------------------- */
static void *host_calloc_cb(int64_t count, int64_t es) {
    if (count <= 0 || es <= 0) return NULL;
    size_t total = (size_t)count * (size_t)es;
    total = (total + 15) & ~(size_t)15;
    if (g_scratch_off + total > SCRATCH_POOL_BYTES) return NULL;
    void *p = g_scratch_pool + g_scratch_off;
    g_scratch_off += total;
    memset(p, 0, total);
    return p;
}
static void host_free_cb(void *p) { (void)p; }
static void host_log_str_cb(const char *s) { uart_puts(COM1_PORT, "[APP] "); uart_puts(COM1_PORT, s); uart_puts(COM1_PORT, "\n"); }
static void host_log_i64_cb(int64_t v) { uart_puts(COM1_PORT, "[APP] "); uart_put_i64(COM1_PORT, v); uart_puts(COM1_PORT, "\n"); }
static void host_log_f64_cb(double v) { host_log_i64_cb((int64_t)v); }

static void host_contract_trap_cb(const char *kind, const char *fn, const char *expr) {
    int in_c = (g_in_cartridge != 0);
    g_in_cartridge = 0;
    k_strcpy_cap(g_trap_kind, kind, sizeof(g_trap_kind));
    k_strcpy_cap(g_trap_fn, fn, sizeof(g_trap_fn));
    k_strcpy_cap(g_trap_expr, expr, sizeof(g_trap_expr));
    if (in_c) krn_longjmp(&g_recovery_jmp, FAULT_CONTRACT);
    g_in_kernel = 0;
    krn_longjmp(&g_kernel_jmp, FAULT_CONTRACT);
}

static void host_timeout_cb(void) {
    int in_c = (g_in_cartridge != 0);
    g_in_cartridge = 0;
    if (in_c) krn_longjmp(&g_recovery_jmp, FAULT_TIMEOUT);
    g_in_kernel = 0;
    krn_longjmp(&g_kernel_jmp, FAULT_TIMEOUT);
}

static int64_t host_time_ms_cb(void) { return g_uptime_ms; }
static void host_reboot_cb(void) { g_st->RuntimeServices->ResetSystem(EfiResetCold, EFI_SUCCESS, 0, NULL); }
static void host_shutdown_cb(void) { g_st->RuntimeServices->ResetSystem(EfiResetShutdown, EFI_SUCCESS, 0, NULL); }
static int64_t host_glyph_row_cb(int64_t ch, int64_t row) { return font8x16_row(ch, row); }
static void host_open_tool_cb(int64_t id) { win_open_tool(id); }

static int64_t host_get_stat_cb(int64_t id) {
    int app_cnt = 0;
    for (int i = 0; i < APP_SLOT_AGENT; i++) if (g_apps[i].in_use) app_cnt++;
    switch (id) {
        case KRN_STAT_GEN:        return g_gen;
        case KRN_STAT_RELOADS:    return g_reloads;
        case KRN_STAT_ROLLBACKS:  return g_rollbacks;
        case KRN_STAT_UPTIME_MS:  return g_uptime_ms;
        case KRN_STAT_FPS:        return g_fps;
        case KRN_STAT_PROBATION:  return g_probation_frames;
        case KRN_STAT_LAST_FAULT: return g_last_fault_code;
        case KRN_STAT_NUM_FNS:    return g_active.num_fns;
        case KRN_STAT_PE_BYTES:   return g_active.pe_bytes;
        case KRN_STAT_OVERLAY_B:  return g_active.overlay_bytes;
        case KRN_STAT_MOUSE_X:    return g_mx;
        case KRN_STAT_MOUSE_Y:    return g_my;
        case KRN_STAT_MOUSE_BTN:  return g_mbtn;
        case KRN_STAT_APP_COUNT:  return app_cnt;
        case KRN_STAT_RTC_HMS: {
            EFI_TIME t;
            if (g_st->RuntimeServices->GetTime(&t, NULL) == EFI_SUCCESS)
                return ((int64_t)t.Hour << 16) | ((int64_t)t.Minute << 8) | (int64_t)t.Second;
            return 0;
        }
        default: return 0;
    }
}

static int64_t host_get_merkle_char_cb(int64_t idx) {
    if (idx < 0 || idx >= 64) return ' ';
    return (unsigned char)g_active.merkle[idx];
}

/* Kernel Window Scissor Clip Rect (prevents ANY app from ever bleeding outside its client area!) */
static int64_t g_clip_x0 = 0, g_clip_y0 = 0, g_clip_x1 = 1024, g_clip_y1 = 768;

static void clip_set_full(void) {
    g_clip_x0 = 0; g_clip_y0 = 0; g_clip_x1 = g_fb_w; g_clip_y1 = g_fb_h;
}

static void clip_set_rect(int64_t x, int64_t y, int64_t w, int64_t h) {
    g_clip_x0 = x < 0 ? 0 : x;
    g_clip_y0 = y < 0 ? 0 : y;
    g_clip_x1 = (x + w) > g_fb_w ? g_fb_w : (x + w);
    g_clip_y1 = (y + h) > g_fb_h ? g_fb_h : (y + h);
}

static void gfx_fill_rect_cb(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                             int64_t x, int64_t y, int64_t rw, int64_t rh, int64_t rgb) {
    int64_t x0 = x < g_clip_x0 ? g_clip_x0 : x;
    int64_t y0 = y < g_clip_y0 ? g_clip_y0 : y;
    int64_t x1 = (x + rw) > g_clip_x1 ? g_clip_x1 : (x + rw);
    int64_t y1 = (y + rh) > g_clip_y1 ? g_clip_y1 : (y + rh);
    if (x1 > w) x1 = w;
    if (y1 > h) y1 = h;
    if (x0 >= x1 || y0 >= y1) return;
    uint32_t px = (uint32_t)(rgb & 0xFFFFFF);
    uint32_t *fb32 = (uint32_t *)fb;
    for (int64_t yy = y0; yy < y1; yy++) {
        uint32_t *row = fb32 + yy * stride;
        for (int64_t xx = x0; xx < x1; xx++) row[xx] = px;
    }
}

static void gfx_draw_rect_cb(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                             int64_t x, int64_t y, int64_t rw, int64_t rh, int64_t rgb) {
    gfx_fill_rect_cb(fb, stride, w, h, x, y, rw, 1, rgb);
    gfx_fill_rect_cb(fb, stride, w, h, x, y + rh - 1, rw, 1, rgb);
    gfx_fill_rect_cb(fb, stride, w, h, x, y, 1, rh, rgb);
    gfx_fill_rect_cb(fb, stride, w, h, x + rw - 1, y, 1, rh, rgb);
}

static void gfx_draw_line_cb(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                             int64_t x0, int64_t y0, int64_t x1, int64_t y1, int64_t rgb) {
    uint32_t px = (uint32_t)(rgb & 0xFFFFFF);
    uint32_t *fb32 = (uint32_t *)fb;
    int64_t dx = x1 - x0; if (dx < 0) dx = -dx;
    int64_t dy = y1 - y0; if (dy < 0) dy = -dy;
    int64_t sx = (x0 < x1) ? 1 : -1;
    int64_t sy = (y0 < y1) ? 1 : -1;
    int64_t err = dx - dy;
    int64_t cx1 = g_clip_x1 > w ? w : g_clip_x1;
    int64_t cy1 = g_clip_y1 > h ? h : g_clip_y1;
    for (int64_t steps = 0; steps < 4096; steps++) {
        if (x0 >= g_clip_x0 && x0 < cx1 && y0 >= g_clip_y0 && y0 < cy1)
            fb32[y0 * stride + x0] = px;
        if (x0 == x1 && y0 == y1) break;
        int64_t e2 = err * 2;
        if (e2 > -dy) { err -= dy; x0 += sx; }
        if (e2 < dx)  { err += dx; y0 += sy; }
    }
}

static void gfx_fill_circle_cb(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                               int64_t cx, int64_t cy, int64_t r, int64_t rgb) {
    if (r <= 0) return;
    if (r > 300) r = 300;
    uint32_t px = (uint32_t)(rgb & 0xFFFFFF);
    uint32_t *fb32 = (uint32_t *)fb;
    int64_t r2 = r * r;
    int64_t clx1 = g_clip_x1 > w ? w : g_clip_x1;
    int64_t cly1 = g_clip_y1 > h ? h : g_clip_y1;
    for (int64_t dy = -r; dy <= r; dy++) {
        int64_t py = cy + dy;
        if (py < g_clip_y0 || py >= cly1) continue;
        uint32_t *row = fb32 + py * stride;
        int64_t dy2 = dy * dy;
        for (int64_t dx = -r; dx <= r; dx++) {
            if (dx * dx + dy2 <= r2) {
                int64_t px_x = cx + dx;
                if (px_x >= g_clip_x0 && px_x < clx1) row[px_x] = px;
            }
        }
    }
}

static void gfx_draw_char_cb(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                             int64_t x, int64_t y, int64_t ch, int64_t fg_rgb, int64_t bg_rgb) {
    uint32_t *fb32 = (uint32_t *)fb;
    uint32_t fg = (uint32_t)(fg_rgb & 0xFFFFFF);
    uint32_t bg = (uint32_t)(bg_rgb & 0xFFFFFF);
    int transparent = (bg_rgb < 0);
    int64_t clx1 = g_clip_x1 > w ? w : g_clip_x1;
    int64_t cly1 = g_clip_y1 > h ? h : g_clip_y1;
    for (int64_t r = 0; r < 16; r++) {
        int64_t py = y + r;
        if (py < g_clip_y0 || py >= cly1) continue;
        int64_t bits = font8x16_row(ch, r);
        uint32_t *row = fb32 + py * stride;
        for (int64_t c = 0; c < 8; c++) {
            int64_t px = x + c;
            if (px < g_clip_x0 || px >= clx1) continue;
            if ((bits >> (7 - c)) & 1) row[px] = fg;
            else if (!transparent) row[px] = bg;
        }
    }
}

static void gfx_draw_str_cb(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                            int64_t x, int64_t y, const char *s, int64_t fg_rgb, int64_t bg_rgb) {
    if (!s) return;
    int64_t cx = x;
    while (*s) { gfx_draw_char_cb(fb, stride, w, h, cx, y, (unsigned char)*s, fg_rgb, bg_rgb); cx += 8; s++; }
}

static void gfx_draw_int_cb(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                            int64_t x, int64_t y, int64_t val, int64_t fg_rgb, int64_t bg_rgb) {
    char buf[32];
    int idx = 0, neg = 0;
    uint64_t u;
    if (val < 0) { neg = 1; u = (uint64_t)(-(val + 1)) + 1ULL; }
    else { u = (uint64_t)val; }
    if (u == 0) { buf[idx++] = '0'; }
    else {
        char rev[24];
        int r = 0;
        while (u > 0) { rev[r++] = (char)('0' + (u % 10)); u /= 10; }
        if (neg) buf[idx++] = '-';
        while (r > 0) buf[idx++] = rev[--r];
    }
    buf[idx] = 0;
    gfx_draw_str_cb(fb, stride, w, h, x, y, buf, fg_rgb, bg_rgb);
}

static void gfx_draw_button_cb(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                               int64_t x, int64_t y, int64_t bw, int64_t bh,
                               const char *label, int64_t bg_rgb, int64_t fg_rgb) {
    gfx_fill_rect_cb(fb, stride, w, h, x + 2, y + 2, bw, bh, (int64_t)g_th_ink);
    gfx_fill_rect_cb(fb, stride, w, h, x, y, bw, bh, bg_rgb);
    gfx_fill_rect_cb(fb, stride, w, h, x + 1, y + 1, bw - 2, 1, 0xFFFDF8);
    gfx_fill_rect_cb(fb, stride, w, h, x + 1, y + 1, 1, bh - 2, 0xFFFDF8);
    gfx_draw_rect_cb(fb, stride, w, h, x, y, bw, bh, (int64_t)g_th_ink);
    if (label) {
        int64_t lx = x + (bw - (int64_t)k_strlen(label) * 8) / 2;
        int64_t ly = y + (bh - 16) / 2;
        gfx_draw_str_cb(fb, stride, w, h, lx, ly, label, fg_rgb, -1);
    }
}

static int64_t g_trace_frame = 1;
static int64_t g_trace_in_input = 0;

static KrnModule *ast_get_mod(int64_t target) {
    if (target == 0) return g_active.krn_mod;
    if (target == 7) return g_kernel_active.krn_mod;
    if (target == 8) return g_apps[APP_SLOT_AGENT].in_use ? g_apps[APP_SLOT_AGENT].active.krn_mod : NULL;
    if (target == 9) return g_apps[APP_SLOT_EDITOR].in_use ? g_apps[APP_SLOT_EDITOR].active.krn_mod : NULL;
    if (target >= 1 && target <= 6) {
        int s = (int)(target - 1);
        if (g_apps[s].in_use) return g_apps[s].active.krn_mod;
    }
    return NULL;
}

static int64_t host_ast_info_cb(int64_t target, int64_t query, int64_t idx) {
    if (target == -1) {
        int64_t mask = g_active.krn_mod ? 1 : 0;
        for (int i = 0; i < MAX_APPS; i++) {
            if (g_apps[i].in_use && g_apps[i].active.krn_mod) mask |= (1LL << (i < 6 ? i + 1 : i + 2));
        }
        if (g_kernel_active.krn_mod) mask |= (1LL << 7);
        return mask;
    }
    KrnModule *m = ast_get_mod(target);
    if (query == 0) return m ? 1 : 0;
    if (query == 3) return g_trace_frame;
    if (!m) return 0;
    if (query == 1) return m->num_fns;
    if (query == 2) return m->num_trace_nodes;
    if (query == 4) return (int64_t)m->code_bytes;
    if (query >= 5 && query <= 9) {
        if (idx < 0 || idx >= m->num_fns) return 0;
        uint16_t ft = m->fns[idx].first_tid;
        uint16_t nt = m->fns[idx].num_tids;
        if (query == 5) return ft;
        if (query == 6) return nt;
        if (query == 7) {
            int64_t sum = 0;
            for (int t = ft; t < ft + nt && t < m->num_trace_nodes; t++) sum += m->trace_stats[t].hits;
            return sum;
        }
        if (query == 8) {
            int64_t mx = 0;
            for (int t = ft; t < ft + nt && t < m->num_trace_nodes; t++)
                if (m->trace_stats[t].last_frame > mx) mx = m->trace_stats[t].last_frame;
            return mx;
        }
        if (query == 9) {
            int64_t mx = 0;
            for (int t = ft; t < ft + nt && t < m->num_trace_nodes; t++)
                if (m->trace_stats[t].last_input_frame > mx) mx = m->trace_stats[t].last_input_frame;
            return mx;
        }
    }
    if (query >= 10 && query <= 18) {
        if (idx < 0 || idx >= m->num_trace_nodes) return 0;
        if (query == 10) return m->trace_nodes[idx].fn_idx;
        if (query == 11) return m->trace_nodes[idx].parent_tid == 0xFFFF ? -1 : (int64_t)m->trace_nodes[idx].parent_tid;
        if (query == 12) return m->trace_nodes[idx].depth;
        if (query == 13) return m->trace_nodes[idx].kind;
        if (query == 14) return m->trace_nodes[idx].line;
        if (query == 15) return m->trace_stats[idx].hits;
        if (query == 16) return m->trace_stats[idx].last_frame;
        if (query == 17) return m->trace_stats[idx].last_val;
        if (query == 18) return m->trace_stats[idx].last_input_frame;
    }
    if (query == 19) {
        int64_t h = m->trace_ring.head;
        return h > KRNC_TRACE_RING_CAP ? KRNC_TRACE_RING_CAP : h;
    }
    if (query >= 20 && query <= 22) {
        int64_t h = m->trace_ring.head;
        if (idx < 0 || idx >= KRNC_TRACE_RING_CAP || idx >= h) return 0;
        int64_t slot = (h - 1 - idx) & (KRNC_TRACE_RING_CAP - 1);
        if (query == 20) return m->trace_ring.ev[slot].tid;
        if (query == 21) return m->trace_ring.ev[slot].frame;
        if (query == 22) return m->trace_ring.ev[slot].val;
    }
    if (query == 23) {
        int64_t sum = 0;
        for (int i = 0; i < m->num_fns; i++) {
            uint16_t ft = m->fns[i].first_tid;
            if (ft < m->num_trace_nodes) sum += m->trace_stats[ft].hits;
        }
        return sum;
    }
    if (query >= 24 && query <= 27) {
        if (idx < 0 || idx >= m->num_trace_nodes) return 0;
        if (query == 24) return m->trace_nodes[idx].mod_x;
        if (query == 25) return m->trace_nodes[idx].mod_y;
        if (query == 26) return m->trace_nodes[idx].fn_x;
        if (query == 27) return m->trace_nodes[idx].fn_y;
    }
    if (query == 28) return m->max_mod_depth;
    if (query == 29) return (idx >= 0 && idx < m->num_fns) ? m->fns[idx].max_depth : 0;
    return 0;
}

static void host_draw_ast_str_cb(uint8_t *fb, int64_t stride, int64_t w, int64_t h,
                                 int64_t x, int64_t y, int64_t packed_tki, int64_t fg_rgb, int64_t bg_rgb) {
    int64_t target   = (packed_tki >> 24) & 0xFF;
    int64_t str_kind = (packed_tki >> 16) & 0xFF;
    int64_t idx      = packed_tki & 0xFFFF;
    KrnModule *m = ast_get_mod(target);
    if (!m) return;
    char tmp[64];
    const char *s = "";
    if (str_kind == 0) {
        s = (target == 0) ? "Desktop.kex"
          : (target == 7) ? "Kernel.kex"
          : (target == 8) ? "Agent.kex"
          : (target == 9) ? "Editor.kex"
          : g_apps[target - 1].title;
    } else if (str_kind == 1) {
        memcpy(tmp, m->merkle, 12); tmp[12] = 0; s = tmp;
    } else if (str_kind == 2 && idx >= 0 && idx < m->num_fns) {
        k_strcpy_cap(tmp, m->fns[idx].name, 17); s = tmp;
    } else if (str_kind == 3 && idx >= 0 && idx < m->num_trace_nodes) {
        s = m->trace_nodes[idx].label;
    } else if (str_kind == 4 && idx >= 0 && idx < m->num_fns) {
        s = m->fns[idx].sig_str;
    }
    gfx_draw_str_cb(fb, stride, w, h, x, y, s, fg_rgb, bg_rgb);
}

/* -------------------------------------------------------------------------
 * Minimal Immutable UEFI HAL Callbacks (invoked by pure-Karyon kernel.krn)
 * ------------------------------------------------------------------------- */
static void hal_set_clip_cb(int64_t x, int64_t y, int64_t w, int64_t h) {
    clip_set_rect(x, y, w, h);
}

static int64_t hal_theme_color_cb(int64_t id) {
    switch (id) {
        case 0: return g_th_title_act;
        case 1: return g_th_title_in;
        case 2: return g_th_win_bg;
        case 3: return g_th_ink;
        case 4: return g_th_code_bg;
        case 5: return g_th_code_fg;
        default: return g_th_accent;
    }
}

static int64_t hal_run_desktop_cb(int64_t dt_ms, int64_t frame_num) {
    uint64_t saved_k = g_in_kernel;
    g_in_kernel = 0;
    clip_set_full();
    int ok = 1;
    int64_t wm_mode = 0;
    int fault = krn_setjmp(&g_recovery_jmp);
    if (fault != 0) {
        rollback_desktop(fault);
        ok = 0;
    } else if (g_active.vtable) {
        *(g_active.vtable->fuel_ptr) = 25000000LL;
        g_in_cartridge = 1;
        g_active.vtable->tick(g_live_state, dt_ms, frame_num);
        if (g_active.vtable->theme_color) {
            g_th_title_act = (uint32_t)(g_active.vtable->theme_color(0) & 0xFFFFFF);
            g_th_title_in  = (uint32_t)(g_active.vtable->theme_color(1) & 0xFFFFFF);
            g_th_win_bg    = (uint32_t)(g_active.vtable->theme_color(2) & 0xFFFFFF);
            g_th_ink       = (uint32_t)(g_active.vtable->theme_color(3) & 0xFFFFFF);
            g_th_code_bg   = (uint32_t)(g_active.vtable->theme_color(4) & 0xFFFFFF);
            g_th_code_fg   = (uint32_t)(g_active.vtable->theme_color(5) & 0xFFFFFF);
            g_th_accent    = (uint32_t)(g_active.vtable->theme_color(6) & 0xFFFFFF);
        }
        g_active.vtable->render(g_live_state, (uint8_t *)g_fb_back, g_fb_w, g_fb_h, g_fb_stride);
        if (g_active.vtable->wm_mode) wm_mode = g_active.vtable->wm_mode(g_live_state);
        g_in_cartridge = 0;
    }
    if (ok && g_probation_frames > 0) {
        g_probation_frames--;
        if (g_probation_frames == 0) {
            if (!commit_cartridge(&g_active)) {
                rollback_desktop(FAULT_STORE);
                g_in_kernel = saved_k;
                return 0;
            }
            if (cart_valid(&g_good) && !cart_same(&g_good, &g_active)) unload_cartridge(&g_good);
            g_good = g_active;
            g_gen++;
            g_last_fault_code = FAULT_NONE;
            g_fault_banner_frames = 0;
            memcpy(g_backup_state, g_live_state, sizeof(g_live_state));
            emit_telemetry_event("hot_reload_committed", g_active.module);
        }
    }
    g_in_kernel = saved_k;
    return wm_mode;
}

static int64_t hal_wm_tile_rect_cb(int64_t idx, int64_t total, int64_t dw, int64_t dh, int64_t field) {
    if (!g_active.vtable || !g_active.vtable->wm_tile_rect) return 0;
    uint64_t saved_k = g_in_kernel;
    g_in_kernel = 0;
    int64_t res = 0;
    if (krn_setjmp(&g_recovery_jmp) == 0) {
        *(g_active.vtable->fuel_ptr) = 5000000LL;
        g_in_cartridge = 1;
        res = g_active.vtable->wm_tile_rect(idx, total, dw, dh, field);
        g_in_cartridge = 0;
    } else {
        g_in_cartridge = 0;
    }
    g_in_kernel = saved_k;
    return res;
}

static void hal_render_win_body_cb(int64_t kind, int64_t slot, int64_t wx, int64_t wy,
                                   int64_t ww, int64_t wh, int64_t focused, int64_t frame_num) {
    (void)focused; (void)frame_num;
    uint64_t saved_k = g_in_kernel;
    g_in_kernel = 0;
    if (kind == WIN_APP && slot >= 0 && slot < MAX_APPS) {
        int s = (int)slot;
        if (g_apps[s].in_use && g_apps[s].active.vtable) {
            int afault = krn_setjmp(&g_recovery_jmp);
            if (afault != 0) {
                rollback_app(s, afault);
            } else {
                *(g_apps[s].active.vtable->fuel_ptr) = 20000000LL;
                g_in_cartridge = 1;
                g_apps[s].active.vtable->app_render(
                    g_apps[s].state, (uint8_t *)g_fb_back, g_fb_stride,
                    g_fb_w, g_fb_h, wx, wy + TITLE_H, ww, wh - TITLE_H);
                g_in_cartridge = 0;
            }
        }
    }
    g_in_kernel = saved_k;
}

static void hal_draw_win_title_cb(uint8_t *fb, int64_t stride, int64_t fb_w, int64_t fb_h,
                                  int64_t x, int64_t y, int64_t packed_ks, int64_t max_chars, int64_t fg) {
    int64_t kind = (packed_ks >> 8) & 0xFF;
    int64_t slot = packed_ks & 0xFF;
    const char *title = "Window";
    if (kind == WIN_APP && slot >= 0 && slot < MAX_APPS && g_apps[slot].in_use) title = g_apps[slot].title;

    int64_t tlen = (int64_t)k_strlen(title);
    if (max_chars < 1) max_chars = 1;
    if (tlen > max_chars) tlen = max_chars;
    int64_t area_w = max_chars * 8;
    int64_t tx = x + (area_w - tlen * 8) / 2;
    if (tx < x) tx = x;
    char tmp[64];
    int64_t cp = tlen < 63 ? tlen : 63;
    memcpy(tmp, title, (size_t)cp);
    tmp[cp] = 0;
    gfx_draw_str_cb(fb, stride, fb_w, fb_h, tx, y, tmp, fg, -1);
}

static void hal_dispatch_mouse_cb(int64_t kind, int64_t slot, int64_t lx, int64_t ly, int64_t btn, int64_t clicked) {
    uint64_t saved_k = g_in_kernel;
    g_in_kernel = 0;
    if (kind == WIN_APP && slot >= 0 && slot < MAX_APPS) {
        int s = (int)slot;
        if (g_apps[s].in_use && g_apps[s].active.vtable) {
            int fault = krn_setjmp(&g_recovery_jmp);
            if (fault != 0) { rollback_app(s, fault); }
            else {
                static int64_t s_last_drag_mx = -1, s_last_drag_my = -1;
                int trace_this = (clicked || g_mx != s_last_drag_mx || g_my != s_last_drag_my) ? 1 : 0;
                s_last_drag_mx = g_mx; s_last_drag_my = g_my;
                *(g_apps[s].active.vtable->fuel_ptr) = 20000000LL;
                g_in_cartridge = 1;
                g_trace_in_input = trace_this;
                g_apps[s].active.vtable->app_on_mouse(g_apps[s].state, lx, ly, btn, clicked);
                g_trace_in_input = 0;
                g_in_cartridge = 0;
            }
        }
    } else if (kind == 0 && g_active.vtable && g_active.vtable->on_mouse) {
        int fault = krn_setjmp(&g_recovery_jmp);
        if (fault != 0) { rollback_desktop(fault); }
        else {
            *(g_active.vtable->fuel_ptr) = 20000000LL;
            g_in_cartridge = 1;
            g_trace_in_input = 1;
            g_active.vtable->on_mouse(g_live_state, lx, ly, btn, clicked);
            g_trace_in_input = 0;
            g_in_cartridge = 0;
        }
    }
    g_in_kernel = saved_k;
}

static void hal_dispatch_key_cb(int64_t kind, int64_t slot, int64_t ch, int64_t scan) {
    uint64_t saved_k = g_in_kernel;
    g_in_kernel = 0;
    if (kind == WIN_APP && slot >= 0 && slot < MAX_APPS) {
        int s = (int)slot;
        if (g_apps[s].in_use && g_apps[s].active.vtable) {
            int fault = krn_setjmp(&g_recovery_jmp);
            if (fault != 0) { rollback_app(s, fault); }
            else {
                *(g_apps[s].active.vtable->fuel_ptr) = 20000000LL;
                g_in_cartridge = 1;
                g_trace_in_input = 1;
                g_apps[s].active.vtable->app_on_key(g_apps[s].state, ch, scan);
                g_trace_in_input = 0;
                g_in_cartridge = 0;
            }
        }
    } else if (kind == 0 && g_active.vtable && g_active.vtable->on_key) {
        int fault = krn_setjmp(&g_recovery_jmp);
        if (fault != 0) { rollback_desktop(fault); }
        else {
            *(g_active.vtable->fuel_ptr) = 20000000LL;
            g_in_cartridge = 1;
            g_trace_in_input = 1;
            g_active.vtable->on_key(g_live_state, ch, scan);
            g_trace_in_input = 0;
            g_in_cartridge = 0;
        }
    }
    g_in_kernel = saved_k;
}

static int64_t hal_fault_hud_cb(int64_t mode, int64_t bx, int64_t by) {
    if (mode == 0) {
        int64_t r = g_fault_banner_frames;
        if (g_fault_banner_frames > 0) g_fault_banner_frames--;
        return r;
    }
    sup_draw_str(bx + 18, by + 8, g_fault_title, 0xFFCCAA);
    sup_draw_str(bx + 18, by + 32, g_fault_detail, 0xFFF1E8);
    return 1;
}

static int64_t host_buf_byte_cb(int64_t bank, int64_t idx, int64_t val) {
    if (bank < 0 || (size_t)bank >= sizeof(g_io_banks) / sizeof(g_io_banks[0])) return 0;
    IoBank *b = &g_io_banks[bank];
    if (idx == -1 && val == -1) return (int64_t)b->len;
    if (idx == -2 && val == -1) return (int64_t)b->ready;
    if (idx == -2 && val == 0)  { b->ready = 0; b->len = 0; b->data[0] = 0; return 0; }
    if (idx < 0 || (size_t)idx >= b->cap - 1) return 0;
    if (val == -1) return ((size_t)idx < b->len) ? (int64_t)b->data[idx] : 0;
    if (val == -2) { b->len = (size_t)idx; b->data[b->len] = 0; return (int64_t)b->len; }
    b->data[idx] = (uint8_t)(val & 0xFF);
    if ((size_t)idx >= b->len) { b->len = (size_t)idx + 1; b->data[b->len] = 0; }
    return (int64_t)b->data[idx];
}

static int64_t host_buf_cstr_cb(int64_t bank, int64_t mode, int64_t pos, const char *s) {
    if (bank < 0 || (size_t)bank >= sizeof(g_io_banks) / sizeof(g_io_banks[0]) || !s) return 0;
    IoBank *b = &g_io_banks[bank];
    size_t slen = k_strlen(s);
    if (mode == 0 || mode == 1) { /* 0=append, 1=set */
        if (mode == 1) { b->len = 0; b->data[0] = 0; }
        size_t avail = (b->cap - 1) - b->len;
        size_t cp = slen < avail ? slen : avail;
        if (cp > 0) memcpy(b->data + b->len, s, cp);
        b->len += cp;
        b->data[b->len] = 0;
        return (int64_t)b->len;
    }
    if (pos < 0 || (size_t)pos > b->len) return 0;
    if (mode == 2) { /* prefix match at pos */
        if ((size_t)pos + slen > b->len) return 0;
        return (memcmp(b->data + pos, s, slen) == 0) ? 1 : 0;
    }
    if (mode == 3) { /* exact match from pos to len */
        if (b->len - (size_t)pos != slen) return 0;
        return (memcmp(b->data + pos, s, slen) == 0) ? 1 : 0;
    }
    return 0;
}

static int64_t host_sys_exec_cb(int64_t op, int64_t p1, int64_t p2) {
    /* Save outer recovery context & cartridge flag so patching/spawning never clobbers caller! */
    KrnJmpBuf saved_jmp = g_recovery_jmp;
    uint64_t saved_in_cart = g_in_cartridge;
    uint64_t saved_in_kern = g_in_kernel;
    g_in_cartridge = 0;
    g_in_kernel = 0;
    int64_t ret = 0;

    IoBank *b1 = &g_io_banks[1];
    IoBank *b2 = &g_io_banks[2];
    IoBank *b3 = &g_io_banks[3];
    IoBank *b4 = &g_io_banks[4];
    IoBank *b5 = &g_io_banks[5];
    b1->data[b1->len] = 0; b2->data[b2->len] = 0;
    b3->data[b3->len] = 0; b4->data[b4->len] = 0;

    if (op == 0) { /* Send Bank 1 over COM3: p1==0 prompt, p1==1 tool results */
        send_host_req_simple(p1 == 0 ? "llm_prompt" : "llm_tool", (const char *)b1->data, NULL);
        ret = 1;
    } else if (op == 1) { /* Notify agent_done */
        send_host_req_simple("agent_done", "ok", NULL);
        ret = 1;
    } else if (op == 2) { /* inspect_os -> Bank 5 */
        b5->data[0] = 0;
        krnc_inspect_text(g_active.krn_mod, (char *)b5->data, b5->cap);
        b5->len = k_strlen((const char *)b5->data);
        ret = 1;
    } else if (op == 3) { /* unfold_os (Bank 3 -> Bank 5 or Bank 2 if p1==2) */
        IoBank *dst = (p1 == 2) ? b2 : b5;
        dst->data[0] = 0;
        int ok = krnc_unfold_fn(g_active.krn_mod, (const char *)b3->data, (char *)dst->data, dst->cap);
        if (!ok) { krnc_strapp((char *)dst->data, dst->cap, "ERROR: cannot unfold OS function: "); krnc_strapp((char *)dst->data, dst->cap, (const char *)b3->data); }
        dst->len = k_strlen((const char *)dst->data);
        ret = ok ? 1 : 0;
    } else if (op == 4) { /* patch_os (Bank 3 fn, Bank 2 code -> Bank 5) */
        b5->data[0] = 0;
        int ok = (b2->len > 0) && uefi_patch_os_fn((const char *)b3->data, (const char *)b2->data, (char *)b5->data, b5->cap);
        if (!ok && b5->data[0] == 0) k_strcpy_cap((char *)b5->data, "Empty code body", b5->cap);
        b5->len = k_strlen((const char *)b5->data);
        ret = ok ? 1 : 0;
    } else if (op == 5) { /* inspect_kernel -> Bank 5 */
        b5->data[0] = 0;
        krnc_inspect_text(g_kernel_active.krn_mod, (char *)b5->data, b5->cap);
        b5->len = k_strlen((const char *)b5->data);
        ret = 1;
    } else if (op == 6) { /* unfold_kernel (Bank 3 -> Bank 5 or Bank 2 if p1==2) */
        IoBank *dst = (p1 == 2) ? b2 : b5;
        dst->data[0] = 0;
        int ok = krnc_unfold_fn(g_kernel_active.krn_mod, (const char *)b3->data, (char *)dst->data, dst->cap);
        if (!ok) { krnc_strapp((char *)dst->data, dst->cap, "ERROR: cannot unfold kernel function: "); krnc_strapp((char *)dst->data, dst->cap, (const char *)b3->data); }
        dst->len = k_strlen((const char *)dst->data);
        ret = ok ? 1 : 0;
    } else if (op == 7) { /* patch_kernel (Bank 3 fn, Bank 2 code -> Bank 5) */
        b5->data[0] = 0;
        int ok = (b2->len > 0) && uefi_patch_kernel_fn((const char *)b3->data, (const char *)b2->data, (char *)b5->data, b5->cap);
        if (!ok && b5->data[0] == 0) k_strcpy_cap((char *)b5->data, "Empty code body", b5->cap);
        b5->len = k_strlen((const char *)b5->data);
        ret = ok ? 1 : 0;
    } else if (op == 8) { /* inspect_app (Bank 3 app -> Bank 5) */
        char key[24]; uefi_lower_copy(key, (const char *)b3->data, sizeof(key));
        int s = uefi_find_app_slot(key);
        b5->data[0] = 0;
        if (s >= 0 && g_apps[s].active.krn_mod) {
            krnc_inspect_text(g_apps[s].active.krn_mod, (char *)b5->data, b5->cap);
            ret = 1;
        } else {
            krnc_strapp((char *)b5->data, b5->cap, "ERROR: unknown app: ");
            krnc_strapp((char *)b5->data, b5->cap, key);
            ret = 0;
        }
        b5->len = k_strlen((const char *)b5->data);
    } else if (op == 9) { /* unfold_app (Bank 3 app, Bank 4 fn -> Bank 5) */
        char key[24]; uefi_lower_copy(key, (const char *)b3->data, sizeof(key));
        int s = uefi_find_app_slot(key);
        b5->data[0] = 0;
        if (s >= 0 && g_apps[s].active.krn_mod && krnc_unfold_fn(g_apps[s].active.krn_mod, (const char *)b4->data, (char *)b5->data, b5->cap)) {
            ret = 1;
        } else {
            k_strcpy_cap((char *)b5->data, "ERROR: fn not found in app", b5->cap);
            ret = 0;
        }
        b5->len = k_strlen((const char *)b5->data);
    } else if (op == 10) { /* patch_app (Bank 3 app, Bank 4 fn, Bank 2 code -> Bank 5) */
        b5->data[0] = 0;
        int ok = (b2->len > 0) && uefi_patch_app_fn((const char *)b3->data, (const char *)b4->data, (const char *)b2->data, (char *)b5->data, b5->cap);
        if (!ok && b5->data[0] == 0) k_strcpy_cap((char *)b5->data, "Empty code body", b5->cap);
        b5->len = k_strlen((const char *)b5->data);
        ret = ok ? 1 : 0;
    } else if (op == 11) { /* spawn_app (Bank 3 app, Bank 4 title, Bank 2 code, p1=ww, p2=wh -> Bank 5) */
        b5->data[0] = 0;
        int ok = (b2->len > 0) && uefi_spawn_or_replace_app((const char *)b3->data, (const char *)b4->data, p1, p2, NULL,
                                                            (const char *)b2->data, b2->len, (char *)b5->data, b5->cap);
        if (!ok && b5->data[0] == 0) k_strcpy_cap((char *)b5->data, "Empty code body", b5->cap);
        b5->len = k_strlen((const char *)b5->data);
        ret = ok ? 1 : 0;
    } else if (op == 12) { /* open_ast (Bank 3 target -> Bank 5) */
        char key[24]; uefi_lower_copy(key, (const char *)b3->data, sizeof(key));
        win_open_tool(4);
        int64_t tgt = 1;
        if (krnc_streq(key, "os") || krnc_streq(key, "desktop")) tgt = 0;
        else if (krnc_streq(key, "kernel") || krnc_streq(key, "krn")) tgt = 7;
        else if (krnc_streq(key, "agent") || krnc_streq(key, "agnt")) tgt = 8;
        else if (krnc_streq(key, "editor") || krnc_streq(key, "edit")) tgt = 9;
        else if (krnc_streq(key, "self") || krnc_streq(key, "astview")) tgt = 5;
        else { int fs = uefi_find_app_slot(key); if (fs >= 0 && fs < 6) tgt = fs + 1; }
        g_apps[4].state[0] = tgt; g_apps[4].state[1] = 0; g_apps[4].state[2] = 0; g_apps[4].state[3] = 1;
        b5->data[0] = 0;
        krnc_strapp((char *)b5->data, b5->cap, "OK opened AST Live Viewer watching ");
        krnc_strapp((char *)b5->data, b5->cap, key[0] ? key : "calc");
        b5->len = k_strlen((const char *)b5->data);
        ret = 1;
    } else if (op == 13) { /* telemetry agent_submit */
        emit_telemetry_event("agent_submit", (const char *)b1->data);
        ret = 1;
    } else if (op == 15) { /* Is app slot p1 focused? */
        ret = kernel_win_info(WIN_APP, p1, 6);
    } else if (op == 14 || op == 16 || op == 17) {
        /* Editor and AST viewer use the same target IDs. */
        KrnModule *m = ast_get_mod(p1);
        const KexFunction *fn = m && p2 >= 0 && p2 < m->num_fns ? &m->fns[p2] : NULL;
        IoBank *draft = &g_io_banks[8], *label = &g_io_banks[9];
        if (op == 14) { /* List functions, or return the filename stem at -2. */
            const char *text = fn ? fn->name : m && p2 == -2 ? m->stem : "";
            k_strcpy_cap((char *)label->data, text, label->cap);
            label->len = k_strlen((const char *)label->data);
            ret = m ? m->num_fns : 0;
        } else if (op == 16) { /* Unfold one source frame. */
            draft->len = 0;
            g_draft_hash[0] = 0;
            if (fn && krnc_unfold_fn(m, fn->name, (char *)draft->data, draft->cap)) {
                draft->len = fn->source.raw_len;
                memcpy(g_draft_hash, fn->source.sha256_hex, sizeof(g_draft_hash));
                memcpy(g_draft_stem, m->stem, sizeof(g_draft_stem));
                ret = 1;
            }
        } else if (!fn || !krnc_streq(g_draft_stem, m->stem) ||
                   !krnc_streq(g_draft_hash, fn->source.sha256_hex)) {
            ret = -1; /* The agent changed this function since it was opened. */
        } else if (draft->len) {
            char name[48], msg[256] = "";
            memcpy(name, fn->name, sizeof(name));
            const char *body = (const char *)draft->data;
            if (p1 == 0) ret = uefi_patch_os_fn(name, body, msg, sizeof(msg));
            else if (p1 == 7) ret = uefi_patch_kernel_fn(name, body, msg, sizeof(msg));
            else ret = uefi_patch_app_fn(g_draft_stem, name, body, msg, sizeof(msg));
            if (ret) {
                const KexFunction *updated = kex_lookup(ast_get_mod(p1), name);
                if (updated) memcpy(g_draft_hash, updated->source.sha256_hex, sizeof(g_draft_hash));
            } else {
                agent_push_line(msg, 0xFF7B54);
            }
        }
    }

    g_recovery_jmp = saved_jmp;
    g_in_cartridge = saved_in_cart;
    g_in_kernel = saved_in_kern;
    return ret;
}

static HostApi g_host_api = {
    KRN_ABI_VERSION,
    host_calloc_cb,
    host_free_cb,
    host_log_str_cb,
    host_log_i64_cb,
    host_log_f64_cb,
    host_contract_trap_cb,
    host_timeout_cb,
    host_time_ms_cb,
    host_reboot_cb,
    host_shutdown_cb,
    host_glyph_row_cb,
    host_get_stat_cb,
    host_get_merkle_char_cb,
    host_open_tool_cb,
    gfx_fill_rect_cb,
    gfx_draw_rect_cb,
    gfx_draw_line_cb,
    gfx_fill_circle_cb,
    gfx_draw_char_cb,
    gfx_draw_str_cb,
    gfx_draw_int_cb,
    gfx_draw_button_cb,
    &g_trace_frame,
    &g_trace_in_input,
    host_ast_info_cb,
    host_draw_ast_str_cb,
    hal_set_clip_cb,
    hal_run_desktop_cb,
    hal_wm_tile_rect_cb,
    hal_theme_color_cb,
    hal_render_win_body_cb,
    hal_draw_win_title_cb,
    hal_dispatch_mouse_cb,
    hal_dispatch_key_cb,
    hal_fault_hud_cb,
    host_buf_byte_cb,
    host_buf_cstr_cb,
    host_sys_exec_cb,
};

/* -------------------------------------------------------------------------
 * In-UEFI PE/COFF Chromatin Overlay Verifier
 * ------------------------------------------------------------------------- */
typedef struct __attribute__((packed)) {
    uint8_t  magic[4];
    uint16_t version;
    uint16_t flags;
    uint64_t overlay_offset;
    uint64_t idx_offset;
    uint64_t idx_size;
    uint64_t ast_offset;
    uint64_t ast_size;
    uint64_t prov_offset;
    uint64_t prov_size;
    uint32_t footer_crc32;
    uint32_t reserved;
} ChrmFooter;

static int json_extract_str(const char *json, size_t len, const char *key, char *out, size_t cap) {
    size_t klen = k_strlen(key);
    for (size_t i = 0; i + klen + 4 < len; i++) {
        if (json[i] == '"' && memcmp(json + i + 1, key, klen) == 0 && json[i + 1 + klen] == '"') {
            size_t p = i + 2 + klen;
            while (p < len && (json[p] == ':' || json[p] == ' ')) p++;
            if (p < len && json[p] == '"') {
                p++;
                size_t j = 0;
                while (p < len && json[p] != '"' && j + 1 < cap) out[j++] = json[p++];
                out[j] = 0;
                return 1;
            }
        }
    }
    return 0;
}

static int64_t json_extract_int(const char *json, size_t len, const char *key) {
    size_t klen = k_strlen(key);
    for (size_t i = 0; i + klen + 3 < len; i++) {
        if (json[i] == '"' && memcmp(json + i + 1, key, klen) == 0 && json[i + 1 + klen] == '"') {
            size_t p = i + 2 + klen;
            while (p < len && (json[p] == ':' || json[p] == ' ')) p++;
            int64_t v = 0;
            while (p < len && json[p] >= '0' && json[p] <= '9') { v = v * 10 + (json[p] - '0'); p++; }
            return v;
        }
    }
    return 0;
}

static int verify_pe_chromatin(const uint8_t *buf, size_t sz, LoadedCartridge *meta, char *err_out, size_t err_cap) {
    if (sz < 0x100 + sizeof(ChrmFooter)) { k_strcpy_cap(err_out, "Binary too small for PE32+ CHRM", err_cap); return 0; }
    if (buf[0] != 'M' || buf[1] != 'Z') { k_strcpy_cap(err_out, "Invalid PE MZ magic", err_cap); return 0; }
    uint32_t pe_off = *(const uint32_t *)(buf + 0x3C);
    if (pe_off + 24 + 96 > sz || memcmp(buf + pe_off, "PE\0\0", 4) != 0) { k_strcpy_cap(err_out, "Invalid PE header", err_cap); return 0; }
    uint16_t machine = *(const uint16_t *)(buf + pe_off + 4);
    uint16_t opt_magic = *(const uint16_t *)(buf + pe_off + 24);
    uint16_t subsystem = *(const uint16_t *)(buf + pe_off + 24 + 68);
    if (machine != 0x8664 || opt_magic != 0x20B || subsystem != 11) {
        k_strcpy_cap(err_out, "Expected x86_64 PE32+ EFI_BOOT_SERVICE_DRIVER", err_cap);
        return 0;
    }

    const ChrmFooter *ftr = (const ChrmFooter *)(buf + sz - sizeof(ChrmFooter));
    if (memcmp(ftr->magic, "CHRM", 4) != 0 || ftr->version != 1 || ftr->reserved != 0) {
        k_strcpy_cap(err_out, "Missing CHRM chromatin footer", err_cap); return 0;
    }
    if (krn_crc32((const uint8_t *)ftr, sizeof(ChrmFooter) - 8) != ftr->footer_crc32) {
        k_strcpy_cap(err_out, "CHRM footer CRC32 mismatch", err_cap); return 0;
    }
    size_t ftr_start = sz - sizeof(ChrmFooter);
    if (ftr->overlay_offset >= ftr_start || ftr->prov_offset < ftr->overlay_offset ||
        ftr->prov_offset + ftr->prov_size > ftr_start) {
        k_strcpy_cap(err_out, "CHRM overlay bounds invalid", err_cap); return 0;
    }

    char calc_sha[65], prov_sha[65];
    krn_sha256_hex(buf, (size_t)ftr->overlay_offset, calc_sha);
    const char *prov_json = (const char *)(buf + ftr->prov_offset);
    if (!json_extract_str(prov_json, (size_t)ftr->prov_size, "pe_runtime_sha256", prov_sha, sizeof(prov_sha))) {
        k_strcpy_cap(err_out, "Missing pe_runtime_sha256 in .prov", err_cap); return 0;
    }
    if (memcmp(calc_sha, prov_sha, 64) != 0) {
        k_strcpy_cap(err_out, "pe_runtime_sha256 TAMPER DETECTED", err_cap); return 0;
    }

    memset(meta->merkle, '0', 64); meta->merkle[64] = 0;
    json_extract_str(prov_json, (size_t)ftr->prov_size, "merkle_root", meta->merkle, sizeof(meta->merkle));
    k_strcpy_cap(meta->module, "karyon", sizeof(meta->module));
    json_extract_str(prov_json, (size_t)ftr->prov_size, "module", meta->module, sizeof(meta->module));
    meta->num_fns = json_extract_int(prov_json, (size_t)ftr->prov_size, "num_fns");
    meta->pe_bytes = (int64_t)ftr->overlay_offset;
    meta->overlay_bytes = (int64_t)(sz - ftr->overlay_offset);
    return 1;
}

static int load_cartridge_from_buffer(const uint8_t *src_buf, size_t sz, uint64_t expected_kind,
                                      LoadedCartridge *out, char *err_out, size_t err_cap) {
    memset(out, 0, sizeof(*out));
    if (!verify_pe_chromatin(src_buf, sz, out, err_out, err_cap)) return 0;

    void *copy = NULL;
    if (EFI_ERROR(g_bs->AllocatePool(EfiLoaderData, sz, &copy)) || !copy) {
        k_strcpy_cap(err_out, "AllocatePool failed", err_cap); return 0;
    }
    memcpy(copy, src_buf, sz);

    EFI_HANDLE child = NULL;
    if (EFI_ERROR(g_bs->LoadImage(0, g_image_handle, NULL, copy, sz, &child)) || !child) {
        g_bs->FreePool(copy);
        k_strcpy_cap(err_out, "UEFI LoadImage rejected PE", err_cap); return 0;
    }
    EFI_LOADED_IMAGE_PROTOCOL *li = NULL;
    if (EFI_ERROR(g_bs->HandleProtocol(child, &gEfiLoadedImageProtocolGuid, (void **)&li)) || !li) {
        g_bs->UnloadImage(child); g_bs->FreePool(copy);
        k_strcpy_cap(err_out, "LoadedImage missing", err_cap); return 0;
    }

    CartridgeBootBlock bb = { KRN_BOOT_MAGIC, &g_host_api, NULL };
    li->LoadOptions = &bb;
    li->LoadOptionsSize = sizeof(bb);
    EFI_STATUS st = g_bs->StartImage(child, NULL, NULL);
    li->LoadOptions = NULL;
    li->LoadOptionsSize = 0;

    if (EFI_ERROR(st) || !bb.vtable || bb.vtable->abi_version != KRN_ABI_VERSION || bb.vtable->kind != expected_kind) {
        g_bs->UnloadImage(child); g_bs->FreePool(copy);
        k_strcpy_cap(err_out, "Cartridge ABI/kind handshake failed", err_cap); return 0;
    }

    out->handle = child;
    out->vtable = bb.vtable;
    out->pe_buf = (uint8_t *)copy;
    out->pe_size = sz;
    return 1;
}

static void *uefi_krnc_alloc_exec(size_t bytes) {
    uint64_t pages = (bytes + 4095) / 4096;
    if (pages == 0) pages = 1;
    EFI_PHYSICAL_ADDRESS addr = 0;
    if (EFI_ERROR(g_bs->AllocatePages(AllocateAnyPages, EfiBootServicesCode, pages, &addr))) return NULL;
    return (void *)(uintptr_t)addr;
}

static void uefi_krnc_free_exec(void *ptr, size_t bytes) {
    if (!ptr) return;
    uint64_t pages = (bytes + 4095) / 4096;
    if (pages == 0) pages = 1;
    g_bs->FreePages((EFI_PHYSICAL_ADDRESS)(uintptr_t)ptr, pages);
}

static void *uefi_krnc_alloc_data(size_t bytes) {
    void *p = NULL;
    if (EFI_ERROR(g_bs->AllocatePool(EfiBootServicesData, bytes, &p))) return NULL;
    return p;
}

static void uefi_krnc_free_data(void *ptr) {
    if (ptr) g_bs->FreePool(ptr);
}

static KrncMemOps g_krnc_mem = {
    uefi_krnc_alloc_exec, uefi_krnc_free_exec, uefi_krnc_alloc_data, uefi_krnc_free_data
};

#include "kex_esp.h"

static void kex_log(const char *event, const char *stem) {
    uart_puts(COM1_PORT, "[KEX] ");
    uart_puts(COM1_PORT, event);
    uart_puts(COM1_PORT, " ");
    uart_puts(COM1_PORT, stem);
    uart_puts(COM1_PORT, ".KEX\n");
}

/* Initial boot, new apps and live edits all use exactly the same loader. */
static int load_executable(KexReader file, const char *stem, uint32_t kind,
                           LoadedCartridge *out, char *err, size_t cap) {
    memset(out, 0, sizeof(*out));
    KrnModule *m = uefi_krnc_alloc_data(sizeof(*m));
    if (!m) { k_strcpy_cap(err, "Out of UEFI RAM for KEX", cap); return 0; }
    if (!kex_load(m, file, kind, &g_host_api, &g_krnc_mem, err, cap)) {
        uefi_krnc_free_data(m);
        return 0;
    }
    k_strcpy_cap(m->stem, stem, sizeof(m->stem));
    out->krn_mod = m;
    out->vtable = &m->vtable;
    memcpy(out->merkle, m->merkle, 65);
    k_strcpy_cap(out->module, m->mod_name, sizeof(out->module));
    out->num_fns = m->num_fns;
    out->pe_bytes = (int64_t)m->code_bytes;
    out->overlay_bytes = (int64_t)(file.size - m->code_bytes - m->rodata_bytes);
    return 1;
}

static int load_disk_executable(const char *stem, uint32_t kind,
                                LoadedCartridge *out, char *err, size_t cap) {
    EFI_FILE_PROTOCOL *fh = esp_open_executable(stem);
    if (!fh) { k_strcpy_cap(err, "Missing KEX on boot volume", cap); return 0; }
    KexReader file = {fh, esp_size(fh), esp_read_handle};
    int ok = load_executable(file, stem, kind, out, err, cap);
    fh->Close(fh);
    if (ok) {
        KrnModule *m = out->krn_mod;
        m->file.context = m->stem;
        m->file.read = esp_source_read;
        kex_log("loaded", stem);
    }
    return ok;
}

/* Only a user edit or spawn enters the compiler. Keep the new file in RAM
 * while the app runs on probation. Confirmation replaces the FAT copy. */
static int compile_edit(const KrnModule *old, const char *patch_fn, const char *src, size_t len,
                        uint32_t kind, const char *stem, const char *title, uint16_t w, uint16_t h,
                        LoadedCartridge *out, char *err, size_t cap) {
    char *patched = NULL, *check = NULL;
    int ok = 0;
    if (patch_fn) {
        patched = uefi_krnc_alloc_data(KRNC_SRC_CAP);
        if (!patched || !krnc_splice_fn(old, patch_fn, src, patched, KRNC_SRC_CAP, &len)) {
            k_strcpy_cap(err, "Failed to recover or splice KEX source", cap);
            goto done;
        }
        src = patched;
    }
    kex_log("compiling", stem);
    size_t size = 0;
    uint8_t *image = kex_build(src, len, kind, title, w, h, &g_krnc_mem, &size, err, cap);
    if (!image) goto done;
    KexReader file = {image, size, kex_mem_read};
    if (!load_executable(file, stem, kind, out, err, cap)) {
        uefi_krnc_free_data(image);
        goto done;
    }
    out->krn_mod->pending = image;
    /* Reject a candidate unless its own frames recover the exact edited module. */
    check = uefi_krnc_alloc_data(len + 1);
    if (patch_fn && !kex_lookup(out->krn_mod, patch_fn)) {
        k_strcpy_cap(err, "Replacement must keep the selected function name", cap);
    } else if (!check || !kex_restore(out->krn_mod, check, len + 1) || memcmp(check, src, len)) {
        k_strcpy_cap(err, "Edited KEX failed source verification", cap);
    } else {
        ok = 1;
    }
    if (!ok) unload_cartridge(out);
done:
    uefi_krnc_free_data(check);
    uefi_krnc_free_data(patched);
    return ok;
}

static int commit_cartridge(LoadedCartridge *c) {
    KrnModule *m = c->krn_mod;
    if (!m || !m->pending) return 1;
    if (!esp_commit_image(m)) {
        kex_log("save failed", m->stem);
        return 0;
    }
    kex_log("saved", m->stem);
    char msg[48] = "  [esp] saved ";
    krnc_strapp(msg, sizeof(msg), m->stem);
    krnc_strapp(msg, sizeof(msg), ".KEX");
    agent_push_line(msg, 0xA8C8BE);
    return 1;
}

static void unload_cartridge(LoadedCartridge *c) {
    if (c->krn_mod) { krnc_module_free(c->krn_mod, &g_krnc_mem); uefi_krnc_free_data(c->krn_mod); c->krn_mod = NULL; }
    if (c->handle) { g_bs->UnloadImage(c->handle); c->handle = NULL; }
    if (c->pe_buf) { g_bs->FreePool(c->pe_buf); c->pe_buf = NULL; }
    c->vtable = NULL;
    c->pe_size = 0;
}

/* -------------------------------------------------------------------------
 * Supervisor Drawing Primitives (Picotron Chrome, Editor, Agent, Cursor)
 * ------------------------------------------------------------------------- */
static void sup_fill_rect(int64_t x, int64_t y, int64_t rw, int64_t rh, uint32_t rgb) {
    if (x < 0) { rw += x; x = 0; }
    if (y < 0) { rh += y; y = 0; }
    if (x + rw > g_fb_w) rw = g_fb_w - x;
    if (y + rh > g_fb_h) rh = g_fb_h - y;
    if (rw <= 0 || rh <= 0) return;
    for (int64_t yy = y; yy < y + rh; yy++) {
        uint32_t *row = g_fb_back + yy * g_fb_stride + x;
        for (int64_t xx = 0; xx < rw; xx++) row[xx] = rgb;
    }
}

static void sup_draw_char(int64_t x, int64_t y, char ch, uint32_t fg) {
    for (int64_t r = 0; r < 16; r++) {
        int64_t py = y + r;
        if (py < 0 || py >= g_fb_h) continue;
        int64_t bits = font8x16_row((unsigned char)ch, r);
        uint32_t *row = g_fb_back + py * g_fb_stride;
        for (int64_t c = 0; c < 8; c++) {
            int64_t px = x + c;
            if (px >= 0 && px < g_fb_w && ((bits >> (7 - c)) & 1)) row[px] = fg;
        }
    }
}

static void sup_draw_str(int64_t x, int64_t y, const char *s, uint32_t fg) {
    int64_t cx = x;
    while (s && *s) { sup_draw_char(cx, y, *s++, fg); cx += 8; }
}

/* -------------------------------------------------------------------------
 * Telemetry & Host Bridge Requests (@REQ JSON over COM3)
 * ------------------------------------------------------------------------- */
static void emit_telemetry_event(const char *ev, const char *detail) {
    uart_puts(COM1_PORT, "[KRN] {\"event\":\"");
    uart_puts(COM1_PORT, ev);
    uart_puts(COM1_PORT, "\",\"gen\":");
    uart_put_i64(COM1_PORT, g_gen);
    uart_puts(COM1_PORT, ",\"reloads\":");
    uart_put_i64(COM1_PORT, g_reloads);
    uart_puts(COM1_PORT, ",\"rollbacks\":");
    uart_put_i64(COM1_PORT, g_rollbacks);
    uart_puts(COM1_PORT, ",\"merkle\":\"");
    for (int i = 0; i < 12; i++) uart_putc(COM1_PORT, g_active.merkle[i] ? g_active.merkle[i] : '0');
    uart_puts(COM1_PORT, "\",\"detail\":\"");
    uart_puts_json_escaped(COM1_PORT, detail ? detail : "");
    uart_puts(COM1_PORT, "\"}\n");
}

static void send_host_req_simple(const char *op, const char *arg1, const char *arg2) {
    uart_puts(COM3_PORT, "@REQ {\"op\":\"");
    uart_puts_json_escaped(COM3_PORT, op);
    uart_puts(COM3_PORT, "\"");
    if (arg1) {
        uart_puts(COM3_PORT, ",\"a\":\"");
        uart_puts_json_escaped(COM3_PORT, arg1);
        uart_puts(COM3_PORT, "\"");
    }
    if (arg2) {
        uart_puts(COM3_PORT, ",\"b\":\"");
        uart_puts_json_escaped(COM3_PORT, arg2);
        uart_puts(COM3_PORT, "\"");
    }
    uart_puts(COM3_PORT, "}\n");
}

/* -------------------------------------------------------------------------
 * Guarded Microkernel Window Trampolines (delegates 100% to kernel.krn!)
 * ------------------------------------------------------------------------- */
static int64_t kernel_open_win(int64_t kind, int64_t slot, int64_t ww, int64_t wh) {
    if (!g_kernel_active.vtable || !g_kernel_active.vtable->kern_open_win) return -1;
    uint64_t prev_k = g_in_kernel;
    int64_t wid = -1;
    if (prev_k) {
        *(g_kernel_active.vtable->fuel_ptr) = 5000000LL;
        wid = g_kernel_active.vtable->kern_open_win(g_kstate, kind, slot, ww, wh);
    } else if (krn_setjmp(&g_kernel_jmp) == 0) {
        *(g_kernel_active.vtable->fuel_ptr) = 5000000LL;
        g_in_kernel = 1;
        wid = g_kernel_active.vtable->kern_open_win(g_kstate, kind, slot, ww, wh);
        g_in_kernel = 0;
    } else {
        rollback_kernel(FAULT_CPU_EXCEPTION);
    }
    return wid;
}

static int64_t kernel_win_info(int64_t kind, int64_t slot, int64_t field) {
    if (!g_kernel_active.vtable || !g_kernel_active.vtable->kern_win_info) return 0;
    *(g_kernel_active.vtable->fuel_ptr) = 5000000LL;
    return g_kernel_active.vtable->kern_win_info(g_kstate, kind, slot, field);
}

typedef struct {
    int slot;
    const char *name, *title;
    int width, height, visible;
} Builtin;

static const Builtin tools[] = {
    { APP_SLOT_AGENT,  "agent",   "Karyon Agent (agent.kex)",     466, 360, 1 },
    { APP_SLOT_EDITOR, "editor",  "Chromatin Editor (editor.kex)",560, 340, 0 },
    { 0,               "calc",    "Calculator.kex",              232, 296, 1 },
    { 1,               "shader",  "Shader",                      280, 240, 0 },
    { 4,               "astview", "AST Live Viewer",             592, 560, 0 },
};

static void open_builtin(const Builtin *tool, int visible) {
    if (g_apps[tool->slot].in_use) kernel_open_win(WIN_APP, tool->slot, 0, 0);
    else uefi_open_disk_app(tool->slot, tool->name, tool->title, tool->width, tool->height, visible);
}

static void win_open_tool(int64_t tool_id) {
    if (tool_id >= 0 && (size_t)tool_id < sizeof(tools) / sizeof(*tools))
        open_builtin(&tools[tool_id], 1);
}

/* -------------------------------------------------------------------------
 * Safe Recovery & Rollback (Desktop OS Slot 0 OR App Slots 1..6)
 * ------------------------------------------------------------------------- */
static void format_fault_strings(int fault_code, const char *who) {
    g_last_fault_code = fault_code;
    g_rollbacks++;
    g_fault_banner_frames = 500;
    if (fault_code == FAULT_CONTRACT) {
        k_strcpy_cap(g_fault_title, "SAFE RECOVERY: ROLLED BACK (Karyon Contract Violation)", sizeof(g_fault_title));
        const char *parts[6] = { who, " ", g_trap_kind, " in ", g_trap_fn, ": " };
        size_t pos = 0;
        for (int k = 0; k < 6; k++) {
            const char *s = parts[k];
            while (*s && pos + 1 < sizeof(g_fault_detail)) g_fault_detail[pos++] = *s++;
        }
        const char *e = g_trap_expr;
        while (*e && pos + 1 < sizeof(g_fault_detail)) g_fault_detail[pos++] = *e++;
        g_fault_detail[pos] = 0;
    } else if (fault_code == FAULT_CPU_EXCEPTION) {
        const char *vn = "CPU Exception";
        if (g_exc_vector == 0)  vn = "#DE Divide-by-Zero";
        if (g_exc_vector == 6)  vn = "#UD Invalid Opcode";
        if (g_exc_vector == 13) vn = "#GP General Protection Fault";
        if (g_exc_vector == 14) vn = "#PF Page Fault (Bad Pointer)";
        k_strcpy_cap(g_fault_title, "SAFE RECOVERY: ROLLED BACK (x86_64 IDT Trap)", sizeof(g_fault_title));
        k_strcpy_cap(g_fault_detail, vn, sizeof(g_fault_detail));
    } else if (fault_code == FAULT_STORE) {
        k_strcpy_cap(g_fault_title, "Save failed. Restored the previous executable.", sizeof(g_fault_title));
        k_strcpy_cap(g_fault_detail, "Check the writable FAT32 disk and available space.", sizeof(g_fault_detail));
    } else if (fault_code == FAULT_TIMEOUT) {
        k_strcpy_cap(g_fault_title, "SAFE RECOVERY: ROLLED BACK (Watchdog Loop Timeout)", sizeof(g_fault_title));
        k_strcpy_cap(g_fault_detail, "Cartridge exceeded loop fuel budget (infinite loop caught)", sizeof(g_fault_detail));
    } else {
        k_strcpy_cap(g_fault_title, "HOT-RELOAD REJECTED (PE Chromatin Verify Failed)", sizeof(g_fault_title));
    }
}

static void rollback_desktop(int fault_code) {
    g_in_cartridge = 0;
    g_trace_in_input = 0;
    format_fault_strings(fault_code, "[OS]");
    memcpy(g_live_state, g_backup_state, sizeof(g_live_state));
    g_scratch_off = 0;
    g_probation_frames = 0;
    if (!cart_same(&g_active, &g_good) && cart_valid(&g_good)) {
        unload_cartridge(&g_active);
        g_active = g_good;
    }
    emit_telemetry_event("rollback", g_fault_detail);
    send_host_req_simple("fault_report", "os", g_fault_detail);
}

static void rollback_kernel(int fault_code) {
    g_in_kernel = 0;
    g_in_cartridge = 0;
    g_trace_in_input = 0;
    format_fault_strings(fault_code, "[KERNEL]");
    memcpy(g_kstate, g_kbackup, sizeof(g_kstate));
    g_kernel_probation = 0;
    if (cart_valid(&g_kernel_good) && !cart_same(&g_kernel_active, &g_kernel_good)) {
        unload_cartridge(&g_kernel_active);
        g_kernel_active = g_kernel_good;
    }
    emit_telemetry_event("kernel_rollback", g_fault_detail);
    send_host_req_simple("fault_report", "kernel", g_fault_detail);
    agent_push_line("! Microkernel fault caught & rolled back:", 0xFF77A8);
    agent_push_line(g_fault_detail, 0xFFCCAA);
}

static void rollback_app(int slot, int fault_code) {
    g_in_cartridge = 0;
    g_trace_in_input = 0;
    AppSlot *a = &g_apps[slot];
    format_fault_strings(fault_code, a->title[0] ? a->title : "[APP]");
    memcpy(a->state, a->backup, sizeof(a->state));
    a->probation = 0;
    if (cart_valid(&a->good) && !cart_same(&a->active, &a->good)) {
        unload_cartridge(&a->active);
        a->active = a->good;
    } else {
        /* First-time bad app with no prior good version: cleanly unload & close its window */
        unload_cartridge(&a->active);
        memset(&a->good, 0, sizeof(a->good));
        a->in_use = 0;
        kernel_open_win(WIN_APP, slot, -1, 0);
    }
    emit_telemetry_event("app_rollback", g_fault_detail);
    send_host_req_simple("fault_report", a->title, g_fault_detail);
    agent_push_line("! App fault caught & rolled back:", 0xFF77A8);
    agent_push_line(g_fault_detail, 0xFFCCAA);
}

/* -------------------------------------------------------------------------
 * Hot-Reload Desktop (Slot 0) OR Spawn/Update App (Slots 1..6)
 * ------------------------------------------------------------------------- */
typedef struct __attribute__((packed)) {
    uint8_t  slot;     /* 0 = desktop OS, 1..6 = app slot */
    uint8_t  kind;     /* 0 = desktop, 1 = app */
    uint16_t win_w;
    uint16_t win_h;
    uint16_t reserved;
    char     title[24];
} KrnLoadMeta;

static void handle_krnl_payload(const uint8_t *payload, size_t total_sz) {
    if (total_sz <= sizeof(KrnLoadMeta)) return;
    const KrnLoadMeta *meta = (const KrnLoadMeta *)payload;
    const uint8_t *pe_buf = payload + sizeof(KrnLoadMeta);
    size_t pe_sz = total_sz - sizeof(KrnLoadMeta);

    char err[160] = "";
    if (meta->slot == 0) {
        LoadedCartridge cand;
        if (!load_cartridge_from_buffer(pe_buf, pe_sz, KRN_KIND_DESKTOP, &cand, err, sizeof(err))) {
            g_last_fault_code = FAULT_VERIFY;
            g_rollbacks++;
            g_fault_banner_frames = 500;
            k_strcpy_cap(g_fault_title, "HOT-RELOAD REJECTED (PE Chromatin Verify Failed)", sizeof(g_fault_title));
            k_strcpy_cap(g_fault_detail, err, sizeof(g_fault_detail));
            emit_telemetry_event("verify_rejected", err);
            return;
        }
        memcpy(g_backup_state, g_live_state, sizeof(g_live_state));
        g_scratch_off = 0;
        if (cart_valid(&g_active) && !cart_same(&g_active, &g_good)) unload_cartridge(&g_active);
        g_active = cand;
        g_reloads++;
        g_probation_frames = 10;
        emit_telemetry_event("hot_reload_probation", g_active.module);
    } else if (meta->slot >= 1 && meta->slot <= MAX_APPS) {
        int s = meta->slot - 1;
        AppSlot *a = &g_apps[s];
        LoadedCartridge cand;
        if (!load_cartridge_from_buffer(pe_buf, pe_sz, KRN_KIND_APP, &cand, err, sizeof(err))) {
            g_last_fault_code = FAULT_VERIFY;
            g_rollbacks++;
            g_fault_banner_frames = 500;
            k_strcpy_cap(g_fault_title, "APP LOAD REJECTED (PE Chromatin Verify Failed)", sizeof(g_fault_title));
            k_strcpy_cap(g_fault_detail, err, sizeof(g_fault_detail));
            emit_telemetry_event("verify_rejected", err);
            send_host_req_simple("fault_report", meta->title, err);
            return;
        }
        memcpy(a->backup, a->state, sizeof(a->state));
        if (cart_valid(&a->active) && !cart_same(&a->active, &a->good)) unload_cartridge(&a->active);
        a->active = cand;
        a->in_use = 1;
        a->probation = 10;
        k_strcpy_cap(a->title, meta->title[0] ? meta->title : cand.module, sizeof(a->title));
        int64_t ww = meta->win_w >= 140 ? meta->win_w : 260;
        int64_t wh = meta->win_h >= 120 ? meta->win_h : 280;
        kernel_open_win(WIN_APP, s, ww, wh);
        /* Initialize state ONLY on first load of this slot; hot-reloads preserve live state[]! */
        if (!cart_valid(&a->good)) {
            memset(a->state, 0, sizeof(a->state));
            int fault = krn_setjmp(&g_recovery_jmp);
            if (fault != 0) {
                rollback_app(s, fault);
                return;
            }
            *(a->active.vtable->fuel_ptr) = 20000000LL;
            g_in_cartridge = 1;
            a->active.vtable->app_init(a->state, ww, wh - TITLE_H);
            g_in_cartridge = 0;
        }
        g_reloads++;
        emit_telemetry_event("app_loaded", a->title);
    }
}

/* -------------------------------------------------------------------------
 * 100% Native In-UEFI Chromatin + krnc + FAT32 Compiler Primitives
 * (Agent UI & TOOL:/FINAL: engine live in pure-Karyon apps/agent.krn!)
 * ------------------------------------------------------------------------- */
static void uefi_open_disk_app(int slot, const char *name, const char *title,
                               int64_t ww, int64_t wh, int visible) {
    if (slot < 0 || slot >= MAX_APPS) return;
    char err[160] = "";
    LoadedCartridge cand;
    if (!load_disk_executable(name, KRN_KIND_APP, &cand, err, sizeof(err))) {
        kex_log("load failed", name);
        uart_puts(COM1_PORT, err);
        uart_puts(COM1_PORT, "\n");
        return;
    }
    const KexHeader *h = &cand.krn_mod->header;
    if (!title) title = h->title[0] ? h->title : h->module;
    if (!ww) ww = h->width >= 180 && h->width <= 520 ? h->width : 240;
    if (!wh) wh = h->height >= 160 && h->height <= 460 ? h->height : 280;
    AppSlot *a = &g_apps[slot];
    a->good = cand;
    a->active = cand;
    a->in_use = 1;
    a->probation = 0;
    k_strcpy_cap(a->name, name, sizeof(a->name));
    k_strcpy_cap(a->title, title, sizeof(a->title));
    kernel_open_win(WIN_APP, slot, ww, wh);
    if (!visible) kernel_open_win(WIN_APP, slot, -1, 0);
    memset(a->state, 0, sizeof(a->state));
    int fault = krn_setjmp(&g_recovery_jmp);
    if (fault) {
        rollback_app(slot, fault);
        return;
    }
    *(a->active.vtable->fuel_ptr) = 20000000LL;
    g_in_cartridge = 1;
    a->active.vtable->app_init(a->state, ww, wh - TITLE_H);
    g_in_cartridge = 0;
    memcpy(a->backup, a->state, sizeof(a->state));
}

static int uefi_find_app_slot(const char *name) {
    for (int i = 0; i < MAX_APPS; i++) {
        if (g_apps[i].in_use && krnc_streq(g_apps[i].name, name)) return i;
    }
    return -1;
}

static int uefi_alloc_app_slot(const char *name) {
    int ex = uefi_find_app_slot(name);
    if (ex >= 0) return ex;
    if (krnc_streq(name, "calc")) return 0;
    if (krnc_streq(name, "shader")) return 1;
    if (krnc_streq(name, "astview")) return 4;
    if (krnc_streq(name, "agent")) return APP_SLOT_AGENT;
    if (krnc_streq(name, "editor")) return APP_SLOT_EDITOR;
    for (int i = 2; i < APP_SLOT_AGENT; i++) {
        if (i == 4) continue; /* keep slot 4 cleanly for AST Viewer unless full */
        if (!g_apps[i].in_use) return i;
    }
    return -1;
}

static void uefi_lower_copy(char *dst, const char *src, size_t cap) {
    size_t i = 0;
    while (src && src[i] && i + 1 < cap) {
        char ch = src[i++];
        if (ch >= 'A' && ch <= 'Z') ch = (char)(ch - 'A' + 'a');
        dst[i - 1] = ch;
    }
    if (cap > 0) dst[i] = 0;
}

/* Discover custom apps on reboot from the .KEX directory itself. No loose
 * sources, registry or companion manifest are needed to reopen them. */
static void restore_custom_apps(void) {
    EFI_FILE_PROTOCOL *dir = esp_directory();
    if (!dir) return;
    uint64_t buf[96];
    for (;;) {
        uint64_t n = sizeof(buf);
        if (EFI_ERROR(dir->Read(dir, &n, buf)) || !n) break;
        EFI_FILE_INFO *info = (EFI_FILE_INFO *)buf;
        if (info->Attribute & 0x10) continue;
        char name[14];
        unsigned i = 0;
        while (i < 13 && info->FileName[i] && info->FileName[i] < 128) {
            char c = (char)info->FileName[i];
            name[i++] = c >= 'A' && c <= 'Z' ? (char)(c + 32) : c;
        }
        if (info->FileName[i] || i < 5 || i > 12) continue;
        name[i] = 0;
        if (!krnc_streq(name + i - 4, ".kex") && !krnc_streq(name + i - 4, ".old")) continue;
        name[i - 4] = 0;
        if (!esp_valid_stem(name) || krnc_streq(name, "desktop") || krnc_streq(name, "kernel") ||
            uefi_find_app_slot(name) >= 0) continue;
        int slot = uefi_alloc_app_slot(name);
        if (slot >= 2 && slot < APP_SLOT_AGENT && slot != 4)
            uefi_open_disk_app(slot, name, NULL, 0, 0, 1);
    }
    dir->Close(dir);
}

static int uefi_patch_os_fn(const char *fn_name, const char *code, char *msg_out, size_t msg_cap) {
    uint64_t t0 = rdtsc_now();
    LoadedCartridge cand;
    char err[200] = "";
    if (!compile_edit(g_active.krn_mod, fn_name, code, 0, KRN_KIND_DESKTOP, "desktop",
                      "", 0, 0, &cand, err, sizeof(err))) {
        k_strcpy_cap(msg_out, err, msg_cap);
        return 0;
    }
    uint64_t dt_us = (rdtsc_now() - t0) * 1000ULL / g_tsc_per_ms;

    memcpy(g_backup_state, g_live_state, sizeof(g_live_state));
    g_scratch_off = 0;
    if (cart_valid(&g_active) && !cart_same(&g_active, &g_good)) unload_cartridge(&g_active);
    g_active = cand;
    g_reloads++;
    g_probation_frames = 10;

    /* Immediate guarded 1-frame smoke probe inside UEFI! */
    int fault = krn_setjmp(&g_recovery_jmp);
    if (fault != 0) {
        rollback_desktop(fault);
        msg_out[0] = 0;
        krnc_strapp(msg_out, msg_cap, "Runtime fault rolled back: ");
        krnc_strapp(msg_out, msg_cap, g_fault_detail);
        return 0;
    }
    *(g_active.vtable->fuel_ptr) = 25000000LL;
    g_in_cartridge = 1;
    g_active.vtable->tick(g_live_state, 16, 0);
    g_active.vtable->render(g_live_state, (uint8_t *)g_fb_back, g_fb_w, g_fb_h, g_fb_stride);
    g_in_cartridge = 0;

    char mk12[13]; memcpy(mk12, g_active.merkle, 12); mk12[12] = 0;
    msg_out[0] = 0;
    krnc_strapp(msg_out, msg_cap, "OK patched OS fn ");
    krnc_strapp(msg_out, msg_cap, fn_name);
    krnc_strapp(msg_out, msg_cap, " merkle=#");
    krnc_strapp(msg_out, msg_cap, mk12);
    krnc_strapp(msg_out, msg_cap, " x86_64=");
    krnc_strapp_i64(msg_out, msg_cap, g_active.pe_bytes);
    krnc_strapp(msg_out, msg_cap, "B (");
    krnc_strapp_i64(msg_out, msg_cap, (int64_t)(dt_us / 1000ULL));
    krnc_strapp(msg_out, msg_cap, ".");
    krnc_strapp_i64(msg_out, msg_cap, (int64_t)((dt_us % 1000ULL) / 100ULL));
    krnc_strapp(msg_out, msg_cap, "ms) saving KEX after probation");

    char log1[96]; log1[0] = 0;
    krnc_strapp(log1, sizeof(log1), "  [krnc] patch_os(");
    krnc_strapp(log1, sizeof(log1), fn_name);
    krnc_strapp(log1, sizeof(log1), ") -> ");
    krnc_strapp_i64(log1, sizeof(log1), g_active.pe_bytes);
    krnc_strapp(log1, sizeof(log1), "B x86_64");
    agent_push_line(log1, 0x8ED1B9);
    emit_telemetry_event("hot_reload_probation", g_active.module);
    return 1;
}

static int uefi_patch_kernel_fn(const char *fn_name, const char *code, char *msg_out, size_t msg_cap) {
    uint64_t t0 = rdtsc_now();
    LoadedCartridge cand;
    char err[200] = "";
    if (!compile_edit(g_kernel_active.krn_mod, fn_name, code, 0, KRN_KIND_KERNEL, "kernel",
                      "", 0, 0, &cand, err, sizeof(err))) {
        k_strcpy_cap(msg_out, err, msg_cap);
        return 0;
    }
    uint64_t dt_us = (rdtsc_now() - t0) * 1000ULL / g_tsc_per_ms;

    memcpy(g_kbackup, g_kstate, sizeof(g_kstate));
    if (cart_valid(&g_kernel_active) && !cart_same(&g_kernel_active, &g_kernel_good))
        unload_cartridge(&g_kernel_active);
    g_kernel_active = cand;
    g_reloads++;
    g_kernel_probation = 10;

    /* Immediate guarded 1-frame microkernel smoke probe under g_kernel_jmp! */
    int fault = krn_setjmp(&g_kernel_jmp);
    if (fault != 0) {
        rollback_kernel(fault);
        msg_out[0] = 0;
        krnc_strapp(msg_out, msg_cap, "Microkernel fault rolled back: ");
        krnc_strapp(msg_out, msg_cap, g_fault_detail);
        return 0;
    }
    *(g_kernel_active.vtable->fuel_ptr) = 25000000LL;
    g_in_kernel = 1;
    g_kernel_active.vtable->kern_render(g_kstate, (uint8_t *)g_fb_back, g_fb_stride, g_fb_w, g_fb_h, 16, 0);
    g_in_kernel = 0;

    char mk12[13]; memcpy(mk12, g_kernel_active.merkle, 12); mk12[12] = 0;
    msg_out[0] = 0;
    krnc_strapp(msg_out, msg_cap, "OK patched KERNEL fn ");
    krnc_strapp(msg_out, msg_cap, fn_name);
    krnc_strapp(msg_out, msg_cap, " merkle=#");
    krnc_strapp(msg_out, msg_cap, mk12);
    krnc_strapp(msg_out, msg_cap, " x86_64=");
    krnc_strapp_i64(msg_out, msg_cap, g_kernel_active.pe_bytes);
    krnc_strapp(msg_out, msg_cap, "B (");
    krnc_strapp_i64(msg_out, msg_cap, (int64_t)(dt_us / 1000ULL));
    krnc_strapp(msg_out, msg_cap, ".");
    krnc_strapp_i64(msg_out, msg_cap, (int64_t)((dt_us % 1000ULL) / 100ULL));
    krnc_strapp(msg_out, msg_cap, "ms) saving KEX after probation");

    char log1[96]; log1[0] = 0;
    krnc_strapp(log1, sizeof(log1), "  [krnc] patch_kernel(");
    krnc_strapp(log1, sizeof(log1), fn_name);
    krnc_strapp(log1, sizeof(log1), ") -> ");
    krnc_strapp_i64(log1, sizeof(log1), g_kernel_active.pe_bytes);
    krnc_strapp(log1, sizeof(log1), "B x86_64");
    agent_push_line(log1, 0x8ED1B9);
    emit_telemetry_event("kernel_hot_reload", g_kernel_active.module);
    return 1;
}

static int uefi_spawn_or_replace_app(const char *raw_name, const char *title, int64_t ww, int64_t wh,
                                         const char *patch_fn,
                                     const char *code, size_t code_len, char *msg_out, size_t msg_cap) {
    char key[24];
    uefi_lower_copy(key, raw_name, sizeof(key));
    if (!esp_valid_stem(key) || krnc_streq(key, "kernel") || krnc_streq(key, "desktop")) {
        k_strcpy_cap(msg_out, "Choose a non-reserved name of 1-8 letters, digits or underscores", msg_cap);
        return 0;
    }
    int s = uefi_alloc_app_slot(key);
    if (s < 0) { k_strcpy_cap(msg_out, "No free application slots", msg_cap); return 0; }
    if ((s == APP_SLOT_AGENT || s == APP_SLOT_EDITOR) && g_apps[s].probation) {
        k_strcpy_cap(msg_out, "Previous change still on probation", msg_cap);
        return 0;
    }
    if (ww < 180) ww = 180;
    if (ww > 520) ww = 520;
    if (wh < 160) wh = 160;
    if (wh > 460) wh = 460;

    uint64_t t0 = rdtsc_now();
    LoadedCartridge cand;
    char err[200] = "";
    if (!compile_edit(g_apps[s].active.krn_mod, patch_fn, code, code_len, KRN_KIND_APP,
                      key, title, (uint16_t)ww, (uint16_t)wh, &cand, err, sizeof(err))) {
        k_strcpy_cap(msg_out, err, msg_cap);
        return 0;
    }
    uint64_t dt_us = (rdtsc_now() - t0) * 1000ULL / g_tsc_per_ms;

    AppSlot *a = &g_apps[s];
    int first_load = (!a->in_use || !cart_valid(&a->good));
    memcpy(a->backup, a->state, sizeof(a->state));
    if (cart_valid(&a->active) && !cart_same(&a->active, &a->good))
        unload_cartridge(&a->active);
    a->active = cand;
    a->in_use = 1;
    a->probation = 10;
    k_strcpy_cap(a->name, key, sizeof(a->name));
    if (title != a->title) k_strcpy_cap(a->title, (title && title[0]) ? title : cand.module, sizeof(a->title));
    kernel_open_win(WIN_APP, s, ww, wh);
    int64_t wx = kernel_win_info(WIN_APP, s, 1);
    int64_t wy = kernel_win_info(WIN_APP, s, 2);
    int64_t rw = kernel_win_info(WIN_APP, s, 3);
    int64_t rh = kernel_win_info(WIN_APP, s, 4);
    if (rw <= 0) rw = ww;
    if (rh <= 0) rh = wh;

    /* Initialize state ONLY on first load; hot-reload preserves live state[]! */
    int fault = krn_setjmp(&g_recovery_jmp);
    if (fault != 0) {
        rollback_app(s, fault);
        msg_out[0] = 0;
        krnc_strapp(msg_out, msg_cap, "Runtime fault rolled back: ");
        krnc_strapp(msg_out, msg_cap, g_fault_detail);
        return 0;
    }
    if (first_load) {
        memset(a->state, 0, sizeof(a->state));
        *(a->active.vtable->fuel_ptr) = 20000000LL;
        g_in_cartridge = 1;
        a->active.vtable->app_init(a->state, rw, rh - TITLE_H);
        g_in_cartridge = 0;
    }
    /* Immediate guarded 1-frame smoke probe (avoid nested ticks during self-patches) */
    clip_set_rect(wx, wy + TITLE_H, rw, rh - TITLE_H);
    *(a->active.vtable->fuel_ptr) = 20000000LL;
    g_in_cartridge = 1;
    if (s != APP_SLOT_AGENT && s != APP_SLOT_EDITOR) a->active.vtable->app_tick(a->state, 16, 0);
    a->active.vtable->app_render(a->state, (uint8_t *)g_fb_back, g_fb_stride, g_fb_w, g_fb_h,
                                 wx, wy + TITLE_H, rw, rh - TITLE_H);
    g_in_cartridge = 0;
    clip_set_full();
    g_reloads++;

    /* Notify recorder of window bounds (pure UI metadata) */
    char dim[32]; dim[0] = 0;
    krnc_strapp_i64(dim, sizeof(dim), rw);
    krnc_strapp(dim, sizeof(dim), "x");
    krnc_strapp_i64(dim, sizeof(dim), rh);
    send_host_req_simple("app_meta", key, dim);

    char mk12[13]; memcpy(mk12, a->active.merkle, 12); mk12[12] = 0;
    msg_out[0] = 0;
    krnc_strapp(msg_out, msg_cap, "OK ");
    krnc_strapp(msg_out, msg_cap, first_load ? "spawned " : "hot-replaced ");
    krnc_strapp(msg_out, msg_cap, a->title);
    krnc_strapp(msg_out, msg_cap, " slot=");
    krnc_strapp_i64(msg_out, msg_cap, s + 1);
    krnc_strapp(msg_out, msg_cap, " merkle=#");
    krnc_strapp(msg_out, msg_cap, mk12);
    krnc_strapp(msg_out, msg_cap, " x86_64=");
    krnc_strapp_i64(msg_out, msg_cap, a->active.pe_bytes);
    krnc_strapp(msg_out, msg_cap, "B (");
    krnc_strapp_i64(msg_out, msg_cap, (int64_t)(dt_us / 1000ULL));
    krnc_strapp(msg_out, msg_cap, ".");
    krnc_strapp_i64(msg_out, msg_cap, (int64_t)((dt_us % 1000ULL) / 100ULL));
    krnc_strapp(msg_out, msg_cap, "ms) saving KEX after probation");

    char log1[96]; log1[0] = 0;
    krnc_strapp(log1, sizeof(log1), "  [krnc] ");
    krnc_strapp(log1, sizeof(log1), first_load ? "compile " : "reload ");
    krnc_strapp(log1, sizeof(log1), a->title);
    krnc_strapp(log1, sizeof(log1), " -> ");
    krnc_strapp_i64(log1, sizeof(log1), a->active.pe_bytes);
    krnc_strapp(log1, sizeof(log1), "B x86_64");
    agent_push_line(log1, 0x8ED1B9);
    emit_telemetry_event("app_loaded", a->title);
    return 1;
}

static int uefi_patch_app_fn(const char *raw_name, const char *fn_name, const char *code, char *msg_out, size_t msg_cap) {
    char key[24]; uefi_lower_copy(key, raw_name, sizeof(key));
    int s = uefi_find_app_slot(key);
    if (s < 0 || !g_apps[s].active.krn_mod) {
        msg_out[0] = 0;
        krnc_strapp(msg_out, msg_cap, "Unknown app: ");
        krnc_strapp(msg_out, msg_cap, key);
        return 0;
    }
    int64_t ww = kernel_win_info(WIN_APP, s, 3);
    int64_t wh = kernel_win_info(WIN_APP, s, 4);
    if (ww <= 0) ww = 260;
    if (wh <= 0) wh = 280;
    return uefi_spawn_or_replace_app(key, g_apps[s].title, ww, wh, fn_name, code, 0, msg_out, msg_cap);
}

static void handle_kmsg_payload(const uint8_t *payload, size_t total_sz) {
    if (total_sz < 2) return;
    uint8_t ch = payload[0];
    const char *txt = (const char *)(payload + 1);
    size_t len = total_sz - 1;

    if (ch == 7) { /* Raw LLM reply -> deposit into Bank 0 for pure-Karyon apps/agent.krn! */
        IoBank *b0 = &g_io_banks[0];
        size_t cp = len < (b0->cap - 1) ? len : (b0->cap - 1);
        memcpy(b0->data, txt, cp);
        b0->len = cp;
        b0->data[cp] = 0;
        b0->ready = 1;
        return;
    }

    static char tmp[1024];
    if (len >= sizeof(tmp)) len = sizeof(tmp) - 1;
    memcpy(tmp, txt, len);
    tmp[len] = 0;

    if (ch == 1) { /* Agent chat output */
        sys_log_push('3', tmp);
        kernel_open_win(WIN_APP, APP_SLOT_AGENT, 0, 0);
    } else if (ch == 5) { /* Agent progress/tool line */
        sys_log_push('1', tmp);
    } else if (ch == 6) { /* Synthetic mouse event: "x,y,btn" */
        int64_t vals[3] = {g_mx, g_my, 0};
        int vi = 0;
        for (size_t i = 0; i < len && vi < 3; ) {
            int64_t v = 0;
            while (i < len && tmp[i] >= '0' && tmp[i] <= '9') { v = v * 10 + (tmp[i] - '0'); i++; }
            vals[vi++] = v;
            if (i < len && tmp[i] == ',') i++;
        }
        g_syn_mx = vals[0];
        g_syn_my = vals[1];
        g_syn_mbtn = vals[2];
        g_syn_mouse_pending = 1;
    }
}

/* -------------------------------------------------------------------------
 * COM3 (0x3E8) FIFO-Safe Frame Receiver (KRNL + KMSG)
 * ------------------------------------------------------------------------- */
#define MAX_RX_PE_SIZE (512 * 1024)
static uint8_t *g_rx_buf = NULL;

static void poll_com3_bridge(void) {
    if (!g_rx_buf) return;
    uint8_t b = 0;
    if (!uart_try_getc(COM3_PORT, &b)) return;
    if (b != 'K') return;

    __asm__ volatile("cli");
    uint8_t hdr[12];
    hdr[0] = 'K';
    size_t hpos = 1;
    uint64_t spin = 0;
    while (hpos < 12) {
        if (uart_try_getc(COM3_PORT, &b)) { hdr[hpos++] = b; spin = 0; }
        else if (++spin > 50000000ULL) { __asm__ volatile("sti"); return; }
    }
    int is_krnl = (memcmp(hdr, "KRNL", 4) == 0);
    int is_kmsg = (memcmp(hdr, "KMSG", 4) == 0);
    if (!is_krnl && !is_kmsg) { __asm__ volatile("sti"); return; }

    uint32_t expected_sz  = *(const uint32_t *)(hdr + 4);
    uint32_t expected_crc = *(const uint32_t *)(hdr + 8);
    if (expected_sz < 2 || expected_sz >= MAX_RX_PE_SIZE - 1) {
        __asm__ volatile("sti");
        uart_puts(COM3_PORT, "ERR_SIZE\n");
        return;
    }

    uart_puts(COM3_PORT, "RDY\n");
    size_t pos = 0;
    spin = 0;
    while (pos < expected_sz) {
        size_t chunk = expected_sz - pos;
        if (chunk > 14) chunk = 14;
        size_t got = 0;
        while (got < chunk) {
            if (uart_try_getc(COM3_PORT, &b)) { g_rx_buf[pos++] = b; got++; spin = 0; }
            else if (++spin > 200000000ULL) {
                __asm__ volatile("sti");
                uart_puts(COM3_PORT, "ERR_TIMEOUT\n");
                return;
            }
        }
        uart_putc(COM3_PORT, '.');
    }
    __asm__ volatile("sti");

    if (krn_crc32(g_rx_buf, expected_sz) != expected_crc) {
        uart_puts(COM3_PORT, "ERR_CRC\n");
        return;
    }
    g_rx_buf[expected_sz] = 0;
    uart_puts(COM3_PORT, "ACK\n");
    if (is_krnl) handle_krnl_payload(g_rx_buf, expected_sz);
    else handle_kmsg_payload(g_rx_buf, expected_sz);
}

/* All UI windows (Agent, Editor, Calc, AST Viewer, user apps) now run as pure Karyon cartridges! */

/* -------------------------------------------------------------------------
 * Hardware Mouse Polling (USB Tablet / PS2 -> routed to kernel.krn!)
 * ------------------------------------------------------------------------- */
static void poll_mouse(void) {
    g_prev_mbtn = g_mbtn;
    if (g_syn_mouse_pending) {
        g_mx = g_syn_mx;
        g_my = g_syn_my;
        g_mbtn = g_syn_mbtn;
        g_syn_mouse_pending = 0;
    } else if (g_abs_ptr) {
        EFI_ABSOLUTE_POINTER_STATE st;
        if (g_abs_ptr->GetState(g_abs_ptr, &st) == EFI_SUCCESS && g_abs_ptr->Mode) {
            uint64_t rx = g_abs_ptr->Mode->AbsoluteMaxX - g_abs_ptr->Mode->AbsoluteMinX;
            uint64_t ry = g_abs_ptr->Mode->AbsoluteMaxY - g_abs_ptr->Mode->AbsoluteMinY;
            if (rx > 0) g_mx = (int64_t)(((st.CurrentX - g_abs_ptr->Mode->AbsoluteMinX) * (uint64_t)(g_fb_w - 1)) / rx);
            if (ry > 0) g_my = (int64_t)(((st.CurrentY - g_abs_ptr->Mode->AbsoluteMinY) * (uint64_t)(g_fb_h - 1)) / ry);
            g_mbtn = (int64_t)(st.ActiveButtons & 3);
        }
    } else if (g_rel_ptr) {
        EFI_SIMPLE_POINTER_STATE st;
        if (g_rel_ptr->GetState(g_rel_ptr, &st) == EFI_SUCCESS) {
            g_mx += st.RelativeMovementX / 2;
            g_my += st.RelativeMovementY / 2;
            g_mbtn = (st.LeftButton ? 1 : 0) | (st.RightButton ? 2 : 0);
        }
    }
    if (g_mx < 0) g_mx = 0;
    if (g_mx >= g_fb_w) g_mx = g_fb_w - 1;
    if (g_my < 0) g_my = 0;
    if (g_my >= g_fb_h) g_my = g_fb_h - 1;
    g_mclicked  = ((g_mbtn & 1) && !(g_prev_mbtn & 1)) ? 1 : 0;
    g_mreleased = (!(g_mbtn & 1) && (g_prev_mbtn & 1)) ? 1 : 0;
}

/* -------------------------------------------------------------------------
 * UEFI Entry Point
 * ------------------------------------------------------------------------- */
EFI_STATUS EFIAPI EfiMain(EFI_HANDLE ImageHandle, EFI_SYSTEM_TABLE *SystemTable) {
    g_image_handle = ImageHandle;
    g_st = SystemTable;
    g_bs = SystemTable->BootServices;
    g_bs->SetWatchdogTimer(0, 0, 0, NULL);

    uart_init(COM1_PORT);
    uart_init(COM3_PORT);
    uart_puts(COM1_PORT, "[KRN] {\"event\":\"boot_start\",\"os\":\"KaryonOS v2 Picotron UEFI\"}\n");

    install_idt_hooks();

    /* Locate GOP (prefer 1024x768 32-bit) */
    if (EFI_ERROR(g_bs->LocateProtocol(&gEfiGraphicsOutputProtocolGuid, NULL, (void **)&g_gop)) || !g_gop) {
        for (;;) {}
    }
    uint32_t best_mode = g_gop->Mode->Mode;
    for (uint32_t m = 0; m < g_gop->Mode->MaxMode; m++) {
        uint64_t isz = 0;
        EFI_GRAPHICS_OUTPUT_MODE_INFORMATION *info = NULL;
        if (EFI_ERROR(g_gop->QueryMode(g_gop, m, &isz, &info)) || !info) continue;
        if (info->PixelFormat <= 1 && info->HorizontalResolution == 1024 && info->VerticalResolution == 768) {
            best_mode = m; break;
        }
    }
    g_gop->SetMode(g_gop, best_mode);
    g_fb_hw = (uint32_t *)(uintptr_t)g_gop->Mode->FrameBufferBase;
    g_fb_w = (int64_t)g_gop->Mode->Info->HorizontalResolution;
    g_fb_h = (int64_t)g_gop->Mode->Info->VerticalResolution;
    g_fb_stride = (int64_t)g_gop->Mode->Info->PixelsPerScanLine;
    g_mx = g_fb_w / 2; g_my = g_fb_h / 2;

    size_t fb_bytes = (size_t)g_fb_stride * (size_t)g_fb_h * 4;
    if (EFI_ERROR(g_bs->AllocatePool(EfiLoaderData, fb_bytes, (void **)&g_fb_back))) g_fb_back = g_fb_hw;
    g_bs->AllocatePool(EfiLoaderData, MAX_RX_PE_SIZE, (void **)&g_rx_buf);

    /* Locate USB Tablet Absolute Pointer (preferred) or PS/2 Simple Pointer */
    if (!EFI_ERROR(g_bs->LocateProtocol(&gEfiAbsolutePointerProtocolGuid, NULL, (void **)&g_abs_ptr)) && g_abs_ptr) {
        g_abs_ptr->Reset(g_abs_ptr, 0);
    } else if (!EFI_ERROR(g_bs->LocateProtocol(&gEfiSimplePointerProtocolGuid, NULL, (void **)&g_rel_ptr)) && g_rel_ptr) {
        g_rel_ptr->Reset(g_rel_ptr, 0);
    }

    uint64_t t0 = rdtsc_now(); g_bs->Stall(10000); uint64_t t1 = rdtsc_now();
    if (t1 > t0) g_tsc_per_ms = (t1 - t0) / 10ULL;
    if (g_tsc_per_ms < 10000ULL) g_tsc_per_ms = 2000000ULL;
    g_boot_tsc = rdtsc_now();

    /* Load native cartridges. No .ast reads or source compilation on boot. */
    char err[160] = "";
    if (!load_disk_executable("kernel", KRN_KIND_KERNEL, &g_kernel_good, err, sizeof(err))) {
        uart_puts(COM1_PORT, "[KRN] {\"event\":\"fatal\",\"detail\":\"KERNEL.KEX load failed\"}\n");
        uart_puts(COM1_PORT, err);
        sup_fill_rect(0, 0, g_fb_w, g_fb_h, 0x3B0D14);
        sup_draw_str(40, 40, "FATAL: Could not load KERNEL.KEX", 0xFFF1E8);
        sup_draw_str(40, 66, err, 0xFFCCAA);
        memcpy(g_fb_hw, g_fb_back, fb_bytes);
        for (;;) {}
    }
    g_kernel_active = g_kernel_good;
    memset(g_kstate, 0, sizeof(g_kstate));
    if (krn_setjmp(&g_kernel_jmp) == 0) {
        *(g_kernel_active.vtable->fuel_ptr) = 25000000LL;
        g_in_kernel = 1;
        g_kernel_active.vtable->kern_init(g_kstate, g_fb_w, g_fb_h);
        g_in_kernel = 0;
    }
    memcpy(g_kbackup, g_kstate, sizeof(g_kstate));

    if (!load_disk_executable("desktop", KRN_KIND_DESKTOP, &g_good, err, sizeof(err))) {
        uart_puts(COM1_PORT, "[KRN] {\"event\":\"fatal\",\"detail\":\"DESKTOP.KEX load failed\"}\n");
        uart_puts(COM1_PORT, err);
        sup_fill_rect(0, 0, g_fb_w, g_fb_h, 0x3B0D14);
        sup_draw_str(40, 40, "FATAL: Could not load DESKTOP.KEX", 0xFFF1E8);
        sup_draw_str(40, 66, err, 0xFFCCAA);
        memcpy(g_fb_hw, g_fb_back, fb_bytes);
        for (;;) {}
    }

    g_active = g_good;
    g_gen = 1;
    memset(g_live_state, 0, sizeof(g_live_state));
    memset(g_apps, 0, sizeof(g_apps));

    /* Initialize Desktop OS cartridge */
    if (krn_setjmp(&g_recovery_jmp) == 0) {
        *(g_active.vtable->fuel_ptr) = 25000000LL;
        g_in_cartridge = 1;
        g_active.vtable->init(g_live_state, g_fb_w, g_fb_h);
        g_in_cartridge = 0;
    }
    memcpy(g_backup_state, g_live_state, sizeof(g_live_state));

    /* Load every built-in so the agent can inspect even a hidden app. */
    for (int id = 4; id >= 0; --id) open_builtin(&tools[id], tools[id].visible);
    restore_custom_apps();

    emit_telemetry_event("boot_ready", g_active.module);

    /* Main Minimal HAL Event Loop — delegates 100% of WM/Input/Compositing to kernel.krn! */
    int64_t frame_num = 0;
    uint64_t prev_tsc = rdtsc_now(), fps_tsc = prev_tsc;
    int64_t fps_cnt = 0;

    for (;;) {
        g_trace_frame++;
        poll_com3_bridge();
        poll_mouse();

        /* 1. Route mouse into pure-Karyon microkernel (drag, resize, focus, hit-test) */
        if (krn_setjmp(&g_kernel_jmp) == 0) {
            *(g_kernel_active.vtable->fuel_ptr) = 20000000LL;
            g_in_kernel = 1;
            g_trace_in_input = (g_mclicked != 0) ? 1 : 0;
            g_kernel_active.vtable->kern_on_mouse(g_kstate, g_mx, g_my, g_mbtn, g_mclicked);
            g_trace_in_input = 0;
            g_in_kernel = 0;
        } else {
            rollback_kernel(FAULT_CPU_EXCEPTION);
        }

        /* 2. Route keyboard into pure-Karyon microkernel */
        EFI_INPUT_KEY key;
        while (g_st->ConIn && g_st->ConIn->ReadKeyStroke(g_st->ConIn, &key) == EFI_SUCCESS) {
            if (krn_setjmp(&g_kernel_jmp) == 0) {
                *(g_kernel_active.vtable->fuel_ptr) = 20000000LL;
                g_in_kernel = 1;
                g_trace_in_input = 1;
                g_kernel_active.vtable->kern_on_key(g_kstate, (int64_t)key.UnicodeChar, (int64_t)key.ScanCode);
                g_trace_in_input = 0;
                g_in_kernel = 0;
            } else {
                rollback_kernel(FAULT_CPU_EXCEPTION);
            }
        }

        uint64_t now = rdtsc_now();
        int64_t dt_ms = (int64_t)((now - prev_tsc) / g_tsc_per_ms);
        if (dt_ms < 1) dt_ms = 16;
        if (dt_ms > 200) dt_ms = 200;
        prev_tsc = now;
        g_uptime_ms = (int64_t)((now - g_boot_tsc) / g_tsc_per_ms);

        /* 2.5. Tick all active Karyon apps outside kern_render (zero re-entrancy for agent.krn / editor.krn!) */
        for (int s = 0; s < MAX_APPS; s++) {
            if (!g_apps[s].in_use || !g_apps[s].active.vtable) continue;
            int afault = krn_setjmp(&g_recovery_jmp);
            if (afault != 0) {
                rollback_app(s, afault);
            } else {
                *(g_apps[s].active.vtable->fuel_ptr) = 20000000LL;
                g_in_cartridge = 1;
                g_apps[s].active.vtable->app_tick(g_apps[s].state, dt_ms, frame_num);
                g_in_cartridge = 0;
                if (g_apps[s].probation > 0) {
                    g_apps[s].probation--;
                    if (g_apps[s].probation == 0) {
                        if (!commit_cartridge(&g_apps[s].active)) {
                            rollback_app(s, FAULT_STORE);
                            continue;
                        }
                        if (cart_valid(&g_apps[s].good) && !cart_same(&g_apps[s].good, &g_apps[s].active))
                            unload_cartridge(&g_apps[s].good);
                        g_apps[s].good = g_apps[s].active;
                        memcpy(g_apps[s].backup, g_apps[s].state, sizeof(g_apps[s].state));
                        emit_telemetry_event("app_committed", g_apps[s].title);
                    }
                }
            }
        }

        /* 3. Run pure-Karyon microkernel compositor (Desktop -> Tiling -> Chrome -> Apps -> HUD -> Cursor) */
        int kfault = krn_setjmp(&g_kernel_jmp);
        if (kfault != 0) {
            rollback_kernel(kfault);
        } else {
            *(g_kernel_active.vtable->fuel_ptr) = 25000000LL;
            g_in_kernel = 1;
            g_kernel_active.vtable->kern_render(
                g_kstate, (uint8_t *)g_fb_back, g_fb_stride, g_fb_w, g_fb_h, dt_ms, frame_num);
            g_in_kernel = 0;
            if (g_kernel_probation > 0) {
                g_kernel_probation--;
                if (g_kernel_probation == 0) {
                    if (!commit_cartridge(&g_kernel_active)) {
                        rollback_kernel(FAULT_STORE);
                        continue;
                    }
                    if (cart_valid(&g_kernel_good) && !cart_same(&g_kernel_good, &g_kernel_active))
                        unload_cartridge(&g_kernel_good);
                    g_kernel_good = g_kernel_active;
                    memcpy(g_kbackup, g_kstate, sizeof(g_kstate));
                    emit_telemetry_event("kernel_committed", g_kernel_active.module);
                }
            }
        }

        if (g_fb_back != g_fb_hw) memcpy(g_fb_hw, g_fb_back, fb_bytes);

        frame_num++;
        fps_cnt++;
        if (now - fps_tsc >= g_tsc_per_ms * 500ULL) { g_fps = fps_cnt * 2; fps_cnt = 0; fps_tsc = now; }
        g_bs->Stall(14000);
    }
    return EFI_SUCCESS;
}
