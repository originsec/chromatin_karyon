function fillA(a, n) {
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < n; j++) {
      a[i * n + j] = ((i * 7 + j * 13) % 97) / 97.0;
    }
  }
}

function fillB(b, n) {
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < n; j++) {
      b[i * n + j] = ((i * 11 + j * 5) % 89) / 89.0;
    }
  }
}

function mulSum(a, b, c, n) {
  for (let i = 0; i < n; i++) {
    const row = i * n;
    for (let k = 0; k < n; k++) {
      const aik = a[row + k];
      const brow = k * n;
      for (let j = 0; j < n; j++) {
        c[row + j] += aik * b[brow + j];
      }
    }
  }
  let acc = 0.0;
  for (let t = 0; t < n * n; t++) acc += c[t];
  return acc;
}

function runMatmul(n) {
  const a = new Float64Array(n * n);
  const b = new Float64Array(n * n);
  const c = new Float64Array(n * n);
  fillA(a, n);
  fillB(b, n);
  return mulSum(a, b, c, n);
}

console.log(runMatmul(240).toFixed(6));
