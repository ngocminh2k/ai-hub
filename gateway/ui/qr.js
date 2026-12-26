// QR codes for the login link: byte mode, error correction L, versions 1 to 10 (271 bytes). ISO/IEC 18004.
const PER_BLOCK = [0, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18]; // error correction codewords of one block, by version
const BLOCKS = [0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4];
const MASKS = [
  (x, y) => (x + y) % 2, (x, y) => y % 2, (x) => x % 3, (x, y) => (x + y) % 3,
  (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2, (x, y) => ((x * y) % 2) + ((x * y) % 3),
  (x, y) => (((x * y) % 2) + ((x * y) % 3)) % 2, (x, y) => (((x + y) % 2) + ((x * y) % 3)) % 2,
];

const EXP = [1];
for (let i = 1; i < 255; i++) EXP[i] = (EXP[i - 1] << 1) ^ (EXP[i - 1] & 128 ? 0x11d : 0);
const LOG = Object.fromEntries(EXP.map((v, i) => [v, i]));
const times = (a, b) => (a && b ? EXP[(LOG[a] + LOG[b]) % 255] : 0);

function capacity(v) { // codewords in the symbol, data and error correction
  const n = Math.floor(v / 7) + 2;
  return Math.floor(((16 * v + 128) * v + 64 - (v > 1 ? (25 * n - 10) * n - 55 : 0) - (v > 6 ? 36 : 0)) / 8);
}

function remainder(data, degree) {
  let gen = [1];
  for (let i = 0; i < degree; i++) gen = [...gen, 0].map((c, j) => c ^ (j ? times(gen[j - 1], EXP[i]) : 0));
  const rest = Array(degree).fill(0);
  for (const byte of data) {
    const lead = byte ^ rest.shift();
    rest.push(0);
    for (let j = 0; j < degree; j++) rest[j] ^= times(gen[j + 1], lead);
  }
  return rest;
}

function codewords(bytes, v) {
  const room = capacity(v) - PER_BLOCK[v] * BLOCKS[v];
  const bits = [];
  const put = (value, n) => { while (n--) bits.push((value >> n) & 1); };
  put(4, 4);
  put(bytes.length, v < 10 ? 8 : 16);
  for (const b of bytes) put(b, 8);
  put(0, Math.min(4, room * 8 - bits.length));
  while (bits.length % 8) bits.push(0);
  const data = [];
  for (let i = 0; i < bits.length; i += 8) data.push(parseInt(bits.slice(i, i + 8).join(""), 2));
  for (let pad = 0xec; data.length < room; pad ^= 0xec ^ 0x11) data.push(pad);

  const short = Math.floor(room / BLOCKS[v]);
  const shorts = BLOCKS[v] - (room % BLOCKS[v]);
  const parts = [];
  for (let b = 0, at = 0; b < BLOCKS[v]; b++) parts.push(data.slice(at, at += short + (b >= shorts)));
  const checks = parts.map((p) => remainder(p, PER_BLOCK[v]));
  const woven = (rows) => rows.at(-1).flatMap((_, i) => rows.map((r) => r[i])).filter((c) => c !== undefined);
  return [...woven(parts), ...woven(checks)];
}

function penalty(m) {
  const size = m.length;
  let score = 0;
  for (const rows of [m, m[0].map((_, x) => m.map((r) => r[x]))]) {
    for (const row of rows) {
      const line = row.map(Number).join("");
      for (const run of line.match(/0{5,}|1{5,}/g) || []) score += run.length - 2;
      for (let i = 0; i + 11 <= size; i++) if (/^(10111010000|00001011101)/.test(line.slice(i))) score += 40;
    }
  }
  for (let y = 1; y < size; y++)
    for (let x = 1; x < size; x++)
      if (m[y][x] === m[y - 1][x] && m[y][x] === m[y][x - 1] && m[y][x] === m[y - 1][x - 1]) score += 3;
  const dark = m.flat().filter(Boolean).length / size ** 2;
  return score + Math.floor(Math.abs(dark - 0.5) * 20) * 10;
}

/** The modules of the code as rows of booleans, true is dark. `mask` is for tests; by default the best one is taken. */
export function qr(text, mask) {
  const bytes = new TextEncoder().encode(text);
  const v = BLOCKS.findIndex((n, i) => i && bytes.length + (i < 10 ? 2 : 3) <= capacity(i) - n * PER_BLOCK[i]);
  if (v < 0) throw new RangeError("too long for a QR code");
  const size = 17 + 4 * v;
  const m = Array.from({ length: size }, () => Array(size).fill(false));
  const fixed = m.map((row) => [...row]);
  const set = (x, y, dark) => { if (m[y]?.[x] !== undefined) { m[y][x] = Boolean(dark); fixed[y][x] = true; } };
  const square = (cx, cy, r, light) => {
    for (let y = -r; y <= r; y++)
      for (let x = -r; x <= r; x++) set(cx + x, cy + y, !light.includes(Math.max(Math.abs(x), Math.abs(y))));
  };
  for (let i = 0; i < size; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0); }
  for (const [x, y] of [[3, 3], [size - 4, 3], [3, size - 4]]) square(x, y, 4, [2, 4]);
  const spots = v === 1 ? [] : v < 7 ? [6, size - 7] : [6, (size - 1) / 2, size - 7];
  spots.forEach((x, i) => spots.forEach((y, j) => {
    const last = spots.length - 1;
    if (!((i === 0 && j === 0) || (i === 0 && j === last) || (i === last && j === 0))) square(x, y, 2, [1]);
  }));

  const format = (k) => {
    const data = (1 << 3) | k; // 01: level L
    let rest = data;
    for (let i = 0; i < 10; i++) rest = (rest << 1) ^ ((rest >> 9) * 0x537);
    const bits = ((data << 10) | rest) ^ 0x5412;
    for (let i = 0; i < 15; i++) {
      const bit = (bits >> i) & 1;
      if (i < 8) { set(8, i < 6 ? i : i + 1, bit); set(size - 1 - i, 8, bit); }
      else { set(i === 8 ? 7 : 14 - i, 8, bit); set(8, size - 15 + i, bit); }
    }
    set(8, size - 8, true);
  };
  format(0); // keeps the place
  if (v >= 7) {
    let rest = v;
    for (let i = 0; i < 12; i++) rest = (rest << 1) ^ ((rest >> 11) * 0x1f25);
    const bits = (v << 12) | rest;
    for (let i = 0; i < 18; i++) {
      const [a, b] = [size - 11 + (i % 3), Math.floor(i / 3)];
      set(a, b, (bits >> i) & 1);
      set(b, a, (bits >> i) & 1);
    }
  }

  const words = codewords(bytes, v);
  let at = 0;
  for (let right = size - 1; right > 0; right -= right === 8 ? 3 : 2) // skips the timing column
    for (let step = 0; step < size; step++)
      for (const x of [right, right - 1]) {
        const y = (right + 1) & 2 ? step : size - 1 - step;
        if (!fixed[y][x]) { m[y][x] = Boolean((words[at >> 3] >> (7 - (at & 7))) & 1); at++; }
      }

  const flip = (k) => m.forEach((row, y) => row.forEach((_, x) => { if (!fixed[y][x] && !MASKS[k](x, y)) row[x] = !row[x]; }));
  const score = (k) => { flip(k); format(k); const s = penalty(m); flip(k); return s; };
  const best = mask ?? MASKS.map((_, k) => [score(k), k]).sort((a, b) => a[0] - b[0] || a[1] - b[1])[0][1];
  flip(best);
  format(best);
  return m;
}
