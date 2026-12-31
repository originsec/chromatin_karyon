#ifndef KARYON_IN_OS_COMPILER_H
#define KARYON_IN_OS_COMPILER_H

/*
 * krn_compiler.h — Self-Hosted Native x86_64 Karyon Compiler & Chromatin Engine
 *
 * Runs 100% natively inside bare-metal UEFI (BOOTX64.EFI) with zero host dependencies:
 *   - S-expression lexer & arena AST parser
 *   - Static type checker & effect containment verifier ((), write, sys, alloc, io)
 *   - Direct Microsoft x64 ABI native machine-code emitter into executable UEFI RAM
 *   - Runtime contract checks (pre/post) & loop-fuel watchdog instrumentation
 *   - Native SHA-256 per-function content hashing & Chromatin Merkle root
 *   - In-OS Chromatin inspect, unfold, and single-function live source patching
 */

#include <stdint.h>
#include <stddef.h>
#include "cartridge_abi.h"
#include "sha256_min.h"

/* -------------------------------------------------------------------------
 * Configuration Limits (statically bounded, zero heap fragmentation)
 * ------------------------------------------------------------------------- */
#define KRNC_MAX_NODES      16384
#define KRNC_MAX_FNS        128
#define KRNC_MAX_EXTERNS    48
#define KRNC_MAX_PARAMS     16
#define KRNC_MAX_LOCALS     96
#define KRNC_MAX_LOOPS      16
#define KRNC_MAX_BREAKS     64
#define KRNC_MAX_FIXUPS     1024
#define KRNC_MAX_TRACE_NODES 1536
#define KRNC_TRACE_RING_CAP  64
#define KRNC_CODE_CAP       (512 * 1024)
#define KRNC_RODATA_CAP     (64 * 1024)
#define KRNC_SRC_CAP        (128 * 1024)

/* AST Execution Trace Node Kinds */
#define KTN_FN    0
#define KTN_IF    1
#define KTN_LOOP  2
#define KTN_CALL  3
#define KTN_MUT   4
#define KTN_OP    5

typedef struct {
    uint16_t fn_idx;
    uint16_t parent_tid;   /* 0xFFFF = function root */
    uint8_t  depth;
    uint8_t  kind;
    uint16_t line;
    uint16_t mod_x;        /* 0..1000 normalized X in full module root->leaf tree */
    uint16_t mod_y;        /* 0..1000 normalized Y in full module root->leaf tree */
    uint16_t fn_x;         /* 0..1000 normalized X in zoomed fn root->leaf tree */
    uint16_t fn_y;         /* 0..1000 normalized Y in zoomed fn root->leaf tree */
    char     label[32];
} KrnTraceNode;

typedef struct {
    int64_t  hits;
    int64_t  last_frame;
    int64_t  last_val;
    int64_t  last_input_frame;
} KrnTraceStat;

typedef struct {
    int64_t  tid;
    int64_t  frame;
    int64_t  val;
} KrnTraceEvent;

typedef struct {
    int64_t       head;
    KrnTraceEvent ev[KRNC_TRACE_RING_CAP];
} KrnTraceRing;

/* Value / expression types */
typedef enum {
    KT_VOID = 0,
    KT_I64,
    KT_F64,
    KT_U8,
    KT_BOOL,
    KT_BUF_U8,
    KT_BUF_I64,
    KT_BUF_F64,
    KT_CSTR,
    KT_ERR
} KrnType;

/* Effect bitmask */
#define KEFF_NONE   0u
#define KEFF_ALLOC  1u
#define KEFF_WRITE  2u
#define KEFF_IO     4u
#define KEFF_SYS    8u

/* S-expression AST nodes */
typedef enum {
    KN_LIST = 0,
    KN_SYM,
    KN_INT,
    KN_FLOAT,
    KN_STR
} KrnNodeKind;

typedef struct {
    KrnNodeKind kind;
    int         line;
    uint32_t    src_off;   /* byte offset in source */
    uint32_t    src_end;   /* byte end offset in source */
    int32_t     first_child;
    int32_t     next_sib;
    int64_t     ival;
    double      fval;
    uint32_t    str_off;   /* offset into parser string arena */
    uint32_t    str_len;
} KrnNode;

typedef struct {
    char     name[48];
    KrnType  params[KRNC_MAX_PARAMS];
    int      nparams;
    KrnType  ret;
    uint32_t effs;
    void    *addr;
} KrnExtern;

typedef struct {
    char     name[48];
    char     param_names[KRNC_MAX_PARAMS][32];
    KrnType  params[KRNC_MAX_PARAMS];
    int      nparams;
    KrnType  ret;
    uint32_t effs;
    int32_t  ast_node;
    uint32_t src_off;
    uint32_t src_end;
    uint32_t code_off;
    uint32_t code_size;
    uint16_t first_tid;
    uint16_t num_tids;
    uint8_t  max_depth;
    char     sha256_hex[65];
    char     sig_str[160];
} KrnFnInfo;

typedef struct {
    char     name[32];
    KrnType  type;
    int      is_mut;
    int      slot;     /* rbp - 8 * slot (slot >= 2; slot 1 = saved rbx) */
    int      depth;
} KrnLocal;

typedef struct {
    uint32_t patch_off;
    int      fn_idx;
} KrnCallFixup;

typedef struct {
    uint32_t cont_off;
    int      break_offs[KRNC_MAX_BREAKS];
    int      nbreaks;
    int      cont_patches[KRNC_MAX_BREAKS];
    int      nconts;
    int      has_cont_target;
} KrnLoopCtx;

/* Compiled self-contained Karyon module in executable UEFI RAM */
typedef struct {
    int             valid;
    uint64_t        kind;          /* KRN_KIND_DESKTOP or KRN_KIND_APP */
    char            mod_name[48];
    char            merkle[65];
    uint8_t        *exec_buf;      /* executable x86_64 code + rodata */
    size_t          exec_cap;
    size_t          code_bytes;
    size_t          rodata_bytes;
    char           *src_buf;       /* canonical Karyon .krn source */
    size_t          src_len;
    int             num_fns;
    KrnFnInfo       fns[KRNC_MAX_FNS];
    int             num_trace_nodes;
    uint8_t         max_mod_depth;
    KrnTraceNode    trace_nodes[KRNC_MAX_TRACE_NODES];
    KrnTraceStat    trace_stats[KRNC_MAX_TRACE_NODES];
    KrnTraceRing    trace_ring;
    int64_t         fuel;
    CartridgeVTable vtable;
} KrnModule;

/* Memory allocator callbacks provided by host (UEFI BootServices or test harness) */
typedef void *(*KrncAllocExecFn)(size_t bytes);
typedef void  (*KrncFreeExecFn)(void *ptr, size_t bytes);
typedef void *(*KrncAllocDataFn)(size_t bytes);
typedef void  (*KrncFreeDataFn)(void *ptr);

typedef struct {
    KrncAllocExecFn alloc_exec;
    KrncFreeExecFn  free_exec;
    KrncAllocDataFn alloc_data;
    KrncFreeDataFn  free_data;
} KrncMemOps;

/* -------------------------------------------------------------------------
 * Freestanding String / Formatting Helpers
 * ------------------------------------------------------------------------- */
static size_t krnc_strlen(const char *s) {
    size_t n = 0;
    while (s && s[n]) n++;
    return n;
}

static int krnc_streq(const char *a, const char *b) {
    if (!a || !b) return 0;
    while (*a && *b) { if (*a != *b) return 0; a++; b++; }
    return *a == *b;
}

static int krnc_streq_n(const char *a, size_t alen, const char *b) {
    size_t i = 0;
    while (i < alen && b[i]) { if (a[i] != b[i]) return 0; i++; }
    return (i == alen && b[i] == 0);
}

static void krnc_memcpy(void *dst, const void *src, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    for (size_t i = 0; i < n; i++) d[i] = s[i];
}

static void krnc_memset(void *dst, int v, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    for (size_t i = 0; i < n; i++) d[i] = (uint8_t)v;
}

static void krnc_strcpy_cap(char *dst, const char *src, size_t cap) {
    if (cap == 0) return;
    size_t i = 0;
    while (src && src[i] && i + 1 < cap) { dst[i] = src[i]; i++; }
    dst[i] = 0;
}

static void krnc_strapp(char *dst, size_t cap, const char *src) {
    size_t n = krnc_strlen(dst);
    size_t i = 0;
    while (src && src[i] && n + 1 < cap) dst[n++] = src[i++];
    if (cap > 0) dst[n] = 0;
}

static void krnc_strapp_i64(char *dst, size_t cap, int64_t v) {
    char tmp[32];
    int neg = 0;
    uint64_t u;
    if (v < 0) { neg = 1; u = (uint64_t)(-(v + 1)) + 1ULL; }
    else u = (uint64_t)v;
    int p = 0;
    do { tmp[p++] = (char)('0' + (u % 10)); u /= 10; } while (u);
    if (neg) tmp[p++] = '-';
    char rev[32];
    for (int i = 0; i < p; i++) rev[i] = tmp[p - 1 - i];
    rev[p] = 0;
    krnc_strapp(dst, cap, rev);
}

static void krnc_sha256_hex(const uint8_t *data, size_t len, char out[65]) {
    krn_sha256_hex(data, len, out);
}

static const char *krnc_type_name(KrnType t) {
    switch (t) {
        case KT_VOID:    return "void";
        case KT_I64:     return "i64";
        case KT_F64:     return "f64";
        case KT_U8:      return "u8";
        case KT_BOOL:    return "bool";
        case KT_BUF_U8:  return "buf_u8";
        case KT_BUF_I64: return "buf_i64";
        case KT_BUF_F64: return "buf_f64";
        case KT_CSTR:    return "cstr";
        default:         return "err";
    }
}

static KrnType krnc_parse_type(const char *s) {
    if (krnc_streq(s, "void"))    return KT_VOID;
    if (krnc_streq(s, "i64"))     return KT_I64;
    if (krnc_streq(s, "f64"))     return KT_F64;
    if (krnc_streq(s, "u8"))      return KT_U8;
    if (krnc_streq(s, "bool"))    return KT_BOOL;
    if (krnc_streq(s, "buf_u8"))  return KT_BUF_U8;
    if (krnc_streq(s, "buf_i64")) return KT_BUF_I64;
    if (krnc_streq(s, "buf_f64")) return KT_BUF_F64;
    if (krnc_streq(s, "cstr"))    return KT_CSTR;
    return KT_ERR;
}

/* -------------------------------------------------------------------------
 * Compiler Working Context (allocated temporarily during compilation)
 * ------------------------------------------------------------------------- */
typedef struct {
    const char    *src;
    size_t         src_len;
    size_t         pos;
    int            line;

    KrnNode        nodes[KRNC_MAX_NODES];
    int            nnodes;
    char           str_arena[128 * 1024];
    uint32_t       str_used;

    HostApi       *host;
    int64_t       *fuel_ptr;
    KrnModule     *out_mod;
    uint16_t       cur_parent_tid;
    uint8_t        cur_ast_depth;

    KrnExtern      externs[KRNC_MAX_EXTERNS];
    int            nexterns;

    KrnFnInfo      fns[KRNC_MAX_FNS];
    int            nfns;

    /* Current function codegen state */
    int            cur_fn;
    KrnLocal       locals[KRNC_MAX_LOCALS];
    int            nlocals;
    int            max_slots;
    int            scope_depth;
    int            ret_fixups[128];
    int            nret_fixups;
    int            has_post;
    int            in_contract;
    int            res_slot;
    int32_t        post_nodes[8];
    int            npost_nodes;

    KrnLoopCtx     loops[KRNC_MAX_LOOPS];
    int            nloops;

    /* Code & rodata buffers (inside module->exec_buf) */
    uint8_t       *code;
    size_t         code_len;
    size_t         code_cap;
    uint8_t       *rodata;
    size_t         rodata_len;
    size_t         rodata_cap;

    KrnCallFixup   fixups[KRNC_MAX_FIXUPS];
    int            nfixups;

    int            had_err;
    char           err[256];
} KrncCtx;

static void krnc_err(KrncCtx *c, int line, const char *msg) {
    if (c->had_err) return;
    c->had_err = 1;
    c->err[0] = 0;
    if (line > 0) {
        krnc_strapp(c->err, sizeof(c->err), "line ");
        krnc_strapp_i64(c->err, sizeof(c->err), line);
        krnc_strapp(c->err, sizeof(c->err), ": ");
    }
    krnc_strapp(c->err, sizeof(c->err), msg);
}

static void krnc_err2(KrncCtx *c, int line, const char *a, const char *b) {
    if (c->had_err) return;
    char buf[220];
    buf[0] = 0;
    krnc_strapp(buf, sizeof(buf), a);
    krnc_strapp(buf, sizeof(buf), b);
    krnc_err(c, line, buf);
}

/* -------------------------------------------------------------------------
 * S-Expression Lexer & Parser
 * ------------------------------------------------------------------------- */
static void krnc_skip_ws(KrncCtx *c) {
    while (c->pos < c->src_len) {
        char ch = c->src[c->pos];
        if (ch == ' ' || ch == '\t' || ch == '\r') { c->pos++; }
        else if (ch == '\n') { c->pos++; c->line++; }
        else if (ch == ';') {
            while (c->pos < c->src_len && c->src[c->pos] != '\n') c->pos++;
        } else break;
    }
}

static int krnc_alloc_node(KrncCtx *c, KrnNodeKind kind, int line, uint32_t off) {
    if (c->nnodes >= KRNC_MAX_NODES) {
        krnc_err(c, line, "AST node limit exceeded");
        return -1;
    }
    int idx = c->nnodes++;
    KrnNode *n = &c->nodes[idx];
    krnc_memset(n, 0, sizeof(*n));
    n->kind = kind;
    n->line = line;
    n->src_off = off;
    n->first_child = -1;
    n->next_sib = -1;
    return idx;
}

static uint32_t krnc_intern(KrncCtx *c, const char *s, uint32_t len) {
    if (c->str_used + len + 1 >= sizeof(c->str_arena)) {
        krnc_err(c, c->line, "String arena exhausted");
        return 0;
    }
    uint32_t off = c->str_used;
    krnc_memcpy(c->str_arena + off, s, len);
    c->str_arena[off + len] = 0;
    c->str_used += len + 1;
    return off;
}

static const char *krnc_sym(KrncCtx *c, int nid) {
    if (nid < 0 || nid >= c->nnodes) return "";
    return c->str_arena + c->nodes[nid].str_off;
}

static int krnc_is_delim(char ch) {
    return ch == 0 || ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n' ||
           ch == '(' || ch == ')' || ch == ';' || ch == '"';
}

static int krnc_parse_number(const char *s, size_t len, int *is_float, int64_t *out_i, double *out_f) {
    if (len == 0) return 0;
    size_t i = 0;
    int neg = 0;
    if (s[i] == '-') {
        if (len == 1) return 0;
        neg = 1; i++;
    }
    /* Hex integer: 0x... */
    if (i + 2 <= len && s[i] == '0' && (s[i + 1] == 'x' || s[i + 1] == 'X')) {
        if (i + 2 == len) return 0;
        uint64_t v = 0;
        for (size_t j = i + 2; j < len; j++) {
            char ch = s[j];
            int d = -1;
            if (ch >= '0' && ch <= '9') d = ch - '0';
            else if (ch >= 'a' && ch <= 'f') d = 10 + (ch - 'a');
            else if (ch >= 'A' && ch <= 'F') d = 10 + (ch - 'A');
            else return 0;
            v = (v << 4) | (uint64_t)d;
        }
        *is_float = 0;
        *out_i = neg ? -(int64_t)v : (int64_t)v;
        return 1;
    }
    /* Decimal integer or float */
    int has_digit = 0, has_dot = 0, has_exp = 0;
    size_t j = i;
    while (j < len && s[j] >= '0' && s[j] <= '9') { has_digit = 1; j++; }
    if (j < len && s[j] == '.') {
        has_dot = 1; j++;
        while (j < len && s[j] >= '0' && s[j] <= '9') { has_digit = 1; j++; }
    }
    if (has_digit && j < len && (s[j] == 'e' || s[j] == 'E')) {
        has_exp = 1; j++;
        if (j < len && (s[j] == '+' || s[j] == '-')) j++;
        int ed = 0;
        while (j < len && s[j] >= '0' && s[j] <= '9') { ed = 1; j++; }
        if (!ed) return 0;
    }
    if (!has_digit || j != len) return 0;

    if (!has_dot && !has_exp) {
        uint64_t v = 0;
        for (size_t k = i; k < len; k++) v = v * 10ULL + (uint64_t)(s[k] - '0');
        *is_float = 0;
        *out_i = neg ? -(int64_t)v : (int64_t)v;
        return 1;
    }
    /* Parse f64 */
    double val = 0.0;
    size_t k = i;
    while (k < len && s[k] >= '0' && s[k] <= '9') { val = val * 10.0 + (double)(s[k] - '0'); k++; }
    if (k < len && s[k] == '.') {
        k++;
        double frac = 0.1;
        while (k < len && s[k] >= '0' && s[k] <= '9') { val += (double)(s[k] - '0') * frac; frac *= 0.1; k++; }
    }
    if (k < len && (s[k] == 'e' || s[k] == 'E')) {
        k++;
        int eneg = 0;
        if (k < len && s[k] == '-') { eneg = 1; k++; }
        else if (k < len && s[k] == '+') { k++; }
        int exp = 0;
        while (k < len && s[k] >= '0' && s[k] <= '9') { exp = exp * 10 + (s[k] - '0'); k++; }
        double p10 = 1.0;
        for (int e = 0; e < exp && e < 308; e++) p10 *= 10.0;
        val = eneg ? (val / p10) : (val * p10);
    }
    *is_float = 1;
    *out_f = neg ? -val : val;
    return 1;
}

static int krnc_parse_expr(KrncCtx *c) {
    krnc_skip_ws(c);
    if (c->pos >= c->src_len || c->had_err) return -1;
    uint32_t start = (uint32_t)c->pos;
    int line = c->line;
    char ch = c->src[c->pos];

    if (ch == '(') {
        c->pos++;
        int list_id = krnc_alloc_node(c, KN_LIST, line, start);
        if (list_id < 0) return -1;
        int last = -1;
        while (!c->had_err) {
            krnc_skip_ws(c);
            if (c->pos >= c->src_len) { krnc_err(c, line, "Unclosed '('"); return -1; }
            if (c->src[c->pos] == ')') {
                c->pos++;
                c->nodes[list_id].src_end = (uint32_t)c->pos;
                return list_id;
            }
            int child = krnc_parse_expr(c);
            if (child < 0) return -1;
            if (last < 0) c->nodes[list_id].first_child = child;
            else c->nodes[last].next_sib = child;
            last = child;
        }
        return -1;
    }
    if (ch == ')') {
        krnc_err(c, line, "Unexpected ')'");
        return -1;
    }
    if (ch == '"') {
        c->pos++;
        char tmp[1024];
        uint32_t tlen = 0;
        while (c->pos < c->src_len && c->src[c->pos] != '"') {
            char sc = c->src[c->pos++];
            if (sc == '\n') c->line++;
            if (sc == '\\' && c->pos < c->src_len) {
                char esc = c->src[c->pos++];
                if (esc == 'n') sc = '\n';
                else if (esc == 'r') sc = '\r';
                else if (esc == 't') sc = '\t';
                else if (esc == '0') sc = '\0';
                else sc = esc;
            }
            if (tlen + 1 < sizeof(tmp)) tmp[tlen++] = sc;
        }
        if (c->pos >= c->src_len) { krnc_err(c, line, "Unterminated string literal"); return -1; }
        c->pos++;
        int id = krnc_alloc_node(c, KN_STR, line, start);
        if (id < 0) return -1;
        c->nodes[id].str_off = krnc_intern(c, tmp, tlen);
        c->nodes[id].str_len = tlen;
        c->nodes[id].src_end = (uint32_t)c->pos;
        return id;
    }
    /* Atom: number or symbol */
    while (c->pos < c->src_len && !krnc_is_delim(c->src[c->pos])) c->pos++;
    size_t len = c->pos - start;
    int is_flt = 0; int64_t iv = 0; double fv = 0.0;
    if (krnc_parse_number(c->src + start, len, &is_flt, &iv, &fv)) {
        int id = krnc_alloc_node(c, is_flt ? KN_FLOAT : KN_INT, line, start);
        if (id < 0) return -1;
        c->nodes[id].ival = iv;
        c->nodes[id].fval = fv;
        c->nodes[id].src_end = (uint32_t)c->pos;
        return id;
    }
    int id = krnc_alloc_node(c, KN_SYM, line, start);
    if (id < 0) return -1;
    c->nodes[id].str_off = krnc_intern(c, c->src + start, (uint32_t)len);
    c->nodes[id].str_len = (uint32_t)len;
    c->nodes[id].src_end = (uint32_t)c->pos;
    return id;
}

static int krnc_list_len(KrncCtx *c, int list_id) {
    int n = 0;
    for (int ch = c->nodes[list_id].first_child; ch >= 0; ch = c->nodes[ch].next_sib) n++;
    return n;
}

static int krnc_list_nth(KrncCtx *c, int list_id, int idx) {
    int ch = c->nodes[list_id].first_child;
    while (ch >= 0 && idx > 0) { ch = c->nodes[ch].next_sib; idx--; }
    return ch;
}

/* -------------------------------------------------------------------------
 * x86_64 Native Code Emitter Helpers
 * ------------------------------------------------------------------------- */
static void em_u8(KrncCtx *c, uint8_t b) {
    if (c->code_len >= c->code_cap) { krnc_err(c, 0, "x86_64 code buffer full"); return; }
    c->code[c->code_len++] = b;
}
static void em_u32(KrncCtx *c, uint32_t v) {
    em_u8(c, (uint8_t)(v & 0xFF));
    em_u8(c, (uint8_t)((v >> 8) & 0xFF));
    em_u8(c, (uint8_t)((v >> 16) & 0xFF));
    em_u8(c, (uint8_t)((v >> 24) & 0xFF));
}
static void em_i32(KrncCtx *c, int32_t v) { em_u32(c, (uint32_t)v); }
static void em_u64(KrncCtx *c, uint64_t v) {
    em_u32(c, (uint32_t)(v & 0xFFFFFFFFULL));
    em_u32(c, (uint32_t)(v >> 32));
}
static void patch_i32(KrncCtx *c, uint32_t off, int32_t v) {
    if (off + 4 > c->code_cap) return;
    c->code[off + 0] = (uint8_t)(v & 0xFF);
    c->code[off + 1] = (uint8_t)((v >> 8) & 0xFF);
    c->code[off + 2] = (uint8_t)((v >> 16) & 0xFF);
    c->code[off + 3] = (uint8_t)((v >> 24) & 0xFF);
}
static void patch_rel32_here(KrncCtx *c, uint32_t disp_off) {
    int32_t rel = (int32_t)((int64_t)c->code_len - (int64_t)(disp_off + 4));
    patch_i32(c, disp_off, rel);
}

/* Emit string literal into module rodata and return its runtime pointer */
static const char *em_rodata_str(KrncCtx *c, const char *s, size_t len) {
    if (c->rodata_len + len + 1 > c->rodata_cap) {
        krnc_err(c, 0, "rodata buffer full");
        return "";
    }
    char *dst = (char *)(c->rodata + c->rodata_len);
    krnc_memcpy(dst, s, len);
    dst[len] = 0;
    c->rodata_len += len + 1;
    return dst;
}

/* Common x86_64 instructions */
static void em_mov_rax_imm64(KrncCtx *c, uint64_t v) { em_u8(c, 0x48); em_u8(c, 0xB8); em_u64(c, v); }
static void em_mov_rcx_imm64(KrncCtx *c, uint64_t v) { em_u8(c, 0x48); em_u8(c, 0xB9); em_u64(c, v); }
static void em_mov_rdx_imm64(KrncCtx *c, uint64_t v) { em_u8(c, 0x48); em_u8(c, 0xBA); em_u64(c, v); }
static void em_mov_r8_imm64(KrncCtx *c, uint64_t v)  { em_u8(c, 0x49); em_u8(c, 0xB8); em_u64(c, v); }
static void em_mov_r10_imm64(KrncCtx *c, uint64_t v) { em_u8(c, 0x49); em_u8(c, 0xBA); em_u64(c, v); }
static void em_mov_r11_imm64(KrncCtx *c, uint64_t v) { em_u8(c, 0x49); em_u8(c, 0xBB); em_u64(c, v); }
static void em_push_rax(KrncCtx *c) { em_u8(c, 0x50); }
static void em_pop_rax(KrncCtx *c)  { em_u8(c, 0x58); }
static void em_pop_rcx(KrncCtx *c)  { em_u8(c, 0x59); }
static void em_pop_rdx(KrncCtx *c)  { em_u8(c, 0x5A); }

/* movq rax, xmm0: 66 48 0F 7E C0 */
static void em_movq_rax_xmm0(KrncCtx *c) { em_u8(c, 0x66); em_u8(c, 0x48); em_u8(c, 0x0F); em_u8(c, 0x7E); em_u8(c, 0xC0); }
/* movq xmm0, rax: 66 48 0F 6E C0 */
static void em_movq_xmm0_rax(KrncCtx *c) { em_u8(c, 0x66); em_u8(c, 0x48); em_u8(c, 0x0F); em_u8(c, 0x6E); em_u8(c, 0xC0); }
/* movq xmm1, rcx: 66 48 0F 6E C9 */
static void em_movq_xmm1_rcx(KrncCtx *c) { em_u8(c, 0x66); em_u8(c, 0x48); em_u8(c, 0x0F); em_u8(c, 0x6E); em_u8(c, 0xC9); }

/* Local slot load/store: [rbp - 8*slot] */
static void em_load_slot_rax(KrncCtx *c, int slot) {
    int32_t disp = -8 * slot;
    em_u8(c, 0x48); em_u8(c, 0x8B); em_u8(c, 0x85); em_i32(c, disp); /* mov rax, [rbp+disp32] */
}
static void em_store_slot_rax(KrncCtx *c, int slot) {
    int32_t disp = -8 * slot;
    em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0x85); em_i32(c, disp); /* mov [rbp+disp32], rax */
}

/* Jump helpers returning offset of disp32 to patch */
static uint32_t em_jmp_rel32(KrncCtx *c) { em_u8(c, 0xE9); uint32_t o = (uint32_t)c->code_len; em_i32(c, 0); return o; }
static uint32_t em_jz_rel32(KrncCtx *c)  { em_u8(c, 0x0F); em_u8(c, 0x84); uint32_t o = (uint32_t)c->code_len; em_i32(c, 0); return o; }
static uint32_t em_jnz_rel32(KrncCtx *c) { em_u8(c, 0x0F); em_u8(c, 0x85); uint32_t o = (uint32_t)c->code_len; em_i32(c, 0); return o; }
static void em_test_rax_rax(KrncCtx *c)  { em_u8(c, 0x48); em_u8(c, 0x85); em_u8(c, 0xC0); }

/* Aligned MS-x64 ABI indirect call to addr in r10 (with 0..3 already loaded in rcx/rdx/r8) */
static void em_call_r10_aligned(KrncCtx *c) {
    /* mov rbx, rsp; and rsp, -16; sub rsp, 32; call r10; mov rsp, rbx */
    em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0xE3);             /* mov rbx, rsp */
    em_u8(c, 0x48); em_u8(c, 0x83); em_u8(c, 0xE4); em_u8(c, 0xF0); /* and rsp, -16 */
    em_u8(c, 0x48); em_u8(c, 0x83); em_u8(c, 0xEC); em_u8(c, 0x20); /* sub rsp, 32 */
    em_u8(c, 0x41); em_u8(c, 0xFF); em_u8(c, 0xD2);             /* call r10 */
    em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0xDC);             /* mov rsp, rbx */
}

/* Register an AST node into module's live trace table */
static int krnc_add_trace_node(KrncCtx *c, int nid, uint8_t kind, const char *override_lbl) {
    KrnModule *m = c->out_mod;
    if (!m || m->num_trace_nodes >= KRNC_MAX_TRACE_NODES) return -1;
    int tid = m->num_trace_nodes++;
    KrnTraceNode *tn = &m->trace_nodes[tid];
    tn->fn_idx = (uint16_t)c->cur_fn;
    tn->parent_tid = c->cur_parent_tid;
    tn->depth = c->cur_ast_depth;
    tn->kind = kind;
    tn->line = (nid >= 0 && nid < c->nnodes) ? (uint16_t)c->nodes[nid].line : 0;
    if (override_lbl) {
        krnc_strcpy_cap(tn->label, override_lbl, sizeof(tn->label));
    } else if (nid >= 0 && nid < c->nnodes) {
        uint32_t s0 = c->nodes[nid].src_off;
        uint32_t s1 = c->nodes[nid].src_end;
        if (s1 > c->src_len) s1 = (uint32_t)c->src_len;
        size_t o = 0;
        int prev_sp = 0;
        for (uint32_t p = s0; p < s1 && o + 1 < sizeof(tn->label); p++) {
            char ch = c->src[p];
            if (ch == '\r' || ch == '\n' || ch == '\t' || ch == ' ') {
                if (!prev_sp && o > 0) { tn->label[o++] = ' '; prev_sp = 1; }
            } else {
                tn->label[o++] = ch;
                prev_sp = 0;
            }
        }
        if (o >= sizeof(tn->label) - 1 && o > 2) {
            tn->label[o - 2] = '.'; tn->label[o - 1] = '.';
        }
        tn->label[o] = 0;
    } else {
        tn->label[0] = 0;
    }
    return tid;
}

/* Emit lock-free inline x86_64 AST execution telemetry (preserves rax, xmm0, rcx, rdx, r8, r9, rbx!) */
static void em_trace_hit(KrncCtx *c, int tid, int record_rax) {
    if (tid < 0 || !c->out_mod || c->in_contract) return;
    KrnTraceStat *st = &c->out_mod->trace_stats[tid];
    /* mov r10, &trace_stats[tid]; inc qword [r10] */
    em_mov_r10_imm64(c, (uint64_t)(uintptr_t)st);
    em_u8(c, 0x49); em_u8(c, 0xFF); em_u8(c, 0x02); /* inc qword ptr [r10] */
    if (c->host && c->host->trace_frame_ptr) {
        em_mov_r11_imm64(c, (uint64_t)(uintptr_t)c->host->trace_frame_ptr);
        em_u8(c, 0x4D); em_u8(c, 0x8B); em_u8(c, 0x1B);             /* mov r11, [r11] */
        em_u8(c, 0x4D); em_u8(c, 0x89); em_u8(c, 0x5A); em_u8(c, 8); /* mov [r10+8], r11 */
    }
    if (record_rax) {
        em_u8(c, 0x49); em_u8(c, 0x89); em_u8(c, 0x42); em_u8(c, 16); /* mov [r10+16], rax */
    }
    if (c->host && c->host->trace_input_ptr && c->host->trace_frame_ptr) {
        em_mov_r11_imm64(c, (uint64_t)(uintptr_t)c->host->trace_input_ptr);
        em_u8(c, 0x49); em_u8(c, 0x83); em_u8(c, 0x3B); em_u8(c, 0x00); /* cmp qword ptr [r11], 0 */
        uint32_t j_skip = em_jz_rel32(c);
        /* Input event active! Update last_input_frame AND push into live trace_ring! */
        em_mov_r11_imm64(c, (uint64_t)(uintptr_t)c->host->trace_frame_ptr);
        em_u8(c, 0x4D); em_u8(c, 0x8B); em_u8(c, 0x1B);              /* mov r11, [r11] */
        em_u8(c, 0x4D); em_u8(c, 0x89); em_u8(c, 0x5A); em_u8(c, 24); /* mov [r10+24], r11 */
        /* Push (tid, frame=r11, val=record_rax?rax:0) to ring */
        em_u8(c, 0x51); /* push rcx */
        em_u8(c, 0x52); /* push rdx */
        em_mov_r10_imm64(c, (uint64_t)(uintptr_t)&c->out_mod->trace_ring);
        em_u8(c, 0x49); em_u8(c, 0x8B); em_u8(c, 0x0A);              /* mov rcx, [r10] (head) */
        em_u8(c, 0x48); em_u8(c, 0x8D); em_u8(c, 0x51); em_u8(c, 1); /* lea rdx, [rcx+1] */
        em_u8(c, 0x49); em_u8(c, 0x89); em_u8(c, 0x12);              /* mov [r10], rdx */
        em_u8(c, 0x48); em_u8(c, 0x83); em_u8(c, 0xE1); em_u8(c, KRNC_TRACE_RING_CAP - 1); /* and rcx, 63 */
        em_u8(c, 0x48); em_u8(c, 0x6B); em_u8(c, 0xC9); em_u8(c, 24); /* imul rcx, rcx, 24 */
        em_u8(c, 0x4D); em_u8(c, 0x8D); em_u8(c, 0x54); em_u8(c, 0x0A); em_u8(c, 8); /* lea r10, [r10+rcx+8] */
        em_mov_rdx_imm64(c, (uint64_t)(int64_t)tid);
        em_u8(c, 0x49); em_u8(c, 0x89); em_u8(c, 0x12);              /* mov [r10+0], rdx (tid) */
        em_u8(c, 0x4D); em_u8(c, 0x89); em_u8(c, 0x5A); em_u8(c, 8); /* mov [r10+8], r11 (frame) */
        if (record_rax) {
            em_u8(c, 0x49); em_u8(c, 0x89); em_u8(c, 0x42); em_u8(c, 16); /* mov [r10+16], rax (val) */
        } else {
            em_u8(c, 0x49); em_u8(c, 0xC7); em_u8(c, 0x42); em_u8(c, 16); em_i32(c, 0); /* mov qword [r10+16], 0 */
        }
        em_u8(c, 0x5A); /* pop rdx */
        em_u8(c, 0x59); /* pop rcx */
        patch_rel32_here(c, j_skip);
    }
}

/* Watchdog fuel check emitted on loop back-edges: if (--(*fuel_ptr) <= 0) host->on_timeout(); */
static void em_fuel_check(KrncCtx *c) {
    if (!c->fuel_ptr || !c->host || !c->host->on_timeout) return;
    em_mov_rax_imm64(c, (uint64_t)(uintptr_t)c->fuel_ptr);
    /* dec qword ptr [rax]: 48 FF 08 */
    em_u8(c, 0x48); em_u8(c, 0xFF); em_u8(c, 0x08);
    /* jg ok (0F 8F disp32) */
    em_u8(c, 0x0F); em_u8(c, 0x8F);
    uint32_t j_ok = (uint32_t)c->code_len; em_i32(c, 0);
    em_mov_r10_imm64(c, (uint64_t)(uintptr_t)c->host->on_timeout);
    em_call_r10_aligned(c);
    patch_rel32_here(c, j_ok);
}

/* -------------------------------------------------------------------------
 * Built-in HostApi Symbol Resolution for `(extern ...)`
 * ------------------------------------------------------------------------- */
static void *krnc_resolve_host_sym(HostApi *h, const char *sym) {
    if (!h) return NULL;
    if (krnc_streq(sym, "host_stat"))        return (void *)h->get_stat;
    if (krnc_streq(sym, "host_merkle_char")) return (void *)h->get_merkle_char;
    if (krnc_streq(sym, "host_open_tool"))   return (void *)h->open_tool;
    if (krnc_streq(sym, "host_time_ms"))     return (void *)h->time_ms;
    if (krnc_streq(sym, "host_glyph_row"))   return (void *)h->glyph_row;
    if (krnc_streq(sym, "host_reboot"))      return (void *)h->reboot;
    if (krnc_streq(sym, "host_shutdown"))    return (void *)h->shutdown;
    if (krnc_streq(sym, "host_log_str"))     return (void *)h->log_str;
    if (krnc_streq(sym, "host_log_i64"))     return (void *)h->log_i64;
    if (krnc_streq(sym, "host_log_f64"))     return (void *)h->log_f64;
    if (krnc_streq(sym, "host_calloc"))      return (void *)h->calloc_fn;
    if (krnc_streq(sym, "host_free"))        return (void *)h->free_fn;
    if (krnc_streq(sym, "host_fill_rect"))   return (void *)h->fill_rect;
    if (krnc_streq(sym, "host_draw_rect"))   return (void *)h->draw_rect;
    if (krnc_streq(sym, "host_draw_line"))   return (void *)h->draw_line;
    if (krnc_streq(sym, "host_fill_circle")) return (void *)h->fill_circle;
    if (krnc_streq(sym, "host_draw_char"))   return (void *)h->draw_char;
    if (krnc_streq(sym, "host_draw_str"))    return (void *)h->draw_str;
    if (krnc_streq(sym, "host_draw_int"))    return (void *)h->draw_int;
    if (krnc_streq(sym, "host_draw_button")) return (void *)h->draw_button;
    if (krnc_streq(sym, "host_ast_info"))       return (void *)h->ast_info;
    if (krnc_streq(sym, "host_draw_ast_str"))   return (void *)h->draw_ast_str;
    if (krnc_streq(sym, "hal_set_clip"))        return (void *)h->hal_set_clip;
    if (krnc_streq(sym, "hal_run_desktop"))     return (void *)h->hal_run_desktop;
    if (krnc_streq(sym, "hal_wm_tile_rect"))    return (void *)h->hal_wm_tile_rect;
    if (krnc_streq(sym, "hal_theme_color"))     return (void *)h->hal_theme_color;
    if (krnc_streq(sym, "hal_render_win_body")) return (void *)h->hal_render_win_body;
    if (krnc_streq(sym, "hal_draw_win_title"))  return (void *)h->hal_draw_win_title;
    if (krnc_streq(sym, "hal_dispatch_mouse"))  return (void *)h->hal_dispatch_mouse;
    if (krnc_streq(sym, "hal_dispatch_key"))    return (void *)h->hal_dispatch_key;
    if (krnc_streq(sym, "hal_fault_hud"))       return (void *)h->hal_fault_hud;
    if (krnc_streq(sym, "host_buf_byte"))       return (void *)h->buf_byte;
    if (krnc_streq(sym, "host_buf_cstr"))       return (void *)h->buf_cstr;
    if (krnc_streq(sym, "host_sys_exec"))       return (void *)h->sys_exec;
    return NULL;
}

static int krnc_find_local(KrncCtx *c, const char *name) {
    for (int i = c->nlocals - 1; i >= 0; i--) {
        if (krnc_streq(c->locals[i].name, name)) return i;
    }
    return -1;
}

static int krnc_add_local(KrncCtx *c, const char *name, KrnType t, int is_mut, int line) {
    if (c->nlocals >= KRNC_MAX_LOCALS) { krnc_err(c, line, "Too many local variables"); return -1; }
    int slot = 2 + c->nlocals;
    if (slot > c->max_slots) c->max_slots = slot;
    KrnLocal *l = &c->locals[c->nlocals++];
    krnc_strcpy_cap(l->name, name, sizeof(l->name));
    l->type = t;
    l->is_mut = is_mut;
    l->slot = slot;
    l->depth = c->scope_depth;
    return slot;
}

static int krnc_find_fn(KrncCtx *c, const char *name) {
    for (int i = 0; i < c->nfns; i++) if (krnc_streq(c->fns[i].name, name)) return i;
    return -1;
}

static int krnc_find_extern(KrncCtx *c, const char *name) {
    for (int i = 0; i < c->nexterns; i++) if (krnc_streq(c->externs[i].name, name)) return i;
    return -1;
}

static void krnc_check_eff(KrncCtx *c, uint32_t req, int line, const char *what) {
    if (c->in_contract && req != KEFF_NONE) {
        krnc_err2(c, line, "Contract must be pure (): ", what);
        return;
    }
    uint32_t have = c->fns[c->cur_fn].effs;
    if ((req & ~have) != 0) {
        krnc_err2(c, line, "Missing required effect for ", what);
    }
}

/* Forward declaration of recursive expression compiler */
static KrnType krnc_emit_expr(KrncCtx *c, int nid);

static void krnc_emit_contract_check(KrncCtx *c, const char *kind, int cond_nid) {
    int line = c->nodes[cond_nid].line;
    c->in_contract = 1;
    KrnType ct = krnc_emit_expr(c, cond_nid);
    c->in_contract = 0;
    if (c->had_err) return;
    if (ct != KT_BOOL) { krnc_err(c, line, "Contract expression must return bool"); return; }
    em_test_rax_rax(c);
    uint32_t j_ok = em_jnz_rel32(c);
    if (c->host && c->host->on_contract_trap) {
        const char *k_s = em_rodata_str(c, kind, krnc_strlen(kind));
        const char *f_s = em_rodata_str(c, c->fns[c->cur_fn].name, krnc_strlen(c->fns[c->cur_fn].name));
        uint32_t s0 = c->nodes[cond_nid].src_off;
        uint32_t s1 = c->nodes[cond_nid].src_end;
        size_t slen = (s1 > s0 && s1 <= c->src_len) ? (s1 - s0) : 0;
        if (slen > 80) slen = 80;
        const char *e_s = em_rodata_str(c, c->src + s0, slen);
        em_mov_rcx_imm64(c, (uint64_t)(uintptr_t)k_s);
        em_mov_rdx_imm64(c, (uint64_t)(uintptr_t)f_s);
        em_mov_r8_imm64(c, (uint64_t)(uintptr_t)e_s);
        em_mov_r10_imm64(c, (uint64_t)(uintptr_t)c->host->on_contract_trap);
        em_call_r10_aligned(c);
    }
    patch_rel32_here(c, j_ok);
}

/* Emit a call with N arguments to either an internal fn (fn_idx >= 0) or external C ptr */
static KrnType krnc_emit_call(KrncCtx *c, int list_id, const char *callee,
                              const KrnType *ptypes, int nparams, KrnType ret_t,
                              uint32_t effs, int fn_idx, void *ext_addr) {
    int line = c->nodes[list_id].line;
    krnc_check_eff(c, effs, line, callee);
    int nargs = krnc_list_len(c, list_id) - 1;
    if (nargs != nparams) {
        krnc_err2(c, line, "Wrong argument count calling ", callee);
        return KT_ERR;
    }
    /* Evaluate args left-to-right, pushing each 8-byte value onto hardware stack */
    int arg_id = c->nodes[c->nodes[list_id].first_child].next_sib;
    for (int i = 0; i < nargs; i++) {
        KrnType at = krnc_emit_expr(c, arg_id);
        if (c->had_err) return KT_ERR;
        if (at != ptypes[i]) {
            krnc_err2(c, line, "Argument type mismatch calling ", callee);
            return KT_ERR;
        }
        if (at == KT_F64) em_movq_rax_xmm0(c);
        em_push_rax(c);
        arg_id = c->nodes[arg_id].next_sib;
    }
    /* Stack now has arg[nargs-1] at [rsp+0], arg[i] at [rsp + (nargs-1-i)*8] */
    /* Save rsp in rbx, 16-byte align, allocate outgoing shadow + stack args */
    int stack_args = nargs > 4 ? (nargs - 4) : 0;
    int out_bytes = 32 + stack_args * 8;
    out_bytes = (out_bytes + 15) & ~15;

    em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0xE3);             /* mov rbx, rsp */
    em_u8(c, 0x48); em_u8(c, 0x83); em_u8(c, 0xE4); em_u8(c, 0xF0); /* and rsp, -16 */
    em_u8(c, 0x48); em_u8(c, 0x81); em_u8(c, 0xEC); em_i32(c, out_bytes); /* sub rsp, out_bytes */

    /* Copy stack args 4..nargs-1 */
    for (int i = 4; i < nargs; i++) {
        int32_t src_disp = (nargs - 1 - i) * 8;
        int32_t dst_disp = 32 + (i - 4) * 8;
        /* mov rax, [rbx + src_disp]; mov [rsp + dst_disp], rax */
        em_u8(c, 0x48); em_u8(c, 0x8B); em_u8(c, 0x83); em_i32(c, src_disp);
        em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0x84); em_u8(c, 0x24); em_i32(c, dst_disp);
    }
    /* Load reg args 0..3 */
    for (int i = 0; i < nargs && i < 4; i++) {
        int32_t src_disp = (nargs - 1 - i) * 8;
        if (ptypes[i] == KT_F64) {
            /* movq xmm{i}, [rbx + src_disp]: F3 0F 7E (0x83 | (i<<3)) disp32 */
            em_u8(c, 0xF3); em_u8(c, 0x0F); em_u8(c, 0x7E);
            em_u8(c, (uint8_t)(0x83 | (i << 3)));
            em_i32(c, src_disp);
        } else {
            if (i == 0) { em_u8(c, 0x48); em_u8(c, 0x8B); em_u8(c, 0x8B); em_i32(c, src_disp); } /* rcx */
            if (i == 1) { em_u8(c, 0x48); em_u8(c, 0x8B); em_u8(c, 0x93); em_i32(c, src_disp); } /* rdx */
            if (i == 2) { em_u8(c, 0x4C); em_u8(c, 0x8B); em_u8(c, 0x83); em_i32(c, src_disp); } /* r8 */
            if (i == 3) { em_u8(c, 0x4C); em_u8(c, 0x8B); em_u8(c, 0x8B); em_i32(c, src_disp); } /* r9 */
        }
    }

    if (fn_idx >= 0) {
        /* call rel32 (patched after all functions are emitted) */
        em_u8(c, 0xE8);
        if (c->nfixups < KRNC_MAX_FIXUPS) {
            c->fixups[c->nfixups].patch_off = (uint32_t)c->code_len;
            c->fixups[c->nfixups].fn_idx = fn_idx;
            c->nfixups++;
        }
        em_i32(c, 0);
    } else {
        em_mov_r10_imm64(c, (uint64_t)(uintptr_t)ext_addr);
        em_u8(c, 0x41); em_u8(c, 0xFF); em_u8(c, 0xD2); /* call r10 */
    }

    /* Restore rsp and pop evaluated args */
    em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0xDC); /* mov rsp, rbx */
    if (nargs > 0) {
        em_u8(c, 0x48); em_u8(c, 0x81); em_u8(c, 0xC4); em_i32(c, nargs * 8); /* add rsp, nargs*8 */
    }
    return ret_t;
}

static KrnType krnc_emit_expr(KrncCtx *c, int nid) {
    if (c->had_err || nid < 0) return KT_ERR;
    KrnNode *n = &c->nodes[nid];
    int line = n->line;

    if (n->kind == KN_INT) {
        em_mov_rax_imm64(c, (uint64_t)n->ival);
        return KT_I64;
    }
    if (n->kind == KN_FLOAT) {
        uint64_t bits = 0;
        krnc_memcpy(&bits, &n->fval, 8);
        em_mov_rax_imm64(c, bits);
        em_movq_xmm0_rax(c);
        return KT_F64;
    }
    if (n->kind == KN_STR) {
        const char *p = em_rodata_str(c, c->str_arena + n->str_off, n->str_len);
        em_mov_rax_imm64(c, (uint64_t)(uintptr_t)p);
        return KT_CSTR;
    }
    if (n->kind == KN_SYM) {
        const char *s = krnc_sym(c, nid);
        if (krnc_streq(s, "true"))  { em_mov_rax_imm64(c, 1); return KT_BOOL; }
        if (krnc_streq(s, "false")) { em_mov_rax_imm64(c, 0); return KT_BOOL; }
        int li = krnc_find_local(c, s);
        if (li < 0) { krnc_err2(c, line, "Undefined variable: ", s); return KT_ERR; }
        em_load_slot_rax(c, c->locals[li].slot);
        if (c->locals[li].type == KT_F64) em_movq_xmm0_rax(c);
        return c->locals[li].type;
    }

    /* List form: (op args...) */
    int head = n->first_child;
    if (head < 0 || c->nodes[head].kind != KN_SYM) {
        krnc_err(c, line, "Expected operator or function name after '('");
        return KT_ERR;
    }
    const char *op = krnc_sym(c, head);
    int len = krnc_list_len(c, nid);

    /* (let x [T] e) / (mut x [T] e) */
    if (krnc_streq(op, "let") || krnc_streq(op, "mut")) {
        if (c->in_contract) { krnc_err(c, line, "let/mut forbidden in contract"); return KT_ERR; }
        if (len != 3 && len != 4) { krnc_err(c, line, "let/mut expects (let x [T] expr)"); return KT_ERR; }
        int vnode = krnc_list_nth(c, nid, 1);
        if (c->nodes[vnode].kind != KN_SYM) { krnc_err(c, line, "Expected identifier in let/mut"); return KT_ERR; }
        KrnType decl_t = KT_ERR;
        int enode = (len == 4) ? krnc_list_nth(c, nid, 3) : krnc_list_nth(c, nid, 2);
        if (len == 4) {
            decl_t = krnc_parse_type(krnc_sym(c, krnc_list_nth(c, nid, 2)));
            if (decl_t == KT_ERR || decl_t == KT_VOID) { krnc_err(c, line, "Invalid type in let/mut"); return KT_ERR; }
        }
        int tid = krnc_add_trace_node(c, nid, KTN_MUT, NULL);
        uint16_t sp = c->cur_parent_tid; uint8_t sd = c->cur_ast_depth;
        if (tid >= 0) { c->cur_parent_tid = (uint16_t)tid; c->cur_ast_depth++; }
        KrnType et = krnc_emit_expr(c, enode);
        c->cur_parent_tid = sp; c->cur_ast_depth = sd;
        if (c->had_err) return KT_ERR;
        if (et == KT_VOID) { krnc_err(c, line, "Cannot bind void in let/mut"); return KT_ERR; }
        if (decl_t != KT_ERR && decl_t != et) { krnc_err(c, line, "Type mismatch in let/mut"); return KT_ERR; }
        int slot = krnc_add_local(c, krnc_sym(c, vnode), et, krnc_streq(op, "mut"), line);
        if (slot < 0) return KT_ERR;
        if (et == KT_F64) em_movq_rax_xmm0(c);
        em_store_slot_rax(c, slot);
        em_trace_hit(c, tid, (et == KT_I64 || et == KT_BOOL || et == KT_U8));
        return KT_VOID;
    }

    /* (set x e) */
    if (krnc_streq(op, "set")) {
        if (c->in_contract) { krnc_err(c, line, "set forbidden in contract"); return KT_ERR; }
        if (len != 3) { krnc_err(c, line, "set expects 2 args"); return KT_ERR; }
        const char *vn = krnc_sym(c, krnc_list_nth(c, nid, 1));
        int li = krnc_find_local(c, vn);
        if (li < 0) { krnc_err2(c, line, "Undefined variable in set: ", vn); return KT_ERR; }
        if (!c->locals[li].is_mut) { krnc_err2(c, line, "Cannot assign immutable let: ", vn); return KT_ERR; }
        int tid = krnc_add_trace_node(c, nid, KTN_MUT, NULL);
        uint16_t sp = c->cur_parent_tid; uint8_t sd = c->cur_ast_depth;
        if (tid >= 0) { c->cur_parent_tid = (uint16_t)tid; c->cur_ast_depth++; }
        KrnType et = krnc_emit_expr(c, krnc_list_nth(c, nid, 2));
        c->cur_parent_tid = sp; c->cur_ast_depth = sd;
        if (c->had_err) return KT_ERR;
        if (et != c->locals[li].type) { krnc_err2(c, line, "Type mismatch in set: ", vn); return KT_ERR; }
        if (et == KT_F64) em_movq_rax_xmm0(c);
        em_store_slot_rax(c, c->locals[li].slot);
        em_trace_hit(c, tid, (et == KT_I64 || et == KT_BOOL || et == KT_U8));
        return KT_VOID;
    }

    /* (do e1 e2 ...) */
    if (krnc_streq(op, "do")) {
        if (len < 2) { krnc_err(c, line, "Empty (do) block; use (do 0)"); return KT_ERR; }
        int saved_locals = c->nlocals;
        c->scope_depth++;
        KrnType last_t = KT_VOID;
        for (int ch = c->nodes[head].next_sib; ch >= 0; ch = c->nodes[ch].next_sib) {
            last_t = krnc_emit_expr(c, ch);
            if (c->had_err) break;
        }
        c->scope_depth--;
        c->nlocals = saved_locals;
        return last_t;
    }

    /* (if cond then [else]) */
    if (krnc_streq(op, "if")) {
        if (len != 3 && len != 4) { krnc_err(c, line, "if expects 2 or 3 args"); return KT_ERR; }
        int tid = (!c->in_contract && c->cur_ast_depth < 9) ? krnc_add_trace_node(c, nid, KTN_IF, NULL) : -1;
        uint16_t sp = c->cur_parent_tid; uint8_t sd = c->cur_ast_depth;
        if (tid >= 0) { c->cur_parent_tid = (uint16_t)tid; c->cur_ast_depth++; }
        KrnType ct = krnc_emit_expr(c, krnc_list_nth(c, nid, 1));
        if (c->had_err) { c->cur_parent_tid = sp; c->cur_ast_depth = sd; return KT_ERR; }
        if (ct != KT_BOOL) { c->cur_parent_tid = sp; c->cur_ast_depth = sd; krnc_err(c, line, "if condition must be bool"); return KT_ERR; }
        em_trace_hit(c, tid, 1); /* records exact branch bool (1=taken, 0=not taken)! */
        em_test_rax_rax(c);
        uint32_t j_else = em_jz_rel32(c);
        int sl = c->nlocals;
        KrnType tt = krnc_emit_expr(c, krnc_list_nth(c, nid, 2));
        c->nlocals = sl;
        if (c->had_err) { c->cur_parent_tid = sp; c->cur_ast_depth = sd; return KT_ERR; }
        if (len == 3) {
            c->cur_parent_tid = sp; c->cur_ast_depth = sd;
            patch_rel32_here(c, j_else);
            return KT_VOID;
        }
        uint32_t j_end = em_jmp_rel32(c);
        patch_rel32_here(c, j_else);
        sl = c->nlocals;
        KrnType ft = krnc_emit_expr(c, krnc_list_nth(c, nid, 3));
        c->nlocals = sl;
        c->cur_parent_tid = sp; c->cur_ast_depth = sd;
        patch_rel32_here(c, j_end);
        if (c->had_err) return KT_ERR;
        if (tt == ft) return tt;
        if (tt == KT_VOID || ft == KT_VOID) return KT_VOID;
        krnc_err(c, line, "if/else branch type mismatch");
        return KT_ERR;
    }

    /* (while cond body...) */
    if (krnc_streq(op, "while")) {
        if (c->in_contract) { krnc_err(c, line, "while forbidden in contract"); return KT_ERR; }
        if (len < 3) { krnc_err(c, line, "while expects cond and body"); return KT_ERR; }
        if (c->nloops >= KRNC_MAX_LOOPS) { krnc_err(c, line, "Loop nesting too deep"); return KT_ERR; }
        int tid = krnc_add_trace_node(c, nid, KTN_LOOP, NULL);
        uint16_t sp = c->cur_parent_tid; uint8_t sd = c->cur_ast_depth;
        KrnLoopCtx *lp = &c->loops[c->nloops++];
        krnc_memset(lp, 0, sizeof(*lp));
        lp->cont_off = (uint32_t)c->code_len;
        lp->has_cont_target = 1;

        KrnType ct = krnc_emit_expr(c, krnc_list_nth(c, nid, 1));
        if (c->had_err) { c->nloops--; return KT_ERR; }
        if (ct != KT_BOOL) { krnc_err(c, line, "while condition must be bool"); c->nloops--; return KT_ERR; }
        em_test_rax_rax(c);
        uint32_t j_exit = em_jz_rel32(c);
        em_fuel_check(c);
        em_trace_hit(c, tid, 0);

        if (tid >= 0) { c->cur_parent_tid = (uint16_t)tid; c->cur_ast_depth++; }
        int sl = c->nlocals;
        for (int ch = c->nodes[krnc_list_nth(c, nid, 1)].next_sib; ch >= 0; ch = c->nodes[ch].next_sib) {
            krnc_emit_expr(c, ch);
            if (c->had_err) break;
        }
        c->nlocals = sl;
        c->cur_parent_tid = sp; c->cur_ast_depth = sd;
        uint32_t j_back = em_jmp_rel32(c);
        patch_i32(c, j_back, (int32_t)((int64_t)lp->cont_off - (int64_t)(j_back + 4)));

        patch_rel32_here(c, j_exit);
        for (int b = 0; b < lp->nbreaks; b++) patch_rel32_here(c, (uint32_t)lp->break_offs[b]);
        c->nloops--;
        return KT_VOID;
    }

    /* (for (var start end [step]) body...) */
    if (krnc_streq(op, "for")) {
        if (c->in_contract) { krnc_err(c, line, "for forbidden in contract"); return KT_ERR; }
        if (len < 3) { krnc_err(c, line, "for expects header and body"); return KT_ERR; }
        int hdr = krnc_list_nth(c, nid, 1);
        int hlen = (c->nodes[hdr].kind == KN_LIST) ? krnc_list_len(c, hdr) : 0;
        if (hlen != 3 && hlen != 4) { krnc_err(c, line, "for header expects (var start end [step])"); return KT_ERR; }
        int vnode = krnc_list_nth(c, hdr, 0);
        if (c->nodes[vnode].kind != KN_SYM) { krnc_err(c, line, "for var must be symbol"); return KT_ERR; }

        int tid = krnc_add_trace_node(c, nid, KTN_LOOP, NULL);
        uint16_t sp = c->cur_parent_tid; uint8_t sd = c->cur_ast_depth;

        int sl = c->nlocals;
        KrnType st = krnc_emit_expr(c, krnc_list_nth(c, hdr, 1));
        if (c->had_err || st != KT_I64) { krnc_err(c, line, "for start must be i64"); return KT_ERR; }
        int slot_i = krnc_add_local(c, krnc_sym(c, vnode), KT_I64, 0, line);
        em_store_slot_rax(c, slot_i);

        KrnType et = krnc_emit_expr(c, krnc_list_nth(c, hdr, 2));
        if (c->had_err || et != KT_I64) { krnc_err(c, line, "for end must be i64"); return KT_ERR; }
        int slot_end = krnc_add_local(c, "$fend", KT_I64, 0, line);
        em_store_slot_rax(c, slot_end);

        int slot_step = krnc_add_local(c, "$fstep", KT_I64, 0, line);
        if (hlen == 4) {
            KrnType dt = krnc_emit_expr(c, krnc_list_nth(c, hdr, 3));
            if (c->had_err || dt != KT_I64) { krnc_err(c, line, "for step must be i64"); return KT_ERR; }
        } else {
            em_mov_rax_imm64(c, 1);
        }
        em_store_slot_rax(c, slot_step);

        if (c->nloops >= KRNC_MAX_LOOPS) { krnc_err(c, line, "Loop nesting too deep"); return KT_ERR; }
        KrnLoopCtx *lp = &c->loops[c->nloops++];
        krnc_memset(lp, 0, sizeof(*lp));

        uint32_t loop_top = (uint32_t)c->code_len;
        /* Check step == 0 -> exit; step > 0 -> i < end; step < 0 -> i > end */
        em_load_slot_rax(c, slot_step);
        em_test_rax_rax(c);
        uint32_t j_zero_exit = em_jz_rel32(c);
        /* jg pos_cmp (0F 8F) */
        em_u8(c, 0x0F); em_u8(c, 0x8F); uint32_t j_pos = (uint32_t)c->code_len; em_i32(c, 0);
        /* Negative step: cmp i, end; jle exit */
        em_load_slot_rax(c, slot_i);
        em_u8(c, 0x48); em_u8(c, 0x3B); em_u8(c, 0x85); em_i32(c, -8 * slot_end); /* cmp rax, [rbp-end] */
        em_u8(c, 0x0F); em_u8(c, 0x8E); uint32_t j_neg_exit = (uint32_t)c->code_len; em_i32(c, 0);
        uint32_t j_body = em_jmp_rel32(c);

        /* Positive step: cmp i, end; jge exit */
        patch_rel32_here(c, j_pos);
        em_load_slot_rax(c, slot_i);
        em_u8(c, 0x48); em_u8(c, 0x3B); em_u8(c, 0x85); em_i32(c, -8 * slot_end);
        em_u8(c, 0x0F); em_u8(c, 0x8D); uint32_t j_pos_exit = (uint32_t)c->code_len; em_i32(c, 0);

        patch_rel32_here(c, j_body);
        em_fuel_check(c);
        em_load_slot_rax(c, slot_i);
        em_trace_hit(c, tid, 1); /* records current loop index! */

        if (tid >= 0) { c->cur_parent_tid = (uint16_t)tid; c->cur_ast_depth++; }
        int sl_body = c->nlocals;
        for (int ch = c->nodes[hdr].next_sib; ch >= 0; ch = c->nodes[ch].next_sib) {
            krnc_emit_expr(c, ch);
            if (c->had_err) break;
        }
        c->nlocals = sl_body;
        c->cur_parent_tid = sp; c->cur_ast_depth = sd;

        /* Step target (for continue) */
        for (int k = 0; k < lp->nconts; k++) patch_rel32_here(c, (uint32_t)lp->cont_patches[k]);
        em_load_slot_rax(c, slot_i);
        em_u8(c, 0x48); em_u8(c, 0x03); em_u8(c, 0x85); em_i32(c, -8 * slot_step); /* add rax, [rbp-step] */
        em_store_slot_rax(c, slot_i);
        uint32_t j_back = em_jmp_rel32(c);
        patch_i32(c, j_back, (int32_t)((int64_t)loop_top - (int64_t)(j_back + 4)));

        patch_rel32_here(c, j_zero_exit);
        patch_rel32_here(c, j_neg_exit);
        patch_rel32_here(c, j_pos_exit);
        for (int b = 0; b < lp->nbreaks; b++) patch_rel32_here(c, (uint32_t)lp->break_offs[b]);
        c->nloops--;
        c->nlocals = sl;
        return KT_VOID;
    }

    if (krnc_streq(op, "break")) {
        if (c->nloops <= 0) { krnc_err(c, line, "break outside loop"); return KT_ERR; }
        KrnLoopCtx *lp = &c->loops[c->nloops - 1];
        if (lp->nbreaks < KRNC_MAX_BREAKS) lp->break_offs[lp->nbreaks++] = (int)em_jmp_rel32(c);
        return KT_VOID;
    }
    if (krnc_streq(op, "continue")) {
        if (c->nloops <= 0) { krnc_err(c, line, "continue outside loop"); return KT_ERR; }
        KrnLoopCtx *lp = &c->loops[c->nloops - 1];
        if (lp->has_cont_target) {
            uint32_t j = em_jmp_rel32(c);
            patch_i32(c, j, (int32_t)((int64_t)lp->cont_off - (int64_t)(j + 4)));
        } else if (lp->nconts < KRNC_MAX_BREAKS) {
            lp->cont_patches[lp->nconts++] = (int)em_jmp_rel32(c);
        }
        return KT_VOID;
    }

    /* (ret [val]) */
    if (krnc_streq(op, "ret")) {
        if (c->in_contract) { krnc_err(c, line, "ret forbidden in contract"); return KT_ERR; }
        KrnType fn_ret = c->fns[c->cur_fn].ret;
        if (fn_ret == KT_VOID) {
            if (len != 1) { krnc_err(c, line, "void fn cannot return value"); return KT_ERR; }
        } else {
            if (len != 2) { krnc_err(c, line, "non-void fn ret expects value"); return KT_ERR; }
            KrnType vt = krnc_emit_expr(c, krnc_list_nth(c, nid, 1));
            if (c->had_err) return KT_ERR;
            if (vt != fn_ret) { krnc_err(c, line, "ret value type mismatch"); return KT_ERR; }
        }
        if (c->nret_fixups < 128) c->ret_fixups[c->nret_fixups++] = (int)em_jmp_rel32(c);
        return fn_ret;
    }

    /* Short-circuit logic: && || */
    if (krnc_streq(op, "&&") || krnc_streq(op, "||")) {
        if (len != 3) { krnc_err2(c, line, "Expected 2 args for ", op); return KT_ERR; }
        KrnType lt = krnc_emit_expr(c, krnc_list_nth(c, nid, 1));
        if (c->had_err || lt != KT_BOOL) { krnc_err(c, line, "Logic op requires bool"); return KT_ERR; }
        em_test_rax_rax(c);
        uint32_t j_short = krnc_streq(op, "&&") ? em_jz_rel32(c) : em_jnz_rel32(c);
        KrnType rt = krnc_emit_expr(c, krnc_list_nth(c, nid, 2));
        if (c->had_err || rt != KT_BOOL) { krnc_err(c, line, "Logic op requires bool"); return KT_ERR; }
        patch_rel32_here(c, j_short);
        return KT_BOOL;
    }

    /* Unary ops & casts */
    if (krnc_streq(op, "!") || krnc_streq(op, "neg") || krnc_streq(op, "bnot") ||
        krnc_streq(op, "i2f") || krnc_streq(op, "f2i") || krnc_streq(op, "i2u8") || krnc_streq(op, "u82i") ||
        krnc_streq(op, "to_f64") || krnc_streq(op, "to_i64") || krnc_streq(op, "to_u8")) {
        if (len != 2) { krnc_err2(c, line, "Unary op expects 1 arg: ", op); return KT_ERR; }
        KrnType t = krnc_emit_expr(c, krnc_list_nth(c, nid, 1));
        if (c->had_err) return KT_ERR;
        if (krnc_streq(op, "!")) {
            if (t != KT_BOOL) { krnc_err(c, line, "! expects bool"); return KT_ERR; }
            em_u8(c, 0x48); em_u8(c, 0x83); em_u8(c, 0xF0); em_u8(c, 0x01); /* xor rax, 1 */
            return KT_BOOL;
        }
        if (krnc_streq(op, "neg")) {
            if (t == KT_I64) { em_u8(c, 0x48); em_u8(c, 0xF7); em_u8(c, 0xD8); return KT_I64; } /* neg rax */
            if (t == KT_F64) {
                em_movq_rax_xmm0(c);
                em_mov_rcx_imm64(c, 0x8000000000000000ULL);
                em_u8(c, 0x48); em_u8(c, 0x31); em_u8(c, 0xC8); /* xor rax, rcx */
                em_movq_xmm0_rax(c);
                return KT_F64;
            }
            krnc_err(c, line, "neg expects i64 or f64"); return KT_ERR;
        }
        if (krnc_streq(op, "bnot")) {
            if (t != KT_I64) { krnc_err(c, line, "bnot expects i64"); return KT_ERR; }
            em_u8(c, 0x48); em_u8(c, 0xF7); em_u8(c, 0xD0); /* not rax */
            return KT_I64;
        }
        if (krnc_streq(op, "i2f") || krnc_streq(op, "to_f64")) {
            if (t != KT_I64 && t != KT_U8) { krnc_err(c, line, "i2f expects i64"); return KT_ERR; }
            em_u8(c, 0xF2); em_u8(c, 0x48); em_u8(c, 0x0F); em_u8(c, 0x2A); em_u8(c, 0xC0); /* cvtsi2sd xmm0, rax */
            return KT_F64;
        }
        if (krnc_streq(op, "f2i") || (krnc_streq(op, "to_i64") && t == KT_F64)) {
            if (t != KT_F64) { krnc_err(c, line, "f2i expects f64"); return KT_ERR; }
            em_u8(c, 0xF2); em_u8(c, 0x48); em_u8(c, 0x0F); em_u8(c, 0x2C); em_u8(c, 0xC0); /* cvttsd2si rax, xmm0 */
            return KT_I64;
        }
        if (krnc_streq(op, "i2u8") || krnc_streq(op, "to_u8")) {
            if (t != KT_I64) { krnc_err(c, line, "i2u8 expects i64"); return KT_ERR; }
            em_u8(c, 0x48); em_u8(c, 0x25); em_u32(c, 0xFF); /* and rax, 0xFF */
            return KT_U8;
        }
        if (krnc_streq(op, "u82i") || krnc_streq(op, "to_i64")) {
            if (t != KT_U8 && t != KT_I64) { krnc_err(c, line, "u82i expects u8"); return KT_ERR; }
            if (t == KT_U8) { em_u8(c, 0x48); em_u8(c, 0x25); em_u32(c, 0xFF); }
            return KT_I64;
        }
    }

    /* Binary arithmetic, bitwise, comparison */
    if (krnc_streq(op, "+") || krnc_streq(op, "-") || krnc_streq(op, "*") || krnc_streq(op, "/") || krnc_streq(op, "%") ||
        krnc_streq(op, "band") || krnc_streq(op, "bor") || krnc_streq(op, "bxor") ||
        krnc_streq(op, "shl") || krnc_streq(op, "shr") || krnc_streq(op, "ashr") ||
        krnc_streq(op, "<") || krnc_streq(op, "<=") || krnc_streq(op, ">") || krnc_streq(op, ">=") ||
        krnc_streq(op, "==") || krnc_streq(op, "!=")) {
        if (len != 3) { krnc_err2(c, line, "Binary operator expects EXACTLY 2 args: ", op); return KT_ERR; }
        int tid = (!c->in_contract && c->cur_ast_depth < 8) ? krnc_add_trace_node(c, nid, KTN_OP, NULL) : -1;
        uint16_t sp = c->cur_parent_tid; uint8_t sd = c->cur_ast_depth;
        if (tid >= 0) { c->cur_parent_tid = (uint16_t)tid; c->cur_ast_depth++; }
        KrnType lt = krnc_emit_expr(c, krnc_list_nth(c, nid, 1));
        if (c->had_err) { c->cur_parent_tid = sp; c->cur_ast_depth = sd; return KT_ERR; }
        if (lt == KT_F64) em_movq_rax_xmm0(c);
        em_push_rax(c);
        KrnType rt = krnc_emit_expr(c, krnc_list_nth(c, nid, 2));
        c->cur_parent_tid = sp; c->cur_ast_depth = sd;
        if (c->had_err) return KT_ERR;
        if (lt != rt) { krnc_err2(c, line, "Mismatched operand types for ", op); return KT_ERR; }

        if (lt == KT_F64) {
            /* Right is in xmm0; move right->xmm1, pop left->xmm0 */
            em_movq_rax_xmm0(c);
            em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0xC1); /* mov rcx, rax */
            em_movq_xmm1_rcx(c);
            em_pop_rax(c);
            em_movq_xmm0_rax(c);
            if (krnc_streq(op, "+")) { em_u8(c, 0xF2); em_u8(c, 0x0F); em_u8(c, 0x58); em_u8(c, 0xC1); return KT_F64; }
            if (krnc_streq(op, "-")) { em_u8(c, 0xF2); em_u8(c, 0x0F); em_u8(c, 0x5C); em_u8(c, 0xC1); return KT_F64; }
            if (krnc_streq(op, "*")) { em_u8(c, 0xF2); em_u8(c, 0x0F); em_u8(c, 0x59); em_u8(c, 0xC1); return KT_F64; }
            if (krnc_streq(op, "/")) { em_u8(c, 0xF2); em_u8(c, 0x0F); em_u8(c, 0x5E); em_u8(c, 0xC1); return KT_F64; }
            /* Comparisons via ucomisd xmm0, xmm1 */
            em_u8(c, 0x66); em_u8(c, 0x0F); em_u8(c, 0x2E); em_u8(c, 0xC1);
            uint8_t setcc = 0;
            if (krnc_streq(op, "<"))  setcc = 0x92; /* setb */
            else if (krnc_streq(op, "<=")) setcc = 0x96; /* setbe */
            else if (krnc_streq(op, ">"))  setcc = 0x97; /* seta */
            else if (krnc_streq(op, ">=")) setcc = 0x93; /* setae */
            else if (krnc_streq(op, "==")) setcc = 0x94; /* sete */
            else if (krnc_streq(op, "!=")) setcc = 0x95; /* setne */
            else { krnc_err2(c, line, "Unsupported f64 op: ", op); return KT_ERR; }
            em_u8(c, 0x0F); em_u8(c, setcc); em_u8(c, 0xC0);
            em_u8(c, 0x48); em_u8(c, 0x0F); em_u8(c, 0xB6); em_u8(c, 0xC0); /* movzx rax, al */
            return KT_BOOL;
        }

        /* Integer / u8 / bool: right in rax -> rcx, pop left -> rax */
        em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0xC1); /* mov rcx, rax */
        em_pop_rax(c);

        if (krnc_streq(op, "+") || krnc_streq(op, "-") || krnc_streq(op, "*") || krnc_streq(op, "/") || krnc_streq(op, "%") ||
            krnc_streq(op, "band") || krnc_streq(op, "bor") || krnc_streq(op, "bxor") ||
            krnc_streq(op, "shl") || krnc_streq(op, "shr") || krnc_streq(op, "ashr")) {
            if (lt != KT_I64) { krnc_err2(c, line, "Int op requires i64: ", op); return KT_ERR; }
            if (krnc_streq(op, "+"))    { em_u8(c, 0x48); em_u8(c, 0x01); em_u8(c, 0xC8); }
            else if (krnc_streq(op, "-"))    { em_u8(c, 0x48); em_u8(c, 0x29); em_u8(c, 0xC8); }
            else if (krnc_streq(op, "*"))    { em_u8(c, 0x48); em_u8(c, 0x0F); em_u8(c, 0xAF); em_u8(c, 0xC1); }
            else if (krnc_streq(op, "/"))    { em_u8(c, 0x48); em_u8(c, 0x99); em_u8(c, 0x48); em_u8(c, 0xF7); em_u8(c, 0xF9); }
            else if (krnc_streq(op, "%"))    { em_u8(c, 0x48); em_u8(c, 0x99); em_u8(c, 0x48); em_u8(c, 0xF7); em_u8(c, 0xF9); em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0xD0); }
            else if (krnc_streq(op, "band")) { em_u8(c, 0x48); em_u8(c, 0x21); em_u8(c, 0xC8); }
            else if (krnc_streq(op, "bor"))  { em_u8(c, 0x48); em_u8(c, 0x09); em_u8(c, 0xC8); }
            else if (krnc_streq(op, "bxor")) { em_u8(c, 0x48); em_u8(c, 0x31); em_u8(c, 0xC8); }
            else if (krnc_streq(op, "shl"))  { em_u8(c, 0x48); em_u8(c, 0xD3); em_u8(c, 0xE0); }
            else if (krnc_streq(op, "shr"))  { em_u8(c, 0x48); em_u8(c, 0xD3); em_u8(c, 0xE8); }
            else if (krnc_streq(op, "ashr")) { em_u8(c, 0x48); em_u8(c, 0xD3); em_u8(c, 0xF8); }
            em_trace_hit(c, tid, 1);
            return KT_I64;
        }
        /* Comparisons */
        if (lt != KT_I64 && lt != KT_U8 && lt != KT_BOOL) {
            krnc_err2(c, line, "Type cannot be compared with ", op); return KT_ERR;
        }
        em_u8(c, 0x48); em_u8(c, 0x39); em_u8(c, 0xC8); /* cmp rax, rcx */
        uint8_t setcc = 0;
        int uns = (lt == KT_U8);
        if (krnc_streq(op, "==")) setcc = 0x94;
        else if (krnc_streq(op, "!=")) setcc = 0x95;
        else if (krnc_streq(op, "<"))  setcc = uns ? 0x92 : 0x9C;
        else if (krnc_streq(op, "<=")) setcc = uns ? 0x96 : 0x9E;
        else if (krnc_streq(op, ">"))  setcc = uns ? 0x97 : 0x9F;
        else if (krnc_streq(op, ">=")) setcc = uns ? 0x93 : 0x9D;
        em_u8(c, 0x0F); em_u8(c, setcc); em_u8(c, 0xC0);
        em_u8(c, 0x48); em_u8(c, 0x0F); em_u8(c, 0xB6); em_u8(c, 0xC0);
        em_trace_hit(c, tid, 1);
        return KT_BOOL;
    }

    /* Buffer ops: get, put, new_u8, new_i64, new_f64, free */
    if (krnc_streq(op, "get")) {
        if (len != 3) { krnc_err(c, line, "get expects 2 args"); return KT_ERR; }
        int tid = (!c->in_contract && c->cur_ast_depth < 8) ? krnc_add_trace_node(c, nid, KTN_OP, NULL) : -1;
        KrnType bt = krnc_emit_expr(c, krnc_list_nth(c, nid, 1));
        if (c->had_err) return KT_ERR;
        em_push_rax(c);
        KrnType it = krnc_emit_expr(c, krnc_list_nth(c, nid, 2));
        if (c->had_err || it != KT_I64) { krnc_err(c, line, "get index must be i64"); return KT_ERR; }
        em_pop_rcx(c); /* rcx = buf, rax = idx */
        if (bt == KT_BUF_U8) {
            em_u8(c, 0x48); em_u8(c, 0x0F); em_u8(c, 0xB6); em_u8(c, 0x04); em_u8(c, 0x01); /* movzx rax, byte [rcx+rax] */
            em_trace_hit(c, tid, 1);
            return KT_U8;
        }
        if (bt == KT_BUF_I64) {
            em_u8(c, 0x48); em_u8(c, 0x8B); em_u8(c, 0x04); em_u8(c, 0xC1); /* mov rax, [rcx+rax*8] */
            em_trace_hit(c, tid, 1);
            return KT_I64;
        }
        if (bt == KT_BUF_F64) {
            em_u8(c, 0x48); em_u8(c, 0x8B); em_u8(c, 0x04); em_u8(c, 0xC1);
            em_movq_xmm0_rax(c);
            em_trace_hit(c, tid, 0);
            return KT_F64;
        }
        krnc_err(c, line, "get requires buf_u8/buf_i64/buf_f64");
        return KT_ERR;
    }

    if (krnc_streq(op, "put")) {
        krnc_check_eff(c, KEFF_WRITE, line, "put");
        if (len != 4) { krnc_err(c, line, "put expects 3 args"); return KT_ERR; }
        int tid = krnc_add_trace_node(c, nid, KTN_MUT, NULL);
        uint16_t sp = c->cur_parent_tid; uint8_t sd = c->cur_ast_depth;
        if (tid >= 0) { c->cur_parent_tid = (uint16_t)tid; c->cur_ast_depth++; }
        KrnType bt = krnc_emit_expr(c, krnc_list_nth(c, nid, 1));
        if (c->had_err) { c->cur_parent_tid = sp; c->cur_ast_depth = sd; return KT_ERR; }
        em_push_rax(c);
        KrnType it = krnc_emit_expr(c, krnc_list_nth(c, nid, 2));
        if (c->had_err || it != KT_I64) { c->cur_parent_tid = sp; c->cur_ast_depth = sd; krnc_err(c, line, "put index must be i64"); return KT_ERR; }
        em_push_rax(c);
        KrnType vt = krnc_emit_expr(c, krnc_list_nth(c, nid, 3));
        c->cur_parent_tid = sp; c->cur_ast_depth = sd;
        if (c->had_err) return KT_ERR;
        if (vt == KT_F64) em_movq_rax_xmm0(c);
        em_pop_rdx(c); /* idx */
        em_pop_rcx(c); /* buf */
        if (bt == KT_BUF_U8 && vt == KT_U8) {
            em_u8(c, 0x88); em_u8(c, 0x04); em_u8(c, 0x11); /* mov [rcx+rdx], al */
            em_trace_hit(c, tid, 1);
            return KT_VOID;
        }
        if (bt == KT_BUF_I64 && vt == KT_I64) {
            em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0x04); em_u8(c, 0xD1); /* mov [rcx+rdx*8], rax */
            em_trace_hit(c, tid, 1); /* records exact i64 written to state[]! */
            return KT_VOID;
        }
        if (bt == KT_BUF_F64 && vt == KT_F64) {
            em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0x04); em_u8(c, 0xD1);
            em_trace_hit(c, tid, 0);
            return KT_VOID;
        }
        krnc_err(c, line, "put buffer/value type mismatch");
        return KT_ERR;
    }

    if (krnc_streq(op, "new_u8") || krnc_streq(op, "new_i64") || krnc_streq(op, "new_f64")) {
        krnc_check_eff(c, KEFF_ALLOC, line, op);
        if (len != 2) { krnc_err(c, line, "new_* expects 1 arg"); return KT_ERR; }
        KrnType nt = krnc_emit_expr(c, krnc_list_nth(c, nid, 1));
        if (c->had_err || nt != KT_I64) { krnc_err(c, line, "new_* length must be i64"); return KT_ERR; }
        em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0xC1); /* mov rcx, rax */
        em_mov_rdx_imm64(c, krnc_streq(op, "new_u8") ? 1ULL : 8ULL);
        em_mov_r10_imm64(c, (uint64_t)(uintptr_t)c->host->calloc_fn);
        em_call_r10_aligned(c);
        return krnc_streq(op, "new_u8") ? KT_BUF_U8 : (krnc_streq(op, "new_i64") ? KT_BUF_I64 : KT_BUF_F64);
    }

    if (krnc_streq(op, "free")) {
        krnc_check_eff(c, KEFF_ALLOC, line, "free");
        if (len != 2) { krnc_err(c, line, "free expects 1 arg"); return KT_ERR; }
        krnc_emit_expr(c, krnc_list_nth(c, nid, 1));
        em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0xC1);
        em_mov_r10_imm64(c, (uint64_t)(uintptr_t)c->host->free_fn);
        em_call_r10_aligned(c);
        return KT_VOID;
    }

    if (krnc_streq(op, "print_i64") || krnc_streq(op, "print_f64")) {
        krnc_check_eff(c, KEFF_IO, line, op);
        KrnType pt = krnc_streq(op, "print_i64") ? KT_I64 : KT_F64;
        void *fn = krnc_streq(op, "print_i64") ? (void *)c->host->log_i64 : (void *)c->host->log_f64;
        return krnc_emit_call(c, nid, op, &pt, 1, KT_VOID, KEFF_IO, -1, fn);
    }

    /* User-defined function call */
    int fi = krnc_find_fn(c, op);
    if (fi >= 0) {
        int tid = (!c->in_contract && c->cur_ast_depth < 8) ? krnc_add_trace_node(c, nid, KTN_CALL, NULL) : -1;
        uint16_t sp = c->cur_parent_tid; uint8_t sd = c->cur_ast_depth;
        if (tid >= 0) { c->cur_parent_tid = (uint16_t)tid; c->cur_ast_depth++; }
        KrnType rt = krnc_emit_call(c, nid, op, c->fns[fi].params, c->fns[fi].nparams,
                                    c->fns[fi].ret, c->fns[fi].effs, fi, NULL);
        c->cur_parent_tid = sp; c->cur_ast_depth = sd;
        em_trace_hit(c, tid, (rt == KT_I64 || rt == KT_BOOL || rt == KT_U8));
        return rt;
    }
    /* Extern C-ABI call */
    int ei = krnc_find_extern(c, op);
    if (ei >= 0) {
        int tid = (!c->in_contract && c->cur_ast_depth < 8) ? krnc_add_trace_node(c, nid, KTN_CALL, NULL) : -1;
        KrnType rt = krnc_emit_call(c, nid, op, c->externs[ei].params, c->externs[ei].nparams,
                                    c->externs[ei].ret, c->externs[ei].effs, -1, c->externs[ei].addr);
        em_trace_hit(c, tid, (rt == KT_I64 || rt == KT_BOOL || rt == KT_U8));
        return rt;
    }

    krnc_err2(c, line, "Unknown function or operator: ", op);
    return KT_ERR;
}

/* -------------------------------------------------------------------------
 * Parse Declarations & Compile Whole Module to Native x86_64
 * ------------------------------------------------------------------------- */
static uint32_t krnc_parse_effects(KrncCtx *c, int eff_list) {
    uint32_t m = 0;
    if (eff_list < 0 || c->nodes[eff_list].kind != KN_LIST) {
        krnc_err(c, eff_list >= 0 ? c->nodes[eff_list].line : 0, "Expected effect list (...)");
        return 0;
    }
    for (int ch = c->nodes[eff_list].first_child; ch >= 0; ch = c->nodes[ch].next_sib) {
        const char *e = krnc_sym(c, ch);
        if (krnc_streq(e, "alloc")) m |= KEFF_ALLOC;
        else if (krnc_streq(e, "write")) m |= KEFF_WRITE;
        else if (krnc_streq(e, "io"))    m |= KEFF_IO;
        else if (krnc_streq(e, "sys"))   m |= KEFF_SYS;
        else krnc_err2(c, c->nodes[ch].line, "Unknown effect: ", e);
    }
    return m;
}

static void krnc_format_fn_sig(KrnFnInfo *f) {
    f->sig_str[0] = 0;
    krnc_strapp(f->sig_str, sizeof(f->sig_str), "(");
    for (int i = 0; i < f->nparams; i++) {
        if (i > 0) krnc_strapp(f->sig_str, sizeof(f->sig_str), " ");
        krnc_strapp(f->sig_str, sizeof(f->sig_str), krnc_type_name(f->params[i]));
    }
    krnc_strapp(f->sig_str, sizeof(f->sig_str), ") -> ");
    krnc_strapp(f->sig_str, sizeof(f->sig_str), krnc_type_name(f->ret));
    krnc_strapp(f->sig_str, sizeof(f->sig_str), " [");
    int first = 1;
    if (f->effs & KEFF_ALLOC) { krnc_strapp(f->sig_str, sizeof(f->sig_str), "alloc"); first = 0; }
    if (f->effs & KEFF_WRITE) { if (!first) krnc_strapp(f->sig_str, sizeof(f->sig_str), " "); krnc_strapp(f->sig_str, sizeof(f->sig_str), "write"); first = 0; }
    if (f->effs & KEFF_IO)    { if (!first) krnc_strapp(f->sig_str, sizeof(f->sig_str), " "); krnc_strapp(f->sig_str, sizeof(f->sig_str), "io"); first = 0; }
    if (f->effs & KEFF_SYS)   { if (!first) krnc_strapp(f->sig_str, sizeof(f->sig_str), " "); krnc_strapp(f->sig_str, sizeof(f->sig_str), "sys"); first = 0; }
    if (first) krnc_strapp(f->sig_str, sizeof(f->sig_str), "pure");
    krnc_strapp(f->sig_str, sizeof(f->sig_str), "]");
}

static void krnc_compile_fn(KrncCtx *c, int fi) {
    KrnFnInfo *f = &c->fns[fi];
    c->cur_fn = fi;
    c->nlocals = 0;
    c->max_slots = 2;
    c->scope_depth = 0;
    c->nret_fixups = 0;
    c->nloops = 0;
    c->in_contract = 0;
    c->npost_nodes = 0;
    c->res_slot = 0;

    /* 16-byte align function entry */
    while (c->code_len & 15) em_u8(c, 0x90);
    f->code_off = (uint32_t)c->code_len;

    /* Register root AST trace node for this function */
    c->cur_parent_tid = 0xFFFF;
    c->cur_ast_depth = 0;
    f->first_tid = c->out_mod ? (uint16_t)c->out_mod->num_trace_nodes : 0;
    char fn_lbl[32]; fn_lbl[0] = 0;
    krnc_strapp(fn_lbl, sizeof(fn_lbl), "(fn ");
    krnc_strapp(fn_lbl, sizeof(fn_lbl), f->name);
    krnc_strapp(fn_lbl, sizeof(fn_lbl), ")");
    int fn_tid = krnc_add_trace_node(c, f->ast_node, KTN_FN, fn_lbl);
    if (fn_tid >= 0) { c->cur_parent_tid = (uint16_t)fn_tid; c->cur_ast_depth = 1; }

    /* Prologue: push rbp; mov rbp, rsp; push rbx; sub rsp, <imm32_placeholder> */
    em_u8(c, 0x55);                                     /* push rbp */
    em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0xE5);     /* mov rbp, rsp */
    em_u8(c, 0x53);                                     /* push rbx (at [rbp-8]) */
    em_u8(c, 0x48); em_u8(c, 0x81); em_u8(c, 0xEC);     /* sub rsp, imm32 */
    uint32_t sub_rsp_off = (uint32_t)c->code_len;
    em_i32(c, 0);

    /* Copy incoming MS-x64 ABI params into local slots */
    for (int i = 0; i < f->nparams; i++) {
        int slot = krnc_add_local(c, f->param_names[i], f->params[i], 0, c->nodes[f->ast_node].line);
        if (i < 4) {
            if (f->params[i] == KT_F64) {
                /* movq [rbp - 8*slot], xmm{i}: 66 0F D6 (0x85 | (i<<3)) disp32 */
                em_u8(c, 0x66); em_u8(c, 0x0F); em_u8(c, 0xD6);
                em_u8(c, (uint8_t)(0x85 | (i << 3)));
                em_i32(c, -8 * slot);
            } else {
                if (i == 0) { em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0x8D); em_i32(c, -8 * slot); } /* rcx */
                if (i == 1) { em_u8(c, 0x48); em_u8(c, 0x89); em_u8(c, 0x95); em_i32(c, -8 * slot); } /* rdx */
                if (i == 2) { em_u8(c, 0x4C); em_u8(c, 0x89); em_u8(c, 0x85); em_i32(c, -8 * slot); } /* r8 */
                if (i == 3) { em_u8(c, 0x4C); em_u8(c, 0x89); em_u8(c, 0x8D); em_i32(c, -8 * slot); } /* r9 */
            }
        } else {
            int32_t in_disp = 48 + (i - 4) * 8;
            em_u8(c, 0x48); em_u8(c, 0x8B); em_u8(c, 0x85); em_i32(c, in_disp);
            em_store_slot_rax(c, slot);
        }
    }
    /* Emit live function-entry trace hit (records first i64 param if any!) */
    if (f->nparams > 0 && f->params[0] == KT_I64) {
        em_load_slot_rax(c, 2);
        em_trace_hit(c, fn_tid, 1);
    } else if (f->nparams > 1 && f->params[1] == KT_I64) {
        em_load_slot_rax(c, 3);
        em_trace_hit(c, fn_tid, 1);
    } else {
        em_trace_hit(c, fn_tid, 0);
    }

    /* Walk body nodes starting at index 5: collect (pre ...), (post ...), then expressions */
    int body_start = krnc_list_nth(c, f->ast_node, 5);
    int ch = body_start;
    while (ch >= 0 && !c->had_err) {
        if (c->nodes[ch].kind == KN_LIST && c->nodes[ch].first_child >= 0) {
            const char *kw = krnc_sym(c, c->nodes[ch].first_child);
            if (krnc_streq(kw, "pre")) {
                if (krnc_list_len(c, ch) != 2) { krnc_err(c, c->nodes[ch].line, "pre expects 1 expr"); return; }
                krnc_emit_contract_check(c, "pre", krnc_list_nth(c, ch, 1));
                ch = c->nodes[ch].next_sib;
                continue;
            }
            if (krnc_streq(kw, "post")) {
                if (krnc_list_len(c, ch) != 2) { krnc_err(c, c->nodes[ch].line, "post expects 1 expr"); return; }
                if (c->npost_nodes < 8) c->post_nodes[c->npost_nodes++] = krnc_list_nth(c, ch, 1);
                ch = c->nodes[ch].next_sib;
                continue;
            }
        }
        break;
    }

    KrnType last_t = KT_VOID;
    int body_count = 0;
    while (ch >= 0 && !c->had_err) {
        last_t = krnc_emit_expr(c, ch);
        body_count++;
        ch = c->nodes[ch].next_sib;
    }
    if (c->had_err) return;
    if (body_count == 0) { krnc_err(c, c->nodes[f->ast_node].line, "Function has empty body"); return; }
    if (f->ret != KT_VOID && last_t != f->ret) {
        krnc_err2(c, c->nodes[f->ast_node].line, "Return type mismatch in fn ", f->name);
        return;
    }

    /* Epilogue target for early (ret ...) */
    for (int r = 0; r < c->nret_fixups; r++) patch_rel32_here(c, (uint32_t)c->ret_fixups[r]);

    /* Post contracts (with 'res' bound to return value if non-void) */
    if (c->npost_nodes > 0) {
        int res_s = 0;
        if (f->ret != KT_VOID) {
            if (f->ret == KT_F64) em_movq_rax_xmm0(c);
            res_s = krnc_add_local(c, "res", f->ret, 0, c->nodes[f->ast_node].line);
            em_store_slot_rax(c, res_s);
        }
        for (int p = 0; p < c->npost_nodes; p++) {
            krnc_emit_contract_check(c, "post", c->post_nodes[p]);
            if (c->had_err) return;
        }
        if (f->ret != KT_VOID) {
            em_load_slot_rax(c, res_s);
            if (f->ret == KT_F64) em_movq_xmm0_rax(c);
        }
    }

    /* Patch frame_size (keep 16-byte stack alignment: entry 8 + push rbp 8 + push rbx 8 => need frame % 16 == 8) */
    int frame_bytes = (c->max_slots + 2) * 8;
    if ((frame_bytes & 15) == 0) frame_bytes += 8;
    patch_i32(c, sub_rsp_off, frame_bytes);

    /* Epilogue: mov rsp, rbp; sub rsp, 8; pop rbx; pop rbp; ret */
    em_u8(c, 0x48); em_u8(c, 0x8D); em_u8(c, 0x65); em_u8(c, 0xF8); /* lea rsp, [rbp - 8] */
    em_u8(c, 0x5B); /* pop rbx */
    em_u8(c, 0x5D); /* pop rbp */
    em_u8(c, 0xC3); /* ret */

    f->code_size = (uint32_t)c->code_len - f->code_off;
    f->num_tids = c->out_mod ? (uint16_t)(c->out_mod->num_trace_nodes - f->first_tid) : 0;
}

static void krnc_compute_merkle(KrnModule *m) {
    /* Compute deterministic Chromatin Merkle root over sorted function SHA-256 hashes */
    int order[KRNC_MAX_FNS];
    for (int i = 0; i < m->num_fns; i++) order[i] = i;
    for (int i = 0; i < m->num_fns; i++) {
        for (int j = i + 1; j < m->num_fns; j++) {
            const char *a = m->fns[order[i]].name;
            const char *b = m->fns[order[j]].name;
            int cmp = 0;
            for (int k = 0; a[k] || b[k]; k++) {
                if (a[k] != b[k]) { cmp = (unsigned char)a[k] - (unsigned char)b[k]; break; }
            }
            if (cmp > 0) { int t = order[i]; order[i] = order[j]; order[j] = t; }
        }
    }
    krn_sha256_ctx st;
    krn_sha256_init(&st);
    krn_sha256_update(&st, (const uint8_t *)m->mod_name, krnc_strlen(m->mod_name));
    for (int i = 0; i < m->num_fns; i++) {
        KrnFnInfo *f = &m->fns[order[i]];
        krn_sha256_update(&st, (const uint8_t *)f->name, krnc_strlen(f->name));
        krn_sha256_update(&st, (const uint8_t *)f->sha256_hex, 64);
    }
    uint8_t dig[32];
    krn_sha256_final(&st, dig);
    static const char hx[] = "0123456789abcdef";
    for (int i = 0; i < 32; i++) {
        m->merkle[i * 2]     = hx[(dig[i] >> 4) & 0xF];
        m->merkle[i * 2 + 1] = hx[dig[i] & 0xF];
    }
    m->merkle[64] = 0;
}

static void krnc_module_free(KrnModule *m, const KrncMemOps *mem) {
    if (!m) return;
    if (m->exec_buf && mem && mem->free_exec) mem->free_exec(m->exec_buf, m->exec_cap);
    if (m->src_buf && mem && mem->free_data) mem->free_data(m->src_buf);
    krnc_memset(m, 0, sizeof(*m));
}

/* Compile Karyon source into a live executable native x86_64 KrnModule inside UEFI RAM! */
static int krnc_compile_module(const char *src, size_t src_len, uint64_t kind,
                               HostApi *host, const KrncMemOps *mem,
                               KrnModule *out_mod, char *err_out, size_t err_cap) {
    krnc_memset(out_mod, 0, sizeof(*out_mod));
    if (err_out && err_cap > 0) err_out[0] = 0;

    KrncCtx *c = (KrncCtx *)mem->alloc_data(sizeof(KrncCtx));
    if (!c) { krnc_strcpy_cap(err_out, "Out of RAM for compiler context", err_cap); return 0; }
    krnc_memset(c, 0, sizeof(*c));
    c->src = src;
    c->src_len = src_len;
    c->line = 1;
    c->host = host;
    c->fuel_ptr = &out_mod->fuel;
    c->out_mod = out_mod;

    size_t total_exec = KRNC_CODE_CAP + KRNC_RODATA_CAP;
    uint8_t *exec = (uint8_t *)mem->alloc_exec(total_exec);
    if (!exec) {
        mem->free_data(c);
        krnc_strcpy_cap(err_out, "Failed to allocate executable UEFI pages", err_cap);
        return 0;
    }
    krnc_memset(exec, 0, total_exec);
    c->code = exec;
    c->code_cap = KRNC_CODE_CAP;
    c->rodata = exec + KRNC_CODE_CAP;
    c->rodata_cap = KRNC_RODATA_CAP;

    int root = krnc_parse_expr(c);
    if (!c->had_err && (root < 0 || c->nodes[root].kind != KN_LIST)) {
        krnc_err(c, 1, "Expected top-level (mod <name> ...)");
    }
    if (!c->had_err) {
        int h = c->nodes[root].first_child;
        if (h < 0 || !krnc_streq(krnc_sym(c, h), "mod")) {
            krnc_err(c, 1, "Top-level form must start with (mod ...)");
        } else {
            int mn = c->nodes[h].next_sib;
            if (mn < 0 || c->nodes[mn].kind != KN_SYM) {
                krnc_err(c, 1, "Missing module name after mod");
            } else {
                krnc_strcpy_cap(out_mod->mod_name, krnc_sym(c, mn), sizeof(out_mod->mod_name));
                /* Pass 1: collect all externs and fn signatures */
                for (int it = c->nodes[mn].next_sib; it >= 0 && !c->had_err; it = c->nodes[it].next_sib) {
                    if (c->nodes[it].kind != KN_LIST || c->nodes[it].first_child < 0) {
                        krnc_err(c, c->nodes[it].line, "Expected (extern ...) or (fn ...)");
                        break;
                    }
                    const char *kw = krnc_sym(c, c->nodes[it].first_child);
                    if (krnc_streq(kw, "extern")) {
                        if (krnc_list_len(c, it) != 6) { krnc_err(c, c->nodes[it].line, "extern expects 5 clauses"); break; }
                        if (c->nexterns >= KRNC_MAX_EXTERNS) { krnc_err(c, c->nodes[it].line, "Too many externs"); break; }
                        KrnExtern *e = &c->externs[c->nexterns++];
                        krnc_memset(e, 0, sizeof(*e));
                        krnc_strcpy_cap(e->name, krnc_sym(c, krnc_list_nth(c, it, 1)), sizeof(e->name));
                        int pl = krnc_list_nth(c, it, 2);
                        for (int p = c->nodes[pl].first_child; p >= 0; p = c->nodes[p].next_sib) {
                            if (e->nparams >= KRNC_MAX_PARAMS) break;
                            e->params[e->nparams++] = krnc_parse_type(krnc_sym(c, krnc_list_nth(c, p, 1)));
                        }
                        e->ret = krnc_parse_type(krnc_sym(c, krnc_list_nth(c, it, 3)));
                        e->effs = krnc_parse_effects(c, krnc_list_nth(c, it, 4));
                        const char *csym = krnc_sym(c, krnc_list_nth(c, it, 5));
                        e->addr = krnc_resolve_host_sym(host, csym);
                        if (!e->addr) { krnc_err2(c, c->nodes[it].line, "Unknown host extern: ", csym); break; }
                    } else if (krnc_streq(kw, "fn")) {
                        if (krnc_list_len(c, it) < 6) { krnc_err(c, c->nodes[it].line, "fn missing clauses/body"); break; }
                        if (c->nfns >= KRNC_MAX_FNS) { krnc_err(c, c->nodes[it].line, "Too many functions"); break; }
                        KrnFnInfo *f = &c->fns[c->nfns++];
                        krnc_memset(f, 0, sizeof(*f));
                        f->ast_node = it;
                        f->src_off = c->nodes[it].src_off;
                        f->src_end = c->nodes[it].src_end;
                        krnc_strcpy_cap(f->name, krnc_sym(c, krnc_list_nth(c, it, 1)), sizeof(f->name));
                        int pl = krnc_list_nth(c, it, 2);
                        if (c->nodes[pl].kind != KN_LIST) { krnc_err(c, c->nodes[it].line, "Expected param list"); break; }
                        for (int p = c->nodes[pl].first_child; p >= 0; p = c->nodes[p].next_sib) {
                            if (f->nparams >= KRNC_MAX_PARAMS) { krnc_err(c, c->nodes[p].line, "Too many params"); break; }
                            if (c->nodes[p].kind != KN_LIST || krnc_list_len(c, p) != 2) {
                                krnc_err(c, c->nodes[p].line, "Param must be (name type)"); break;
                            }
                            krnc_strcpy_cap(f->param_names[f->nparams], krnc_sym(c, krnc_list_nth(c, p, 0)), 32);
                            f->params[f->nparams] = krnc_parse_type(krnc_sym(c, krnc_list_nth(c, p, 1)));
                            if (f->params[f->nparams] == KT_ERR || f->params[f->nparams] == KT_VOID) {
                                krnc_err(c, c->nodes[p].line, "Invalid param type"); break;
                            }
                            f->nparams++;
                        }
                        f->ret = krnc_parse_type(krnc_sym(c, krnc_list_nth(c, it, 3)));
                        if (f->ret == KT_ERR) { krnc_err(c, c->nodes[it].line, "Invalid return type"); break; }
                        f->effs = krnc_parse_effects(c, krnc_list_nth(c, it, 4));
                        krnc_format_fn_sig(f);
                        krnc_sha256_hex((const uint8_t *)(src + f->src_off), f->src_end - f->src_off, f->sha256_hex);
                    } else {
                        krnc_err2(c, c->nodes[it].line, "Unexpected top-level form: ", kw);
                        break;
                    }
                }
            }
        }
    }

    /* Pass 2: compile every function to native x86_64 machine code */
    for (int i = 0; i < c->nfns && !c->had_err; i++) {
        krnc_compile_fn(c, i);
    }

    /* Pass 3: resolve internal call rel32 fixups */
    if (!c->had_err) {
        for (int i = 0; i < c->nfixups; i++) {
            uint32_t poff = c->fixups[i].patch_off;
            uint32_t target = c->fns[c->fixups[i].fn_idx].code_off;
            int32_t rel = (int32_t)((int64_t)target - (int64_t)(poff + 4));
            patch_i32(c, poff, rel);
        }
    }

    /* Wire CartridgeVTable entrypoints */
    if (!c->had_err) {
        out_mod->vtable.abi_version = KRN_ABI_VERSION;
        out_mod->vtable.kind = kind;
        out_mod->vtable.fuel_ptr = &out_mod->fuel;

        #define BIND_FN(field, fname, req) do { \
            int _i = krnc_find_fn(c, fname); \
            if (_i >= 0) *(void **)&out_mod->vtable.field = (void *)(exec + c->fns[_i].code_off); \
            else if (req) krnc_err2(c, 0, "Missing required entrypoint: ", fname); \
        } while (0)

        if (kind == KRN_KIND_DESKTOP) {
            BIND_FN(init,         "cart_init",    1);
            BIND_FN(tick,         "cart_tick",    1);
            BIND_FN(render,       "cart_render",  1);
            BIND_FN(on_key,       "cart_on_key",  1);
            BIND_FN(on_mouse,     "cart_on_mouse",1);
            BIND_FN(theme_color,  "theme_color",  1);
            BIND_FN(wm_mode,      "wm_mode",      0);
            BIND_FN(wm_tile_rect, "wm_tile_rect", 0);
        } else if (kind == KRN_KIND_KERNEL) {
            BIND_FN(kern_init,     "kern_init",     1);
            BIND_FN(kern_on_mouse, "kern_on_mouse", 1);
            BIND_FN(kern_on_key,   "kern_on_key",   1);
            BIND_FN(kern_render,   "kern_render",   1);
            BIND_FN(kern_open_win, "kern_open_win", 1);
            BIND_FN(kern_win_info, "kern_win_info", 1);
        } else {
            BIND_FN(app_init,     "app_init",     1);
            BIND_FN(app_tick,     "app_tick",     1);
            BIND_FN(app_render,   "app_render",   1);
            BIND_FN(app_on_key,   "app_on_key",   1);
            BIND_FN(app_on_mouse, "app_on_mouse", 1);
        }
        #undef BIND_FN
    }

    if (c->had_err) {
        krnc_strcpy_cap(err_out, c->err, err_cap);
        mem->free_exec(exec, total_exec);
        mem->free_data(c);
        return 0;
    }

    /* Copy canonical source & function table into out_mod */
    char *src_copy = (char *)mem->alloc_data(src_len + 1);
    if (!src_copy) {
        krnc_strcpy_cap(err_out, "Out of RAM for source store", err_cap);
        mem->free_exec(exec, total_exec);
        mem->free_data(c);
        return 0;
    }
    krnc_memcpy(src_copy, src, src_len);
    src_copy[src_len] = 0;

    out_mod->valid = 1;
    out_mod->kind = kind;
    out_mod->exec_buf = exec;
    out_mod->exec_cap = total_exec;
    out_mod->code_bytes = c->code_len;
    out_mod->rodata_bytes = c->rodata_len;
    out_mod->src_buf = src_copy;
    out_mod->src_len = src_len;
    out_mod->num_fns = c->nfns;
    for (int i = 0; i < c->nfns; i++) out_mod->fns[i] = c->fns[i];
    krnc_compute_merkle(out_mod);

    /* O(N) Leaf-Weighted 2D Tree Layout for BOTH Full-Module (MOD) & Per-Function (FN) Root->Leaf Views! */
    {
        int n = out_mod->num_trace_nodes;
        static uint16_t leaves[KRNC_MAX_TRACE_NODES];
        static uint16_t span_lo[KRNC_MAX_TRACE_NODES];
        static uint16_t span_hi[KRNC_MAX_TRACE_NODES];
        static uint16_t cursor[KRNC_MAX_TRACE_NODES];

        uint8_t max_d = 1;
        for (int i = 0; i < n; i++) {
            leaves[i] = 0;
            if (out_mod->trace_nodes[i].depth > max_d) max_d = out_mod->trace_nodes[i].depth;
        }
        out_mod->max_mod_depth = max_d;

        /* Bottom-up leaf counts (parent_tid < i always holds in pre-order!) */
        for (int i = n - 1; i >= 0; i--) {
            if (leaves[i] == 0) leaves[i] = 1;
            uint16_t p = out_mod->trace_nodes[i].parent_tid;
            if (p != 0xFFFF && p < (uint16_t)n) leaves[p] = (uint16_t)(leaves[p] + leaves[i]);
        }

        /* 1. Full Module Root -> Deepest Leaf (MOD) normalized 0..1000 */
        uint32_t total_mod_leaves = 0;
        for (int i = 0; i < n; i++) {
            if (out_mod->trace_nodes[i].parent_tid == 0xFFFF) total_mod_leaves += leaves[i];
        }
        if (total_mod_leaves == 0) total_mod_leaves = 1;
        uint32_t mod_cur = 18;
        for (int i = 0; i < n; i++) {
            KrnTraceNode *tn = &out_mod->trace_nodes[i];
            if (tn->parent_tid == 0xFFFF) {
                uint32_t w = (leaves[i] * 964U) / total_mod_leaves;
                if (w < 4) w = 4;
                span_lo[i] = (uint16_t)mod_cur;
                span_hi[i] = (uint16_t)(mod_cur + w);
                if (span_hi[i] > 982) span_hi[i] = 982;
                mod_cur += w;
            } else {
                uint16_t p = tn->parent_tid;
                uint32_t pw = (span_hi[p] > span_lo[p]) ? (uint32_t)(span_hi[p] - span_lo[p]) : 1U;
                uint32_t pl = leaves[p] > 0 ? (uint32_t)leaves[p] : 1U;
                uint32_t w = (leaves[i] * pw) / pl;
                if (w < 1) w = 1;
                uint16_t lo = cursor[p];
                uint16_t hi = (uint16_t)(lo + w);
                if (hi > span_hi[p]) hi = span_hi[p];
                span_lo[i] = lo;
                span_hi[i] = hi;
                cursor[p] = hi;
            }
            cursor[i] = span_lo[i];
            tn->mod_x = (uint16_t)((span_lo[i] + span_hi[i]) / 2);
            tn->mod_y = (uint16_t)(120 + ((uint32_t)tn->depth * 810U) / (uint32_t)(max_d > 0 ? max_d : 1));
        }

        /* 2. Per-Function Zoomed Root -> Deepest Leaf (FN) normalized 0..1000 */
        for (int fi = 0; fi < out_mod->num_fns; fi++) {
            uint16_t ft = out_mod->fns[fi].first_tid;
            uint16_t nt = out_mod->fns[fi].num_tids;
            if (nt == 0 || ft >= (uint16_t)n) continue;
            uint8_t fd = 0;
            for (int t = ft; t < ft + nt && t < n; t++) {
                if (out_mod->trace_nodes[t].depth > fd) fd = out_mod->trace_nodes[t].depth;
            }
            out_mod->fns[fi].max_depth = fd;
            for (int t = ft; t < ft + nt && t < n; t++) {
                KrnTraceNode *tn = &out_mod->trace_nodes[t];
                if (t == ft || tn->parent_tid == 0xFFFF) {
                    span_lo[t] = 24;
                    span_hi[t] = 976;
                } else {
                    uint16_t p = tn->parent_tid;
                    uint32_t pw = (span_hi[p] > span_lo[p]) ? (uint32_t)(span_hi[p] - span_lo[p]) : 1U;
                    uint32_t pl = leaves[p] > 0 ? (uint32_t)leaves[p] : 1U;
                    uint32_t w = (leaves[t] * pw) / pl;
                    if (w < 2) w = 2;
                    uint16_t lo = cursor[p];
                    uint16_t hi = (uint16_t)(lo + w);
                    if (hi > span_hi[p]) hi = span_hi[p];
                    span_lo[t] = lo;
                    span_hi[t] = hi;
                    cursor[p] = hi;
                }
                cursor[t] = span_lo[t];
                tn->fn_x = (uint16_t)((span_lo[t] + span_hi[t]) / 2);
                tn->fn_y = (fd == 0) ? 180 : (uint16_t)(65 + ((uint32_t)tn->depth * 845U) / (uint32_t)fd);
            }
        }
    }

    mem->free_data(c);
    return 1;
}

/* -------------------------------------------------------------------------
 * In-UEFI Chromatin Inspection, Unfolding & Single-Function Splicing
 * ------------------------------------------------------------------------- */
static void krnc_inspect_text(const KrnModule *m, char *out, size_t cap) {
    if (!out || cap == 0) return;
    out[0] = 0;
    if (!m || !m->valid) { krnc_strapp(out, cap, "Module not loaded"); return; }
    krnc_strapp(out, cap, "module=");
    krnc_strapp(out, cap, m->mod_name);
    krnc_strapp(out, cap, " merkle=");
    char mk[13]; krnc_memcpy(mk, m->merkle, 12); mk[12] = 0;
    krnc_strapp(out, cap, mk);
    krnc_strapp(out, cap, " fns=");
    krnc_strapp_i64(out, cap, m->num_fns);
    krnc_strapp(out, cap, " x86_64=");
    krnc_strapp_i64(out, cap, (int64_t)m->code_bytes);
    krnc_strapp(out, cap, "B\n");
    for (int i = 0; i < m->num_fns; i++) {
        krnc_strapp(out, cap, "  ");
        krnc_strapp(out, cap, m->fns[i].name);
        krnc_strapp(out, cap, " ");
        krnc_strapp(out, cap, m->fns[i].sig_str);
        krnc_strapp(out, cap, " #");
        char h8[9]; krnc_memcpy(h8, m->fns[i].sha256_hex, 8); h8[8] = 0;
        krnc_strapp(out, cap, h8);
        krnc_strapp(out, cap, "\n");
    }
}

static int krnc_unfold_fn(const KrnModule *m, const char *fn_name, char *out, size_t cap) {
    if (!m || !m->valid || !out || cap == 0) return 0;
    out[0] = 0;
    for (int i = 0; i < m->num_fns; i++) {
        if (krnc_streq(m->fns[i].name, fn_name)) {
            uint32_t s0 = m->fns[i].src_off, s1 = m->fns[i].src_end;
            size_t len = (s1 > s0 && s1 <= m->src_len) ? (s1 - s0) : 0;
            if (len + 1 > cap) len = cap - 1;
            krnc_memcpy(out, m->src_buf + s0, len);
            out[len] = 0;
            return 1;
        }
    }
    return 0;
}

/* Splice a single function definition into module source (replaces existing fn, or inserts before final ')') */
static int krnc_splice_fn(const KrnModule *m, const char *fn_name, const char *new_fn_src,
                          char *out_src, size_t out_cap, size_t *out_len) {
    if (!m || !m->valid || !m->src_buf) return 0;
    size_t nlen = krnc_strlen(new_fn_src);
    for (int i = 0; i < m->num_fns; i++) {
        if (krnc_streq(m->fns[i].name, fn_name)) {
            uint32_t s0 = m->fns[i].src_off;
            uint32_t s1 = m->fns[i].src_end;
            size_t tail = m->src_len - s1;
            if (s0 + nlen + tail + 2 >= out_cap) return 0;
            krnc_memcpy(out_src, m->src_buf, s0);
            krnc_memcpy(out_src + s0, new_fn_src, nlen);
            krnc_memcpy(out_src + s0 + nlen, m->src_buf + s1, tail);
            size_t tot = s0 + nlen + tail;
            out_src[tot] = 0;
            *out_len = tot;
            return 1;
        }
    }
    /* Not found: insert before final ')' of (mod ...) so agents can add new helpers seamlessly! */
    size_t last_rp = m->src_len;
    while (last_rp > 0 && m->src_buf[last_rp - 1] != ')') last_rp--;
    if (last_rp == 0) return 0;
    last_rp--; /* index of final ')' */
    size_t tail = m->src_len - last_rp;
    if (last_rp + nlen + tail + 4 >= out_cap) return 0;
    krnc_memcpy(out_src, m->src_buf, last_rp);
    out_src[last_rp] = '\n';
    krnc_memcpy(out_src + last_rp + 1, new_fn_src, nlen);
    out_src[last_rp + 1 + nlen] = '\n';
    krnc_memcpy(out_src + last_rp + 2 + nlen, m->src_buf + last_rp, tail);
    size_t tot = last_rp + 2 + nlen + tail;
    out_src[tot] = 0;
    *out_len = tot;
    return 1;
}

#endif /* KARYON_IN_OS_COMPILER_H */
