#ifndef KEX_H
#define KEX_H

/* Shared by the host packer and BOOTX64.EFI. The loader never invokes krnc.
 * The source section lives on the disk except during unfold or rebuild. */
#include "krn_compiler.h"
#include "kex_zstd.h"

static int kex_equal(const void *a, const void *b, size_t n) {
    const uint8_t *x = a, *y = b;
    for (size_t i = 0; i < n; ++i) if (x[i] != y[i]) return 0;
    return 1;
}

static int kex_mem_read(const void *base, size_t offset, size_t size, void *dst) {
    krnc_memcpy(dst, (const uint8_t *)base + offset, size);
    return 1;
}
static int kex_read(KexReader file, size_t offset, size_t size, void *dst) {
    if (offset > file.size || size > file.size - offset) return 0;
    return !size || file.read(file.context, offset, size, dst);
}
static int kex_named(const char *s, size_t cap) {
    if (!s[0]) return 0;
    for (size_t i = 0; i < cap; ++i) {
        unsigned char c = (unsigned char)s[i];
        if (!c) return 1;
        if (c < 33 || c > 126 || c == '"' || c == '\\') return 0;
    }
    return 0;
}
static size_t kex_ast_start(const KexHeader *h) {
    return sizeof(*h) + h->code_size + h->rodata_size +
           h->reloc_count * sizeof(KexReloc) + h->trace_count * sizeof(KrnTraceNode) +
           sizeof(KexIndex) + h->function_count * sizeof(KexFunction);
}

static void kex_finish_hash(krn_sha256_ctx *ctx, char hex[65]) {
    static const char digits[] = "0123456789abcdef";
    uint8_t bytes[32];
    krn_sha256_final(ctx, bytes);
    for (int i = 0; i < 32; ++i) {
        hex[2 * i] = digits[bytes[i] >> 4];
        hex[2 * i + 1] = digits[bytes[i] & 15];
    }
    hex[64] = 0;
}

/* Canonical JSON. Reconstructing it at load verifies every runtime and index
 * byte, without needing a JSON parser or reading .ast. The length of .prov
 * itself is zeroed when hashing the header. Source hashes are checked lazily. */
static size_t kex_provenance(const KrnModule *m, const uint8_t *rodata, char *out) {
    KexHeader h = m->header;
    h.prov_size = 0;
    char runtime[65], index[65];
    krn_sha256_ctx hash;
    krn_sha256_init(&hash);
    krn_sha256_update(&hash, (const uint8_t *)&h, sizeof(h));
    krn_sha256_update(&hash, m->exec_buf, h.code_size);
    krn_sha256_update(&hash, rodata, h.rodata_size);
    krn_sha256_update(&hash, (const uint8_t *)m->relocs, h.reloc_count * sizeof(KexReloc));
    krn_sha256_update(&hash, (const uint8_t *)m->trace_nodes, h.trace_count * sizeof(KrnTraceNode));
    kex_finish_hash(&hash, runtime);
    krn_sha256_init(&hash);
    krn_sha256_update(&hash, (const uint8_t *)&m->index, sizeof(m->index));
    krn_sha256_update(&hash, (const uint8_t *)m->fns, h.function_count * sizeof(KexFunction));
    kex_finish_hash(&hash, index);

    out[0] = 0;
#define STR(s) krnc_strapp(out, KEX_MAX_PROV, (s))
#define NUM(i) krnc_strapp_i64(out, KEX_MAX_PROV, (i))
    STR("{\"format\":\"chromatin-1\",\"language\":\"karyon\",\"binding\":\"KEX\","
        "\"target_arch\":\"x86_64-uefi\",\"compiler\":\"krnc\",\"opt_flags\":[\"trace\",\"fuel\"],"
        "\"module\":\""); STR(h.module);
    STR("\",\"merkle_root\":\""); STR(m->merkle);
    STR("\",\"runtime_sha256\":\""); STR(runtime);
    STR("\",\"idx_sha256\":\""); STR(index);
    STR("\",\"ast_sha256\":\""); STR(m->index.ast_sha256);
    STR("\",\"source_sha256\":\""); STR(m->index.raw_sha256);
    STR("\",\"ast_embedded\":true,\"ast_raw_bytes\":"); NUM(m->index.raw_size);
    STR(",\"ast_zstd_bytes\":"); NUM(h.ast_size);
    STR(",\"num_fns\":"); NUM(h.function_count);
    STR(",\"abi\":"); NUM(h.abi);
    STR("}");
#undef NUM
#undef STR
    return krnc_strlen(out);
}

static void kex_pack_slice(KzWorkspace *work, KexSlice *slice, const uint8_t *src,
                           uint8_t *ast, uint32_t *cursor) {
    slice->ast_offset = *cursor;
    slice->ast_zstd_len = (uint32_t)kz_encode(work, src, slice->raw_len, ast + *cursor);
    *cursor += slice->ast_zstd_len;
}

static uint8_t *kex_build(const char *source, size_t length, uint32_t kind,
                          const char *title, uint16_t width, uint16_t height,
                          const KrncMemOps *mem, size_t *size, char *err, size_t cap) {
    if (!source || !length || length >= KRNC_SRC_CAP || length >= KZ_LIMIT || kind > KRN_KIND_KERNEL) {
        krnc_strcpy_cap(err, "Invalid KEX input", cap);
        return NULL;
    }
    const uint8_t *src = (const uint8_t *)source;
    KrnModule *m = mem->alloc_data(sizeof(*m));
    if (!m) { krnc_strcpy_cap(err, "Out of RAM for KEX compiler", cap); return NULL; }
    if (!krnc_compile_module(source, length, kind, mem, m, err, cap)) {
        mem->free_data(m);
        return NULL;
    }

    KexHeader *h = &m->header;
    h->magic = KEX_FORMAT;
    h->arch = KEX_X64;
    h->abi = KRN_ABI_VERSION;
    h->kind = kind;
    h->code_size = (uint32_t)m->code_bytes;
    h->rodata_size = (uint32_t)m->rodata_bytes;
    h->reloc_count = m->reloc_count;
    h->trace_count = (uint32_t)m->num_trace_nodes;
    h->function_count = (uint32_t)m->num_fns;
    krnc_strcpy_cap(h->module, m->mod_name, sizeof(h->module));
    krnc_strcpy_cap(h->title, title, sizeof(h->title));
    h->width = width;
    h->height = height;

    size_t start = kex_ast_start(h);
    uint8_t *file = mem->alloc_data(start + length + (m->num_fns + 1) * KZ_OVERHEAD + KEX_MAX_PROV);
    uint8_t *gaps = mem->alloc_data(length);
    KzWorkspace *work = mem->alloc_data(sizeof(*work));
    if (!file || !work || !gaps) {
        krnc_strcpy_cap(err, "Out of RAM packing KEX", cap);
        if (file) mem->free_data(file);
        file = NULL;
        goto done;
    }

    /* One frame holds the module wrapper, externs, comments and whitespace
     * between functions. Each other frame is exactly one function body. */
    m->index.magic = KEX_INDEX;
    m->index.raw_size = (uint32_t)length;
    krnc_memcpy(m->index.merkle, m->merkle, sizeof(m->merkle));
    krnc_sha256_hex(src, length, m->index.raw_sha256);
    uint32_t prev = 0, gap_len = 0, cursor = 0;
    for (int i = 0; i < m->num_fns; ++i) {
        const KexFunction *f = &m->fns[i];
        uint32_t n = f->src_off - prev;
        krnc_memcpy(gaps + gap_len, src + prev, n);
        gap_len += n;
        prev = f->src_off + f->source.raw_len;
    }
    krnc_memcpy(gaps + gap_len, src + prev, length - prev);
    m->index.gaps.raw_len = gap_len + (uint32_t)length - prev;
    krnc_sha256_hex(gaps, m->index.gaps.raw_len, m->index.gaps.sha256_hex);
    kex_pack_slice(work, &m->index.gaps, gaps, file + start, &cursor);
    for (int i = 0; i < m->num_fns; ++i) {
        KexFunction *f = &m->fns[i];
        kex_pack_slice(work, &f->source, src + f->src_off, file + start, &cursor);
    }
    h->ast_size = cursor;
    krnc_sha256_hex(file + start, h->ast_size, m->index.ast_sha256);
    const uint8_t *rodata = m->exec_buf + KRNC_CODE_CAP;
    h->prov_size = (uint32_t)kex_provenance(m, rodata, (char *)file + start + cursor);
    *size = start + h->ast_size + h->prov_size;
    uint8_t *p = file;
#define PUT(data, n) do { krnc_memcpy(p, (data), (n)); p += (n); } while (0)
    PUT(h, sizeof(*h));
    PUT(m->exec_buf, h->code_size);
    PUT(rodata, h->rodata_size);
    PUT(m->relocs, h->reloc_count * sizeof(KexReloc));
    PUT(m->trace_nodes, h->trace_count * sizeof(KrnTraceNode));
    PUT(&m->index, sizeof(m->index));
    PUT(m->fns, h->function_count * sizeof(KexFunction));
#undef PUT
done:
    if (work) mem->free_data(work);
    if (gaps) mem->free_data(gaps);
    krnc_module_free(m, mem);
    mem->free_data(m);
    return file;
}

/* The only writes to loaded code replace the eight-byte, zero-filled
 * address fields recorded by em_address. Intra-module calls use rel32. */
static int kex_relocate(KrnModule *m, const HostApi *host) {
    uint32_t end = 0;
    for (unsigned i = 0; i < m->header.reloc_count; ++i) {
        KexReloc r = m->relocs[i];
        if (r.offset < end + 2 || r.offset > m->code_bytes - 8) return 0;
        uint8_t *p = m->exec_buf + r.offset;
        if (!((p[-2] == 0x48 || p[-2] == 0x49) && (p[-1] & 0xf8) == 0xb8)) return 0;
        uint64_t value;
        krnc_memcpy(&value, p, 8);
        if (value) return 0;
        switch (r.kind) {
            case KEX_HOST:
                if (!r.target || r.target >= sizeof(*host) / 8) return 0;
                krnc_memcpy(&value, (const uint8_t *)host + 8 * r.target, 8);
                break;
            case KEX_RODATA:
                if (r.target >= m->rodata_bytes) return 0;
                value = (uintptr_t)(m->exec_buf + m->code_bytes + r.target);
                break;
            case KEX_STAT:
                if (r.target >= m->num_trace_nodes) return 0;
                value = (uintptr_t)&m->trace_stats[r.target];
                break;
            case KEX_RING:
                if (r.target) return 0;
                value = (uintptr_t)&m->trace_ring;
                break;
            case KEX_FUEL:
                if (r.target) return 0;
                value = (uintptr_t)&m->fuel;
                break;
            default: return 0;
        }
        if (!value) return 0;
        krnc_memcpy(p, &value, 8);
        end = r.offset + 8;
    }
    return 1;
}

static const KexFunction *kex_lookup(const KrnModule *m, const char *name) {
    if (!m) return NULL;
    for (int i = 0; i < m->num_fns; ++i)
        if (krnc_streq(m->fns[i].name, name)) return &m->fns[i];
    return NULL;
}

static int kex_bind(KrnModule *m) {
    m->vtable.abi_version = KRN_ABI_VERSION;
    m->vtable.kind = m->kind;
    m->vtable.fuel_ptr = &m->fuel;
#define BIND(field, name, required) do { \
        const KexFunction *fn = kex_lookup(m, name); \
        if (fn) { \
            uint8_t *entry = m->exec_buf + fn->code_off; \
            krnc_memcpy(&m->vtable.field, &entry, sizeof(entry)); \
        } else if (required) return 0; \
    } while (0)
    if (m->kind == KRN_KIND_DESKTOP) {
        BIND(init, "cart_init", 1);
        BIND(tick, "cart_tick", 1);
        BIND(render, "cart_render", 1);
        BIND(on_key, "cart_on_key", 1);
        BIND(on_mouse, "cart_on_mouse", 1);
        BIND(theme_color, "theme_color", 1);
        BIND(wm_mode, "wm_mode", 0);
        BIND(wm_tile_rect, "wm_tile_rect", 0);
    } else if (m->kind == KRN_KIND_KERNEL) {
        BIND(kern_init, "kern_init", 1);
        BIND(kern_on_mouse, "kern_on_mouse", 1);
        BIND(kern_on_key, "kern_on_key", 1);
        BIND(kern_render, "kern_render", 1);
        BIND(kern_open_win, "kern_open_win", 1);
        BIND(kern_win_info, "kern_win_info", 1);
    } else {
        BIND(app_init, "app_init", 1);
        BIND(app_tick, "app_tick", 1);
        BIND(app_render, "app_render", 1);
        BIND(app_on_key, "app_on_key", 1);
        BIND(app_on_mouse, "app_on_mouse", 1);
    }
#undef BIND
    return 1;
}

static int kex_slice_valid(const KexSlice *s, uint32_t offset) {
    return !s->sha256_hex[64] && s->ast_offset == offset && s->raw_len < KRNC_SRC_CAP &&
           s->ast_zstd_len >= KZ_OVERHEAD && s->ast_zstd_len <= s->raw_len + KZ_OVERHEAD;
}
static int kex_index_valid(KrnModule *m) {
    if (m->index.magic != KEX_INDEX || m->index.raw_size >= KRNC_SRC_CAP ||
        m->index.merkle[64] || m->index.ast_sha256[64] || m->index.raw_sha256[64] ||
        !kex_slice_valid(&m->index.gaps, 0)) return 0;
    uint32_t packed = m->index.gaps.ast_zstd_len, raw = m->index.gaps.raw_len;
    uint32_t src = 0, code = 0, tid = 0;
    for (int i = 0; i < m->num_fns; ++i) {
        const KexFunction *f = &m->fns[i];
        if (!kex_named(f->name, sizeof(f->name)) || f->sig_str[sizeof(f->sig_str)-1] ||
            !kex_slice_valid(&f->source, packed) || !f->source.raw_len ||
            f->src_off < src || f->src_off > m->index.raw_size ||
            f->source.raw_len > m->index.raw_size - f->src_off ||
            f->code_off < code || f->code_off % 16 || f->code_off >= m->code_bytes ||
            !f->code_size || f->code_size > m->code_bytes - f->code_off ||
            f->first_tid != tid || tid + f->num_tids > m->header.trace_count) return 0;
        for (int j = 0; j < i; ++j) if (krnc_streq(f->name, m->fns[j].name)) return 0;
        src = f->src_off + f->source.raw_len;
        packed += f->source.ast_zstd_len;
        raw += f->source.raw_len;
        code = f->code_off + f->code_size;
        tid += f->num_tids;
    }
    if (raw != m->index.raw_size || packed != m->header.ast_size ||
        code != m->code_bytes || tid != m->header.trace_count) return 0;
    for (int i = 0; i < m->num_trace_nodes; ++i) {
        const KrnTraceNode *node = &m->trace_nodes[i];
        if (node->fn_idx >= m->num_fns || node->label[sizeof(node->label)-1] ||
            (node->parent_tid != 0xffff && node->parent_tid >= i)) return 0;
        if (node->depth > m->max_mod_depth) m->max_mod_depth = node->depth;
    }
    krnc_compute_merkle(m);
    return krnc_streq(m->merkle, m->index.merkle);
}

static int kex_load(KrnModule *m, KexReader file, uint32_t kind, const HostApi *host,
                    const KrncMemOps *mem, char *err, size_t cap) {
    char expected[KEX_MAX_PROV], actual[KEX_MAX_PROV];
    krnc_memset(m, 0, sizeof(*m));
    KexHeader *h = &m->header;
    size_t pos = 0;
#define FAIL(reason) do { krnc_strcpy_cap(err, reason, cap); goto fail; } while (0)
#define GET(data, n) do { \
        if (!kex_read(file, pos, (n), (data))) FAIL("KEX read failed"); \
        pos += (n); \
    } while (0)
    GET(h, sizeof(*h));
    if (h->magic != KEX_FORMAT || h->arch != KEX_X64 || h->abi != KRN_ABI_VERSION ||
        !host || host->abi_version != KRN_ABI_VERSION || h->kind != kind || kind > KRN_KIND_KERNEL ||
        !kex_named(h->module, sizeof(h->module)) || h->title[sizeof(h->title)-1] ||
        h->code_size < 10 || h->code_size > KRNC_CODE_CAP || h->rodata_size > KRNC_RODATA_CAP ||
        h->reloc_count > KEX_MAX_RELOCS || h->trace_count > KRNC_MAX_TRACE_NODES ||
        !h->function_count || h->function_count > KRNC_MAX_FNS ||
        h->ast_size > KRNC_SRC_CAP + KZ_OVERHEAD * (KRNC_MAX_FNS + 1) ||
        !h->prov_size || h->prov_size >= KEX_MAX_PROV ||
        kex_ast_start(h) + h->ast_size + h->prov_size != file.size) FAIL("Invalid KEX header");
    m->kind = h->kind;
    krnc_memcpy(m->mod_name, h->module, sizeof(h->module));
    m->code_bytes = h->code_size;
    m->rodata_bytes = h->rodata_size;
    m->exec_cap = h->code_size + h->rodata_size;
    m->num_fns = (int)h->function_count;
    m->num_trace_nodes = (int)h->trace_count;
    m->max_mod_depth = 1;
    m->exec_buf = mem->alloc_exec(m->exec_cap);
    if (h->reloc_count) m->relocs = mem->alloc_data(h->reloc_count * sizeof(KexReloc));
    if (!m->exec_buf || (h->reloc_count && !m->relocs)) FAIL("Out of RAM loading KEX");
    GET(m->exec_buf, m->exec_cap);
    GET(m->relocs, h->reloc_count * sizeof(KexReloc));
    GET(m->trace_nodes, h->trace_count * sizeof(KrnTraceNode));
    GET(&m->index, sizeof(m->index));
    GET(m->fns, h->function_count * sizeof(KexFunction));
    m->ast_offset = pos;
    pos += h->ast_size; /* Deliberately skip every source frame. */
    GET(actual, h->prov_size);
#undef GET
    if (!kex_index_valid(m)) FAIL("Invalid KEX index");
    if (kex_provenance(m, m->exec_buf + h->code_size, expected) != h->prov_size ||
        !kex_equal(actual, expected, h->prov_size)) FAIL("KEX integrity check failed");
    if (!kex_relocate(m, host) || !kex_bind(m)) FAIL("Invalid KEX relocation or entrypoint");
    if (m->relocs) { mem->free_data(m->relocs); m->relocs = NULL; }
    m->file = file;
    m->mem = mem;
    m->valid = 1;
    return 1;
fail:
#undef FAIL
    krnc_module_free(m, mem);
    return 0;
}

static int kex_hash_ok(const uint8_t *data, size_t n, const char *expected) {
    char digest[65];
    krnc_sha256_hex(data, n, digest);
    return krnc_streq(expected, digest);
}
static int kex_decode(const KexSlice *slice, const uint8_t *frame, uint8_t *dst) {
    return kz_decode(frame, slice->ast_zstd_len, dst, slice->raw_len) &&
           kex_hash_ok(dst, slice->raw_len, slice->sha256_hex);
}

/* One exact range read, one frame and its raw-content digest. */
static int krnc_unfold_fn(const KrnModule *m, const char *name, char *out, size_t cap) {
    if (!out || !cap) return 0;
    out[0] = 0;
    const KexFunction *fn = m && m->valid ? kex_lookup(m, name) : NULL;
    if (!fn || fn->source.raw_len >= cap) return 0;
    const KexSlice *s = &fn->source;
    uint8_t *frame = m->mem->alloc_data(s->ast_zstd_len);
    if (!frame) return 0;
    int ok = kex_read(m->file, m->ast_offset + s->ast_offset, s->ast_zstd_len, frame) &&
             kex_decode(s, frame, (uint8_t *)out);
    m->mem->free_data(frame);
    out[ok ? s->raw_len : 0] = 0;
    return ok;
}

/* Recompiling needs the full module, including its comments and externs. */
static int kex_restore(const KrnModule *m, char *dst, size_t cap) {
    if (!m || !m->valid || m->index.raw_size >= cap) return 0;
    const KexSlice *s = &m->index.gaps;
    uint8_t *ast = m->mem->alloc_data(m->header.ast_size);
    uint8_t *gaps = m->mem->alloc_data(s->raw_len + 1);
    int ok = 0;
    if (!ast || !gaps ||
        !kex_read(m->file, m->ast_offset, m->header.ast_size, ast) ||
        !kex_hash_ok(ast, m->header.ast_size, m->index.ast_sha256) ||
        !kex_decode(s, ast, gaps)) goto done;
    uint32_t src = 0, pos = 0;
    for (int i = 0; i < m->num_fns; ++i) {
        const KexFunction *f = &m->fns[i];
        uint32_t n = f->src_off - pos;
        krnc_memcpy(dst + pos, gaps + src, n);
        src += n;
        if (!kex_decode(&f->source, ast + f->source.ast_offset, (uint8_t *)dst + f->src_off)) goto done;
        pos = f->src_off + f->source.raw_len;
    }
    krnc_memcpy(dst + pos, gaps + src, m->index.raw_size - pos);
    dst[m->index.raw_size] = 0;
    ok = kex_hash_ok((uint8_t *)dst, m->index.raw_size, m->index.raw_sha256);
done:
    if (ast) m->mem->free_data(ast);
    if (gaps) m->mem->free_data(gaps);
    if (!ok) dst[0] = 0;
    return ok;
}

static int krnc_splice_fn(const KrnModule *m, const char *name, const char *replacement,
                          char *dst, size_t cap, size_t *out_len) {
    if (!m || !m->valid) return 0;
    char *src = m->mem->alloc_data(m->index.raw_size + 1);
    if (!src) return 0;
    int ok = 0;
    if (!kex_restore(m, src, m->index.raw_size + 1)) goto done;
    const KexFunction *f = kex_lookup(m, name);
    size_t begin = f ? f->src_off : m->index.raw_size;
    if (!f) {
        while (begin && src[begin - 1] != ')') --begin;
        if (!begin) goto done;
        --begin;
    }
    size_t end = begin + (f ? f->source.raw_len : 0);
    size_t tail = m->index.raw_size - end, n = krnc_strlen(replacement);
    if (begin + n + tail + (f ? 0 : 2) >= cap) goto done;
    krnc_memcpy(dst, src, begin);
    if (!f) dst[begin++] = '\n';
    krnc_memcpy(dst + begin, replacement, n);
    begin += n;
    if (!f) dst[begin++] = '\n';
    krnc_memcpy(dst + begin, src + end, tail + 1);
    *out_len = begin + tail;
    ok = 1;
done:
    m->mem->free_data(src);
    return ok;
}
#endif
