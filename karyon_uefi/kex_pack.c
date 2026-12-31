/* Offline packer for KaryonOS. Compile the same code as a live guest edit,
 * verify the loader's read ranges and recover the input byte for byte.
 * The packer never calls a Karyon entrypoint on the build host. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "uefi/kex.h"

static void free_exec(void *p, size_t n) { (void)n; free(p); }
static const KrncMemOps memory = {malloc, free_exec, malloc, free};

typedef struct {
    const uint8_t *image;
    size_t first, limit;
    size_t reads, offset, count;
} Audit;

static int audit_read(const void *ctx, size_t off, size_t count, void *dst) {
    Audit *a = (Audit *)ctx;
    if (off < a->limit && off + count > a->first) {
        a->reads++;
        a->offset = off;
        a->count = count;
    }
    return kex_mem_read(a->image, off, count, dst);
}

static int verify(uint8_t *image, size_t size, const char *src, size_t length, uint32_t kind) {
    const KexHeader *h = (const KexHeader *)image;
    size_t start = kex_ast_start(h);
    Audit a = {image, start, start + h->ast_size, 0, 0, 0};
    KexReader file = {&a, size, audit_read};
    HostApi host;
    memset(&host, 0x51, sizeof(host)); /* nonzero placeholders for relocation checks */
    host.abi_version = KRN_ABI_VERSION;
    char err[256];
    KrnModule *m = malloc(sizeof(*m));
    char *raw = malloc(length + 1);
    int ok = 0;
    if (!m || !raw) goto done;
    if (!kex_load(m, file, kind, &host, &memory, err, sizeof(err))) {
        fprintf(stderr, "KEX load failed: %s\n", err);
        goto done;
    }
    if (a.reads) goto unload;
    for (int i = 0; i < m->num_fns; ++i) {
        const KexFunction *fn = &m->fns[i];
        a.reads = 0;
        if (!krnc_unfold_fn(m, fn->name, raw, length + 1) ||
            a.reads != 1 || a.offset != start + fn->source.ast_offset ||
            a.count != fn->source.ast_zstd_len ||
            memcmp(raw, src + fn->src_off, fn->source.raw_len)) {
            fprintf(stderr, "KEX unfold failed: %s\n", fn->name);
            goto unload;
        }
    }
    ok = kex_restore(m, raw, length + 1) && !memcmp(raw, src, length);
unload:
    krnc_module_free(m, &memory);
done:
    free(raw);
    free(m);
    return ok;
}

int main(int argc, char **argv) {
    if (argc != 4) {
        fprintf(stderr, "usage: kex_pack {kernel|desktop|app} source.krn output.KEX\n");
        return 2;
    }
    uint32_t kind;
    if (!strcmp(argv[1], "kernel")) kind = KRN_KIND_KERNEL;
    else if (!strcmp(argv[1], "desktop")) kind = KRN_KIND_DESKTOP;
    else if (!strcmp(argv[1], "app")) kind = KRN_KIND_APP;
    else return 2;
    static char src[KRNC_SRC_CAP];
    FILE *input = fopen(argv[2], "rb");
    if (!input) { perror(argv[2]); return 1; }
    size_t len = fread(src, 1, sizeof(src), input);
    int bad = ferror(input) || len == sizeof(src) || !len || memchr(src, '\0', len);
    fclose(input);
    if (bad) { fprintf(stderr, "Bad or oversized source: %s\n", argv[2]); return 1; }

    size_t size = 0;
    char err[256] = {0};
    uint8_t *blob = kex_build(src, len, kind, "", 0, 0, &memory, &size, err, sizeof(err));
    if (!blob) { fprintf(stderr, "%s: %s\n", argv[2], err); return 1; }
    if (!verify(blob, size, src, len, kind)) {
        fprintf(stderr, "Verification failed for %s\n", argv[2]);
        free(blob);
        return 1;
    }
    KexHeader *h = (KexHeader *)blob;
    FILE *out = fopen(argv[3], "wb");
    if (!out) { perror(argv[3]); free(blob); return 1; }
    int complete = fwrite(blob, 1, size, out) == size;
    if (fclose(out)) complete = 0;
    if (complete) printf("%s: %u functions, %u B native code, %u B folded source\n",
                         h->module, h->function_count, h->code_size, h->ast_size);
    free(blob);
    return complete ? 0 : 1;
}
