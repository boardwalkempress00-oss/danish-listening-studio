// Generates the PWA PNG icons (no dependencies): a teal rounded square with five
// white "sound wave" bars. Run: node scripts/make-icons.mjs (output in public/icons/).
import { writeFileSync } from "node:fs";
import { deflateSync } from "node:zlib";

const BG = [23, 103, 95];
const FG = [255, 255, 255];
const BARS = [0.36, 0.62, 0.86, 0.56, 0.3]; // relative heights

function crc32(buffer) {
  let crc = ~0;
  for (const byte of buffer) {
    crc ^= byte;
    for (let k = 0; k < 8; k++) crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1));
  }
  return ~crc >>> 0;
}

function chunk(type, data) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length);
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body));
  return Buffer.concat([length, body, crc]);
}

function inRoundRect(x, y, x0, y0, x1, y1, r) {
  if (x < x0 || x > x1 || y < y0 || y > y1) return false;
  const cx = Math.min(Math.max(x, x0 + r), x1 - r);
  const cy = Math.min(Math.max(y, y0 + r), y1 - r);
  return (x - cx) ** 2 + (y - cy) ** 2 <= r * r;
}

/** Colour at unit coordinates (u, v); `full` = maskable/opaque square without corners. */
function sample(u, v, full) {
  const inside = full || inRoundRect(u, v, 0, 0, 1, 1, 0.22);
  if (!inside) return null;
  const safe = full ? 0.62 : 0.74; // maskable icons keep content in the central safe zone
  const width = safe / (BARS.length * 2 - 1);
  const left = 0.5 - safe / 2;
  for (let i = 0; i < BARS.length; i++) {
    const x0 = left + i * 2 * width;
    const h = (BARS[i] ?? 0.5) * safe;
    if (inRoundRect(u, v, x0, 0.5 - h / 2, x0 + width, 0.5 + h / 2, width / 2)) return FG;
  }
  return BG;
}

function png(size, full) {
  const S = 4; // supersampling
  const rows = [];
  for (let y = 0; y < size; y++) {
    const row = Buffer.alloc(1 + size * 4);
    for (let x = 0; x < size; x++) {
      let r = 0,
        g = 0,
        b = 0,
        a = 0;
      for (let sy = 0; sy < S; sy++) {
        for (let sx = 0; sx < S; sx++) {
          const c = sample((x + (sx + 0.5) / S) / size, (y + (sy + 0.5) / S) / size, full);
          if (c) {
            r += c[0];
            g += c[1];
            b += c[2];
            a += 1;
          }
        }
      }
      const o = 1 + x * 4;
      row[o] = a ? Math.round(r / a) : 0;
      row[o + 1] = a ? Math.round(g / a) : 0;
      row[o + 2] = a ? Math.round(b / a) : 0;
      row[o + 3] = Math.round((a / (S * S)) * 255);
    }
    rows.push(row);
  }
  const header = Buffer.alloc(13);
  header.writeUInt32BE(size, 0);
  header.writeUInt32BE(size, 4);
  header[8] = 8; // bit depth
  header[9] = 6; // RGBA
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk("IHDR", header),
    chunk("IDAT", deflateSync(Buffer.concat(rows), { level: 9 })),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

const out = new URL("../public/icons/", import.meta.url);
writeFileSync(new URL("icon-192.png", out), png(192, false));
writeFileSync(new URL("icon-512.png", out), png(512, false));
writeFileSync(new URL("maskable-512.png", out), png(512, true));
// iOS ignores transparency and rounds corners itself: use the full square.
writeFileSync(new URL("apple-touch-icon.png", out), png(180, true));
