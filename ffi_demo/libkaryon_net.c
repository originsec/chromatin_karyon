#include <arpa/inet.h>
#include <netinet/in.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

int64_t krn_tcp_listen(int64_t port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    int opt = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons((uint16_t)port);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(fd);
        return -2;
    }
    if (listen(fd, 16) < 0) {
        close(fd);
        return -3;
    }
    return (int64_t)fd;
}

int64_t krn_tcp_accept(int64_t listen_fd) {
    int cfd = accept((int)listen_fd, NULL, NULL);
    return (int64_t)cfd;
}

int64_t krn_tcp_read(int64_t fd, uint8_t *buf, int64_t cap) {
    ssize_t n = read((int)fd, buf, (size_t)cap);
    return (int64_t)n;
}

int64_t krn_tcp_write_cstr(int64_t fd, const char *s) {
    size_t len = strlen(s);
    ssize_t n = write((int)fd, s, len);
    return (int64_t)n;
}

int64_t krn_tcp_close(int64_t fd) {
    return (int64_t)close((int)fd);
}

int64_t krn_buf_starts_with(const uint8_t *buf, int64_t n, const char *prefix) {
    size_t plen = strlen(prefix);
    if (n < (int64_t)plen) return 0;
    return memcmp(buf, prefix, plen) == 0 ? 1 : 0;
}
