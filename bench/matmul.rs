fn fill_a(a: &mut [f64], n: usize) {
    for i in 0..n {
        for j in 0..n {
            a[i * n + j] = ((i * 7 + j * 13) % 97) as f64 / 97.0;
        }
    }
}

fn fill_b(b: &mut [f64], n: usize) {
    for i in 0..n {
        for j in 0..n {
            b[i * n + j] = ((i * 11 + j * 5) % 89) as f64 / 89.0;
        }
    }
}

fn mul_sum(a: &[f64], b: &[f64], c: &mut [f64], n: usize) -> f64 {
    for i in 0..n {
        let row = i * n;
        for k in 0..n {
            let aik = a[row + k];
            let brow = k * n;
            for j in 0..n {
                c[row + j] += aik * b[brow + j];
            }
        }
    }
    let mut acc = 0.0f64;
    for t in 0..(n * n) {
        acc += c[t];
    }
    acc
}

fn run_matmul(n: usize) -> f64 {
    let mut a = vec![0.0f64; n * n];
    let mut b = vec![0.0f64; n * n];
    let mut c = vec![0.0f64; n * n];
    fill_a(&mut a, n);
    fill_b(&mut b, n);
    mul_sum(&a, &b, &mut c, n)
}

fn main() {
    println!("{:.6}", run_matmul(240));
}
