fn mark_composites(flags: &mut [u8], n: usize) {
    let mut p = 2usize;
    while p * p <= n {
        if flags[p] == 0 {
            let mut m = p * p;
            while m <= n {
                flags[m] = 1;
                m += p;
            }
        }
        p += 1;
    }
}

fn count_primes(n: usize) -> usize {
    let mut flags = vec![0u8; n + 1];
    mark_composites(&mut flags, n);
    let mut cnt = 0usize;
    for i in 2..=n {
        if flags[i] == 0 {
            cnt += 1;
        }
    }
    cnt
}

fn main() {
    println!("{}", count_primes(5_000_000));
}
