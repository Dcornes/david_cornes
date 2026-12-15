# Hot-path benchmark results (200000 recorded book updates)

Times in microseconds (µs). Throughput: the whole replay's time divided by its updates (best of several runs; for sharded, fed as fast as it can take them). Latency: one update's handling (single-thread designs), or from the feed thread handing it over to its decision done (threaded designs, fed at 20,000 updates a second). Matches: the same decisions and order bytes as the Python reference.

## Plain: string-keyed maps, objects per level, JSON built per order (like the bot today)

| Language | µs per update | p50 | p99 | p99.9 | worst | Decisions | Matches |
|---|---:|---:|---:|---:|---:|---:|---|
| C++ (MSVC 19.29) | 0.21 | 0.20 | 0.70 | 1.40 | 260 | 136 | yes |
| C# (.NET 6) | 0.41 | 0.30 | 1.30 | 4.00 | 210 | 136 | yes |
| Rust | 0.43 | 0.40 | 1.20 | 4.70 | 167 | 136 | yes |
| JavaScript (Node 24.21.0) | 0.78 | 0.80 | 1.90 | 5.10 | 819 | 136 | yes |
| Python 3.12 | 7.00 | 7.30 | 12 | 22 | 1,164 | 136 | yes |

## Data-oriented: markets by number, books in flat int arrays, orders pre-built (only count/price/id filled in)

| Language | µs per update | p50 | p99 | p99.9 | worst | Decisions | Matches |
|---|---:|---:|---:|---:|---:|---:|---|
| C++ (MSVC 19.29) | 0.02 | 0.00 | 0.10 | 0.30 | 147 | 136 | yes |
| Rust | 0.03 | 0.10 | 0.10 | 0.50 | 8.90 | 136 | yes |
| C# (.NET 6) | 0.04 | 0.00 | 0.10 | 0.20 | 42 | 136 | yes |
| JavaScript (Node 24.21.0) | 0.11 | 0.20 | 0.30 | 1.90 | 292 | 136 | yes |
| Python 3.12 | 2.02 | 2.20 | 2.80 | 7.70 | 272 | 136 | yes |

## Pipeline, blocking: a feed thread hands each update to a strategy thread over a queue that sleeps when empty

| Language | µs per update | p50 | p99 | p99.9 | worst | Decisions | Matches |
|---|---:|---:|---:|---:|---:|---:|---|
| Python 3.12 | 50 | 20 | 79 | 125 | 271 | 136 | yes |
| C++ (MSVC 19.29) | 50 | 6.10 | 14 | 26 | 830 | 136 | yes |
| Rust | 50 | 8.40 | 18 | 61 | 333 | 136 | yes |
| C# (.NET 6) | 50 | 6.60 | 17 | 67 | 5,018 | 136 | yes |

## Pipeline, hot loop: the strategy thread spins on a lock-free ring, never sleeping

| Language | µs per update | p50 | p99 | p99.9 | worst | Decisions | Matches |
|---|---:|---:|---:|---:|---:|---:|---|
| Rust | 50 | 0.20 | 1.20 | 59 | 297 | 136 | yes |
| C++ (MSVC 19.29) | 50 | 0.10 | 2.00 | 103 | 1,162 | 136 | yes |
| C# (.NET 6) | 50 | 0.10 | 1.70 | 86 | 3,842 | 136 | yes |
| Python 3.12 | 50 | 485 | 872 | 1,055 | 1,157 | 136 | yes |

## Sharded: 4 strategy threads, each owning a quarter of the markets (a loop per instrument group), shared order count

| Language | µs per update | p50 | p99 | p99.9 | worst | Decisions | Matches |
|---|---:|---:|---:|---:|---:|---:|---|
| C++ (MSVC 19.29) | 0.10 | 0.30 | 1.40 | 36 | 1,736 | 136 | yes |
| C# (.NET 6) | 0.11 | 0.40 | 1.50 | 29 | 1,008 | 136 | yes |
| Rust | 0.14 | 0.40 | 1.90 | 55 | 1,518 | 136 | yes |
| Python 3.12 | 2.78 | 18 | 95 | 177 | 423 | 136 | yes |
