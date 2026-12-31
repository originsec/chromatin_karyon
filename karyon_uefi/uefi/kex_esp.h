#ifndef KEX_ESP_H
#define KEX_ESP_H

/* FAT binding for the UEFI KEX reader. Only the requested byte range of an
 * already loaded module is read when the user unfolds a function. */
static int esp_valid_stem(const char *stem) {
    if (!stem || !*stem) return 0;
    for (unsigned i = 0; stem[i]; ++i) {
        char c = stem[i];
        if (i >= 8 || !((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                        (c >= '0' && c <= '9') || c == '_')) return 0;
    }
    return 1;
}

static EFI_FILE_PROTOCOL *esp_directory(void) {
    EFI_LOADED_IMAGE_PROTOCOL *self = NULL;
    EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *fs = NULL;
    EFI_FILE_PROTOCOL *root = NULL, *dir = NULL;
    static CHAR16 path[] = u"\\EFI\\KARYON";
    if (EFI_ERROR(g_bs->HandleProtocol(g_image_handle, &gEfiLoadedImageProtocolGuid, (void **)&self)) ||
        EFI_ERROR(g_bs->HandleProtocol(self->DeviceHandle, &gEfiSimpleFileSystemProtocolGuid, (void **)&fs)) ||
        EFI_ERROR(fs->OpenVolume(fs, &root))) return NULL;
    EFI_STATUS status = root->Open(root, &dir, path, EFI_FILE_MODE_READ, 0);
    root->Close(root);
    return EFI_ERROR(status) ? NULL : dir;
}

static void esp_basename(CHAR16 *dest, const char *stem, const char *ext) {
    while (*stem) {
        char c = *stem++;
        *dest++ = (CHAR16)(c >= 'a' && c <= 'z' ? c - 32 : c);
    }
    *dest++ = '.';
    while (*ext) *dest++ = (CHAR16)*ext++;
    *dest = 0;
}
static EFI_FILE_PROTOCOL *esp_open(EFI_FILE_PROTOCOL *dir, const char *stem, const char *ext,
                                   uint64_t mode) {
    if (!dir || !esp_valid_stem(stem)) return NULL;
    CHAR16 name[13];
    esp_basename(name, stem, ext);
    EFI_FILE_PROTOCOL *fh = NULL;
    if (EFI_ERROR(dir->Open(dir, &fh, name, mode, 0))) return NULL;
    return fh;
}
static size_t esp_size(EFI_FILE_PROTOCOL *fh) {
    uint64_t buf[64], size = sizeof(buf);
    if (EFI_ERROR(fh->GetInfo(fh, &gEfiFileInfoGuid, &size, buf))) return 0;
    return (size_t)((EFI_FILE_INFO *)buf)->FileSize;
}

static int esp_read_handle(const void *ctx, size_t offset, size_t size, void *out) {
    EFI_FILE_PROTOCOL *fh = (EFI_FILE_PROTOCOL *)ctx;
    uint64_t n = size;
    return !EFI_ERROR(fh->SetPosition(fh, offset)) &&
           !EFI_ERROR(fh->Read(fh, &n, out)) && n == size;
}

static int esp_source_read(const void *ctx, size_t offset, size_t size, void *out) {
    const char *stem = ctx;
    EFI_FILE_PROTOCOL *dir = esp_directory();
    if (!dir) return 0;
    EFI_FILE_PROTOCOL *fh = esp_open(dir, stem, "KEX", EFI_FILE_MODE_READ);
    dir->Close(dir);
    if (!fh) return 0;
    char range[64] = ".KEX ";
    krnc_strapp_i64(range, sizeof(range), (int64_t)offset);
    krnc_strapp(range, sizeof(range), "+");
    krnc_strapp_i64(range, sizeof(range), (int64_t)size);
    uart_puts(COM1_PORT, "[KEX] source ");
    uart_puts(COM1_PORT, stem);
    uart_puts(COM1_PORT, range);
    uart_puts(COM1_PORT, "\n");
    int ok = esp_read_handle(fh, offset, size, out);
    fh->Close(fh);
    return ok;
}

#define ESP_RW (EFI_FILE_MODE_READ | EFI_FILE_MODE_WRITE)

static int esp_delete_if_present(EFI_FILE_PROTOCOL *dir, const char *stem, const char *ext) {
    EFI_FILE_PROTOCOL *fh = esp_open(dir, stem, ext, ESP_RW);
    return !fh || fh->Delete(fh) == EFI_SUCCESS;
}

static int esp_rename(EFI_FILE_PROTOCOL *dir, const char *stem, const char *from, const char *to) {
    EFI_FILE_PROTOCOL *fh = esp_open(dir, stem, from, ESP_RW);
    if (!fh) return 0;
    uint64_t buf[64], size = sizeof(buf);
    int ok = 0;
    if (!EFI_ERROR(fh->GetInfo(fh, &gEfiFileInfoGuid, &size, buf))) {
        EFI_FILE_INFO *info = (EFI_FILE_INFO *)buf;
        /* All three extensions have equal width. */
        esp_basename(info->FileName, stem, to);
        ok = !EFI_ERROR(fh->SetInfo(fh, &gEfiFileInfoGuid, size, info));
    }
    fh->Close(fh);
    return ok;
}

/* If QEMU was stopped between the two renames, recover the previous file. */
static EFI_FILE_PROTOCOL *esp_open_executable(const char *stem) {
    EFI_FILE_PROTOCOL *dir = esp_directory();
    if (!dir) return NULL;
    EFI_FILE_PROTOCOL *fh = esp_open(dir, stem, "KEX", EFI_FILE_MODE_READ);
    if (!fh && esp_rename(dir, stem, "OLD", "KEX"))
        fh = esp_open(dir, stem, "KEX", EFI_FILE_MODE_READ);
    dir->Close(dir);
    return fh;
}

/* Write, flush, and compare before replacing the existing executable. This
 * happens only after probation. On a failed save the old module is retained. */
static int esp_commit_image(KrnModule *m) {
    const char *stem = m->stem;
    EFI_FILE_PROTOCOL *dir = esp_directory();
    if (!dir) return 0;
    int ok = 0;
    if (!esp_delete_if_present(dir, stem, "NEW")) goto done;
    EFI_FILE_PROTOCOL *next = esp_open(dir, stem, "NEW", ESP_RW | EFI_FILE_MODE_CREATE);
    if (!next) goto done;
    uint64_t written = m->file.size;
    if (EFI_ERROR(next->Write(next, &written, m->pending)) || written != m->file.size ||
        EFI_ERROR(next->Flush(next)) || esp_size(next) != m->file.size) goto failed;
    uint8_t check[4096];
    for (size_t i = 0; i < written; i += sizeof(check)) {
        size_t n = written - i;
        if (n > sizeof(check)) n = sizeof(check);
        if (!esp_read_handle(next, i, n, check) || !kex_equal(check, m->pending + i, n)) goto failed;
    }
    next->Close(next);
    next = NULL;
    EFI_FILE_PROTOCOL *old = esp_open(dir, stem, "KEX", EFI_FILE_MODE_READ);
    int replacing = old != NULL;
    if (replacing) {
        old->Close(old);
        if (!esp_delete_if_present(dir, stem, "OLD") || !esp_rename(dir, stem, "KEX", "OLD"))
            goto failed;
    }
    if (!esp_rename(dir, stem, "NEW", "KEX")) {
        if (replacing) esp_rename(dir, stem, "OLD", "KEX");
        goto failed;
    }
    if (replacing) esp_delete_if_present(dir, stem, "OLD");
    m->file.context = m->stem;
    m->file.read = esp_source_read;
    m->mem->free_data(m->pending);
    m->pending = NULL;
    ok = 1;
    goto done;
failed:
    if (next) next->Close(next);
    esp_delete_if_present(dir, stem, "NEW");
done:
    dir->Close(dir);
    return ok;
}
#undef ESP_RW
#endif
