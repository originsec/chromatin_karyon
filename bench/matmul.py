def fill_a(a: list[float], n: int) -> None:
    for i in range(n):
        row = i * n
        for j in range(n):
            a[row + j] = ((i * 7 + j * 13) % 97) / 97.0


def fill_b(b: list[float], n: int) -> None:
    for i in range(n):
        row = i * n
        for j in range(n):
            b[row + j] = ((i * 11 + j * 5) % 89) / 89.0


def mul_sum(a: list[float], b: list[float], c: list[float], n: int) -> float:
    for i in range(n):
        row = i * n
        for k in range(n):
            aik = a[row + k]
            brow = k * n
            for j in range(n):
                c[row + j] += aik * b[brow + j]
    return sum(c)


def run_matmul(n: int) -> float:
    a = [0.0] * (n * n)
    b = [0.0] * (n * n)
    c = [0.0] * (n * n)
    fill_a(a, n)
    fill_b(b, n)
    return mul_sum(a, b, c, n)


if __name__ == "__main__":
    print(f"{run_matmul(240):.6f}")
