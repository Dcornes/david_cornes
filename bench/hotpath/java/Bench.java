// The hot-path benchmark in Java 8: the same rules as ../python/bench.py (the reference), see ../README.md.
// javac -d build Bench.java && java -cp build Bench <plain|dod> [events]
import java.io.*;
import java.nio.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;

public class Bench {
    static final int LEVELS = 5, STRIDE = 4 * LEVELS * 2, EDGE_MIN = 5, MAX_QTY = 5, POS_LIMIT = 20;
    static final long COOLDOWN_US = 250000;
    static int feeK(int p) { return (70 * p * (1000 - p) + 999999) / 1000000; }

    static long[] ts; static int[] mk; static int[] book; static String[] tickers, names;

    static void load(int limit) throws IOException {
        byte[] raw = Files.readAllBytes(Paths.get("../data/events.bin"));
        int rec = 12 + STRIDE * 4, n = Math.min(limit, raw.length / rec);
        ByteBuffer bb = ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN);
        ts = new long[n]; mk = new int[n]; book = new int[n * STRIDE];
        for (int i = 0; i < n; i++) {
            ts[i] = bb.getLong(i * rec); mk[i] = bb.getInt(i * rec + 8);
            for (int x = 0; x < STRIDE; x++) book[i * STRIDE + x] = bb.getInt(i * rec + 12 + 4 * x);
        }
        List<String> lines = Files.readAllLines(Paths.get("../data/markets.tsv"), StandardCharsets.UTF_8);
        tickers = new String[lines.size()]; names = new String[lines.size()];
        for (int i = 0; i < lines.size(); i++) { String[] f = lines.get(i).split("\t"); tickers[i] = f[1]; names[i] = f[2]; }
    }

    static final class Decision { long seq; int market, direction, n, kp, pp;
        Decision(long s, int m, int d, int n, int k, int p) { seq = s; market = m; direction = d; this.n = n; kp = k; pp = p; } }

    // ------------------------------------------------------------ plain: string-keyed maps, lists, StringBuilder
    static final class Level { final int price, size; Level(int p, int s) { price = p; size = s; } }
    static final class Books { List<Level> kb, ka, pb, pa; }
    static List<Level> side(int o) {
        List<Level> s = new ArrayList<>();
        for (int x = 0; x < LEVELS; x++) if (book[o + 2 * x + 1] > 0) s.add(new Level(book[o + 2 * x], book[o + 2 * x + 1]));
        return s;
    }
    static final class Plain {
        Map<String, Books> books = new HashMap<>(); Map<String, Integer> pos = new HashMap<>(), index = new HashMap<>();
        Map<String, Long> last = new HashMap<>(); Map<String, String> nm = new HashMap<>();
        List<byte[]> bodies = new ArrayList<>(); List<Decision> decisions = new ArrayList<>(); long orders;
        Plain() { for (int i = 0; i < tickers.length; i++) { nm.put(tickers[i], names[i]); index.put(tickers[i], i); } }
        static int[][] cols(List<Level> s) {
            int[] px = new int[LEVELS], sz = new int[LEVELS];
            for (int x = 0; x < s.size() && x < LEVELS; x++) { px[x] = s.get(x).price; sz[x] = s.get(x).size; }
            return new int[][]{px, sz};
        }
        void onEvent(long seq, long t, String ticker, Books in) {
            Books b = new Books(); b.kb = new ArrayList<>(in.kb); b.ka = new ArrayList<>(in.ka); b.pb = new ArrayList<>(in.pb); b.pa = new ArrayList<>(in.pa);
            books.put(ticker, b);
            Long lt = last.get(ticker);
            if (lt != null && t - lt < COOLDOWN_US) return;
            int p = pos.getOrDefault(ticker, 0);
            int[][] kb = cols(b.kb), ka = cols(b.ka), pb = cols(b.pb), pa = cols(b.pa);
            for (int direction = 1; direction <= 2; direction++) {
                int cap = (direction == 1 ? Math.min(MAX_QTY, POS_LIMIT - p) : Math.min(MAX_QTY, POS_LIMIT + p)) * 100;
                if (cap <= 0) continue;
                int[] sp = direction == 1 ? kb[0] : pb[0], ss = direction == 1 ? kb[1] : pb[1], bp = direction == 1 ? pa[0] : ka[0], bs = direction == 1 ? pa[1] : ka[1];
                boolean kalshiSells = direction == 1;
                int i = 0, j = 0, rs = ss[0], rb = bs[0], qty = 0, s = 0, bb = 0;
                while (i < LEVELS && j < LEVELS && qty < cap && rs > 0 && rb > 0) {
                    int x = sp[i], y = bp[j];
                    if (x - y - (kalshiSells ? feeK(x) : feeK(y)) < EDGE_MIN) break;
                    int take = Math.min(Math.min(rs, rb), cap - qty);
                    qty += take; rs -= take; rb -= take; s = x; bb = y;
                    if (rs == 0) { i++; rs = i < LEVELS ? ss[i] : 0; }
                    if (rb == 0) { j++; rb = j < LEVELS ? bs[j] : 0; }
                }
                int n = qty / 100;
                if (n < 1) continue;
                int kp = direction == 1 ? s : bb, pp = direction == 1 ? bb : s;
                String k = new StringBuilder().append("{\"ticker\":\"").append(ticker).append("\",\"action\":\"").append(direction == 1 ? "sell" : "buy")
                    .append("\",\"side\":\"yes\",\"count\":").append(n).append(",\"type\":\"limit\",\"yes_price_dollars\":\"0.").append(String.format("%03d", kp))
                    .append("\",\"time_in_force\":\"immediate_or_cancel\",\"client_order_id\":\"b-").append(seq).append("-k\"}").toString();
                String q = new StringBuilder().append("{\"marketSlug\":\"").append(nm.get(ticker)).append("\",\"intent\":\"").append(direction == 1 ? "BUY_LONG" : "SELL_LONG")
                    .append("\",\"price\":{\"value\":\"0.").append(String.format("%03d", pp)).append("\",\"currency\":\"USD\"},\"quantity\":").append(n)
                    .append(",\"tif\":\"IOC\",\"clientOrderId\":\"b-").append(seq).append("-p\"}").toString();
                bodies.add(k.getBytes(StandardCharsets.UTF_8)); bodies.add(q.getBytes(StandardCharsets.UTF_8));
                pos.put(ticker, p + (direction == 1 ? n : -n)); last.put(ticker, t); orders += 2;
                decisions.add(new Decision(seq, index.get(ticker), direction, n, kp, pp));
                return;
            }
        }
    }

    // ------------------------------------------------------------ dod: flat arrays, pre-built order bytes
    static byte[] a(String s) { return s.getBytes(StandardCharsets.US_ASCII); }
    static final byte[] K_MID = a(",\"type\":\"limit\",\"yes_price_dollars\":\"0."), K_TAIL = a("\",\"time_in_force\":\"immediate_or_cancel\",\"client_order_id\":\"b-"),
        P_MID = a("\",\"currency\":\"USD\"},\"quantity\":"), P_TAIL = a(",\"tif\":\"IOC\",\"clientOrderId\":\"b-"), K_END = a("-k\"}"), P_END = a("-p\"}");
    static final class Dod {
        int[] state = new int[tickers.length * STRIDE], pos = new int[tickers.length], fees = new int[1001];
        long[] last = new long[tickers.length];
        byte[][][] kPre = new byte[2][tickers.length][], pPre = new byte[2][tickers.length][];
        byte[] scratch = new byte[256], tmp = new byte[20];
        List<byte[]> bodies = new ArrayList<>(4096); List<Decision> decisions = new ArrayList<>(2048); long orders;
        Dod() {
            Arrays.fill(last, Long.MIN_VALUE / 2);
            String[] ka = {"sell", "buy"}, pa = {"BUY_LONG", "SELL_LONG"};
            for (int x = 0; x < 2; x++) for (int m = 0; m < tickers.length; m++) {
                kPre[x][m] = a("{\"ticker\":\"" + tickers[m] + "\",\"action\":\"" + ka[x] + "\",\"side\":\"yes\",\"count\":");
                pPre[x][m] = a("{\"marketSlug\":\"" + names[m] + "\",\"intent\":\"" + pa[x] + "\",\"price\":{\"value\":\"0.");
            }
            for (int p = 0; p <= 1000; p++) fees[p] = feeK(p);
        }
        int put(int at, byte[] s) { System.arraycopy(s, 0, scratch, at, s.length); return at + s.length; }
        int putInt(int at, long v) { int k = 0; do { tmp[k++] = (byte) ('0' + v % 10); v /= 10; } while (v != 0); while (k > 0) scratch[at++] = tmp[--k]; return at; }
        int put3(int at, int p) { scratch[at] = (byte) ('0' + p / 100); scratch[at + 1] = (byte) ('0' + p / 10 % 10); scratch[at + 2] = (byte) ('0' + p % 10); return at + 3; }
        void onEvent(long seq, long t, int m, int off) {
            int b0 = m * STRIDE;
            System.arraycopy(book, off, state, b0, STRIDE);
            if (t - last[m] < COOLDOWN_US) return;
            int p = pos[m];
            for (int direction = 1; direction <= 2; direction++) {
                int cap = (direction == 1 ? Math.min(MAX_QTY, POS_LIMIT - p) : Math.min(MAX_QTY, POS_LIMIT + p)) * 100;
                if (cap <= 0) continue;
                int so = b0 + (direction == 1 ? 0 : 20), bo = b0 + (direction == 1 ? 30 : 10);
                boolean kalshiSells = direction == 1;
                int i = 0, j = 0, rs = state[so + 1], rb = state[bo + 1], qty = 0, s = 0, b = 0;
                while (i < LEVELS && j < LEVELS && qty < cap && rs > 0 && rb > 0) {
                    int x = state[so + 2 * i], y = state[bo + 2 * j];
                    if (x - y - (kalshiSells ? fees[x] : fees[y]) < EDGE_MIN) break;
                    int take = Math.min(Math.min(rs, rb), cap - qty);
                    qty += take; rs -= take; rb -= take; s = x; b = y;
                    if (rs == 0) { i++; rs = i < LEVELS ? state[so + 2 * i + 1] : 0; }
                    if (rb == 0) { j++; rb = j < LEVELS ? state[bo + 2 * j + 1] : 0; }
                }
                int n = qty / 100;
                if (n < 1) continue;
                int kp = direction == 1 ? s : b, pp = direction == 1 ? b : s, dd = direction - 1;
                int at = put(0, kPre[dd][m]); at = putInt(at, n); at = put(at, K_MID); at = put3(at, kp); at = put(at, K_TAIL); at = putInt(at, seq); at = put(at, K_END);
                bodies.add(Arrays.copyOf(scratch, at));
                at = put(0, pPre[dd][m]); at = put3(at, pp); at = put(at, P_MID); at = putInt(at, n); at = put(at, P_TAIL); at = putInt(at, seq); at = put(at, P_END);
                bodies.add(Arrays.copyOf(scratch, at));
                pos[m] = p + (direction == 1 ? n : -n); last[m] = t; orders += 2;
                decisions.add(new Decision(seq, m, direction, n, kp, pp));
                return;
            }
        }
    }

    static String checksum(List<byte[]> bodies, List<Decision> ds) {
        long h = 0xcbf29ce484222325L;
        for (byte[] b : bodies) for (byte x : b) { h ^= (x & 0xff); h *= 0x100000001b3L; }
        for (Decision x : ds) for (byte c : (x.seq + "," + tickers[x.market] + "," + x.direction + "," + x.n + "," + x.kp + "," + x.pp + ";").getBytes(StandardCharsets.US_ASCII)) { h ^= (c & 0xff); h *= 0x100000001b3L; }
        return String.format("%016x", h);
    }

    public static void main(String[] args) throws IOException {
        String pattern = args.length > 0 ? args[0] : "dod";
        load(args.length > 1 ? Integer.parseInt(args[1]) : 200000);
        int n = ts.length; long best = Long.MAX_VALUE; long[] v = new long[n];
        List<byte[]> bodies; List<Decision> ds;
        if (pattern.equals("plain")) {
            String[] tk = new String[n]; Books[] ev = new Books[n];
            for (int i = 0; i < n; i++) { int o = i * STRIDE; tk[i] = tickers[mk[i]]; Books b = new Books(); b.kb = side(o); b.ka = side(o + 10); b.pb = side(o + 20); b.pa = side(o + 30); ev[i] = b; }
            for (int r = 0; r < 5; r++) { Plain e = new Plain(); long t0 = System.nanoTime(); for (int i = 0; i < n; i++) e.onEvent(i, ts[i], tk[i], ev[i]); best = Math.min(best, System.nanoTime() - t0); }
            Plain e = new Plain();
            for (int i = 0; i < n; i++) { long t0 = System.nanoTime(); e.onEvent(i, ts[i], tk[i], ev[i]); v[i] = System.nanoTime() - t0; }
            bodies = e.bodies; ds = e.decisions;
        } else if (pattern.equals("dod")) {
            for (int r = 0; r < 5; r++) { Dod e = new Dod(); long t0 = System.nanoTime(); for (int i = 0; i < n; i++) e.onEvent(i, ts[i], mk[i], i * STRIDE); best = Math.min(best, System.nanoTime() - t0); }
            Dod e = new Dod();
            for (int i = 0; i < n; i++) { long t0 = System.nanoTime(); e.onEvent(i, ts[i], mk[i], i * STRIDE); v[i] = System.nanoTime() - t0; }
            bodies = e.bodies; ds = e.decisions;
        } else throw new IllegalArgumentException("Java has plain and dod only");
        Arrays.sort(v);
        System.out.printf("{\"language\": \"Java 8\", \"pattern\": \"%s\", \"events\": %d, \"decisions\": %d, \"checksum\": \"%s\", \"ns_per_event\": %.1f, \"p50_ns\": %d, \"p99_ns\": %d, \"p999_ns\": %d, \"max_ns\": %d}%n",
            pattern, n, ds.size(), checksum(bodies, ds), (double) best / n, v[n / 2], v[(int) (0.99 * n)], v[(int) (0.999 * n)], v[n - 1]);
    }
}
