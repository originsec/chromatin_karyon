def mark_composites(flags: bytearray, n: int) -> None:
    p = 2
    while p * p <= n:
        if flags[p] == 0:
            for m in range(p * p, n + 1, p):
                flags[m] = 1
        p += 1


def count_primes(n: int) -> int:
    flags = bytearray(n + 1)
    mark_composites(flags, n)
    cnt = 0
    for i in range(2, n + 1):
        if flags[i] == 0:
            cnt += 1
    return cnt


if __name__ == "__main__":
    print(count_primes(5_000_000))
