function markComposites(flags, n) {
  for (let p = 2; p * p <= n; p++) {
    if (flags[p] === 0) {
      for (let m = p * p; m <= n; m += p) {
        flags[m] = 1;
      }
    }
  }
}

function countPrimes(n) {
  const flags = new Uint8Array(n + 1);
  markComposites(flags, n);
  let cnt = 0;
  for (let i = 2; i <= n; i++) {
    if (flags[i] === 0) cnt++;
  }
  return cnt;
}

console.log(countPrimes(5000000));
