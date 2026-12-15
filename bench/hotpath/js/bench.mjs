// The hot-path benchmark in JavaScript (Node): the same rules as ../python/bench.py (the reference), see
// ../README.md.   node bench.mjs <plain|dod> [events]
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const LEVELS = 5, STRIDE = 4 * LEVELS * 2, EDGE_MIN = 5, MAX_QTY = 5, POS_LIMIT = 20, COOLDOWN_US = 250000;
const feeK = (p) => Math.floor((70 * p * (1000 - p) + 999999) / 1000000);
const now = () => process.hrtime.bigint();
const DATA = join(dirname(fileURLToPath(import.meta.url)), '..', 'data');

const pattern = process.argv[2] ?? 'dod';
const limit = Number(process.argv[3] ?? 200000);
const raw = readFileSync(join(DATA, 'events.bin'));
const REC = 12 + STRIDE * 4, n = Math.min(limit, Math.floor(raw.length / REC));
const ts = new Float64Array(n), mk = new Int32Array(n), book = new Int32Array(n * STRIDE);
for (let i = 0; i < n; i++) {
  ts[i] = Number(raw.readBigInt64LE(i * REC)); mk[i] = raw.readInt32LE(i * REC + 8);
  for (let x = 0; x < STRIDE; x++) book[i * STRIDE + x] = raw.readInt32LE(i * REC + 12 + 4 * x);
}
const markets = readFileSync(join(DATA, 'markets.tsv'), 'utf8').split('\n').filter(Boolean).map((l) => l.split('\t'));
const tickers = markets.map((m) => m[1]), names = markets.map((m) => m[2]);
const p3 = (p) => String(p).padStart(3, '0');

// ------------------------------------------------------------ plain: Maps of objects, JSON.stringify
class Plain {
  constructor() {
    this.books = new Map(); this.pos = new Map(); this.last = new Map(); this.bodies = []; this.decisions = []; this.orders = 0;
    this.names = new Map(tickers.map((t, i) => [t, names[i]])); this.index = new Map(tickers.map((t, i) => [t, i]));
  }
  static side(o) {
    const s = [];
    for (let x = 0; x < LEVELS; x++) if (book[o + 2 * x + 1] > 0) s.push([book[o + 2 * x], book[o + 2 * x + 1]]);
    return s;
  }
  static cols(levels) {
    const px = [0, 0, 0, 0, 0], sz = [0, 0, 0, 0, 0];
    levels.slice(0, LEVELS).forEach(([p, s], x) => { px[x] = p; sz[x] = s; });
    return [px, sz];
  }
  onEvent(seq, t, ticker, books) {
    const b = { kalshi: { bids: [...books.kalshi.bids], asks: [...books.kalshi.asks] }, polymarket: { bids: [...books.polymarket.bids], asks: [...books.polymarket.asks] } };
    this.books.set(ticker, b);
    if (this.last.has(ticker) && t - this.last.get(ticker) < COOLDOWN_US) return;
    const p = this.pos.get(ticker) ?? 0;
    const [kbp, kbs] = Plain.cols(b.kalshi.bids), [kap, kas] = Plain.cols(b.kalshi.asks), [pbp, pbs] = Plain.cols(b.polymarket.bids), [pap, pas] = Plain.cols(b.polymarket.asks);
    for (let direction = 1; direction <= 2; direction++) {
      const cap = (direction === 1 ? Math.min(MAX_QTY, POS_LIMIT - p) : Math.min(MAX_QTY, POS_LIMIT + p)) * 100;
      if (cap <= 0) continue;
      const [sp, ss, bp, bs] = direction === 1 ? [kbp, kbs, pap, pas] : [pbp, pbs, kap, kas];
      const kalshiSells = direction === 1;
      let i = 0, j = 0, rs = ss[0], rb = bs[0], qty = 0, s = 0, bb = 0;
      while (i < LEVELS && j < LEVELS && qty < cap && rs > 0 && rb > 0) {
        const x = sp[i], y = bp[j];
        if (x - y - (kalshiSells ? feeK(x) : feeK(y)) < EDGE_MIN) break;
        const take = Math.min(rs, rb, cap - qty);
        qty += take; rs -= take; rb -= take; s = x; bb = y;
        if (rs === 0) { i++; rs = i < LEVELS ? ss[i] : 0; }
        if (rb === 0) { j++; rb = j < LEVELS ? bs[j] : 0; }
      }
      const cnt = Math.floor(qty / 100);
      if (cnt < 1) continue;
      const kp = direction === 1 ? s : bb, pp = direction === 1 ? bb : s;
      this.bodies.push(Buffer.from(JSON.stringify({ ticker, action: direction === 1 ? 'sell' : 'buy', side: 'yes', count: cnt, type: 'limit',
        yes_price_dollars: `0.${p3(kp)}`, time_in_force: 'immediate_or_cancel', client_order_id: `b-${seq}-k` })));
      this.bodies.push(Buffer.from(JSON.stringify({ marketSlug: this.names.get(ticker), intent: direction === 1 ? 'BUY_LONG' : 'SELL_LONG',
        price: { value: `0.${p3(pp)}`, currency: 'USD' }, quantity: cnt, tif: 'IOC', clientOrderId: `b-${seq}-p` })));
      this.pos.set(ticker, p + (direction === 1 ? cnt : -cnt)); this.last.set(ticker, t); this.orders += 2;
      this.decisions.push([seq, this.index.get(ticker), direction, cnt, kp, pp]);
      return;
    }
  }
}

// ------------------------------------------------------------ dod: typed arrays, pre-built order bytes
const enc = (s) => Buffer.from(s, 'latin1');
const K_MID = enc(',"type":"limit","yes_price_dollars":"0.'), K_TAIL = enc('","time_in_force":"immediate_or_cancel","client_order_id":"b-');
const P_MID = enc('","currency":"USD"},"quantity":'), P_TAIL = enc(',"tif":"IOC","clientOrderId":"b-'), K_END = enc('-k"}'), P_END = enc('-p"}');
class Dod {
  constructor() {
    const m = tickers.length;
    this.state = new Int32Array(m * STRIDE); this.pos = new Int32Array(m); this.last = new Float64Array(m).fill(-1e18);
    this.fees = new Int32Array(1001).map((_, p) => feeK(p));
    this.kPre = [['sell'], ['buy']].map(([a]) => tickers.map((t) => enc(`{"ticker":"${t}","action":"${a}","side":"yes","count":`)));
    this.pPre = [['BUY_LONG'], ['SELL_LONG']].map(([a]) => names.map((nm) => enc(`{"marketSlug":"${nm}","intent":"${a}","price":{"value":"0.`)));
    this.scratch = Buffer.alloc(256); this.bodies = []; this.decisions = []; this.orders = 0;
  }
  put(at, s) { s.copy(this.scratch, at); return at + s.length; }
  putInt(at, v) { const s = String(v); for (let k = 0; k < s.length; k++) this.scratch[at++] = s.charCodeAt(k); return at; }
  put3(at, p) { const o = this.scratch; o[at] = 48 + ((p / 100) | 0); o[at + 1] = 48 + (((p / 10) | 0) % 10); o[at + 2] = 48 + (p % 10); return at + 3; }
  onEvent(seq, t, m, off) {
    const st = this.state, b0 = m * STRIDE;
    st.set(book.subarray(off, off + STRIDE), b0);
    if (t - this.last[m] < COOLDOWN_US) return;
    const p = this.pos[m], fees = this.fees;
    for (let direction = 1; direction <= 2; direction++) {
      const cap = (direction === 1 ? Math.min(MAX_QTY, POS_LIMIT - p) : Math.min(MAX_QTY, POS_LIMIT + p)) * 100;
      if (cap <= 0) continue;
      const so = b0 + (direction === 1 ? 0 : 20), bo = b0 + (direction === 1 ? 30 : 10), kalshiSells = direction === 1;
      let i = 0, j = 0, rs = st[so + 1], rb = st[bo + 1], qty = 0, s = 0, b = 0;
      while (i < LEVELS && j < LEVELS && qty < cap && rs > 0 && rb > 0) {
        const x = st[so + 2 * i], y = st[bo + 2 * j];
        if (x - y - (kalshiSells ? fees[x] : fees[y]) < EDGE_MIN) break;
        const take = Math.min(rs, rb, cap - qty);
        qty += take; rs -= take; rb -= take; s = x; b = y;
        if (rs === 0) { i++; rs = i < LEVELS ? st[so + 2 * i + 1] : 0; }
        if (rb === 0) { j++; rb = j < LEVELS ? st[bo + 2 * j + 1] : 0; }
      }
      const cnt = (qty / 100) | 0;
      if (cnt < 1) continue;
      const kp = direction === 1 ? s : b, pp = direction === 1 ? b : s, dd = direction - 1;
      let at = this.put(0, this.kPre[dd][m]); at = this.putInt(at, cnt); at = this.put(at, K_MID); at = this.put3(at, kp);
      at = this.put(at, K_TAIL); at = this.putInt(at, seq); at = this.put(at, K_END);
      this.bodies.push(Buffer.from(this.scratch.subarray(0, at)));
      at = this.put(0, this.pPre[dd][m]); at = this.put3(at, pp); at = this.put(at, P_MID); at = this.putInt(at, cnt);
      at = this.put(at, P_TAIL); at = this.putInt(at, seq); at = this.put(at, P_END);
      this.bodies.push(Buffer.from(this.scratch.subarray(0, at)));
      this.pos[m] = p + (direction === 1 ? cnt : -cnt); this.last[m] = t; this.orders += 2;
      this.decisions.push([seq, m, direction, cnt, kp, pp]);
      return;
    }
  }
}

function checksum(bodies, ds) {
  let h = 0xcbf29ce484222325n;
  const M = 0xffffffffffffffffn, P = 0x100000001b3n;
  const add = (buf) => { for (const x of buf) { h ^= BigInt(x); h = (h * P) & M; } };
  bodies.forEach(add);
  for (const [seq, m, d, c, kp, pp] of ds) add(Buffer.from(`${seq},${tickers[m]},${d},${c},${kp},${pp};`, 'latin1'));
  return h.toString(16).padStart(16, '0');
}

let make, step;
if (pattern === 'plain') {
  const events = Array.from({ length: n }, (_, i) => {
    const o = i * STRIDE;
    return [tickers[mk[i]], { kalshi: { bids: Plain.side(o), asks: Plain.side(o + 10) }, polymarket: { bids: Plain.side(o + 20), asks: Plain.side(o + 30) } }];
  });
  make = () => new Plain(); step = (e, i) => e.onEvent(i, ts[i], events[i][0], events[i][1]);
} else if (pattern === 'dod') {
  make = () => new Dod(); step = (e, i) => e.onEvent(i, ts[i], mk[i], i * STRIDE);
} else throw new Error('JavaScript has plain and dod only');

let best = Infinity;
for (let r = 0; r < 5; r++) { const e = make(); const t0 = now(); for (let i = 0; i < n; i++) step(e, i); best = Math.min(best, Number(now() - t0)); }
const e = make(), v = new Float64Array(n);
for (let i = 0; i < n; i++) { const t0 = now(); step(e, i); v[i] = Number(now() - t0); }
v.sort();
const at = (q) => v[Math.min(n - 1, Math.floor(q * n))];
console.log(JSON.stringify({ language: `JavaScript (Node ${process.versions.node})`, pattern, events: n, decisions: e.decisions.length,
  checksum: checksum(e.bodies, e.decisions), ns_per_event: Math.round(best / n * 10) / 10, p50_ns: at(0.5), p99_ns: at(0.99), p999_ns: at(0.999), max_ns: v[n - 1] }));
