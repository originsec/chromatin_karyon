function inSet(cr, ci, maxIter) {
  let zr = 0.0, zi = 0.0;
  for (let k = 0; k < maxIter; k++) {
    const zr2 = zr * zr;
    const zi2 = zi * zi;
    if (zr2 + zi2 > 4.0) return 0;
    zi = 2.0 * zr * zi + ci;
    zr = zr2 - zi2 + cr;
  }
  return 1;
}

function countPixels(size, maxIter) {
  const inv = 1.0 / size;
  let total = 0;
  for (let y = 0; y < size; y++) {
    const ci = (y * inv) * 3.0 - 1.5;
    for (let x = 0; x < size; x++) {
      const cr = (x * inv) * 3.0 - 2.0;
      total += inSet(cr, ci, maxIter);
    }
  }
  return total;
}

console.log(countPixels(800, 200));
