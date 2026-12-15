// The hot-path benchmark in C# (.NET 6): the same rules as ../python/bench.py (the reference), see ../README.md.
// dotnet run -c Release -- <pattern> [events]   pattern: plain | dod | pipeline-block | pipeline-spin | sharded
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading;

static class C
{
    public const int LEVELS = 5, STRIDE = 4 * LEVELS * 2, EDGE_MIN = 5, MAX_QTY = 5, POS_LIMIT = 20, SHARDS = 4;
    public const long COOLDOWN_US = 250000, PACE_PER_SECOND = 20000;
    public static readonly double NsPerTick = 1e9 / Stopwatch.Frequency;
    public static long Now() => (long)(Stopwatch.GetTimestamp() * NsPerTick);
    public static int FeeK(int p) => (70 * p * (1000 - p) + 999999) / 1000000;
}

record Decision(long Seq, int Market, int Direction, int N, int KPrice, int PPrice);

class Data
{
    public long[] Ts = null!; public int[] Mk = null!; public int[] Book = null!;
    public string[] Tickers = null!, Names = null!;
    public static Data Load(int limit)
    {
        var dir = Path.Combine(AppContext.BaseDirectory, "..", "..", "..", "..", "data");
        if (!Directory.Exists(dir)) dir = Path.Combine("..", "data");
        var raw = File.ReadAllBytes(Path.Combine(dir, "events.bin"));
        int rec = 12 + C.STRIDE * 4, n = Math.Min(limit, raw.Length / rec);
        var d = new Data { Ts = new long[n], Mk = new int[n], Book = new int[n * C.STRIDE] };
        for (int i = 0; i < n; i++)
        {
            d.Ts[i] = BitConverter.ToInt64(raw, i * rec);
            d.Mk[i] = BitConverter.ToInt32(raw, i * rec + 8);
            Buffer.BlockCopy(raw, i * rec + 12, d.Book, i * C.STRIDE * 4, C.STRIDE * 4);
        }
        var lines = File.ReadAllLines(Path.Combine(dir, "markets.tsv"), Encoding.UTF8);
        d.Tickers = lines.Select(l => l.Split('\t')[1]).ToArray();
        d.Names = lines.Select(l => l.Split('\t')[2]).ToArray();
        return d;
    }
}

interface IEngine { List<byte[]> Bodies { get; } List<Decision> Decisions { get; } long Orders { get; } }

// ------------------------------------------------------------ plain: string-keyed dictionaries, lists, JSON serializer
class Plain : IEngine
{
    public record Level(int Price, int Size);
    public class Books { public List<Level> Kb = new(), Ka = new(), Pb = new(), Pa = new(); }
    readonly Data d;
    readonly Dictionary<string, Books> books = new();
    readonly Dictionary<string, int> pos = new(), index = new();
    readonly Dictionary<string, long> last = new();
    readonly Dictionary<string, string> names = new();
    public List<byte[]> Bodies { get; } = new();
    public List<Decision> Decisions { get; } = new();
    public long Orders { get; private set; }
    public Plain(Data data) { d = data; for (int i = 0; i < d.Tickers.Length; i++) { names[d.Tickers[i]] = d.Names[i]; index[d.Tickers[i]] = i; } }
    public static List<Level> Side(int[] b, int o)
    {
        var s = new List<Level>();
        for (int x = 0; x < C.LEVELS; x++) if (b[o + 2 * x + 1] > 0) s.Add(new Level(b[o + 2 * x], b[o + 2 * x + 1]));
        return s;
    }
    static (int[], int[]) Cols(List<Level> s)
    {
        var px = new int[C.LEVELS]; var sz = new int[C.LEVELS];
        for (int x = 0; x < s.Count && x < C.LEVELS; x++) { px[x] = s[x].Price; sz[x] = s[x].Size; }
        return (px, sz);
    }
    public void OnEvent(long seq, long ts, string ticker, Books input)
    {
        var b = new Books { Kb = new(input.Kb), Ka = new(input.Ka), Pb = new(input.Pb), Pa = new(input.Pa) };
        books[ticker] = b;
        if (last.TryGetValue(ticker, out var lt) && ts - lt < C.COOLDOWN_US) return;
        pos.TryGetValue(ticker, out var p);
        var (kbp, kbs) = Cols(b.Kb); var (kap, kas) = Cols(b.Ka); var (pbp, pbs) = Cols(b.Pb); var (pap, pas) = Cols(b.Pa);
        for (int direction = 1; direction <= 2; direction++)
        {
            int cap = (direction == 1 ? Math.Min(C.MAX_QTY, C.POS_LIMIT - p) : Math.Min(C.MAX_QTY, C.POS_LIMIT + p)) * 100;
            if (cap <= 0) continue;
            int[] sp = direction == 1 ? kbp : pbp, ss = direction == 1 ? kbs : pbs, bp = direction == 1 ? pap : kap, bs = direction == 1 ? pas : kas;
            bool kalshiSells = direction == 1;
            int i = 0, j = 0, rs = ss[0], rb = bs[0], qty = 0, s = 0, bb = 0;
            while (i < C.LEVELS && j < C.LEVELS && qty < cap && rs > 0 && rb > 0)
            {
                int x = sp[i], y = bp[j];
                if (x - y - (kalshiSells ? C.FeeK(x) : C.FeeK(y)) < C.EDGE_MIN) break;
                int take = Math.Min(Math.Min(rs, rb), cap - qty);
                qty += take; rs -= take; rb -= take; s = x; bb = y;
                if (rs == 0) { i++; rs = i < C.LEVELS ? ss[i] : 0; }
                if (rb == 0) { j++; rb = j < C.LEVELS ? bs[j] : 0; }
            }
            int n = qty / 100;
            if (n < 1) continue;
            int kp = direction == 1 ? s : bb, pp = direction == 1 ? bb : s;
            var kalshi = new Dictionary<string, object> {
                ["ticker"] = ticker, ["action"] = direction == 1 ? "sell" : "buy", ["side"] = "yes", ["count"] = n, ["type"] = "limit",
                ["yes_price_dollars"] = "0." + kp.ToString("D3"), ["time_in_force"] = "immediate_or_cancel", ["client_order_id"] = $"b-{seq}-k" };
            var poly = new Dictionary<string, object> {
                ["marketSlug"] = names[ticker], ["intent"] = direction == 1 ? "BUY_LONG" : "SELL_LONG",
                ["price"] = new Dictionary<string, object> { ["value"] = "0." + pp.ToString("D3"), ["currency"] = "USD" },
                ["quantity"] = n, ["tif"] = "IOC", ["clientOrderId"] = $"b-{seq}-p" };
            Bodies.Add(JsonSerializer.SerializeToUtf8Bytes(kalshi, Json.Options));
            Bodies.Add(JsonSerializer.SerializeToUtf8Bytes(poly, Json.Options));
            pos[ticker] = p + (direction == 1 ? n : -n); last[ticker] = ts; Orders += 2;
            Decisions.Add(new Decision(seq, index[ticker], direction, n, kp, pp));
            return;
        }
    }
}

static class Json { public static readonly JsonSerializerOptions Options = new() { Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping }; }

// ------------------------------------------------------------ dod: flat arrays, pre-built order bytes
class Dod : IEngine
{
    readonly int[] state; readonly int[] pos; readonly long[] last; readonly int[] fees = new int[1001];
    readonly byte[][][] kPre = new byte[2][][], pPre = new byte[2][][];
    static readonly byte[] KMid = Encoding.ASCII.GetBytes(",\"type\":\"limit\",\"yes_price_dollars\":\"0."),
        KTail = Encoding.ASCII.GetBytes("\",\"time_in_force\":\"immediate_or_cancel\",\"client_order_id\":\"b-"),
        PMid = Encoding.ASCII.GetBytes("\",\"currency\":\"USD\"},\"quantity\":"),
        PTail = Encoding.ASCII.GetBytes(",\"tif\":\"IOC\",\"clientOrderId\":\"b-"),
        KEnd = Encoding.ASCII.GetBytes("-k\"}"), PEnd = Encoding.ASCII.GetBytes("-p\"}");
    public List<byte[]> Bodies { get; } = new(4096);
    public List<Decision> Decisions { get; } = new(2048);
    public long Orders { get; private set; }
    readonly byte[] scratch = new byte[256];
    public Dod(Data d)
    {
        int m = d.Tickers.Length;
        state = new int[m * C.STRIDE]; pos = new int[m]; last = Enumerable.Repeat(long.MinValue / 2, m).ToArray();
        string[] ka = { "sell", "buy" }, pa = { "BUY_LONG", "SELL_LONG" };
        for (int x = 0; x < 2; x++)
        {
            kPre[x] = d.Tickers.Select(t => Encoding.ASCII.GetBytes($"{{\"ticker\":\"{t}\",\"action\":\"{ka[x]}\",\"side\":\"yes\",\"count\":")).ToArray();
            pPre[x] = d.Names.Select(nm => Encoding.ASCII.GetBytes($"{{\"marketSlug\":\"{nm}\",\"intent\":\"{pa[x]}\",\"price\":{{\"value\":\"0.")).ToArray();
        }
        for (int p = 0; p <= 1000; p++) fees[p] = C.FeeK(p);
    }
    static int Put(byte[] o, int at, byte[] s) { Buffer.BlockCopy(s, 0, o, at, s.Length); return at + s.Length; }
    static int PutInt(byte[] o, int at, long v)
    {
        Span<byte> tmp = stackalloc byte[20]; int k = 0;
        do { tmp[k++] = (byte)('0' + v % 10); v /= 10; } while (v != 0);
        while (k > 0) o[at++] = tmp[--k];
        return at;
    }
    static int Put3(byte[] o, int at, int p) { o[at] = (byte)('0' + p / 100); o[at + 1] = (byte)('0' + p / 10 % 10); o[at + 2] = (byte)('0' + p % 10); return at + 3; }
    public void OnEvent(long seq, long ts, int m, int[] book, int off)
    {
        int b0 = m * C.STRIDE;
        Array.Copy(book, off, state, b0, C.STRIDE);
        if (ts - last[m] < C.COOLDOWN_US) return;
        int p = pos[m];
        for (int direction = 1; direction <= 2; direction++)
        {
            int cap = (direction == 1 ? Math.Min(C.MAX_QTY, C.POS_LIMIT - p) : Math.Min(C.MAX_QTY, C.POS_LIMIT + p)) * 100;
            if (cap <= 0) continue;
            int so = b0 + (direction == 1 ? 0 : 20), bo = b0 + (direction == 1 ? 30 : 10);
            bool kalshiSells = direction == 1;
            int i = 0, j = 0, rs = state[so + 1], rb = state[bo + 1], qty = 0, s = 0, b = 0;
            while (i < C.LEVELS && j < C.LEVELS && qty < cap && rs > 0 && rb > 0)
            {
                int x = state[so + 2 * i], y = state[bo + 2 * j];
                if (x - y - (kalshiSells ? fees[x] : fees[y]) < C.EDGE_MIN) break;
                int take = Math.Min(Math.Min(rs, rb), cap - qty);
                qty += take; rs -= take; rb -= take; s = x; b = y;
                if (rs == 0) { i++; rs = i < C.LEVELS ? state[so + 2 * i + 1] : 0; }
                if (rb == 0) { j++; rb = j < C.LEVELS ? state[bo + 2 * j + 1] : 0; }
            }
            int n = qty / 100;
            if (n < 1) continue;
            int kp = direction == 1 ? s : b, pp = direction == 1 ? b : s, dd = direction - 1;
            int at = Put(scratch, 0, kPre[dd][m]); at = PutInt(scratch, at, n); at = Put(scratch, at, KMid); at = Put3(scratch, at, kp);
            at = Put(scratch, at, KTail); at = PutInt(scratch, at, seq); at = Put(scratch, at, KEnd);
            Bodies.Add(scratch.AsSpan(0, at).ToArray());
            at = Put(scratch, 0, pPre[dd][m]); at = Put3(scratch, at, pp); at = Put(scratch, at, PMid); at = PutInt(scratch, at, n);
            at = Put(scratch, at, PTail); at = PutInt(scratch, at, seq); at = Put(scratch, at, PEnd);
            Bodies.Add(scratch.AsSpan(0, at).ToArray());
            pos[m] = p + (direction == 1 ? n : -n); last[m] = ts; Orders += 2;
            Decisions.Add(new Decision(seq, m, direction, n, kp, pp));
            return;
        }
    }
}

// ------------------------------------------------------------ queues
sealed class Spsc<T> where T : struct
{
    readonly T[] buf; readonly int mask;
    long head, tail;  // read and written with Volatile
    public Spsc(int pow2) { buf = new T[pow2]; mask = pow2 - 1; }
    public bool Push(T v)
    {
        long t = tail;
        if (t - Volatile.Read(ref head) == buf.Length) return false;
        buf[t & mask] = v; Volatile.Write(ref tail, t + 1); return true;
    }
    public bool Pop(out T v)
    {
        long h = head;
        if (h == Volatile.Read(ref tail)) { v = default; return false; }
        v = buf[h & mask]; Volatile.Write(ref head, h + 1); return true;
    }
}

struct Item { public long I, Sent; }

static class Program
{
    static (long, long, long, long) Pct(long[] v)
    {
        Array.Sort(v);
        long At(double q) => v[Math.Min(v.Length - 1, (int)(q * v.Length))];
        return (At(0.5), At(0.99), At(0.999), v[^1]);
    }
    static string Checksum(List<byte[]> bodies, List<Decision> ds, Data d)
    {
        ulong h = 0xcbf29ce484222325UL;
        void Add(byte[] b) { foreach (var x in b) { h ^= x; h *= 0x100000001b3UL; } }
        foreach (var b in bodies) Add(b);
        foreach (var x in ds) Add(Encoding.ASCII.GetBytes($"{x.Seq},{d.Tickers[x.Market]},{x.Direction},{x.N},{x.KPrice},{x.PPrice};"));
        return h.ToString("x16");
    }
    static void Pace(long start, long i) { long due = start + i * (1000000000L / C.PACE_PER_SECOND); while (C.Now() < due) Thread.SpinWait(10); }

    static void Main(string[] args)
    {
        string pattern = args.Length > 0 ? args[0] : "dod";
        int limit = args.Length > 1 ? int.Parse(args[1]) : 200000;
        var d = Data.Load(limit); int n = d.Ts.Length;
        double nsPer; (long, long, long, long) lat; List<byte[]> bodies; List<Decision> ds;
        if (pattern == "plain")
        {
            var events = new (string, Plain.Books)[n];
            for (int i = 0; i < n; i++)
            {
                int o = i * C.STRIDE;
                events[i] = (d.Tickers[d.Mk[i]], new Plain.Books { Kb = Plain.Side(d.Book, o), Ka = Plain.Side(d.Book, o + 10), Pb = Plain.Side(d.Book, o + 20), Pa = Plain.Side(d.Book, o + 30) });
            }
            long best = long.MaxValue;
            for (int r = 0; r < 5; r++) { var e0 = new Plain(d); long t0 = C.Now(); for (int i = 0; i < n; i++) e0.OnEvent(i, d.Ts[i], events[i].Item1, events[i].Item2); best = Math.Min(best, C.Now() - t0); }
            var e = new Plain(d); var v = new long[n];
            for (int i = 0; i < n; i++) { long t0 = C.Now(); e.OnEvent(i, d.Ts[i], events[i].Item1, events[i].Item2); v[i] = C.Now() - t0; }
            nsPer = (double)best / n; lat = Pct(v); bodies = e.Bodies; ds = e.Decisions;
        }
        else if (pattern == "dod")
        {
            long best = long.MaxValue;
            for (int r = 0; r < 5; r++) { var e0 = new Dod(d); long t0 = C.Now(); for (int i = 0; i < n; i++) e0.OnEvent(i, d.Ts[i], d.Mk[i], d.Book, i * C.STRIDE); best = Math.Min(best, C.Now() - t0); }
            var e = new Dod(d); var v = new long[n];
            for (int i = 0; i < n; i++) { long t0 = C.Now(); e.OnEvent(i, d.Ts[i], d.Mk[i], d.Book, i * C.STRIDE); v[i] = C.Now() - t0; }
            nsPer = (double)best / n; lat = Pct(v); bodies = e.Bodies; ds = e.Decisions;
        }
        else if (pattern.StartsWith("pipeline"))
        {
            bool spin = pattern.EndsWith("spin");
            var e = new Dod(d); var v = new long[n];
            var ring = new Spsc<Item>(1 << 16); var bq = new BlockingCollection<Item>(new ConcurrentQueue<Item>());
            var worker = new Thread(() =>
            {
                for (int got = 0; got < n; got++)
                {
                    Item it;
                    if (spin) { while (!ring.Pop(out it)) Thread.SpinWait(1); } else it = bq.Take();
                    e.OnEvent(it.I, d.Ts[it.I], d.Mk[it.I], d.Book, (int)it.I * C.STRIDE);
                    v[it.I] = C.Now() - it.Sent;
                }
            });
            worker.Start();
            long start = C.Now();
            for (int i = 0; i < n; i++)
            {
                Pace(start, i);
                var it = new Item { I = i, Sent = C.Now() };
                if (spin) { while (!ring.Push(it)) Thread.SpinWait(1); } else bq.Add(it);
            }
            worker.Join();
            nsPer = (double)(C.Now() - start) / n; lat = Pct(v); bodies = e.Bodies; ds = e.Decisions;
        }
        else if (pattern == "sharded")
        {
            var v = new long[n];
            long Run(bool paced, out List<byte[]> outBodies, out List<Decision> outDs)
            {
                var es = Enumerable.Range(0, C.SHARDS).Select(_ => new Dod(d)).ToArray();
                var rings = Enumerable.Range(0, C.SHARDS).Select(_ => new Spsc<Item>(1 << 16)).ToArray();
                long shared = 0; int stop = 0;
                var ws = Enumerable.Range(0, C.SHARDS).Select(k => new Thread(() =>
                {
                    var e = es[k];
                    for (;;)
                    {
                        if (!rings[k].Pop(out var it)) { if (Volatile.Read(ref stop) == 1 && !rings[k].Pop(out it)) return; if (it.Sent == 0) { Thread.SpinWait(1); continue; } }
                        long before = e.Orders;
                        e.OnEvent(it.I, d.Ts[it.I], d.Mk[it.I], d.Book, (int)it.I * C.STRIDE);
                        if (e.Orders != before) Interlocked.Add(ref shared, e.Orders - before);
                        v[it.I] = C.Now() - it.Sent;
                    }
                })).ToArray();
                foreach (var w in ws) w.Start();
                long start = C.Now();
                for (int i = 0; i < n; i++)
                {
                    if (paced) Pace(start, i);
                    var it = new Item { I = i, Sent = C.Now() };
                    while (!rings[d.Mk[i] % C.SHARDS].Push(it)) Thread.SpinWait(1);
                }
                Volatile.Write(ref stop, 1);
                foreach (var w in ws) w.Join();
                long elapsed = C.Now() - start;
                var all = es.SelectMany(e => e.Decisions.Select((x, idx) => (x, e.Bodies[2 * idx], e.Bodies[2 * idx + 1]))).OrderBy(t => t.x.Seq).ToList();
                outDs = all.Select(t => t.x).ToList();
                outBodies = all.SelectMany(t => new[] { t.Item2, t.Item3 }).ToList();
                return elapsed;
            }
            long fast = Run(false, out _, out _);
            Run(true, out bodies, out ds);
            nsPer = (double)fast / n; lat = Pct(v);
        }
        else throw new ArgumentException("unknown pattern");
        Console.WriteLine($"{{\"language\": \"C# (.NET 6)\", \"pattern\": \"{pattern}\", \"events\": {n}, \"decisions\": {ds.Count}, \"checksum\": \"{Checksum(bodies, ds, d)}\", \"ns_per_event\": {nsPer:F1}, \"p50_ns\": {lat.Item1}, \"p99_ns\": {lat.Item2}, \"p999_ns\": {lat.Item3}, \"max_ns\": {lat.Item4}}}");
    }
}
