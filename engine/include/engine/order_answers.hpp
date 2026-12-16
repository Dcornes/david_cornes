// What an exchange's answer to an order means: the C++ port of how trading/live_orders.py reads
// them (send_kalshi, send_polymarket, executions_summary, polymarket_outcome). The follow-up reads
// (positions, fill ids) are separate requests, not here.
#pragma once
#include <optional>
#include <string>

#include "engine/http_client.hpp"

namespace engine {

enum class LegStatus { Filled, Partial, Unfilled, Unknown, Failed };
const char* to_string(LegStatus status);

struct LegResult {
    LegStatus status = LegStatus::Failed;
    double filled = 0;                 // contracts
    std::optional<double> price;       // average fill price, in the shown team's terms
    std::optional<double> fee;         // dollars, the whole leg
    std::string order_id;
    std::string message;               // why it didn't fill, or what to check; empty when filled
};

// quantity: the contracts ordered.
LegResult kalshi_answer(const HttpResponse& response, double quantity);
LegResult polymarket_answer(const HttpResponse& response, double quantity, bool is_yes);

}  // namespace engine
