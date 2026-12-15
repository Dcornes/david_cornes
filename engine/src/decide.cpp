#include "engine/decide.hpp"

#include <algorithm>
#include <cmath>

namespace engine {

std::vector<Step> spread_steps(std::span<const Level> take, std::span<const Level> hit) {
    std::vector<Step> steps;
    std::size_t i = 0, j = 0;
    Size left_a = take.empty() ? 0 : take[0].size;
    Size left_b = hit.empty() ? 0 : hit[0].size;
    while (i < take.size() && j < hit.size()) {
        Size quantity = std::min(left_a, left_b);
        if (quantity > 0) steps.push_back({take[i].price - hit[j].price, quantity, take[i].price, hit[j].price});
        left_a -= quantity;
        left_b -= quantity;
        if (left_a <= 0) {
            i++;
            left_a = i < take.size() ? take[i].size : 0;
        }
        if (left_b <= 0) {
            j++;
            left_b = j < hit.size() ? hit[j].size : 0;
        }
    }
    return steps;
}

namespace {

double dollars(Price p) { return static_cast<double>(p) / kPriceScale; }

// Python's round(x, n) for the cases here: to the nearest 10^-n, halves to even, on the decimal value.
double round_places(double x, int places) {
    double scale = std::pow(10.0, places);
    return std::nearbyint(x * scale) / scale;
}

std::optional<double> mid(const Depth& d) {
    if (!d.bids.empty() && !d.asks.empty()) return (dollars(d.bids[0].price) + dollars(d.asks[0].price)) / 2;
    if (!d.bids.empty()) return dollars(d.bids[0].price);
    if (!d.asks.empty()) return dollars(d.asks[0].price);
    return std::nullopt;
}

}  // namespace

std::optional<double> breakeven(const Depth& kalshi, const Depth& polymarket, const FeeRates& rates) {
    double total = 0.0;
    for (int platform = 0; platform < 2; platform++) {
        auto m = mid(platform == 0 ? kalshi : polymarket);
        auto rate = platform == 0 ? rates.kalshi : rates.polymarket;
        if (!m || !rate || !(0 < *m && *m < 1)) return std::nullopt;
        double per_contract = *rate * *m * (1 - *m);
        if (platform == 0) per_contract = std::ceil(per_contract * 10'000 - 1e-6) / 10'000;
        total += per_contract;
    }
    return total;
}

double adjusted_breakeven(double fee) { return std::ceil(round_places(fee * 100, 6)) / 100; }

std::optional<Decision> decide(const Depth& kalshi, const Depth& polymarket, const FeeRates& rates, Price edge) {
    auto fee = breakeven(kalshi, polymarket, rates);
    if (!fee) return std::nullopt;
    // threshold = round(adjusted + edge, 4), in ten-thousandths
    double threshold_dollars = round_places(adjusted_breakeven(*fee) + dollars(edge), 4);
    auto threshold = static_cast<Price>(std::llround(threshold_dollars * kPriceScale));
    std::vector<Step> asks = spread_steps(kalshi.asks, polymarket.bids);  // buying K - P
    std::vector<Step> bids = spread_steps(kalshi.bids, polymarket.asks);  // selling it
    // The best price with at least one whole contract: an order trades whole contracts.
    auto whole = [](const std::vector<Step>& steps) -> std::optional<Price> {
        for (const Step& s : steps)
            if (s.size >= kSizeScale) return s.spread;
        return std::nullopt;
    };
    if (auto ask = whole(asks); ask && *ask <= -threshold) {
        Size available = 0;
        for (const Step& s : asks)
            if (s.spread <= -threshold) available += s.size;
        return Decision{Side::Buy, -threshold, -threshold - *ask, available};
    }
    if (auto bid = whole(bids); bid && *bid >= threshold) {
        Size available = 0;
        for (const Step& s : bids)
            if (s.spread >= threshold) available += s.size;
        return Decision{Side::Sell, threshold, *bid - threshold, available};
    }
    return std::nullopt;
}

}  // namespace engine
