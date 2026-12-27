def in_set(cr: float, ci: float, max_iter: int) -> int:
    zr = 0.0
    zi = 0.0
    for _ in range(max_iter):
        zr2 = zr * zr
        zi2 = zi * zi
        if zr2 + zi2 > 4.0:
            return 0
        zi = 2.0 * zr * zi + ci
        zr = zr2 - zi2 + cr
    return 1


def count_pixels(size: int, max_iter: int) -> int:
    inv = 1.0 / size
    total = 0
    for y in range(size):
        ci = (y * inv) * 3.0 - 1.5
        for x in range(size):
            cr = (x * inv) * 3.0 - 2.0
            total += in_set(cr, ci, max_iter)
    return total


if __name__ == "__main__":
    print(count_pixels(800, 200))
