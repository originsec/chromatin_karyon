fn clamp(x: i64, lo: i64, hi: i64) -> i64 {
    if x < lo {
        lo
    } else if x > hi {
        hi
    } else {
        x
    }
}

fn score_item(x: i64) -> i64 {
    x * 2
}

fn sum_window(n: i64) -> i64 {
    let mut total: i64 = 0;
    for i in 1..=n {
        total += score_item(clamp(i, 0, n));
    }
    total
}

fn main() {
    println!("{}", sum_window(10));
}
