/**
 * Generator QR Code Model 2 (Versi 1-3, ECC M, Byte mode) tanpa dependensi eksternal.
 * Menghasilkan matriks boolean atau elemen SVG yang tajam untuk dicetak.
 */
(function (global) {
  const VERSIONS = [
    { v: 1, size: 21, dataBytes: 16, eccBytes: 10, align: [] },
    { v: 2, size: 25, dataBytes: 28, eccBytes: 16, align: [6, 18] },
    { v: 3, size: 29, dataBytes: 44, eccBytes: 26, align: [6, 22] },
  ];

  const GF_EXP = new Uint8Array(512);
  const GF_LOG = new Uint8Array(256);
  for (let i = 0, x = 1; i < 255; i++) {
    GF_EXP[i] = x;
    GF_LOG[x] = i;
    x <<= 1;
    if (x & 0x100) x ^= 0x11d;
  }
  for (let i = 255; i < 512; i++) GF_EXP[i] = GF_EXP[i - 255];

  function gfMul(a, b) {
    return a === 0 || b === 0 ? 0 : GF_EXP[GF_LOG[a] + GF_LOG[b]];
  }

  function rsGenerator(degree) {
    let poly = [1];
    for (let i = 0; i < degree; i++) {
      const next = new Array(poly.length + 1).fill(0);
      const factor = GF_EXP[i];
      for (let j = 0; j < poly.length; j++) {
        next[j] ^= poly[j];
        next[j + 1] ^= gfMul(poly[j], factor);
      }
      poly = next;
    }
    return poly;
  }

  function rsEncode(data, eccCount) {
    const gen = rsGenerator(eccCount);
    const res = new Uint8Array(data.length + eccCount);
    res.set(data);
    for (let i = 0; i < data.length; i++) {
      const coef = res[i];
      if (coef !== 0) {
        for (let j = 0; j < gen.length; j++) {
          res[i + j] ^= gfMul(gen[j], coef);
        }
      }
    }
    return res.slice(data.length);
  }

  function encodeData(text) {
    const bytes = new TextEncoder().encode(text);
    const spec = VERSIONS.find((s) => bytes.length + 2 <= s.dataBytes);
    if (!spec) throw new Error("Teks QR terlalu panjang (maks 42 byte).");

    const bits = [];
    const pushBits = (val, len) => {
      for (let i = len - 1; i >= 0; i--) bits.push((val >> i) & 1);
    };

    pushBits(0b0100, 4); // Byte mode
    pushBits(bytes.length, 8);
    for (const b of bytes) pushBits(b, 8);

    const maxBits = spec.dataBytes * 8;
    pushBits(0, Math.min(4, maxBits - bits.length));
    while (bits.length % 8 !== 0) bits.push(0);

    const data = new Uint8Array(spec.dataBytes);
    for (let i = 0; i < bits.length / 8; i++) {
      let byte = 0;
      for (let b = 0; b < 8; b++) byte = (byte << 1) | bits[i * 8 + b];
      data[i] = byte;
    }
    const padBytes = [0xec, 0x11];
    for (let i = bits.length / 8, p = 0; i < spec.dataBytes; i++, p++) {
      data[i] = padBytes[p & 1];
    }

    const ecc = rsEncode(data, spec.eccBytes);
    const allBytes = new Uint8Array(data.length + ecc.length);
    allBytes.set(data);
    allBytes.set(ecc, data.length);
    return { spec, allBytes };
  }

  function createMatrix(size, align) {
    const grid = Array.from({ length: size }, () => new Int8Array(size).fill(-1));
    const fixed = Array.from({ length: size }, () => new Uint8Array(size));

    const setFixed = (r, c, v) => {
      if (r >= 0 && r < size && c >= 0 && c < size) {
        grid[r][c] = v ? 1 : 0;
        fixed[r][c] = 1;
      }
    };

    const drawFinder = (r0, c0) => {
      for (let dr = -1; dr <= 7; dr++) {
        for (let dc = -1; dc <= 7; dc++) {
          const inBox = dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6;
          const dark =
            inBox &&
            (dr === 0 || dr === 6 || dc === 0 || dc === 6 || (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4));
          setFixed(r0 + dr, c0 + dc, dark);
        }
      }
    };

    drawFinder(0, 0);
    drawFinder(0, size - 7);
    drawFinder(size - 7, 0);

    for (let i = 8; i < size - 8; i++) {
      setFixed(6, i, i % 2 === 0);
      setFixed(i, 6, i % 2 === 0);
    }
    setFixed(size - 8, 8, 1);

    if (align.length) {
      for (const r of align) {
        for (const c of align) {
          if (fixed[r][c]) continue;
          for (let dr = -2; dr <= 2; dr++) {
            for (let dc = -2; dc <= 2; dc++) {
              const dark = Math.max(Math.abs(dr), Math.abs(dc)) !== 1;
              setFixed(r + dr, c + dc, dark);
            }
          }
        }
      }
    }

    // Reserve format info cells (dark module di [size-8, 8] tidak ditimpa)
    for (let i = 0; i <= 8; i++) {
      if (!fixed[8][i]) setFixed(8, i, 0);
      if (!fixed[i][8]) setFixed(i, 8, 0);
      if (i < 8) setFixed(8, size - 1 - i, 0);
      if (i < 7) setFixed(size - 1 - i, 8, 0);
    }

    return { grid, fixed };
  }

  function placeData(grid, fixed, bytes) {
    const size = grid.length;
    let bitIdx = 0;
    const totalBits = bytes.length * 8;
    let up = true;

    for (let col = size - 1; col > 0; col -= 2) {
      if (col === 6) col--;
      for (let i = 0; i < size; i++) {
        const r = up ? size - 1 - i : i;
        for (let dc = 0; dc < 2; dc++) {
          const c = col - dc;
          if (!fixed[r][c]) {
            let bit = 0;
            if (bitIdx < totalBits) {
              bit = (bytes[bitIdx >> 3] >> (7 - (bitIdx & 7))) & 1;
              bitIdx++;
            }
            grid[r][c] = bit;
          }
        }
      }
      up = !up;
    }
  }

  const MASKS = [
    (r, c) => (r + c) % 2 === 0,
    (r) => r % 2 === 0,
    (_, c) => c % 3 === 0,
    (r, c) => (r + c) % 3 === 0,
    (r, c) => (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0,
    (r, c) => ((r * c) % 2) + ((r * c) % 3) === 0,
    (r, c) => (((r * c) % 2) + ((r * c) % 3)) % 2 === 0,
    (r, c) => (((r + c) % 2) + ((r * c) % 3)) % 2 === 0,
  ];

  function formatBits(maskId) {
    const data = maskId; // ECC M = 00 -> (0 << 3) | maskId
    let d = data << 10;
    for (let i = 4; i >= 0; i--) {
      if (d & (1 << (i + 10))) d ^= 0x537 << i;
    }
    return ((data << 10) | d) ^ 0x5412;
  }

  function applyMaskAndFormat(baseGrid, fixed, maskId) {
    const size = baseGrid.length;
    const g = baseGrid.map((row) => Int8Array.from(row));
    const fn = MASKS[maskId];
    for (let r = 0; r < size; r++) {
      for (let c = 0; c < size; c++) {
        if (!fixed[r][c] && fn(r, c)) g[r][c] ^= 1;
      }
    }
    const fmt = formatBits(maskId);
    for (let i = 0; i < 15; i++) {
      const bit = (fmt >> i) & 1;
      // Vertical copy (MSB at 0,8 .. LSB at 8,0)
      if (i < 6) g[i][8] = bit;
      else if (i < 8) g[i + 1][8] = bit;
      else g[size - 15 + i][8] = bit;
      // Horizontal copy
      if (i < 8) g[8][size - 1 - i] = bit;
      else if (i === 8) g[8][7] = bit;
      else g[8][14 - i] = bit;
    }
    return g;
  }

  function penalty(g) {
    const n = g.length;
    let score = 0;
    for (let r = 0; r < n; r++) {
      let runR = 1, runC = 1;
      for (let c = 1; c < n; c++) {
        if (g[r][c] === g[r][c - 1]) {
          runR++;
          if (runR === 5) score += 3;
          else if (runR > 5) score++;
        } else runR = 1;

        if (g[c][r] === g[c - 1][r]) {
          runC++;
          if (runC === 5) score += 3;
          else if (runC > 5) score++;
        } else runC = 1;
      }
    }
    for (let r = 0; r < n - 1; r++) {
      for (let c = 0; c < n - 1; c++) {
        const s = g[r][c] + g[r + 1][c] + g[r][c + 1] + g[r + 1][c + 1];
        if (s === 0 || s === 4) score += 3;
      }
    }
    return score;
  }

  function generateMatrix(text) {
    const { spec, allBytes } = encodeData(text);
    const { grid, fixed } = createMatrix(spec.size, spec.align);
    placeData(grid, fixed, allBytes);

    let best = null;
    let bestScore = Infinity;
    for (let m = 0; m < 8; m++) {
      const cand = applyMaskAndFormat(grid, fixed, m);
      const s = penalty(cand);
      if (s < bestScore) {
        bestScore = s;
        best = cand;
      }
    }
    return best;
  }

  function toSVG(text, sizePx = 140) {
    const mat = generateMatrix(text);
    const n = mat.length;
    const quiet = 2;
    const dim = n + quiet * 2;
    let path = "";
    for (let r = 0; r < n; r++) {
      for (let c = 0; c < n; c++) {
        if (mat[r][c]) path += `M${c + quiet},${r + quiet}h1v1h-1z`;
      }
    }
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${dim} ${dim}" width="${sizePx}" height="${sizePx}" shape-rendering="crispEdges"><rect width="${dim}" height="${dim}" fill="#fff"/><path d="${path}" fill="#000"/></svg>`;
  }

  global.SimpleQR = { generateMatrix, toSVG };
})(window);
