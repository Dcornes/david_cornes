// Run decide() over a recorded stretch (bench/hotpath/data/events.bin) and print each decision:
//   seq side limit past available     (prices in ten-thousandths, sizes in hundredths)
// tools/decide_reference.py prints the same from the Python bot's own decide(); the two must match.
// Usage: replay_decide <events.bin> <edge, ten-thousandths> <kalshi rate> <polymarket rate> [events]
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <fstream>
#include <vector>

#include "engine/decide.hpp"

using namespace engine;

int main(int argc, char** argv) {
    if (argc < 5) { std::fprintf(stderr, "usage: replay_decide events.bin edge kalshi_rate polymarket_rate [events]\n"); return 2; }
    std::ifstream f(argv[1], std::ios::binary);
    auto edge = static_cast<Price>(std::atoi(argv[2]));
    FeeRates rates{std::atof(argv[3]), std::atof(argv[4])};
    long limit = argc > 5 ? std::atol(argv[5]) : -1;
    constexpr int kLevels = 5, kRecord = 12 + 40 * 4;
    char raw[kRecord];
    std::vector<Level> side[4];
    long seq = 0, decisions = 0;
    while ((limit < 0 || seq < limit) && f.read(raw, kRecord)) {
        std::int32_t v[40];
        std::memcpy(v, raw + 12, sizeof v);
        for (int s = 0; s < 4; s++) {  // Kalshi bids, asks, Polymarket bids, asks; mils -> ten-thousandths
            side[s].clear();
            for (int x = 0; x < kLevels; x++)
                if (v[s * 10 + 2 * x + 1] > 0) side[s].push_back({v[s * 10 + 2 * x] * 10, v[s * 10 + 2 * x + 1]});
        }
        if (auto d = decide({side[0], side[1]}, {side[2], side[3]}, rates, edge)) {
            std::printf("%ld %s %d %d %lld\n", seq, d->side == Side::Buy ? "buy" : "sell", d->limit, d->past, static_cast<long long>(d->available));
            decisions++;
        }
        seq++;
    }
    std::fprintf(stderr, "%ld events, %ld decisions\n", seq, decisions);
}
