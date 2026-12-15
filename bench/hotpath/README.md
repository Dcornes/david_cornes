# Hot-path benchmark: design patterns × languages

The trading bot's hot path (a new book arrives, check for an edge between the exchanges, decide, build both
orders) written the same way in several languages and designs, run on the same real recorded market data, so
the speed numbers compare like with like. Every run must make **exactly the same decisions with the same
order bytes** as the Python reference: `run_all.py` checks the checksum.

This is a model of the bot's check, not the bot itself: one simple cross-exchange rule, no network, no
signing. It measures what the language and the design cost, which is what a rewrite would change.

## The input

`export_events.py` takes one stretch of the recorder's books (`book_history`, dev database) into
`data/events.bin` (172 bytes an update: time, market, 5 levels of bids and asks on each exchange, prices in
mils, sizes in hundredths of a contract) and `data/markets.tsv`. Default: 8–9 PM CT on 2026-12-14, 581,548
updates across 234 markets (Bitcoin, NBA, college basketball, NFL, NHL). `data/` is Git-ignored: Kalshi's
data stays on this PC. The runs use the first 200,000 updates.

## The work (identical in every language)

For each update, in order (`seq` = its number):

1. **Keep the book:** copy the market's 40 book numbers into its own state.
2. **Cooldown:** skip if this market had an order less than 250 ms ago (by the update's time).
3. **Direction 1:** sell on Kalshi at its bids, buy on Polymarket at its asks. Walk both books best-first
   while a contract's edge `kalshi_bid - poly_ask - kalshi_fee(kalshi_bid)` is at least 5 mils (0.5¢), up to
   5 contracts and a position of +20. Kalshi's fee: `ceil(0.07 × p × (1 − p))` a contract, in mils.
4. **Direction 2** (if 1 found nothing): buy on Kalshi at its asks, sell on Polymarket at its bids, the fee on
   the Kalshi ask, position down to −20.
5. **Decide:** whole contracts only (at least 1). Build both order bodies as JSON (exact bytes below), update
   the position and the market's last-order time, keep the decision.

Kalshi: `{"ticker":"<T>","action":"sell|buy","side":"yes","count":N,"type":"limit","yes_price_dollars":"0.PPP","time_in_force":"immediate_or_cancel","client_order_id":"b-<seq>-k"}`
Polymarket: `{"marketSlug":"<name>","intent":"BUY_LONG|SELL_LONG","price":{"value":"0.PPP","currency":"USD"},"quantity":N,"tif":"IOC","clientOrderId":"b-<seq>-p"}`

Checksum: 64-bit FNV-1a over every body in order, then every decision as `seq,ticker,direction,n,kalshi_price,poly_price;`.

## The designs

| Design | What it is |
|---|---|
| `plain` | How the bot is written today: books in string-keyed maps of lists of (price, size), copied per update; orders built with the language's JSON serializer (or string building where there's none). |
| `dod` | Data-oriented: markets by number, books in one flat int array, fees looked up, each market's order bytes pre-built at start so an order only fills in count, price and id. |
| `pipeline-block` | A feed thread (standing in for the websocket reader) hands each update to a strategy thread over a queue that sleeps when empty. Fed at 20,000 updates a second; latency = hand-over to decision done. |
| `pipeline-spin` | The same, but the strategy thread spins on a lock-free single-producer ring and never sleeps (a "hot loop"): fastest hand-over, one core always busy. |
| `sharded` | 4 strategy threads, each owning a quarter of the markets (a loop per instrument group), fed by one thread over lock-free rings; the order count is shared (an atomic). Throughput fed as fast as it goes; latency fed at 20,000 a second. |

Java and JavaScript have `plain` and `dod` only.

## Build and run

```
python export_events.py                                     # once
cl /O2 /GL /std:c++17 /EHsc cpp\bench.cpp /Fe:cpp\build\bench.exe /link /LTCG   (in a VS x64 prompt)
dotnet build csharp -c Release
javac -d java\build java\Bench.java
cargo build --release --manifest-path rust\Cargo.toml       (if Rust is installed)
python run_all.py                                           # results/results.md
```

**Never run while the auto trader is live:** the threaded designs keep several cores at 100%. `run_all.py`
refuses to.

Timing: each language's own monotonic clock (on Windows all of them are the same 100 ns QueryPerformanceCounter
underneath, so single-update latencies under ~0.2 µs are at the clock's resolution; the throughput figure is exact).
