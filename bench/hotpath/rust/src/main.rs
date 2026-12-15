// The hot-path benchmark in Rust: the same rules as ../python/bench.py (the reference), see ../README.md.
// cargo build --release; target/release/hotpath <pattern> [events]
//   pattern: plain | dod | pipeline-block | pipeline-spin | sharded
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicUsize, Ordering};
use std::sync::{mpsc, Arc};
use std::time::Instant;

const LEVELS: usize = 5;
const STRIDE: usize = 4 * LEVELS * 2;
const EDGE_MIN: i32 = 5;
const MAX_QTY: i32 = 5;
const POS_LIMIT: i32 = 20;
const SHARDS: usize = 4;
const COOLDOWN_US: i64 = 250_000;
const PACE_PER_SECOND: i64 = 20_000;

fn fee_k(p: i32) -> i32 { (70 * p * (1000 - p) + 999_999) / 1_000_000 }

struct Data { ts: Vec<i64>, mk: Vec<i32>, book: Vec<i32>, tickers: Vec<String>, names: Vec<String> }

fn load(limit: usize) -> Data {
    let raw = std::fs::read("../data/events.bin").expect("events.bin");
    let rec = 12 + STRIDE * 4;
    let n = limit.min(raw.len() / rec);
    let mut d = Data { ts: Vec::with_capacity(n), mk: Vec::with_capacity(n), book: Vec::with_capacity(n * STRIDE), tickers: vec![], names: vec![] };
    for i in 0..n {
        let r = &raw[i * rec..(i + 1) * rec];
        d.ts.push(i64::from_le_bytes(r[0..8].try_into().unwrap()));
        d.mk.push(i32::from_le_bytes(r[8..12].try_into().unwrap()));
        for x in 0..STRIDE { d.book.push(i32::from_le_bytes(r[12 + 4 * x..16 + 4 * x].try_into().unwrap())); }
    }
    for line in std::fs::read_to_string("../data/markets.tsv").unwrap().lines() {
        let f: Vec<&str> = line.split('\t').collect();
        d.tickers.push(f[1].to_string());
        d.names.push(f[2].to_string());
    }
    d
}

#[derive(Clone, Copy)]
struct Decision { seq: i64, market: usize, direction: i32, n: i32, kp: i32, pp: i32 }

/// Both books walked against each other while the edge holds: (hundredths matched, worst sell, worst buy).
#[inline(always)]
fn walk(sp: &[i32], ss: &[i32], bp: &[i32], bs: &[i32], cap: i32, kalshi_sells: bool, fees: &[i32]) -> (i32, i32, i32) {
    let (mut i, mut j, mut rs, mut rb, mut qty, mut s, mut b) = (0usize, 0usize, ss[0], bs[0], 0, 0, 0);
    while i < LEVELS && j < LEVELS && qty < cap && rs > 0 && rb > 0 {
        let (x, y) = (sp[i], bp[j]);
        if x - y - if kalshi_sells { fees[x as usize] } else { fees[y as usize] } < EDGE_MIN { break; }
        let take = rs.min(rb).min(cap - qty);
        qty += take; rs -= take; rb -= take; s = x; b = y;
        if rs == 0 { i += 1; rs = if i < LEVELS { ss[i] } else { 0 }; }
        if rb == 0 { j += 1; rb = if j < LEVELS { bs[j] } else { 0 }; }
    }
    (qty, s, b)
}

// ------------------------------------------------------------ plain: string-keyed maps, Vec per side, serde_json
#[derive(Clone)]
struct Books { kb: Vec<(i32, i32)>, ka: Vec<(i32, i32)>, pb: Vec<(i32, i32)>, pa: Vec<(i32, i32)> }

fn side(b: &[i32]) -> Vec<(i32, i32)> { (0..LEVELS).filter(|x| b[2 * x + 1] > 0).map(|x| (b[2 * x], b[2 * x + 1])).collect() }
fn cols(s: &[(i32, i32)]) -> ([i32; LEVELS], [i32; LEVELS]) {
    let (mut px, mut sz) = ([0; LEVELS], [0; LEVELS]);
    for (x, (p, q)) in s.iter().take(LEVELS).enumerate() { px[x] = *p; sz[x] = *q; }
    (px, sz)
}

struct Plain { books: HashMap<String, Books>, pos: HashMap<String, i32>, last: HashMap<String, i64>, names: HashMap<String, String>,
    index: HashMap<String, usize>, bodies: Vec<Vec<u8>>, decisions: Vec<Decision>, fees: Vec<i32> }

impl Plain {
    fn new(d: &Data) -> Self {
        Plain { books: HashMap::new(), pos: HashMap::new(), last: HashMap::new(),
            names: d.tickers.iter().cloned().zip(d.names.iter().cloned()).collect(),
            index: d.tickers.iter().cloned().enumerate().map(|(i, t)| (t, i)).collect(),
            bodies: vec![], decisions: vec![], fees: (0..=1000).map(fee_k).collect() }
    }
    fn on_event(&mut self, seq: i64, ts: i64, ticker: &str, input: &Books) {
        self.books.insert(ticker.to_string(), input.clone());
        if let Some(l) = self.last.get(ticker) { if ts - l < COOLDOWN_US { return; } }
        let b = &self.books[ticker];
        let p = *self.pos.get(ticker).unwrap_or(&0);
        let (kbp, kbs) = cols(&b.kb); let (kap, kas) = cols(&b.ka); let (pbp, pbs) = cols(&b.pb); let (pap, pas) = cols(&b.pa);
        for direction in 1..=2 {
            let cap = if direction == 1 { MAX_QTY.min(POS_LIMIT - p) } else { MAX_QTY.min(POS_LIMIT + p) } * 100;
            if cap <= 0 { continue; }
            let (qty, s, bb) = if direction == 1 { walk(&kbp, &kbs, &pap, &pas, cap, true, &self.fees) } else { walk(&pbp, &pbs, &kap, &kas, cap, false, &self.fees) };
            let n = qty / 100;
            if n < 1 { continue; }
            let (kp, pp) = if direction == 1 { (s, bb) } else { (bb, s) };
            let k = serde_json::json!({"ticker": ticker, "action": if direction == 1 { "sell" } else { "buy" }, "side": "yes", "count": n, "type": "limit",
                "yes_price_dollars": format!("0.{:03}", kp), "time_in_force": "immediate_or_cancel", "client_order_id": format!("b-{}-k", seq)});
            let q = serde_json::json!({"marketSlug": self.names[ticker], "intent": if direction == 1 { "BUY_LONG" } else { "SELL_LONG" },
                "price": {"value": format!("0.{:03}", pp), "currency": "USD"}, "quantity": n, "tif": "IOC", "clientOrderId": format!("b-{}-p", seq)});
            self.bodies.push(serde_json::to_vec(&k).unwrap());
            self.bodies.push(serde_json::to_vec(&q).unwrap());
            self.pos.insert(ticker.to_string(), p + if direction == 1 { n } else { -n });
            self.last.insert(ticker.to_string(), ts);
            self.decisions.push(Decision { seq, market: self.index[ticker], direction, n, kp, pp });
            return;
        }
    }
}

// ------------------------------------------------------------ dod: flat arrays, pre-built order bytes
const K_MID: &[u8] = b",\"type\":\"limit\",\"yes_price_dollars\":\"0.";
const K_TAIL: &[u8] = b"\",\"time_in_force\":\"immediate_or_cancel\",\"client_order_id\":\"b-";
const P_MID: &[u8] = b"\",\"currency\":\"USD\"},\"quantity\":";
const P_TAIL: &[u8] = b",\"tif\":\"IOC\",\"clientOrderId\":\"b-";

struct Dod { state: Vec<i32>, pos: Vec<i32>, last: Vec<i64>, fees: Vec<i32>, k_pre: [Vec<Vec<u8>>; 2], p_pre: [Vec<Vec<u8>>; 2],
    bodies: Vec<Vec<u8>>, decisions: Vec<Decision>, orders: i64 }

fn put_int(out: &mut Vec<u8>, mut v: i64) {
    let mut tmp = [0u8; 20]; let mut k = 0;
    loop { tmp[k] = b'0' + (v % 10) as u8; k += 1; v /= 10; if v == 0 { break; } }
    while k > 0 { k -= 1; out.push(tmp[k]); }
}
fn put3(out: &mut Vec<u8>, p: i32) { out.extend_from_slice(&[b'0' + (p / 100) as u8, b'0' + (p / 10 % 10) as u8, b'0' + (p % 10) as u8]); }

impl Dod {
    fn new(d: &Data) -> Self {
        let m = d.tickers.len();
        let mk = |a: &str| d.tickers.iter().map(|t| format!("{{\"ticker\":\"{}\",\"action\":\"{}\",\"side\":\"yes\",\"count\":", t, a).into_bytes()).collect::<Vec<_>>();
        let mp = |a: &str| d.names.iter().map(|nm| format!("{{\"marketSlug\":\"{}\",\"intent\":\"{}\",\"price\":{{\"value\":\"0.", nm, a).into_bytes()).collect::<Vec<_>>();
        Dod { state: vec![0; m * STRIDE], pos: vec![0; m], last: vec![i64::MIN / 2; m], fees: (0..=1000).map(fee_k).collect(),
            k_pre: [mk("sell"), mk("buy")], p_pre: [mp("BUY_LONG"), mp("SELL_LONG")],
            bodies: Vec::with_capacity(4096), decisions: Vec::with_capacity(2048), orders: 0 }
    }
    #[inline]
    fn on_event(&mut self, seq: i64, ts: i64, m: usize, book: &[i32]) {
        let st = &mut self.state[m * STRIDE..(m + 1) * STRIDE];
        st.copy_from_slice(book);
        if ts - self.last[m] < COOLDOWN_US { return; }
        let p = self.pos[m];
        for direction in 1..=2 {
            let cap = if direction == 1 { MAX_QTY.min(POS_LIMIT - p) } else { MAX_QTY.min(POS_LIMIT + p) } * 100;
            if cap <= 0 { continue; }
            let (so, bo) = if direction == 1 { (0, 30) } else { (20, 10) };
            let (s, b) = (&st[so..so + 10], &st[bo..bo + 10]);
            let sp: [i32; LEVELS] = std::array::from_fn(|x| s[2 * x]); let ss: [i32; LEVELS] = std::array::from_fn(|x| s[2 * x + 1]);
            let bp: [i32; LEVELS] = std::array::from_fn(|x| b[2 * x]); let bs: [i32; LEVELS] = std::array::from_fn(|x| b[2 * x + 1]);
            let (qty, ws, wb) = walk(&sp, &ss, &bp, &bs, cap, direction == 1, &self.fees);
            let n = qty / 100;
            if n < 1 { continue; }
            let (kp, pp) = if direction == 1 { (ws, wb) } else { (wb, ws) };
            let dd = (direction - 1) as usize;
            let mut k = Vec::with_capacity(200);
            k.extend_from_slice(&self.k_pre[dd][m]); put_int(&mut k, n as i64); k.extend_from_slice(K_MID); put3(&mut k, kp);
            k.extend_from_slice(K_TAIL); put_int(&mut k, seq); k.extend_from_slice(b"-k\"}");
            let mut q = Vec::with_capacity(200);
            q.extend_from_slice(&self.p_pre[dd][m]); put3(&mut q, pp); q.extend_from_slice(P_MID); put_int(&mut q, n as i64);
            q.extend_from_slice(P_TAIL); put_int(&mut q, seq); q.extend_from_slice(b"-p\"}");
            self.bodies.push(k); self.bodies.push(q);
            self.pos[m] = p + if direction == 1 { n } else { -n };
            self.last[m] = ts; self.orders += 2;
            self.decisions.push(Decision { seq, market: m, direction, n, kp, pp });
            return;
        }
    }
}

// ------------------------------------------------------------ lock-free single-producer ring
struct Spsc { buf: Vec<std::cell::UnsafeCell<(i64, i64)>>, mask: usize, head: AtomicUsize, tail: AtomicUsize }
unsafe impl Sync for Spsc {}
impl Spsc {
    fn new(pow2: usize) -> Self { Spsc { buf: (0..pow2).map(|_| std::cell::UnsafeCell::new((0, 0))).collect(), mask: pow2 - 1, head: AtomicUsize::new(0), tail: AtomicUsize::new(0) } }
    fn push(&self, v: (i64, i64)) -> bool {
        let t = self.tail.load(Ordering::Relaxed);
        if t - self.head.load(Ordering::Acquire) == self.buf.len() { return false; }
        unsafe { *self.buf[t & self.mask].get() = v; }
        self.tail.store(t + 1, Ordering::Release); true
    }
    fn pop(&self) -> Option<(i64, i64)> {
        let h = self.head.load(Ordering::Relaxed);
        if h == self.tail.load(Ordering::Acquire) { return None; }
        let v = unsafe { *self.buf[h & self.mask].get() };
        self.head.store(h + 1, Ordering::Release); Some(v)
    }
}

fn checksum(bodies: &[Vec<u8>], ds: &[Decision], d: &Data) -> String {
    let mut h: u64 = 0xcbf29ce484222325;
    let mut add = |b: &[u8]| for x in b { h ^= *x as u64; h = h.wrapping_mul(0x100000001b3); };
    for b in bodies { add(b); }
    for x in ds { add(format!("{},{},{},{},{},{};", x.seq, d.tickers[x.market], x.direction, x.n, x.kp, x.pp).as_bytes()); }
    format!("{:016x}", h)
}

fn pct(v: &mut Vec<i64>) -> (i64, i64, i64, i64) {
    v.sort_unstable();
    let at = |q: f64| v[((q * v.len() as f64) as usize).min(v.len() - 1)];
    (at(0.5), at(0.99), at(0.999), *v.last().unwrap())
}

fn pace(start: Instant, i: usize) {
    let due = (i as i64) * (1_000_000_000 / PACE_PER_SECOND);
    while (start.elapsed().as_nanos() as i64) < due { std::hint::spin_loop(); }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let pattern = args.get(1).map(String::as_str).unwrap_or("dod").to_string();
    let limit: usize = args.get(2).and_then(|s| s.parse().ok()).unwrap_or(200_000);
    let d = Arc::new(load(limit));
    let n = d.ts.len();
    let epoch = Instant::now();
    let now = move || epoch.elapsed().as_nanos() as i64;
    let (ns_per, lat, bodies, ds): (f64, (i64, i64, i64, i64), Vec<Vec<u8>>, Vec<Decision>);
    match pattern.as_str() {
        "plain" => {
            let events: Vec<(String, Books)> = (0..n).map(|i| {
                let b = &d.book[i * STRIDE..(i + 1) * STRIDE];
                (d.tickers[d.mk[i] as usize].clone(), Books { kb: side(&b[0..10]), ka: side(&b[10..20]), pb: side(&b[20..30]), pa: side(&b[30..40]) })
            }).collect();
            let mut best = i64::MAX;
            for _ in 0..5 { let mut e = Plain::new(&d); let t0 = now(); for i in 0..n { e.on_event(i as i64, d.ts[i], &events[i].0, &events[i].1); } best = best.min(now() - t0); }
            let mut e = Plain::new(&d); let mut v = vec![0i64; n];
            for i in 0..n { let t0 = now(); e.on_event(i as i64, d.ts[i], &events[i].0, &events[i].1); v[i] = now() - t0; }
            ns_per = best as f64 / n as f64; lat = pct(&mut v); bodies = e.bodies; ds = e.decisions;
        }
        "dod" => {
            let mut best = i64::MAX;
            for _ in 0..5 { let mut e = Dod::new(&d); let t0 = now(); for i in 0..n { e.on_event(i as i64, d.ts[i], d.mk[i] as usize, &d.book[i * STRIDE..(i + 1) * STRIDE]); } best = best.min(now() - t0); }
            let mut e = Dod::new(&d); let mut v = vec![0i64; n];
            for i in 0..n { let t0 = now(); e.on_event(i as i64, d.ts[i], d.mk[i] as usize, &d.book[i * STRIDE..(i + 1) * STRIDE]); v[i] = now() - t0; }
            ns_per = best as f64 / n as f64; lat = pct(&mut v); bodies = e.bodies; ds = e.decisions;
        }
        "pipeline-block" | "pipeline-spin" => {
            let spin = pattern == "pipeline-spin";
            let ring = Arc::new(Spsc::new(1 << 16));
            let (tx, rx) = mpsc::channel::<(i64, i64)>();
            let (d2, r2) = (d.clone(), ring.clone());
            let worker = std::thread::spawn(move || {
                let mut e = Dod::new(&d2); let mut v = vec![0i64; n];
                for _ in 0..n {
                    let (i, sent) = if spin { loop { if let Some(x) = r2.pop() { break x; } std::hint::spin_loop(); } } else { rx.recv().unwrap() };
                    let i = i as usize;
                    e.on_event(i as i64, d2.ts[i], d2.mk[i] as usize, &d2.book[i * STRIDE..(i + 1) * STRIDE]);
                    v[i] = now() - sent;
                }
                (e, v)
            });
            let start = Instant::now(); let t0 = now();
            for i in 0..n {
                pace(start, i);
                let item = (i as i64, now());
                if spin { while !ring.push(item) { std::hint::spin_loop(); } } else { tx.send(item).unwrap(); }
            }
            let (e, mut v) = worker.join().unwrap();
            ns_per = (now() - t0) as f64 / n as f64; lat = pct(&mut v); bodies = e.bodies; ds = e.decisions;
        }
        "sharded" => {
            let run = |paced: bool| -> (i64, Vec<i64>, Vec<Decision>, Vec<Vec<u8>>) {
                let rings: Arc<Vec<Spsc>> = Arc::new((0..SHARDS).map(|_| Spsc::new(1 << 16)).collect());
                let stop = Arc::new(AtomicBool::new(false));
                let shared = Arc::new(AtomicI64::new(0));
                let handles: Vec<_> = (0..SHARDS).map(|k| {
                    let (d, rings, stop, shared) = (d.clone(), rings.clone(), stop.clone(), shared.clone());
                    std::thread::spawn(move || {
                        let mut e = Dod::new(&d); let mut lat: Vec<(usize, i64)> = Vec::new();
                        loop {
                            let item = match rings[k].pop() {
                                Some(x) => x,
                                None => { if !stop.load(Ordering::Acquire) { std::hint::spin_loop(); continue; }
                                          match rings[k].pop() { Some(x) => x, None => break } }
                            };
                            let i = item.0 as usize; let before = e.orders;
                            e.on_event(i as i64, d.ts[i], d.mk[i] as usize, &d.book[i * STRIDE..(i + 1) * STRIDE]);
                            if e.orders != before { shared.fetch_add(e.orders - before, Ordering::Relaxed); }
                            lat.push((i, now() - item.1));
                        }
                        (e, lat)
                    })
                }).collect();
                let start = Instant::now(); let t0 = now();
                for i in 0..n {
                    if paced { pace(start, i); }
                    let item = (i as i64, now());
                    while !rings[d.mk[i] as usize % SHARDS].push(item) { std::hint::spin_loop(); }
                }
                stop.store(true, Ordering::Release);
                let mut v = vec![0i64; n]; let mut all: Vec<(Decision, Vec<u8>, Vec<u8>)> = vec![];
                for h in handles {
                    let (e, lat) = h.join().unwrap();
                    for (i, ns) in lat { v[i] = ns; }
                    for (x, dec) in e.decisions.iter().enumerate() { all.push((*dec, e.bodies[2 * x].clone(), e.bodies[2 * x + 1].clone())); }
                }
                let elapsed = now() - t0;
                all.sort_by_key(|t| t.0.seq);
                let ds = all.iter().map(|t| t.0).collect();
                let bodies = all.into_iter().flat_map(|t| [t.1, t.2]).collect();
                (elapsed, v, ds, bodies)
            };
            let (fast, _, _, _) = run(false);
            let (_, mut v, dd, bb) = run(true);
            ns_per = fast as f64 / n as f64; lat = pct(&mut v); bodies = bb; ds = dd;
        }
        _ => panic!("unknown pattern"),
    }
    println!("{{\"language\": \"Rust\", \"pattern\": \"{}\", \"events\": {}, \"decisions\": {}, \"checksum\": \"{}\", \"ns_per_event\": {:.1}, \"p50_ns\": {}, \"p99_ns\": {}, \"p999_ns\": {}, \"max_ns\": {}}}",
        pattern, n, ds.len(), checksum(&bodies, &ds, &d), ns_per, lat.0, lat.1, lat.2, lat.3);
}
