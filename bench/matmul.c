#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static void fill_a(double *a, int64_t n) {
    for (int64_t i = 0; i < n; i++) {
        for (int64_t j = 0; j < n; j++) {
            a[i * n + j] = (double)((i * 7 + j * 13) % 97) / 97.0;
        }
    }
}

static void fill_b(double *b, int64_t n) {
    for (int64_t i = 0; i < n; i++) {
        for (int64_t j = 0; j < n; j++) {
            b[i * n + j] = (double)((i * 11 + j * 5) % 89) / 89.0;
        }
    }
}

static double mul_sum(const double *a, const double *b, double *c, int64_t n) {
    for (int64_t i = 0; i < n; i++) {
        int64_t row = i * n;
        for (int64_t k = 0; k < n; k++) {
            double aik = a[row + k];
            int64_t brow = k * n;
            for (int64_t j = 0; j < n; j++) {
                c[row + j] += aik * b[brow + j];
            }
        }
    }
    double acc = 0.0;
    for (int64_t t = 0; t < n * n; t++) acc += c[t];
    return acc;
}

static double run_matmul(int64_t n) {
    size_t nn = (size_t)(n * n);
    double *a = (double *)calloc(nn, sizeof(double));
    double *b = (double *)calloc(nn, sizeof(double));
    double *c = (double *)calloc(nn, sizeof(double));
    fill_a(a, n);
    fill_b(b, n);
    double s = mul_sum(a, b, c, n);
    free(a);
    free(b);
    free(c);
    return s;
}

int main(void) {
    printf("%.6f\n", run_matmul(240));
    return 0;
}
