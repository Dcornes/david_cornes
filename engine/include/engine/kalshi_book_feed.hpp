// Kalshi's order books from its websocket messages (orderbook_snapshot, orderbook_delta): the C++ port
// of prediction_markets/kalshi_ws.py's YesBook and stream(), without the network.
//
// Each market's book is bids for yes and bids for no; a yes contract's ask is the other side of a no
// bid (buying yes at 1 - p matches someone bidding p for no). A delta that skips a sequence number
// means the books can't be trusted: on_message says so (Gap) and the caller reconnects.
#pragma once
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#include <simdjson.h>

#include "engine/levels.hpp"

namespace engine {

struct Quote {
    std::optional<Level> bid;  // the yes contract's best bid
    std::optional<Level> ask;  // its best ask: 1 minus the best no bid
};

struct YesBook {
    Levels yes, no;
    std::optional<std::int64_t> at_ms;  // Kalshi's own time on the book's last change (ts_ms)

    Quote quote() const;
    // The yes contract's best `count` bids (highest first) and asks (lowest first, each 1 minus a no bid).
    std::vector<Level> bids(std::size_t count) const { return yes.top(count, true); }
    std::vector<Level> asks(std::size_t count) const;
};

class KalshiBookFeed {
public:
    enum class Result { Ignored, Updated, Gap, KalshiError, Malformed };
    struct Outcome {
        Result result = Result::Ignored;
        std::string ticker;  // the market updated
        std::string detail;  // why, for Gap, KalshiError and Malformed
    };

    // One websocket text message.
    Outcome on_message(std::string_view raw);

    const YesBook* book(std::string_view ticker) const;
    std::size_t markets() const { return books_.size(); }

private:
    struct Hash {
        using is_transparent = void;
        std::size_t operator()(std::string_view s) const noexcept { return std::hash<std::string_view>{}(s); }
    };
    std::unordered_map<std::string, YesBook, Hash, std::equal_to<>> books_;
    std::unordered_map<std::int64_t, std::int64_t> last_seq_;  // subscription id -> last sequence number
    simdjson::ondemand::parser parser_;
    simdjson::padded_string buffer_;
    std::vector<Level> scratch_;
};

}  // namespace engine
