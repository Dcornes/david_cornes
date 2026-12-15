// The auto trader's decision on new prices: the C++ port of trading/auto_trader.py decide() (with
// breakeven, adjusted_breakeven) and trading/paper_trading.py spread_steps / book_steps.
//
// The pair trades as one instrument, "Kalshi minus Polymarket" (K - P): buying it is buying Kalshi's
// YES at its ask and selling Polymarket's at its bid (K ask - P bid); selling it is the other way
// (K bid - P ask). A trade is due when that book is past the fees' breakeven, rounded out to a whole
// cent, plus the edge.
//
// Prices and sizes are exact integers (engine/fixed.hpp). The fee arithmetic is floating point, done
// step for step as Python does it (the build turns off fused multiply-add), so both agree to the bit.
#pragma once
#include <optional>
#include <span>
#include <vector>

#include "engine/levels.hpp"

namespace engine {

struct Depth {
    std::span<const Level> bids;  // best (highest) first
    std::span<const Level> asks;  // best (lowest) first
};

struct FeeRates {
    std::optional<double> kalshi, polymarket;  // taker fee rates (0.07: 7% of p(1 - p) a contract)
};

// One step of a spread book: as many contracts as both levels have left, at their prices' difference.
struct Step {
    Price spread;  // the first platform's price minus the second's
    Size size;
    Price first, second;
};

// Walk `take` (the first platform's side bought or sold, best first) against `hit` (the other's
// opposite side, best first).
std::vector<Step> spread_steps(std::span<const Level> take, std::span<const Level> hit);

// Both legs' taker fees for a contract at each platform's mid (dollars), or nothing without prices or
// rates. Kalshi's is rounded up to a hundredth of a cent, as its fees are.
std::optional<double> breakeven(const Depth& kalshi, const Depth& polymarket, const FeeRates& rates);
// Rounded out to a whole cent: +0.0322 becomes +0.04.
double adjusted_breakeven(double fee);

enum class Side { Buy, Sell };

struct Decision {
    Side side;
    Price limit;      // the K - P price to trade at: -threshold to buy, +threshold to sell
    Price past;       // how far the best whole contract is past the threshold
    Size available;   // contracts at or past the threshold
};

// edge: the settings' edge, in ten-thousandths of a dollar.
std::optional<Decision> decide(const Depth& kalshi, const Depth& polymarket, const FeeRates& rates, Price edge);

}  // namespace engine
