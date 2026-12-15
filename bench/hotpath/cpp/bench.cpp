// The hot-path benchmark in C++ (C++17, MSVC): the same rules as ../python/bench.py (the reference), see
// ../README.md. Usage: bench.exe <pattern> [events]   pattern: plain | dod | pipeline-block | pipeline-spin | sharded
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <fstream>
#include <immintrin.h>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

using namespace std;
using Clock = chrono::steady_clock;

constexpr int LEVELS = 5, STRIDE = 4 * LEVELS * 2, EDGE_MIN = 5, MAX_QTY = 5, POS_LIMIT = 20, SHARDS = 4;
constexpr int64_t COOLDOWN_US = 250000, PACE_PER_SECOND = 20000;

static inline int64_t now_ns() { return chrono::duration_cast<chrono::nanoseconds>(Clock::now().time_since_epoch()).count(); }
static inline int fee_k(int p) { return (70 * p * (1000 - p) + 999999) / 1000000; }

struct Data {
    vector<int64_t> ts; vector<int32_t> mk; vector<int32_t> book;
    vector<string> tickers, names;
};

static Data load(size_t limit) {
    Data d;
    const string dir = "../data/";
    ifstream f(dir + "events.bin", ios::binary);
    const size_t rec = 12 + STRIDE * 4;
    f.seekg(0, ios::end); size_t total = (size_t)f.tellg() / rec; f.seekg(0);
    size_t n = min(limit, total);
    vector<char> raw(n * rec);
    f.read(raw.data(), raw.size());
    d.ts.resize(n); d.mk.resize(n); d.book.resize(n * STRIDE);
    for (size_t i = 0; i < n; i++) {
        memcpy(&d.ts[i], &raw[i * rec], 8);
        memcpy(&d.mk[i], &raw[i * rec + 8], 4);
        memcpy(&d.book[i * STRIDE], &raw[i * rec + 12], STRIDE * 4);
    }
    ifstream m(dir + "markets.tsv");
    string line;
    while (getline(m, line)) {
        size_t a = line.find('\t'), b = line.find('\t', a + 1);
        d.tickers.push_back(line.substr(a + 1, b - a - 1));
        d.names.push_back(line.substr(b + 1));
    }
    return d;
}

struct Decision { int64_t seq; int market; int direction, n, k_price, p_price; };

static string price3(int p) { char b[8]; snprintf(b, sizeof b, "%03d", p); return b; }

// ------------------------------------------------------------ plain: string-keyed maps, vectors, string building
struct Level { int price, size; };
struct Side { vector<Level> levels; };
struct Books { Side kb, ka, pb, pa; };

struct Plain {
    const Data& d;
    unordered_map<string, Books> books;
    unordered_map<string, int> pos;
    unordered_map<string, int64_t> last;
    unordered_map<string, string> names;
    vector<string> bodies; vector<Decision> decisions; int64_t orders = 0;
    unordered_map<string, int> index;
    explicit Plain(const Data& data) : d(data) {
        for (size_t i = 0; i < d.tickers.size(); i++) { names[d.tickers[i]] = d.names[i]; index[d.tickers[i]] = (int)i; }
    }
    static Side side(const int32_t* b) {
        Side s;
        for (int x = 0; x < LEVELS; x++) if (b[2 * x + 1] > 0) s.levels.push_back({b[2 * x], b[2 * x + 1]});
        return s;
    }
    static void cols(const Side& s, int* px, int* sz) {
        for (int x = 0; x < LEVELS; x++) { px[x] = x < (int)s.levels.size() ? s.levels[x].price : 0; sz[x] = x < (int)s.levels.size() ? s.levels[x].size : 0; }
    }
    void on_event(int64_t seq, int64_t ts, const string& ticker, const Books& in) {
        Books& b = books[ticker];
        b = in;  // copied, as the bot keeps its own books
        auto it = last.find(ticker);
        if (it != last.end() && ts - it->second < COOLDOWN_US) return;
        int p = pos[ticker];
        int kbp[LEVELS], kbs[LEVELS], kap[LEVELS], kas[LEVELS], pbp[LEVELS], pbs[LEVELS], pap[LEVELS], pas[LEVELS];
        cols(b.kb, kbp, kbs); cols(b.ka, kap, kas); cols(b.pb, pbp, pbs); cols(b.pa, pap, pas);
        for (int direction = 1; direction <= 2; direction++) {
            int cap = (direction == 1 ? min(MAX_QTY, POS_LIMIT - p) : min(MAX_QTY, POS_LIMIT + p)) * 100;
            if (cap <= 0) continue;
            const int *sp = direction == 1 ? kbp : pbp, *ss = direction == 1 ? kbs : pbs;
            const int *bp = direction == 1 ? pap : kap, *bs = direction == 1 ? pas : kas;
            bool kalshi_sells = direction == 1;
            int i = 0, j = 0, rs = ss[0], rb = bs[0], qty = 0, s = 0, bb = 0;
            while (i < LEVELS && j < LEVELS && qty < cap && rs > 0 && rb > 0) {
                int x = sp[i], y = bp[j];
                if (x - y - (kalshi_sells ? fee_k(x) : fee_k(y)) < EDGE_MIN) break;
                int take = min(min(rs, rb), cap - qty);
                qty += take; rs -= take; rb -= take; s = x; bb = y;
                if (rs == 0) { i++; rs = i < LEVELS ? ss[i] : 0; }
                if (rb == 0) { j++; rb = j < LEVELS ? bs[j] : 0; }
            }
            int n = qty / 100;
            if (n < 1) continue;
            int kp = direction == 1 ? s : bb, pp = direction == 1 ? bb : s;
            string k = string("{\"ticker\":\"") + ticker + "\",\"action\":\"" + (direction == 1 ? "sell" : "buy") +
                       "\",\"side\":\"yes\",\"count\":" + to_string(n) + ",\"type\":\"limit\",\"yes_price_dollars\":\"0." + price3(kp) +
                       "\",\"time_in_force\":\"immediate_or_cancel\",\"client_order_id\":\"b-" + to_string(seq) + "-k\"}";
            string q = string("{\"marketSlug\":\"") + names[ticker] + "\",\"intent\":\"" + (direction == 1 ? "BUY_LONG" : "SELL_LONG") +
                       "\",\"price\":{\"value\":\"0." + price3(pp) + "\",\"currency\":\"USD\"},\"quantity\":" + to_string(n) +
                       ",\"tif\":\"IOC\",\"clientOrderId\":\"b-" + to_string(seq) + "-p\"}";
            bodies.push_back(move(k)); bodies.push_back(move(q));
            pos[ticker] = p + (direction == 1 ? n : -n);
            last[ticker] = ts; orders += 2;
            decisions.push_back({seq, index[ticker], direction, n, kp, pp});
            return;
        }
    }
};

// ------------------------------------------------------------ dod: flat arrays, pre-built order bytes
static inline char* put_int(char* out, int64_t v) {
    char tmp[24]; int k = 0;
    do { tmp[k++] = char('0' + v % 10); v /= 10; } while (v);
    while (k) *out++ = tmp[--k];
    return out;
}
static inline char* put(char* out, const string& s) { memcpy(out, s.data(), s.size()); return out + s.size(); }

struct Body { char bytes[200]; uint16_t len; };

struct Dod {
    const Data& d;
    vector<int32_t> state; vector<int> pos; vector<int64_t> last;
    vector<string> k_pre[2], p_pre[2];
    int fees[1001];
    vector<Body> bodies; vector<Decision> decisions; int64_t orders = 0;
    const string K_MID = ",\"type\":\"limit\",\"yes_price_dollars\":\"0.", K_TAIL = "\",\"time_in_force\":\"immediate_or_cancel\",\"client_order_id\":\"b-";
    const string P_MID = "\",\"currency\":\"USD\"},\"quantity\":", P_TAIL = ",\"tif\":\"IOC\",\"clientOrderId\":\"b-";
    explicit Dod(const Data& data) : d(data), state(data.tickers.size() * STRIDE), pos(data.tickers.size()), last(data.tickers.size(), INT64_MIN / 2) {
        const char* ka[2] = {"sell", "buy"}; const char* pa[2] = {"BUY_LONG", "SELL_LONG"};
        for (int x = 0; x < 2; x++) for (size_t m = 0; m < d.tickers.size(); m++) {
            k_pre[x].push_back("{\"ticker\":\"" + d.tickers[m] + "\",\"action\":\"" + ka[x] + "\",\"side\":\"yes\",\"count\":");
            p_pre[x].push_back("{\"marketSlug\":\"" + d.names[m] + "\",\"intent\":\"" + pa[x] + "\",\"price\":{\"value\":\"0.");
        }
        for (int p = 0; p <= 1000; p++) fees[p] = fee_k(p);
        bodies.reserve(4096); decisions.reserve(2048);
    }
    inline void on_event(int64_t seq, int64_t ts, int m, const int32_t* book) {
        int32_t* st = &state[(size_t)m * STRIDE];
        memcpy(st, book, STRIDE * 4);
        if (ts - last[m] < COOLDOWN_US) return;
        int p = pos[m];
        for (int direction = 1; direction <= 2; direction++) {
            int cap = (direction == 1 ? min(MAX_QTY, POS_LIMIT - p) : min(MAX_QTY, POS_LIMIT + p)) * 100;
            if (cap <= 0) continue;
            const int32_t* so = st + (direction == 1 ? 0 : 20);
            const int32_t* bo = st + (direction == 1 ? 30 : 10);
            bool kalshi_sells = direction == 1;
            int i = 0, j = 0, rs = so[1], rb = bo[1], qty = 0, s = 0, b = 0;
            while (i < LEVELS && j < LEVELS && qty < cap && rs > 0 && rb > 0) {
                int x = so[2 * i], y = bo[2 * j];
                if (x - y - (kalshi_sells ? fees[x] : fees[y]) < EDGE_MIN) break;
                int take = min(min(rs, rb), cap - qty);
                qty += take; rs -= take; rb -= take; s = x; b = y;
                if (rs == 0) { i++; rs = i < LEVELS ? so[2 * i + 1] : 0; }
                if (rb == 0) { j++; rb = j < LEVELS ? bo[2 * j + 1] : 0; }
            }
            int n = qty / 100;
            if (n < 1) continue;
            int kp = direction == 1 ? s : b, pp = direction == 1 ? b : s, dd = direction - 1;
            Body kb, pb;
            char* o = put(kb.bytes, k_pre[dd][m]); o = put_int(o, n); o = put(o, K_MID);
            *o++ = char('0' + kp / 100); *o++ = char('0' + kp / 10 % 10); *o++ = char('0' + kp % 10);
            o = put(o, K_TAIL); o = put_int(o, seq); memcpy(o, "-k\"}", 4); o += 4; kb.len = uint16_t(o - kb.bytes);
            o = put(pb.bytes, p_pre[dd][m]);
            *o++ = char('0' + pp / 100); *o++ = char('0' + pp / 10 % 10); *o++ = char('0' + pp % 10);
            o = put(o, P_MID); o = put_int(o, n); o = put(o, P_TAIL); o = put_int(o, seq); memcpy(o, "-p\"}", 4); o += 4; pb.len = uint16_t(o - pb.bytes);
            bodies.push_back(kb); bodies.push_back(pb);
            pos[m] = p + (direction == 1 ? n : -n); last[m] = ts; orders += 2;
            decisions.push_back({seq, m, direction, n, kp, pp});
            return;
        }
    }
};

// ------------------------------------------------------------ checksum and percentiles
struct Fnv {
    uint64_t h = 0xcbf29ce484222325ULL;
    void add(const char* p, size_t n) { for (size_t i = 0; i < n; i++) { h ^= (uint8_t)p[i]; h *= 0x100000001b3ULL; } }
    void add(const string& s) { add(s.data(), s.size()); }
};
static string checksum(const vector<string>& bodies, const vector<Decision>& ds, const Data& d) {
    Fnv f;
    for (auto& b : bodies) f.add(b);
    for (auto& x : ds) f.add(to_string(x.seq) + "," + d.tickers[x.market] + "," + to_string(x.direction) + "," + to_string(x.n) + "," + to_string(x.k_price) + "," + to_string(x.p_price) + ";");
    char out[24]; snprintf(out, sizeof out, "%016llx", (unsigned long long)f.h); return out;
}
static vector<string> as_strings(const vector<Body>& bodies) { vector<string> v; for (auto& b : bodies) v.emplace_back(b.bytes, b.len); return v; }

struct Pct { int64_t p50, p99, p999, mx; };
static Pct pct(vector<int64_t>& v) {
    sort(v.begin(), v.end());
    auto at = [&](double q) { return v[min(v.size() - 1, (size_t)(q * v.size()))]; };
    return {at(0.5), at(0.99), at(0.999), v.back()};
}

// ------------------------------------------------------------ queues
template <class T> struct Spsc {  // single producer, single consumer ring, lock-free
    vector<T> buf; size_t mask;
    alignas(64) atomic<size_t> head{0};
    alignas(64) atomic<size_t> tail{0};
    explicit Spsc(size_t pow2) : buf(pow2), mask(pow2 - 1) {}
    bool push(const T& v) {
        size_t t = tail.load(memory_order_relaxed);
        if (t - head.load(memory_order_acquire) == buf.size()) return false;
        buf[t & mask] = v; tail.store(t + 1, memory_order_release); return true;
    }
    bool pop(T& v) {
        size_t h = head.load(memory_order_relaxed);
        if (h == tail.load(memory_order_acquire)) return false;
        v = buf[h & mask]; head.store(h + 1, memory_order_release); return true;
    }
};
template <class T> struct Blocking {
    mutex mu; condition_variable cv; deque<T> q;
    void push(const T& v) { { lock_guard<mutex> g(mu); q.push_back(v); } cv.notify_one(); }
    T pop() { unique_lock<mutex> g(mu); cv.wait(g, [&] { return !q.empty(); }); T v = q.front(); q.pop_front(); return v; }
};
struct Item { int64_t i, sent; };

static void pace(int64_t start, int64_t i) {
    int64_t due = start + i * (1000000000LL / PACE_PER_SECOND);
    while (now_ns() < due) _mm_pause();
}

int main(int argc, char** argv) {
    string pattern = argc > 1 ? argv[1] : "dod";
    size_t limit = argc > 2 ? (size_t)atoll(argv[2]) : 200000;
    Data d = load(limit);
    size_t n = d.ts.size();
    double ns_per = 0; Pct lat{}; string sum; size_t decisions = 0;
    if (pattern == "plain") {
        vector<pair<string, Books>> events(n);  // as the bot holds them after decoding: per market name, lists of levels
        for (size_t i = 0; i < n; i++) {
            const int32_t* b = &d.book[i * STRIDE];
            events[i] = {d.tickers[d.mk[i]], Books{Plain::side(b), Plain::side(b + 10), Plain::side(b + 20), Plain::side(b + 30)}};
        }
        int64_t best = INT64_MAX;
        for (int r = 0; r < 5; r++) {
            Plain e(d); int64_t t0 = now_ns();
            for (size_t i = 0; i < n; i++) e.on_event((int64_t)i, d.ts[i], events[i].first, events[i].second);
            best = min(best, now_ns() - t0);
        }
        Plain e(d); vector<int64_t> v(n);
        for (size_t i = 0; i < n; i++) { int64_t t0 = now_ns(); e.on_event((int64_t)i, d.ts[i], events[i].first, events[i].second); v[i] = now_ns() - t0; }
        ns_per = double(best) / n; lat = pct(v); sum = checksum(e.bodies, e.decisions, d); decisions = e.decisions.size();
    } else if (pattern == "dod") {
        int64_t best = INT64_MAX;
        for (int r = 0; r < 5; r++) {
            Dod e(d); int64_t t0 = now_ns();
            for (size_t i = 0; i < n; i++) e.on_event((int64_t)i, d.ts[i], d.mk[i], &d.book[i * STRIDE]);
            best = min(best, now_ns() - t0);
        }
        Dod e(d); vector<int64_t> v(n);
        for (size_t i = 0; i < n; i++) { int64_t t0 = now_ns(); e.on_event((int64_t)i, d.ts[i], d.mk[i], &d.book[i * STRIDE]); v[i] = now_ns() - t0; }
        ns_per = double(best) / n; lat = pct(v); sum = checksum(as_strings(e.bodies), e.decisions, d); decisions = e.decisions.size();
    } else if (pattern == "pipeline-spin" || pattern == "pipeline-block") {
        bool spin = pattern == "pipeline-spin";
        Dod e(d); vector<int64_t> v(n);
        Spsc<Item> ring(1 << 16); Blocking<Item> bq;
        thread worker([&] {
            for (size_t got = 0; got < n; got++) {
                Item it;
                if (spin) { while (!ring.pop(it)) _mm_pause(); } else it = bq.pop();
                e.on_event(it.i, d.ts[it.i], d.mk[it.i], &d.book[it.i * STRIDE]);
                v[it.i] = now_ns() - it.sent;
            }
        });
        int64_t start = now_ns();
        for (size_t i = 0; i < n; i++) {
            pace(start, (int64_t)i);
            Item it{(int64_t)i, now_ns()};
            if (spin) { while (!ring.push(it)) _mm_pause(); } else bq.push(it);
        }
        worker.join();
        ns_per = double(now_ns() - start) / n; lat = pct(v); sum = checksum(as_strings(e.bodies), e.decisions, d); decisions = e.decisions.size();
    } else if (pattern == "sharded") {
        auto run = [&](bool paced, vector<int64_t>& v, vector<Decision>& ds, vector<string>& bodies) {
            vector<Dod*> es; vector<Spsc<Item>*> rings;
            for (int k = 0; k < SHARDS; k++) { es.push_back(new Dod(d)); rings.push_back(new Spsc<Item>(1 << 16)); }
            atomic<int64_t> shared_orders{0}; atomic<bool> stop{false};
            vector<thread> ws;
            for (int k = 0; k < SHARDS; k++) ws.emplace_back([&, k] {
                Item it; Dod& e = *es[k];
                for (;;) {
                    if (!rings[k]->pop(it)) {
                        if (!stop.load(memory_order_acquire)) { _mm_pause(); continue; }
                        if (!rings[k]->pop(it)) return;  // stopped, and nothing left
                    }
                    int64_t before = e.orders;
                    e.on_event(it.i, d.ts[it.i], d.mk[it.i], &d.book[it.i * STRIDE]);
                    if (e.orders != before) shared_orders.fetch_add(e.orders - before, memory_order_relaxed);
                    v[it.i] = now_ns() - it.sent;
                }
            });
            int64_t start = now_ns();
            for (size_t i = 0; i < n; i++) {
                if (paced) pace(start, (int64_t)i);
                Item it{(int64_t)i, now_ns()};
                while (!rings[d.mk[i] % SHARDS]->push(it)) _mm_pause();
            }
            stop.store(true, memory_order_release);
            for (auto& w : ws) w.join();
            int64_t elapsed = now_ns() - start;
            vector<tuple<Decision, Body, Body>> all;
            for (auto* e : es) for (size_t x = 0; x < e->decisions.size(); x++) all.emplace_back(e->decisions[x], e->bodies[2 * x], e->bodies[2 * x + 1]);
            sort(all.begin(), all.end(), [](auto& a, auto& b) { return get<0>(a).seq < get<0>(b).seq; });
            ds.clear(); bodies.clear();
            for (auto& t : all) { ds.push_back(get<0>(t)); bodies.emplace_back(get<1>(t).bytes, get<1>(t).len); bodies.emplace_back(get<2>(t).bytes, get<2>(t).len); }
            for (int k = 0; k < SHARDS; k++) { delete es[k]; delete rings[k]; }
            return elapsed;
        };
        vector<int64_t> v(n); vector<Decision> ds; vector<string> bodies;
        int64_t fast = run(false, v, ds, bodies);
        run(true, v, ds, bodies);
        ns_per = double(fast) / n; lat = pct(v); sum = checksum(bodies, ds, d); decisions = ds.size();
    } else { fprintf(stderr, "unknown pattern\n"); return 2; }
    printf("{\"language\": \"C++ (MSVC 19.29)\", \"pattern\": \"%s\", \"events\": %zu, \"decisions\": %zu, \"checksum\": \"%s\", \"ns_per_event\": %.1f, \"p50_ns\": %lld, \"p99_ns\": %lld, \"p999_ns\": %lld, \"max_ns\": %lld}\n",
           pattern.c_str(), n, decisions, sum.c_str(), ns_per, (long long)lat.p50, (long long)lat.p99, (long long)lat.p999, (long long)lat.mx);
}
