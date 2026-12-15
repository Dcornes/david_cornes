// Polymarket US's order books from its markets websocket (marketData messages, each a market's whole
// book): the C++ port of prediction_markets/polymarket_us.py's MarketBook, TeamBook and stream(),
// without the network.
#pragma once
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#include <simdjson.h>

#include "engine/kalshi_book_feed.hpp"  // Quote
#include "engine/levels.hpp"

namespace engine {

// A market's YES book: bids and offers.
struct MarketBook {
    Levels bids, asks;
    // transactTime: one exchange-wide stamp, the same on every market's book, that advances while the
    // exchange runs; not this book's last change.
    std::string at;
    bool moved = true;  // whether that stamp advanced since the last book (the exchange is running)

    Quote quote() const { return {bids.highest(), asks.lowest()}; }
};

// A team's view of a market: YES as it is, or the other team's mirror (1 - price, bids and asks swapped).
Quote team_quote(const MarketBook& book, bool is_long);
std::vector<Level> team_bids(const MarketBook& book, bool is_long, std::size_t count);
std::vector<Level> team_asks(const MarketBook& book, bool is_long, std::size_t count);

class PolymarketBookFeed {
public:
    enum class Result { Ignored, Updated, ExchangeError, Malformed };
    struct Outcome {
        Result result = Result::Ignored;
        std::string market;  // its slug
        std::string detail;
    };

    Outcome on_message(std::string_view raw);
    const MarketBook* book(std::string_view market) const;
    std::size_t markets() const { return books_.size(); }

private:
    struct Hash {
        using is_transparent = void;
        std::size_t operator()(std::string_view s) const noexcept { return std::hash<std::string_view>{}(s); }
    };
    std::unordered_map<std::string, MarketBook, Hash, std::equal_to<>> books_;
    simdjson::ondemand::parser parser_;
    simdjson::padded_string buffer_;
    std::vector<Level> bids_, asks_;
};

}  // namespace engine
