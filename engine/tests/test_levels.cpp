// The Python test (prediction_markets/tests/test_books.py) ported: a side's kept order and best prices
// match working them out afresh, through 20,000 random snapshots, sets and deltas.
#include <gtest/gtest.h>

#include <algorithm>
#include <map>
#include <random>

#include "engine/levels.hpp"

using namespace engine;

namespace {
std::vector<Level> plain_top(const std::map<Price, Size>& sizes, std::size_t count, bool highest) {
    std::vector<Level> all;
    for (auto [p, s] : sizes) all.push_back({p, s});
    if (highest) std::reverse(all.begin(), all.end());
    if (all.size() > count) all.resize(count);
    return all;
}
}  // namespace

TEST(Levels, KeptOrderAndBestPricesMatchSortingAfresh) {
    std::mt19937 rng(3);
    auto uniform = [&](int lo, int hi) { return std::uniform_int_distribution<int>(lo, hi)(rng); };
    Levels side;
    std::map<Price, Size> plain;
    for (int step = 0; step < 20000; step++) {
        int roll = uniform(0, 99);
        Price price = uniform(1, 99) * 100;
        if (roll < 2) {
            std::vector<Level> snapshot;
            plain.clear();
            for (int k = uniform(0, 30); k > 0; k--) {
                Level l{uniform(1, 99) * 100, uniform(1, 50) * 100};
                snapshot.push_back(l);
                plain[l.price] = l.size;  // later duplicates win
            }
            side.replace(snapshot);
        } else if (roll < 50) {
            Size size = std::array<Size, 3>{0, 0, uniform(1, 500) * 100}[static_cast<std::size_t>(uniform(0, 2))];
            side.set(price, size);
            if (size > 0) plain[price] = size; else plain.erase(price);
        } else {
            Size delta = std::array<Size, 5>{-500, -100, 100, 300, 2000}[static_cast<std::size_t>(uniform(0, 4))];
            side.add(price, delta);
            Size now = (plain.contains(price) ? plain[price] : 0) + delta;
            if (now > 0) plain[price] = now; else plain.erase(price);
        }
        if (step % 3 == 0) {
            std::size_t count = std::array<std::size_t, 4>{1, 3, 10, 100}[static_cast<std::size_t>(uniform(0, 3))];
            ASSERT_EQ(side.top(count, true), plain_top(plain, count, true));
            ASSERT_EQ(side.top(count, false), plain_top(plain, count, false));
        }
        ASSERT_EQ(side.size(), plain.size());
        if (plain.empty()) {
            ASSERT_FALSE(side.highest());
            ASSERT_FALSE(side.lowest());
        } else {
            ASSERT_EQ(side.highest(), (Level{plain.rbegin()->first, plain.rbegin()->second}));
            ASSERT_EQ(side.lowest(), (Level{plain.begin()->first, plain.begin()->second}));
        }
    }
}
