#include <stdint.h>
#include <stdio.h>

static int64_t in_set(double cr, double ci, int64_t max_iter) {
    double zr = 0.0, zi = 0.0;
    for (int64_t k = 0; k < max_iter; k++) {
        double zr2 = zr * zr;
        double zi2 = zi * zi;
        if (zr2 + zi2 > 4.0) return 0;
        zi = 2.0 * zr * zi + ci;
        zr = zr2 - zi2 + cr;
    }
    return 1;
}

static int64_t count_pixels(int64_t size, int64_t max_iter) {
    double inv = 1.0 / (double)size;
    int64_t total = 0;
    for (int64_t y = 0; y < size; y++) {
        double ci = ((double)y * inv) * 3.0 - 1.5;
        for (int64_t x = 0; x < size; x++) {
            double cr = ((double)x * inv) * 3.0 - 2.0;
            total += in_set(cr, ci, max_iter);
        }
    }
    return total;
}

int main(void) {
    printf("%lld\n", (long long)count_pixels(800, 200));
    return 0;
}
