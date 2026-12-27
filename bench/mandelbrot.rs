fn in_set(cr: f64, ci: f64, max_iter: i64) -> i64 {
    let mut zr = 0.0f64;
    let mut zi = 0.0f64;
    for _ in 0..max_iter {
        let zr2 = zr * zr;
        let zi2 = zi * zi;
        if zr2 + zi2 > 4.0 {
            return 0;
        }
        zi = 2.0 * zr * zi + ci;
        zr = zr2 - zi2 + cr;
    }
    1
}

fn count_pixels(size: i64, max_iter: i64) -> i64 {
    let inv = 1.0 / (size as f64);
    let mut total = 0i64;
    for y in 0..size {
        let ci = ((y as f64) * inv) * 3.0 - 1.5;
        for x in 0..size {
            let cr = ((x as f64) * inv) * 3.0 - 2.0;
            total += in_set(cr, ci, max_iter);
        }
    }
    total
}

fn main() {
    println!("{}", count_pixels(800, 200));
}
