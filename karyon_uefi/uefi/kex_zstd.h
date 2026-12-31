#ifndef KEX_ZSTD_H
#define KEX_ZSTD_H

/*
 * Small freestanding encoder/decoder for the RFC 8878 subset emitted by KEX.
 * Each slice is one single-segment frame with a content size and one block.
 * Use raw literals, predefined FSE tables and explicit distances only. Store
 * an incompressible slice in a raw block. Any standard Zstd decoder can read
 * the resulting frames. The guest intentionally rejects other encodings.
 */
#include <stddef.h>
#include <stdint.h>

#define KZ_LIMIT 131072u
#define KZ_OVERHEAD 12u
#define KZ_HASH_SIZE 8192u

typedef struct { uint32_t literals, length, distance; } KzSeq;
typedef struct {
    uint32_t heads[KZ_HASH_SIZE];
    uint32_t previous[KZ_LIMIT];
    KzSeq seq[KZ_LIMIT / 5];
} KzWorkspace;

static uint32_t kz_read(const uint8_t *src, unsigned bytes) {
    uint32_t value = 0;
    for (unsigned i = 0; i < bytes; ++i) value |= (uint32_t)src[i] << (8 * i);
    return value;
}
static void kz_write(uint8_t *dst, unsigned bytes, uint32_t value) {
    for (unsigned i = 0; i < bytes; ++i) dst[i] = (uint8_t)(value >> (8 * i));
}
static unsigned kz_log2(uint32_t n) {
    unsigned bits = 0;
    while ((n >>= 1) != 0) ++bits;
    return bits;
}

/* RFC 8878 sections 3.1.1.3.2.1 and 3.1.1.3.2.2. */
static const uint32_t kz_ll[] = {
    0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,18,20,22,24,28,32,40,48,
    64,128,256,512,1024,2048,4096,8192,16384,32768,65536,131072
};
static const uint32_t kz_ml[] = {
    3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,
    28,29,30,31,32,33,34,35,37,39,41,43,47,51,59,67,83,99,131,259,515,1027,
    2051,4099,8195,16387,32771,65539,131075
};

typedef struct { uint8_t symbol, base, bits; } KzState;
typedef struct { KzState ll[64], ml[64], of[32]; } KzTables;

static void kz_table(KzState *table, unsigned size, const int8_t *freq, unsigned symbols) {
    unsigned next[53], last = size, pos = 0;
    unsigned step = size / 2 + size / 8 + 3;
    for (unsigned s = 0; s < symbols; ++s) {
        if (freq[s] == -1) table[--last].symbol = (uint8_t)s;
        next[s] = freq[s] == -1 ? 1u : (unsigned)freq[s];
    }
    for (unsigned s = 0; s < symbols; ++s) {
        for (int i = 0; i < freq[s]; ++i) {
            table[pos].symbol = (uint8_t)s;
            do { pos = (pos + step) % size; } while (pos >= last);
        }
    }
    for (unsigned i = 0; i < size; ++i) {
        unsigned n = next[table[i].symbol]++;
        table[i].bits = (uint8_t)(kz_log2(size) - kz_log2(n));
        table[i].base = (uint8_t)((n << table[i].bits) - size);
    }
}
static void kz_init(KzTables *t) {
    static const int8_t ll[] = {
        4,3,2,2,2,2,2,2,2,2,2,2,2,1,1,1,2,2,2,2,2,2,2,2,2,3,2,1,1,1,1,1,-1,-1,-1,-1
    };
    static const int8_t ml[] = {
        1,4,3,2,2,2,2,2,2,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,
        1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,-1,-1,-1,-1,-1,-1,-1
    };
    static const int8_t of[] = {1,1,1,1,1,1,2,2,2,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,-1,-1,-1,-1,-1};
    kz_table(t->ll, 64, ll, sizeof(ll));
    kz_table(t->ml, 64, ml, sizeof(ml));
    kz_table(t->of, 32, of, sizeof(of));
}

typedef struct { uint8_t *out; size_t bits, cap; } KzWriter;
static int kz_push(KzWriter *w, unsigned value, unsigned count) {
    if (count > w->cap - w->bits) return 0;
    for (unsigned i = 0; i < count; ++i, ++w->bits) {
        if (!(w->bits % 8)) w->out[w->bits / 8] = 0;
        w->out[w->bits / 8] |= (uint8_t)(((value >> i) & 1) << (w->bits % 8));
    }
    return 1;
}

/* The inverse of decoding one predefined state, with an arbitrary final state. */
static int kz_prev(KzWriter *w, const KzState *table, unsigned size, unsigned sym,
                   int final, unsigned *state) {
    for (unsigned i = 0; i < size; ++i) {
        if (table[i].symbol != sym) continue;
        unsigned delta = *state - table[i].base;
        if (!final && delta >= (1u << table[i].bits)) continue;
        *state = i;
        return final || kz_push(w, delta, table[i].bits);
    }
    return 0;
}
static unsigned kz_code(const uint32_t *base, unsigned value) {
    unsigned n = 0;
    while (base[n + 1] <= value) ++n;
    return n;
}
static unsigned kz_extra(const uint32_t *base, unsigned n) {
    return kz_log2(base[n + 1] - base[n]);
}

static size_t kz_compressed(KzWorkspace *work, const uint8_t *src, uint32_t n, uint8_t *block) {
    if (n < 12) return 0;
    for (unsigned i = 0; i < KZ_HASH_SIZE; ++i) work->heads[i] = 0;
    uint32_t anchor = 0, literals = 0, count = 0;
    for (uint32_t p = 0; p + 5 <= n;) {
        uint32_t best = 0, distance = 0;
        uint32_t key = (kz_read(src + p, 4) * 2654435761u) >> 19;
        uint32_t cursor = work->heads[key];
        for (unsigned k = 0; k < 8 && cursor; ++k) {
            uint32_t q = cursor - 1, length = 0;
            while (p + length < n && src[p + length] == src[q + length]) ++length;
            if (length > best) { best = length; distance = p - q; }
            cursor = work->previous[q];
        }
        uint32_t end = p + 1;
        if (best >= 5) {
            work->seq[count++] = (KzSeq){p - anchor, best, distance};
            literals += p - anchor;
            end = anchor = p + best;
        }
        for (; p < end && p + 4 <= n; ++p) {
            key = (kz_read(src + p, 4) * 2654435761u) >> 19;
            work->previous[p] = work->heads[key];
            work->heads[key] = p + 1;
        }
    }
    if (!count) return 0;
    literals += n - anchor;
    if (literals + 7 >= n) return 0;
    kz_write(block, 3, (literals << 4) | 12); /* raw literals, 20-bit size */
    size_t pos = 3;
    uint32_t input = 0;
    for (uint32_t i = 0; i < count; ++i) {
        for (uint32_t j = 0; j < work->seq[i].literals; ++j) block[pos++] = src[input++];
        input += work->seq[i].length;
    }
    while (input < n) block[pos++] = src[input++];
    if (count >= 128) block[pos++] = (uint8_t)(128 + (count >> 8));
    block[pos++] = (uint8_t)count;
    block[pos++] = 0;  /* predefined LL, OF, ML */
    KzTables t;
    kz_init(&t);
    KzWriter w = {block + pos, 0, (n - pos) * 8};
    unsigned ls = 0, ms = 0, os = 0;
    for (unsigned i = count; i-- > 0;) {
        KzSeq s = work->seq[i];
        unsigned l = kz_code(kz_ll, s.literals), m = kz_code(kz_ml, s.length);
        unsigned o = kz_log2(s.distance + 3);
        int final = (i == count - 1);
        if (!kz_prev(&w, t.of, 32, o, final, &os) ||
            !kz_prev(&w, t.ml, 64, m, final, &ms) ||
            !kz_prev(&w, t.ll, 64, l, final, &ls) ||
            !kz_push(&w, s.literals - kz_ll[l], kz_extra(kz_ll, l)) ||
            !kz_push(&w, s.length - kz_ml[m], kz_extra(kz_ml, m)) ||
            !kz_push(&w, s.distance + 3, o)) return 0;
    }
    if (!kz_push(&w, ms, 6) || !kz_push(&w, os, 5) ||
        !kz_push(&w, ls, 6) || !kz_push(&w, 1, 1)) return 0;
    return pos + (w.bits + 7) / 8;
}

/* Caller provides n + KZ_OVERHEAD bytes. */
static size_t kz_encode(KzWorkspace *work, const uint8_t *src, uint32_t n, uint8_t *frame) {
    if (n >= KZ_LIMIT) return 0;
    kz_write(frame, 4, 0xfd2fb528);
    frame[4] = 0xa0;
    kz_write(frame + 5, 4, n);
    size_t size = kz_compressed(work, src, n, frame + KZ_OVERHEAD);
    if (size && size < n) {
        kz_write(frame + 9, 3, ((uint32_t)size << 3) | 5);
    } else {
        size = n;
        kz_write(frame + 9, 3, (n << 3) | 1);
        for (size_t i = 0; i < n; ++i) frame[KZ_OVERHEAD + i] = src[i];
    }
    return size + KZ_OVERHEAD;
}

typedef struct { const uint8_t *in; size_t bits; int error; } KzReader;
static unsigned kz_pop(KzReader *r, unsigned count) {
    if (count > r->bits) { r->error = 1; return 0; }
    unsigned value = 0;
    while (count--) {
        size_t pos = --r->bits;
        value = (value << 1) | ((r->in[pos / 8] >> (pos % 8)) & 1);
    }
    return value;
}

static int kz_decode(const uint8_t *frame, size_t size, uint8_t *out, uint32_t n) {
    if (n >= KZ_LIMIT || size < KZ_OVERHEAD || size > n + KZ_OVERHEAD ||
        kz_read(frame, 4) != 0xfd2fb528 || frame[4] != 0xa0 || kz_read(frame + 5, 4) != n) return 0;
    uint32_t header = kz_read(frame + 9, 3);
    const uint8_t *block = frame + KZ_OVERHEAD;
    size -= KZ_OVERHEAD;
    if ((header >> 3) != size) return 0;
    if ((header & 7) == 1 && size == n) {
        for (size_t i = 0; i < size; ++i) out[i] = block[i];
        return 1;
    }
    if ((header & 7) != 5 || size < 8 || (block[0] & 15) != 12 || !block[size - 1]) return 0;
    uint32_t literals = kz_read(block, 3) >> 4;
    if (literals > size - 8) return 0;
    size_t pos = 3 + literals;
    unsigned count = block[pos++];
    if (count >= 128) count = ((count - 128) << 8) | block[pos++];
    if (count == 0 || count > n / 5 || block[pos++] != 0) return 0;
    KzReader r = {block + pos, (size - pos - 1) * 8 + kz_log2(block[size - 1]), 0};
    KzTables t;
    kz_init(&t);
    unsigned ls = kz_pop(&r, 6), os = kz_pop(&r, 5), ms = kz_pop(&r, 6);
    unsigned lit = 0, dst = 0;
    while (count--) {
        KzState l = t.ll[ls], m = t.ml[ms], o = t.of[os];
        unsigned distance = (1u << o.symbol) + kz_pop(&r, o.symbol) - 3;
        unsigned match = kz_ml[m.symbol] + kz_pop(&r, kz_extra(kz_ml, m.symbol));
        unsigned run = kz_ll[l.symbol] + kz_pop(&r, kz_extra(kz_ll, l.symbol));
        if (r.error || run > literals - lit || run > n - dst ||
            distance == 0 || distance > dst + run || match < 5 || match > n - dst - run) return 0;
        while (run--) out[dst++] = block[3 + lit++];
        while (match--) { out[dst] = out[dst - distance]; ++dst; }
        if (count) {
            ls = l.base + kz_pop(&r, l.bits);
            ms = m.base + kz_pop(&r, m.bits);
            os = o.base + kz_pop(&r, o.bits);
        }
    }
    if (r.error || r.bits || literals - lit != n - dst) return 0;
    while (lit < literals) out[dst++] = block[3 + lit++];
    return 1;
}
#endif
