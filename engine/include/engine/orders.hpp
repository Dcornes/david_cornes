// Order requests for both exchanges: the C++ port of the bodies trading/live_orders.py sends
// (send_kalshi, send_polymarket). Building only: sending is the connection's job.
#pragma once
#include <string>
#include <string_view>

#include "engine/fixed.hpp"

namespace engine {

enum class Action { Buy, Sell };

// A leg's limit: the price plus the cushion for a buy, less it for a sell, in 1 to 99 cents, to the
// cent (Python's round(x, 2) on the dollar value).
Price limit_price(Action action, Price price, Price cushion);

struct OrderRequest {
    std::string path;  // signed as it is (POST)
    std::string body;  // JSON
    Price limit;       // in the shown team's terms
};

// time_in_force: "immediate_or_cancel" (a trade's leg) or "good_till_canceled" (a hedge left resting).
OrderRequest kalshi_order(std::string_view ticker, std::string_view client_order_id, Action action, Price price,
                          Size quantity, Price cushion, std::string_view time_in_force = "immediate_or_cancel");

// is_yes: whether the Polymarket US market is the same contract as Kalshi's YES (else its opposite:
// buying the shown team sells YES there, at 1 - the price).
OrderRequest polymarket_order(std::string_view market, bool is_yes, Action action, Price price, Size quantity, Price cushion);

}  // namespace engine
