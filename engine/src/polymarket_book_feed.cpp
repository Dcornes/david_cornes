#include "engine/polymarket_book_feed.hpp"

#include "json_util.hpp"

namespace engine {

namespace {

Level mirrored(Level l) { return {kOneDollar - l.price, l.size}; }

std::optional<Level> mirrored(std::optional<Level> l) {
    if (!l) return std::nullopt;
    return mirrored(*l);
}

using simdjson::ondemand::value;

// [{"px": {"value": "0.24", "currency": "USD"} or "0.24", "qty": "13"}, ...] into levels.
bool read_levels(value v, std::vector<Level>& out) {
    out.clear();
    simdjson::ondemand::json_type t;
    if (v.type().get(t)) return false;
    if (t == simdjson::ondemand::json_type::null) return true;
    simdjson::ondemand::array levels;
    if (v.get_array().get(levels)) return false;
    for (auto item : levels) {
        simdjson::ondemand::object level;
        if (item.get_object().get(level)) return false;
        std::optional<Price> price;
        std::optional<Size> size;
        for (auto field : level) {
            std::string_view key;
            if (field.unescaped_key().get(key)) return false;
            value fv;
            if (field.value().get(fv)) return false;
            if (key == "px") {
                simdjson::ondemand::json_type pt;
                if (fv.type().get(pt)) return false;
                if (pt == simdjson::ondemand::json_type::object) {  // an Amount: {"value": "0.24", "currency": "USD"}
                    simdjson::ondemand::object amount;
                    if (fv.get_object().get(amount)) return false;
                    for (auto af : amount) {
                        std::string_view ak;
                        if (af.unescaped_key().get(ak)) return false;
                        if (ak != "value") continue;
                        value av;
                        if (af.value().get(av)) return false;
                        if (auto text = json::decimal_text(av)) price = parse_price(*text);
                    }
                } else if (auto text = json::decimal_text(fv)) {
                    price = parse_price(*text);
                }
            } else if (key == "qty") {
                if (auto text = json::decimal_text(fv)) size = parse_size(*text);
            }
        }
        if (!price || !size) return false;
        out.push_back(Level{*price, *size});
    }
    return true;
}

}  // namespace

Quote team_quote(const MarketBook& book, bool is_long) {
    if (is_long) return book.quote();
    return {mirrored(book.asks.lowest()), mirrored(book.bids.highest())};
}

std::vector<Level> team_bids(const MarketBook& book, bool is_long, std::size_t count) {
    if (is_long) return book.bids.top(count, true);
    std::vector<Level> out = book.asks.top(count, false);
    for (Level& l : out) l = mirrored(l);
    return out;
}

std::vector<Level> team_asks(const MarketBook& book, bool is_long, std::size_t count) {
    if (is_long) return book.asks.top(count, false);
    std::vector<Level> out = book.bids.top(count, true);
    for (Level& l : out) l = mirrored(l);
    return out;
}

PolymarketBookFeed::Outcome PolymarketBookFeed::on_message(std::string_view raw) {
    const char* text = json::padded(buffer_, raw);
    simdjson::ondemand::document doc;
    if (parser_.iterate(text, raw.size(), buffer_.size()).get(doc)) return {Result::Malformed, "", "not JSON"};
    simdjson::ondemand::object message;
    if (doc.get_object().get(message)) return {Result::Malformed, "", "not an object"};
    std::string market, at, error;
    bool have_data = false, have_bids = false, have_asks = false, shape_ok = true;
    for (auto field : message) {
        std::string_view key;
        if (field.unescaped_key().get(key)) return {Result::Malformed, "", "bad key"};
        value v;
        if (field.value().get(v)) return {Result::Malformed, "", "bad value"};
        if (key == "error") {
            std::string_view raw_error = v.raw_json_token();
            error = std::string(raw_error);
        } else if (key == "marketData") {
            have_data = true;
            simdjson::ondemand::object data;
            if (v.get_object().get(data)) { shape_ok = false; continue; }
            for (auto df : data) {
                std::string_view dk;
                if (df.unescaped_key().get(dk)) { shape_ok = false; break; }
                value dv;
                if (df.value().get(dv)) { shape_ok = false; break; }
                if (dk == "marketSlug") {
                    std::string_view s;
                    if (!dv.get_string().get(s)) market = s;
                } else if (dk == "transactTime") {
                    std::string_view s;
                    if (!dv.get_string().get(s)) at = s;
                } else if (dk == "bids") {
                    have_bids = true;
                    if (!read_levels(dv, bids_)) shape_ok = false;
                } else if (dk == "offers") {
                    have_asks = true;
                    if (!read_levels(dv, asks_)) shape_ok = false;
                }
            }
        }
    }
    if (!error.empty()) {
        while (!error.empty() && (error.back() == ' ' || error.back() == '\n')) error.pop_back();
        return {Result::ExchangeError, "", "Polymarket US error: " + error};
    }
    if (!have_data || market.empty()) return {};
    if (!shape_ok) return {Result::Malformed, market, "book without its levels"};
    auto found = books_.find(market);
    MarketBook& book = found != books_.end() ? found->second : books_.emplace(market, MarketBook{}).first->second;
    book.moved = at.empty() || at != book.at;
    book.at = at;
    book.bids.replace(have_bids ? bids_ : std::vector<Level>{});
    book.asks.replace(have_asks ? asks_ : std::vector<Level>{});
    return {Result::Updated, market, ""};
}

const MarketBook* PolymarketBookFeed::book(std::string_view market) const {
    auto it = books_.find(market);
    return it == books_.end() ? nullptr : &it->second;
}

}  // namespace engine
