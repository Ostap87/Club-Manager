// Reads a QR code from a picture, for browsers without a reader of their own (Safari on an
// iPhone, Firefox, Chrome on Windows). attendance-scan.js uses it when there is no
// BarcodeDetector. Our own code, nothing is loaded from another site.
//
//   ScmQr.read(imageData) -> the text of the code, or null
//
// Codes of versions 1 to 10 (up to 57 x 57 modules; the athletes' code is a version 2),
// any rotation, a moderate tilt, numbers, letters and UTF-8 text. The steps are those of
// ISO/IEC 18004: black and white, the three finder patterns, the alignment pattern, the
// grid, the format, the mask, Reed-Solomon, the text.
(function () {
  "use strict";

  var MAX_VERSION = 10;

  // ---- black and white ---------------------------------------------------------------------

  function grey(image) {
    var src = image.data, out = new Uint8Array(image.width * image.height);
    for (var i = 0, j = 0; i < out.length; i++, j += 4) {
      out[i] = (src[j] * 77 + src[j + 1] * 150 + src[j + 2] * 29) >> 8;
    }
    return out;
  }

  // One threshold for the picture (Otsu): best for a clean screen or a printed card.
  function byWhole(lum, w, h) {
    var hist = new Uint32Array(256), i, sum = 0, n = w * h;
    for (i = 0; i < n; i++) hist[lum[i]]++;
    for (i = 0; i < 256; i++) sum += i * hist[i];
    var below = 0, sumBelow = 0, best = -1, level = 127;
    for (i = 0; i < 256; i++) {
      below += hist[i];
      if (!below || below === n) continue;
      sumBelow += i * hist[i];
      var d = sumBelow / below - (sum - sumBelow) / (n - below);
      var between = below * (n - below) * d * d;
      if (between > best) { best = between; level = i; }
    }
    var out = new Uint8Array(n);
    for (i = 0; i < n; i++) out[i] = lum[i] <= level ? 1 : 0;
    return out;
  }

  // A threshold for every place (darker than its surroundings): shadows and glare.
  function byPlace(lum, w, h, part) {
    var r = Math.max(8, Math.round(Math.max(w, h) / part)), W = w + 1;
    var sums = new Float64Array(W * (h + 1)), x, y;
    for (y = 0; y < h; y++) {
      var row = 0;
      for (x = 0; x < w; x++) {
        row += lum[y * w + x];
        sums[(y + 1) * W + x + 1] = sums[y * W + x + 1] + row;
      }
    }
    var out = new Uint8Array(w * h);
    for (y = 0; y < h; y++) {
      var y0 = Math.max(0, y - r), y1 = Math.min(h, y + r + 1);
      for (x = 0; x < w; x++) {
        var x0 = Math.max(0, x - r), x1 = Math.min(w, x + r + 1);
        var s = sums[y1 * W + x1] - sums[y0 * W + x1] - sums[y1 * W + x0] + sums[y0 * W + x0];
        out[y * w + x] = lum[y * w + x] * (x1 - x0) * (y1 - y0) < s * 0.9 ? 1 : 0;
      }
    }
    return out;
  }

  // ---- the finder patterns -------------------------------------------------------------------

  // Five runs, black first, as 1:1:3:1:1? Then the size of a module, else 0.
  function finder(runs) {
    var total = runs[0] + runs[1] + runs[2] + runs[3] + runs[4];
    if (total < 7) return 0;
    var m = total / 7, off = m * 0.65;
    return Math.abs(runs[0] - m) < off && Math.abs(runs[1] - m) < off && Math.abs(runs[2] - 3 * m) < 3 * off &&
      Math.abs(runs[3] - m) < off && Math.abs(runs[4] - m) < off ? m : 0;
  }

  // The runs through (x, y), a black point, along one axis: the module and the middle. No
  // run may be longer than ``max``: a stripe across the picture is given up at once.
  function through(bits, w, h, x, y, dx, dy, max) {
    var runs = [0, 0, 0, 0, 0], cx = x, cy = y;
    // Counts the points of one colour from (cx, cy) on; false: too many of them.
    function run(k, want, sx, sy) {
      while (cx >= 0 && cy >= 0 && cx < w && cy < h && bits[cy * w + cx] === want) {
        if (++runs[k] > max) return false;
        cx += sx; cy += sy;
      }
      return true;
    }
    if (!run(2, 1, -dx, -dy)) return null;
    var back = runs[2];
    if (!run(1, 0, -dx, -dy) || !run(0, 1, -dx, -dy)) return null;
    cx = x + dx; cy = y + dy;
    if (!run(2, 1, dx, dy) || !run(3, 0, dx, dy) || !run(4, 1, dx, dy)) return null;
    var m = finder(runs);
    return m ? { size: m, shift: runs[2] / 2 - back + 0.5 } : null;
  }

  function finders(bits, w, h) {
    var found = [];
    // ``wide``: the whole pattern along the row; upright no single run of it is longer.
    function seen(x, y, wide) {
      var v = through(bits, w, h, x, y, 0, 1, wide);
      if (!v) return;
      var fy = y + v.shift, hz = through(bits, w, h, x, Math.round(fy), 1, 0, wide);
      if (!hz) return;
      var fx = x + hz.shift, size = (v.size + hz.size) / 2;
      for (var i = 0; i < found.length; i++) {
        var f = found[i];
        if (Math.abs(f.x - fx) < size * 2 && Math.abs(f.y - fy) < size * 2) {
          f.x = (f.x * f.n + fx) / (f.n + 1);
          f.y = (f.y * f.n + fy) / (f.n + 1);
          f.size = (f.size * f.n + size) / (f.n + 1);
          f.n++;
          return;
        }
      }
      found.push({ x: fx, y: fy, size: size, n: 1 });
    }
    var step = h > 400 ? 2 : 1;
    for (var y = 0; y < h; y += step) {
      var runs = [0, 0, 0, 0, 0], at = 0, x = 0;
      while (x < w && !bits[y * w + x]) x++;
      for (; x <= w; x++) {
        var black = x < w && bits[y * w + x] === 1;
        if (x < w && black === (at % 2 === 0)) { runs[at]++; continue; }
        if (at === 4) {
          if (finder(runs)) seen(Math.floor(x - runs[4] - runs[3] - runs[2] / 2), y, runs[0] + runs[1] + runs[2] + runs[3] + runs[4]);
          runs = [runs[2], runs[3], runs[4], 0, 0];
          at = 2;
        }
        if (x < w) runs[++at] = 1;
      }
    }
    return found.sort(function (a, b) { return b.n - a.n; }).slice(0, 12);
  }

  function apart(a, b) { return Math.hypot(a.x - b.x, a.y - b.y); }

  // Three finders that could be the corners of one code, the likeliest first.
  function corners(found) {
    var out = [];
    for (var i = 0; i < found.length; i++) {
      for (var j = i + 1; j < found.length; j++) {
        for (var k = j + 1; k < found.length; k++) {
          var p = [found[i], found[j], found[k]];
          var sizes = p.map(function (f) { return f.size; });
          if (Math.max.apply(null, sizes) > Math.min.apply(null, sizes) * 1.8) continue;
          var d = [apart(p[1], p[2]), apart(p[0], p[2]), apart(p[0], p[1])];
          var c = d.indexOf(Math.max.apply(null, d)); // the corner opposite the longest side
          var a = p[(c + 1) % 3], b = p[(c + 2) % 3], tl = p[c];
          var da = apart(tl, a), db = apart(tl, b);
          if (Math.min(da, db) < sizes[c] * 10) continue;
          var skew = Math.abs(da - db) / Math.max(da, db) + Math.abs(d[c] / Math.hypot(da, db) - 1);
          if (skew > 0.6) continue;
          var turn = (a.x - tl.x) * (b.y - tl.y) - (a.y - tl.y) * (b.x - tl.x);
          out.push({ tl: tl, tr: turn > 0 ? a : b, bl: turn > 0 ? b : a, skew: skew });
        }
      }
    }
    return out.sort(function (a, b) { return a.skew - b.skew; }).slice(0, 6);
  }

  // From the middle of a finder along a line: black, white, black end 3.5 modules away.
  function reach(bits, w, h, from, ux, uy) {
    var want = 1, turns = 0, limit = from.size * 8;
    for (var r = 0; r < limit; r += 0.5) {
      var x = Math.floor(from.x + ux * r), y = Math.floor(from.y + uy * r);
      if (x < 0 || y < 0 || x >= w || y >= h) return 0;
      if (bits[y * w + x] !== want) {
        want = 1 - want;
        if (++turns === 3) return r / 3.5;
      }
    }
    return 0;
  }

  function moduleAlong(bits, w, h, a, b) {
    var len = apart(a, b), ux = (b.x - a.x) / len, uy = (b.y - a.y) / len;
    var got = [reach(bits, w, h, a, ux, uy), reach(bits, w, h, a, -ux, -uy),
      reach(bits, w, h, b, ux, uy), reach(bits, w, h, b, -ux, -uy)].filter(Boolean);
    if (!got.length) return (a.size + b.size) / 2;
    return got.reduce(function (s, v) { return s + v; }, 0) / got.length;
  }

  // ---- the grid --------------------------------------------------------------------------------

  // The perspective that takes the four points of the code to those of the picture.
  function perspective(from, to) {
    var rows = [];
    for (var i = 0; i < 4; i++) {
      var u = from[i][0], v = from[i][1], x = to[i][0], y = to[i][1];
      rows.push([u, v, 1, 0, 0, 0, -u * x, -v * x, x], [0, 0, 0, u, v, 1, -u * y, -v * y, y]);
    }
    for (var c = 0; c < 8; c++) {
      var p = c;
      for (var r = c + 1; r < 8; r++) if (Math.abs(rows[r][c]) > Math.abs(rows[p][c])) p = r;
      if (Math.abs(rows[p][c]) < 1e-9) return null;
      var t = rows[c]; rows[c] = rows[p]; rows[p] = t;
      for (r = 0; r < 8; r++) {
        if (r === c) continue;
        var f = rows[r][c] / rows[c][c];
        for (var k = c; k < 9; k++) rows[r][k] -= f * rows[c][k];
      }
    }
    var m = rows.map(function (row, n) { return row[8] / row[n]; });
    return function (u, v) {
      var z = m[6] * u + m[7] * v + 1;
      return [(m[0] * u + m[1] * v + m[2]) / z, (m[3] * u + m[4] * v + m[5]) / z];
    };
  }

  // The alignment pattern near its place: 5 x 5 modules, black round white round black.
  function alignment(bits, w, h, map, at) {
    var best = 0, where = null, bestFar = 0;
    for (var dv = -4; dv <= 4; dv += 0.5) {
      for (var du = -4; du <= 4; du += 0.5) {
        var score = 0;
        for (var r = -2; r <= 2; r++) {
          for (var c = -2; c <= 2; c++) {
            var p = map(at + du + c, at + dv + r), x = Math.floor(p[0]), y = Math.floor(p[1]);
            if (x < 0 || y < 0 || x >= w || y >= h) continue;
            var want = Math.max(Math.abs(r), Math.abs(c)) === 1 ? 0 : 1;
            if (bits[y * w + x] === want) score++;
          }
        }
        var far = du * du + dv * dv;
        if (score > best || (score === best && far < bestFar)) {
          best = score; bestFar = far; where = map(at + du, at + dv);
        }
      }
    }
    return best >= 22 ? where : null;
  }

  function sample(bits, w, h, map, size) {
    var grid = [], out = 0;
    for (var r = 0; r < size; r++) {
      var row = new Uint8Array(size);
      for (var c = 0; c < size; c++) {
        var black = 0;
        for (var k = 0; k < 5; k++) {
          var p = map(c + 0.5 + (k === 1 ? 0.2 : k === 2 ? -0.2 : 0), r + 0.5 + (k === 3 ? 0.2 : k === 4 ? -0.2 : 0));
          var x = Math.floor(p[0]), y = Math.floor(p[1]);
          if (x < 0 || y < 0 || x >= w || y >= h) { out++; continue; }
          black += bits[y * w + x];
        }
        row[c] = black >= 3 ? 1 : 0;
      }
      grid.push(row);
    }
    return out > size ? null : grid;
  }

  // ---- what the grid says ------------------------------------------------------------------------

  // By error correction level L, M, Q, H and version 1 to 10.
  var ECC = [[7, 10, 15, 20, 26, 18, 20, 24, 30, 18], [10, 16, 26, 18, 24, 16, 18, 22, 22, 26],
    [13, 22, 18, 26, 18, 24, 18, 22, 20, 24], [17, 28, 22, 16, 22, 28, 26, 26, 24, 28]];
  var BLOCKS = [[1, 1, 1, 1, 1, 2, 2, 2, 2, 4], [1, 1, 1, 2, 2, 4, 4, 4, 5, 5],
    [1, 1, 2, 2, 4, 4, 6, 6, 8, 8], [1, 1, 2, 4, 4, 4, 5, 6, 8, 8]];
  var LEVELS = [1, 0, 3, 2]; // the two bits of the format -> the row above (01 L, 00 M, 11 Q, 10 H)

  function formatBits(value) {
    var rest = value << 10;
    for (var i = 14; i >= 10; i--) if (rest & (1 << i)) rest ^= 0x537 << (i - 10);
    return ((value << 10) | rest) ^ 0x5412;
  }

  function format(grid) {
    var n = grid.length, a = 0, b = 0, i;
    var one = [[8, 0], [8, 1], [8, 2], [8, 3], [8, 4], [8, 5], [8, 7], [8, 8], [7, 8], [5, 8], [4, 8], [3, 8], [2, 8], [1, 8], [0, 8]];
    for (i = 0; i < 15; i++) a = (a << 1) | grid[one[i][0]][one[i][1]];
    for (i = 0; i < 7; i++) b = (b << 1) | grid[n - 1 - i][8];
    for (i = 0; i < 8; i++) b = (b << 1) | grid[8][n - 8 + i];
    var best = 4, found = null;
    for (var v = 0; v < 32; v++) {
      [a, b].forEach(function (got) {
        var diff = got ^ formatBits(v), d = 0;
        while (diff) { d += diff & 1; diff >>= 1; }
        if (d < best) { best = d; found = { level: LEVELS[v >> 3], mask: v & 7 }; }
      });
    }
    return found;
  }

  var MASKS = [
    function (r, c) { return (r + c) % 2 === 0; },
    function (r) { return r % 2 === 0; },
    function (r, c) { return c % 3 === 0; },
    function (r, c) { return (r + c) % 3 === 0; },
    function (r, c) { return (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0; },
    function (r, c) { return (r * c) % 2 + (r * c) % 3 === 0; },
    function (r, c) { return ((r * c) % 2 + (r * c) % 3) % 2 === 0; },
    function (r, c) { return ((r + c) % 2 + (r * c) % 3) % 2 === 0; },
  ];

  function alignments(version) {
    if (version === 1) return [];
    var n = Math.floor(version / 7) + 2, step = Math.ceil((version * 4 + 4) / (n * 2 - 2)) * 2, out = [];
    for (var i = 0, at = version * 4 + 10; i < n - 1; i++, at -= step) out.unshift(at);
    return [6].concat(out);
  }

  function codewords(grid, version, mask) {
    var n = grid.length, used = [], r, c, out = [], bits = 0, value = 0;
    for (r = 0; r < n; r++) used.push(new Uint8Array(n));
    function box(r0, c0, r1, c1) {
      for (var y = Math.max(0, r0); y <= Math.min(n - 1, r1); y++) for (var x = Math.max(0, c0); x <= Math.min(n - 1, c1); x++) used[y][x] = 1;
    }
    box(0, 0, 8, 8); box(0, n - 8, 8, n - 1); box(n - 8, 0, n - 1, 8);
    box(6, 0, 6, n - 1); box(0, 6, n - 1, 6);
    var places = alignments(version), last = places.length - 1;
    places.forEach(function (y, i) {
      places.forEach(function (x, j) {
        if ((i === 0 && (j === 0 || j === last)) || (i === last && j === 0)) return;
        box(y - 2, x - 2, y + 2, x + 2);
      });
    });
    if (version >= 7) { box(0, n - 11, 5, n - 9); box(n - 11, 0, n - 9, 5); }
    var up = true;
    for (var right = n - 1; right > 0; right -= 2, up = !up) {
      if (right === 6) right = 5;
      for (var i = 0; i < n; i++) {
        r = up ? n - 1 - i : i;
        for (c = right; c > right - 2; c--) {
          if (used[r][c]) continue;
          value = (value << 1) | (grid[r][c] ^ (MASKS[mask](r, c) ? 1 : 0));
          if (++bits === 8) { out.push(value); bits = value = 0; }
        }
      }
    }
    return out;
  }

  // ---- Reed-Solomon over GF(256) --------------------------------------------------------------------

  var EXP = new Uint8Array(512), LOG = new Uint8Array(256);
  for (var e = 0, x = 1; e < 255; e++) { EXP[e] = EXP[e + 255] = x; LOG[x] = e; x = x & 128 ? (x << 1) ^ 0x11d : x << 1; }
  function mul(a, b) { return a && b ? EXP[LOG[a] + LOG[b]] : 0; }
  function inv(a) { return EXP[255 - LOG[a]]; }

  // A polynomial is a list of coefficients, the constant one first.
  function valueAt(poly, at) {
    var y = 0;
    for (var i = poly.length - 1; i >= 0; i--) y = mul(y, at) ^ poly[i];
    return y;
  }

  // Corrects the block in place; false: too much of it is wrong.
  function correct(block, ecc) {
    var n = block.length, syndromes = [], bad = false, i, j;
    var poly = block.slice().reverse();
    for (i = 0; i < ecc; i++) {
      syndromes.push(valueAt(poly, EXP[i]));
      if (syndromes[i]) bad = true;
    }
    if (!bad) return true;
    // Berlekamp-Massey: the polynomial whose roots say where the errors are.
    var locator = [1], prev = [1], length = 0, shift = 1, before = 1;
    for (i = 0; i < ecc; i++) {
      var d = syndromes[i];
      for (j = 1; j <= length; j++) d ^= mul(locator[j] || 0, syndromes[i - j]);
      if (!d) { shift++; continue; }
      var kept = locator.slice(), f = mul(d, inv(before));
      for (j = 0; j < prev.length; j++) locator[j + shift] = (locator[j + shift] || 0) ^ mul(f, prev[j]);
      for (j = 0; j < locator.length; j++) locator[j] = locator[j] || 0;
      if (2 * length <= i) { length = i + 1 - length; prev = kept; before = d; shift = 1; } else shift++;
    }
    if (length * 2 > ecc) return false;
    // Forney: how much to correct at each place.
    var evaluator = [];
    for (i = 0; i < ecc; i++) {
      evaluator[i] = 0;
      for (j = 0; j <= i; j++) evaluator[i] ^= mul(locator[j] || 0, syndromes[i - j]);
    }
    var fixed = 0;
    for (i = 0; i < n; i++) {
      var at = EXP[(255 - i) % 255];
      if (valueAt(locator, at)) continue;
      var slope = 0;
      for (j = 1; j < locator.length; j += 2) slope ^= mul(locator[j], EXP[(LOG[at] * (j - 1)) % 255]);
      if (!slope) return false;
      block[n - 1 - i] ^= mul(EXP[i], mul(valueAt(evaluator, at), inv(slope)));
      fixed++;
    }
    return fixed === length;
  }

  function data(words, version, level) {
    var ecc = ECC[level][version - 1], count = BLOCKS[level][version - 1], total = words.length;
    var size = Math.floor(total / count), short = count - total % count, blocks = [], at = 0, i, b;
    for (b = 0; b < count; b++) blocks.push([]);
    var longest = size - ecc + (short < count ? 1 : 0);
    for (i = 0; i < longest; i++) for (b = 0; b < count; b++) if (i < size - ecc || b >= short) blocks[b].push(words[at++]);
    for (i = 0; i < ecc; i++) for (b = 0; b < count; b++) blocks[b].push(words[at++]);
    var out = [];
    for (b = 0; b < count; b++) {
      if (!correct(blocks[b], ecc)) return null;
      out = out.concat(blocks[b].slice(0, blocks[b].length - ecc));
    }
    return out;
  }

  var LETTERS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:";

  function text(bytes, version) {
    var at = 0, end = bytes.length * 8, out = "", wide = version >= 10;
    function take(n) {
      var v = 0;
      while (n--) { v = v * 2 + ((bytes[at >> 3] >> (7 - (at & 7))) & 1); at++; }
      return v;
    }
    while (end - at >= 4) {
      var mode = take(4), left;
      if (mode === 0) break;
      if (mode === 1) {
        left = take(wide ? 12 : 10);
        if (end - at < Math.ceil(left * 10 / 3)) return null;
        for (; left >= 3; left -= 3) out += String(take(10)).padStart(3, "0");
        if (left === 2) out += String(take(7)).padStart(2, "0");
        else if (left === 1) out += String(take(4));
      } else if (mode === 2) {
        left = take(wide ? 11 : 9);
        if (end - at < Math.ceil(left * 5.5)) return null;
        for (; left >= 2; left -= 2) {
          var two = take(11);
          out += LETTERS.charAt(Math.floor(two / 45)) + LETTERS.charAt(two % 45);
        }
        if (left) out += LETTERS.charAt(take(6));
      } else if (mode === 4) {
        left = take(wide ? 16 : 8);
        if (end - at < left * 8) return null;
        var raw = new Uint8Array(left);
        for (var i = 0; i < left; i++) raw[i] = take(8);
        out += new TextDecoder("utf-8").decode(raw);
      } else if (mode === 7) {
        take(8); // the number of the character set: UTF-8 is what we read
      } else {
        return null;
      }
    }
    return out || null;
  }

  function decode(grid, version) {
    var f = format(grid);
    if (!f) return null;
    var bytes = data(codewords(grid, version, f.mask), version, f.level);
    return bytes && text(bytes, version);
  }

  // ---- all together -----------------------------------------------------------------------------------

  function readCorners(bits, w, h, p) {
    var m = (moduleAlong(bits, w, h, p.tl, p.tr) + moduleAlong(bits, w, h, p.tl, p.bl)) / 2;
    var guess = ((apart(p.tl, p.tr) + apart(p.tl, p.bl)) / 2 / m + 7 - 17) / 4;
    var near = [Math.round(guess)];
    near.push(guess > near[0] ? near[0] + 1 : near[0] - 1, guess > near[0] ? near[0] - 1 : near[0] + 1);
    for (var i = 0; i < near.length; i++) {
      var version = near[i], size = 17 + 4 * version;
      if (version < 1 || version > MAX_VERSION) continue;
      var three = [[3.5, 3.5], [size - 3.5, 3.5], [3.5, size - 3.5]];
      var seen = [[p.tl.x, p.tl.y], [p.tr.x, p.tr.y], [p.bl.x, p.bl.y]];
      var flat = perspective(three.concat([[size - 3.5, size - 3.5]]),
        seen.concat([[p.tr.x + p.bl.x - p.tl.x, p.tr.y + p.bl.y - p.tl.y]]));
      if (!flat) continue;
      var maps = [flat];
      if (version > 1) {
        var corner = alignment(bits, w, h, flat, size - 6.5);
        var tilted = corner && perspective(three.concat([[size - 6.5, size - 6.5]]), seen.concat([corner]));
        if (tilted) maps.unshift(tilted);
      }
      for (var k = 0; k < maps.length; k++) {
        var grid = sample(bits, w, h, maps[k], size), got = grid && decode(grid, version);
        if (got) return got;
      }
    }
    return null;
  }

  function read(image) {
    var w = image.width, h = image.height;
    if (w < 21 || h < 21) return null;
    var lum = grey(image);
    var ways = [
      function () { return byWhole(lum, w, h); },
      function () { return byPlace(lum, w, h, 12); },
      function () { return byPlace(lum, w, h, 5); },
    ];
    for (var i = 0; i < ways.length; i++) {
      var bits = ways[i](), sets = corners(finders(bits, w, h));
      for (var j = 0; j < sets.length; j++) {
        var got = readCorners(bits, w, h, sets[j]);
        if (got) return got;
      }
    }
    return null;
  }

  window.ScmQr = { read: read };
})();
