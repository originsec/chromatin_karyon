#ifndef KEX_FORMAT_H
#define KEX_FORMAT_H

/*
 * Little-endian Karyon executable for the x86-64 UEFI supervisor. No native
 * addresses or compiler structures are written to the filesystem.
 *
 * Header | .text | .rodata | .reloc | .trace | .idx | .ast | .prov
 *
 * All regions are contiguous. Counts and sizes in the header determine every
 * offset. .idx starts with KexIndex, followed by function_count KexFunctions.
 */
#include <stddef.h>
#include <stdint.h>
#include "cartridge_abi.h"

#define KEX_FORMAT 0x0158454bu  /* KEX, wire revision 1 */
#define KEX_INDEX  0x5844494bu  /* KIDX */
#define KEX_X64    0x8664u
#define KEX_MAX_RELOCS 16384u
#define KEX_MAX_PROV 1536u
#define KEX_HOST_SLOT(field) ((uint32_t)(offsetof(HostApi, field) / 8))

enum { KEX_HOST = 1, KEX_RODATA, KEX_STAT, KEX_RING, KEX_FUEL };

#pragma pack(push, 1)
typedef struct {
    uint32_t magic;
    uint16_t arch, abi;
    uint32_t kind, code_size, rodata_size, reloc_count, trace_count, function_count;
    uint32_t ast_size, prov_size;
    char module[48], title[32];
    uint16_t width, height;
} KexHeader;

typedef struct {
    uint32_t offset;        /* Offset of eight zero bytes in .text */
    uint16_t kind, target;  /* HostApi slot, string offset, trace index or zero */
} KexReloc;

typedef struct {
    uint32_t ast_offset, ast_zstd_len, raw_len;
    char sha256_hex[65];
} KexSlice;

typedef struct {
    uint32_t magic, raw_size;
    char merkle[65], raw_sha256[65], ast_sha256[65];
    KexSlice gaps;          /* All bytes outside function declarations, in order */
} KexIndex;

typedef struct {
    char name[48], sig_str[160];
    uint32_t code_off, code_size, src_off;
    uint16_t first_tid, num_tids;
    uint8_t max_depth, effs;
    uint8_t calls[16], host_calls[8];    /* Bitsets, LSB first */
    KexSlice source;
} KexFunction;
#pragma pack(pop)

_Static_assert(sizeof(KexHeader) == 124, "KEX header");
_Static_assert(sizeof(KexReloc) == 8, "KEX relocation");
_Static_assert(sizeof(KexIndex) == 280, "KEX index");
_Static_assert(sizeof(KexFunction) == 327, "KEX function");
_Static_assert(sizeof(HostApi) <= 64 * 8 && sizeof(void *) == 8, "KEX is a 64-bit target");

/* A bounded, random access view over the guest disk or a pending edit. */
typedef struct {
    const void *context;
    size_t size;
    int (*read)(const void *context, size_t offset, size_t size, void *dst);
} KexReader;

#endif
