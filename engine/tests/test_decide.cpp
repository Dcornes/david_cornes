#include <gtest/gtest.h>

#include "engine/decide.hpp"

using namespace engine;

TEST(Decide, SpreadStepsWalkBothBooks) {
    std::vector<Level> take{{4000, 300}, {4100, 500}}, hit{{4500, 200}, {4400, 1000}};
    auto steps = spread_steps(take, hit);
    ASSERT_EQ(steps.size(), 3u);
    EXPECT_EQ(steps[0].spread, -500); EXPECT_EQ(steps[0].size, 200);
    EXPECT_EQ(steps[1].spread, -400); EXPECT_EQ(steps[1].size, 100);
    EXPECT_EQ(steps[2].spread, -300); EXPECT_EQ(steps[2].size, 500);
}

TEST(Decide, BreakevenRoundsKalshiUpAndTheTotalOutToACent) {
    // Kalshi mid 0.40 (0.07: 0.0168 a contract), Polymarket mid 0.45 (0.0695: 0.01719...).
    std::vector<Level> kb{{3900, 100}}, ka{{4100, 100}}, pb{{4400, 100}}, pa{{4600, 100}};
    auto fee = breakeven({kb, ka}, {pb, pa}, {0.07, 0.0695});
    ASSERT_TRUE(fee);
    EXPECT_NEAR(*fee, 0.0168 + 0.0695 * 0.45 * 0.55, 1e-12);
    EXPECT_DOUBLE_EQ(adjusted_breakeven(*fee), 0.04);
    EXPECT_FALSE(breakeven({kb, ka}, {pb, pa}, {0.07, std::nullopt}));
}

TEST(Decide, BuysWhenPolymarketsBidClearsKalshisAskByTheThreshold) {
    // K ask 0.40, P bid 0.46: K - P = -0.06; fees at mids ~0.40 / ~0.46 -> breakeven 0.04; edge 0.01 -> 0.05.
    std::vector<Level> kb{{3900, 1000}}, ka{{4000, 300}, {4100, 500}}, pb{{4600, 200}, {4500, 1000}}, pa{{4700, 1000}};
    auto d = decide({kb, ka}, {pb, pa}, {0.07, 0.0695}, 100);
    ASSERT_TRUE(d);
    EXPECT_EQ(d->side, Side::Buy);
    EXPECT_EQ(d->limit, -500);
    EXPECT_EQ(d->past, 100);
    EXPECT_EQ(d->available, 300);  // -0.06 for 2, then -0.05 for 1 (0.40 against 0.45)
    EXPECT_FALSE(decide({kb, ka}, {pb, pa}, {0.07, 0.0695}, 300));  // a 3 cent edge: not there
}

TEST(Decide, APartContractAtTheTopDoesntCount) {
    std::vector<Level> kb{{3900, 1000}}, ka{{4000, 50}, {4300, 500}}, pb{{4600, 1000}}, pa{{4700, 1000}};
    EXPECT_FALSE(decide({kb, ka}, {pb, pa}, {0.07, 0.0695}, 100));  // half a contract at -0.06, then -0.03
}
