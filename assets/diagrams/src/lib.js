// Hand-drawn diagram helpers on top of rough.js (SVG). Coordinates in px.
const NS = 'http://www.w3.org/2000/svg';
const C = {
  llm: '#FDE68A',     // yellow: an LLM writes text
  ml: '#FBCFE8',      // pink: the learned latency model (LightGBM)
  code: '#BFDBFE',    // blue: plain code decides
  person: '#BBF7D0',  // green: people and screens
  data: '#E9D5FF',    // lilac: data and test sets
  warn: '#FED7AA',    // orange: refused, risky or a caveat
  grey: '#E5E7EB',
  white: '#FFFFFF',
};
const INK = '#1c1c1c';
let SEED = 7;
const seed = () => (SEED += 13);
const FONT = 'Kalam';

function diagram(id, W, H) {
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('id', id);
  svg.setAttribute('width', W);
  svg.setAttribute('height', H);
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  svg.style.display = 'block';
  svg.style.background = '#ffffff';
  const bg = document.createElementNS(NS, 'rect');
  bg.setAttribute('width', W); bg.setAttribute('height', H); bg.setAttribute('fill', '#ffffff');
  svg.appendChild(bg);
  document.body.appendChild(svg);
  const rc = rough.svg(svg);
  return { svg, rc, W, H };
}

const canvas = document.createElement('canvas');
const ctx = canvas.getContext('2d');
function width(text, size, bold) {
  ctx.font = `${bold ? 700 : 400} ${size}px ${FONT}`;
  return ctx.measureText(text).width;
}

function text(d, x, y, str, o = {}) {
  const t = document.createElementNS(NS, 'text');
  t.setAttribute('x', x); t.setAttribute('y', y);
  t.setAttribute('font-family', FONT);
  t.setAttribute('font-size', o.size || 20);
  t.setAttribute('font-weight', o.bold ? 700 : 400);
  t.setAttribute('fill', o.color || INK);
  t.setAttribute('text-anchor', o.anchor || 'start');
  t.setAttribute('dominant-baseline', 'middle');
  if (o.italic) t.setAttribute('font-style', 'italic');
  t.textContent = str;
  d.svg.appendChild(t);
  if (o.check !== false && o.maxW && width(str, o.size || 20, o.bold) > o.maxW) console.warn('TOO WIDE:', str);
  return t;
}

// lines: first is the title (bold), the rest smaller
function lines(d, cx, cy, ls, o = {}) {
  const ts = o.title || 24, ss = o.sub || 19;
  const gap = 6;
  const hs = ls.map((_, i) => (i === 0 ? ts : ss) * 1.12);
  const total = hs.reduce((a, b) => a + b, 0) + gap * (ls.length - 1);
  let y = cy - total / 2;
  ls.forEach((l, i) => {
    const h = hs[i];
    text(d, cx, y + h / 2, l, { size: i === 0 ? ts : ss, bold: i === 0 && o.boldFirst !== false, anchor: 'middle', maxW: o.maxW });
    y += h + gap;
  });
}

function box(d, x, y, w, h, ls, o = {}) {
  const fill = C[o.fill || 'code'] || o.fill;
  const node = d.rc.rectangle(x, y, w, h, { fill, fillStyle: 'solid', stroke: INK, strokeWidth: o.sw || 2.6, roughness: 1.3, bowing: 0.8, seed: seed() });
  d.svg.appendChild(node);
  lines(d, x + w / 2, y + h / 2 + (o.dy || 0), ls, { title: o.title, sub: o.sub, maxW: w - 16, boldFirst: o.boldFirst });
  if (o.badge) {
    const bw = width(o.badge, 15, true) + 16;
    const bn = d.rc.rectangle(x + w - bw - 6, y - 14, bw, 26, { fill: C.llm, fillStyle: 'solid', stroke: INK, strokeWidth: 1.8, roughness: 1, seed: seed() });
    d.svg.appendChild(bn);
    text(d, x + w - bw / 2 - 6, y - 1, o.badge, { size: 15, bold: true, anchor: 'middle' });
  }
  return { x, y, w, h, cx: x + w / 2, cy: y + h / 2, l: [x, y + h / 2], r: [x + w, y + h / 2], t: [x + w / 2, y], b: [x + w / 2, y + h] };
}

function diamond(d, cx, cy, w, h, ls, o = {}) {
  const pts = [[cx, cy - h / 2], [cx + w / 2, cy], [cx, cy + h / 2], [cx - w / 2, cy]];
  const node = d.rc.polygon(pts, { fill: C[o.fill || 'white'], fillStyle: 'solid', stroke: INK, strokeWidth: 2.6, roughness: 1.2, seed: seed() });
  d.svg.appendChild(node);
  lines(d, cx, cy, ls, { title: o.title || 20, sub: o.sub || 18, maxW: w * 0.62, boldFirst: o.boldFirst });
  return { cx, cy, l: [cx - w / 2, cy], r: [cx + w / 2, cy], t: [cx, cy - h / 2], b: [cx, cy + h / 2] };
}

function frame(d, x, y, w, h, title, o = {}) {
  const node = d.rc.rectangle(x, y, w, h, { stroke: o.color || '#555', strokeWidth: 1.8, roughness: 1.1, strokeLineDash: [10, 8], seed: seed(), fill: o.fill, fillStyle: o.fill ? 'solid' : undefined });
  d.svg.appendChild(node);
  if (title) text(d, x + (o.tx || 18), y + 24, title, { size: 21, bold: true, color: '#333' });
}

function arrow(d, pts, o = {}) {
  const opt = { stroke: o.color || INK, strokeWidth: o.sw || 2.3, roughness: 0.8, bowing: 0.6, seed: seed() };
  if (o.dashed) opt.strokeLineDash = [9, 7];
  d.svg.appendChild(d.rc.linearPath(pts, opt));
  if (o.head !== false) head(d, pts[pts.length - 2], pts[pts.length - 1], o);
  if (o.both) head(d, pts[1], pts[0], o);
  if (o.label) {
    const i = o.at ?? Math.floor((pts.length - 1) / 2);
    const [a, b] = [pts[i], pts[i + 1]];
    const mx = (a[0] + b[0]) / 2 + (o.lx || 0), my = (a[1] + b[1]) / 2 + (o.ly || -14);
    const w = width(o.label, o.lsize || 18, false) + 12;
    const r = document.createElementNS(NS, 'rect');
    r.setAttribute('x', mx - w / 2); r.setAttribute('y', my - 13); r.setAttribute('width', w); r.setAttribute('height', 26); r.setAttribute('fill', '#ffffff');
    d.svg.appendChild(r);
    text(d, mx, my, o.label, { size: o.lsize || 18, anchor: 'middle', italic: false, color: '#333' });
  }
}

function head(d, a, b, o = {}) {
  const ang = Math.atan2(b[1] - a[1], b[0] - a[0]);
  const L = 17, s = 0.45;
  const p1 = [b[0] - L * Math.cos(ang - s), b[1] - L * Math.sin(ang - s)];
  const p2 = [b[0] - L * Math.cos(ang + s), b[1] - L * Math.sin(ang + s)];
  const opt = { stroke: o.color || INK, strokeWidth: o.sw || 2.3, roughness: 0.6, seed: seed() };
  d.svg.appendChild(d.rc.linearPath([p1, b, p2], opt));
}

function title(d, t, sub) {
  text(d, 40, 50, t, { size: 40, bold: true });
  if (sub) text(d, 42, 94, sub, { size: 22, color: '#444' });
}

function legend(d, x, y, items, o = {}) {
  const cols = o.cols || items.length;
  const cw = o.cw || 330;
  items.forEach(([k, label], i) => {
    const cx = x + (i % cols) * cw, cy = y + Math.floor(i / cols) * 44;
    d.svg.appendChild(d.rc.rectangle(cx, cy, 44, 30, { fill: C[k], fillStyle: 'solid', stroke: INK, strokeWidth: 2, roughness: 1.1, seed: seed() }));
    text(d, cx + 58, cy + 16, label, { size: 19 });
  });
}

// A database table: header band + columns, left aligned, with PK / FK tags.
function table(d, x, y, w, name, cols, o = {}) {
  const rowH = 30, head = 50;
  const h = head + cols.length * rowH + 14;
  d.svg.appendChild(d.rc.rectangle(x, y, w, h, { fill: '#ffffff', fillStyle: 'solid', stroke: INK, strokeWidth: 2.6, roughness: 1.2, seed: seed() }));
  d.svg.appendChild(d.rc.rectangle(x, y, w, head, { fill: C[o.fill || 'data'], fillStyle: 'solid', stroke: INK, strokeWidth: 2.6, roughness: 1.2, seed: seed() }));
  text(d, x + w / 2, y + head / 2 + 1, name, { size: 24, bold: true, anchor: 'middle' });
  cols.forEach(([c, tag], i) => {
    const cy = y + head + 10 + i * rowH + rowH / 2;
    text(d, x + 16, cy, c, { size: 19, bold: tag === 'PK' });
    if (tag) text(d, x + w - 14, cy, tag, { size: 15, anchor: 'end', color: tag === 'PK' ? '#7c3aed' : '#666', bold: true });
  });
  return { x, y, w, h, l: [x, y + head / 2], r: [x + w, y + head / 2], t: [x + w / 2, y], b: [x + w / 2, y + h],
           at: (i, side) => [side === 'l' ? x : x + w, y + head + 10 + i * rowH + rowH / 2] };
}

// One horizontal bar (hand-drawn) with its value written after it.
function hbar(d, x, y, w, h, fill, label, o = {}) {
  d.svg.appendChild(d.rc.rectangle(x, y, Math.max(w, 3), h, { fill: C[fill] || fill, fillStyle: 'solid', stroke: INK, strokeWidth: 2.2, roughness: 1.2, seed: seed() }));
  if (label) text(d, x + Math.max(w, 3) + 14, y + h / 2, label, { size: o.size || 22, bold: o.bold !== false });
}

function vline(d, x, y1, y2, o = {}) {
  const opt = { stroke: o.color || INK, strokeWidth: o.sw || 2.2, roughness: 0.8, seed: seed() };
  if (o.dashed) opt.strokeLineDash = [8, 7];
  d.svg.appendChild(d.rc.line(x, y1, x, y2, opt));
}
