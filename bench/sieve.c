#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static void mark_composites(uint8_t *flags, int64_t n) {
    for (int64_t p = 2; p * p <= n; p++) {
        if (flags[p] == 0) {
            for (int64_t m = p * p; m <= n; m += p) {
                flags[m] = 1;
            }
        }
    }
}

static int64_t count_primes(int64_t n) {
    uint8_t *flags = (uint8_t *)calloc((size_t)(n + 1), 1);
    mark_composites(flags, n);
    int64_t cnt = 0;
    for (int64_t i = 2; i <= n; i++) {
        if (flags[i] == 0) cnt++;
    }
    free(flags);
    return cnt;
}

int main(void) {
    printf("%lld\n", (long long)count_primes(5000000));
    return 0;
}
