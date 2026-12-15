#include "engine/kalshi_book_feed.hpp"

#include <cstring>

namespace engine {

Quote YesBook::quote() const {
    Quote q{yes.highest(), std::nullopt};
    if (auto no_bid = no.highest()) q.ask = Level{kOneDollar - no_bid->price, no_bid->size};
    return q;
}

std::vector<Level> YesBook::asks(std::size_t count) const {
    std::vector<Level> out = no.top(count, true);
    for (Level& l : out) l.price = kOneDollar - l.price;
    return out;
}

namespace {

using simdjson::ondemand::json_type;
using simdjson::ondemand::value;

// A decimal that Kalshi sends as a string ("0.40") or, possibly, as a bare number.
std::optional<std::string_view> decimal_text(value v) {
    json_type t;
    if (v.type().get(t)) return std::nullopt;
    if (t == json_type::string) {
        std::string_view s;
        if (v.get_string().get(s)) return std::nullopt;
        return s;
    }
    if (t == json_type::number) {
        std::string_view raw = v.raw_json_token();
        while (!raw.empty() && (raw.back() == ' ' || raw.back() == '\n' || raw.back() == '\r' || raw.back() == '\t')) raw.remove_suffix(1);
        return raw;
    }
    return std::nullopt;
}

// [["0.40", "5"], ...] into levels; false if it isn't that shape.
bool read_levels(value v, std::vector<Level>& out) {
    out.clear();
    json_type t;
    if (v.type().get(t)) return false;
    if (t == json_type::null) return true;
    simdjson::ondemand::array levels;
    if (v.get_array().get(levels)) return false;
    for (auto item : levels) {
        simdjson::ondemand::array pair;
        if (item.get_array().get(pair)) return false;
        std::optional<Price> price;
        std::optional<Size> size;
        int k = 0;
        for (auto field : pair) {
            value fv;
            if (field.get(fv)) return false;
            auto text = decimal_text(fv);
            if (!text) return false;
            if (k == 0) price = parse_price(*text);
            else if (k == 1) size = parse_size(*text);
            k++;
        }
        if (k != 2 || !price || !size) return false;
        out.push_back(Level{*price, *size});
    }
    return true;
}

}  // namespace

KalshiBookFeed::Outcome KalshiBookFeed::on_message(std::string_view raw) {
    Outcome out;
    // simdjson reads up to SIMDJSON_PADDING bytes past the message: the buffer must have them spare
    if (buffer_.size() < raw.size() + simdjson::SIMDJSON_PADDING) buffer_ = simdjson::padded_string(raw.size() * 2 + simdjson::SIMDJSON_PADDING);
    std::memcpy(buffer_.data(), raw.data(), raw.size());
    simdjson::ondemand::document doc;
    if (parser_.iterate(buffer_.data(), raw.size(), buffer_.size()).get(doc)) {
        out.result = Result::Malformed;
        out.detail = "not JSON";
        return out;
    }
    simdjson::ondemand::object message;
    if (doc.get_object().get(message)) {
        out.result = Result::Malformed;
        out.detail = "not an object";
        return out;
    }
    std::string_view kind;
    std::optional<std::int64_t> sid, seq;
    // The body's fields, read in one pass (on-demand parsing reads forward only).
    std::string ticker, side, error_code, error_message;
    std::optional<Price> delta_price;
    std::optional<Size> delta_size;
    std::optional<std::int64_t> ts_ms;
    std::vector<Level> yes_levels, no_levels;
    bool have_yes = false, have_no = false, shape_ok = true;

    for (auto field : message) {
        std::string_view key;
        if (field.unescaped_key().get(key)) return {Result::Malformed, "", "bad key"};
        value v;
        if (field.value().get(v)) return {Result::Malformed, "", "bad value"};
        if (key == "type") {
            if (v.get_string().get(kind)) return {Result::Malformed, "", "type isn't text"};
        } else if (key == "sid") {
            std::int64_t x;
            if (!v.get_int64().get(x)) sid = x;
        } else if (key == "seq") {
            std::int64_t x;
            if (!v.get_int64().get(x)) seq = x;
        } else if (key == "msg") {
            simdjson::ondemand::object body;
            if (v.get_object().get(body)) { shape_ok = false; continue; }
            for (auto bf : body) {
                std::string_view bk;
                if (bf.unescaped_key().get(bk)) { shape_ok = false; break; }
                value bv;
                if (bf.value().get(bv)) { shape_ok = false; break; }
                std::string bkey(bk);
                if (bkey == "market_ticker") {
                    std::string_view s;
                    if (bv.get_string().get(s)) shape_ok = false; else ticker = s;
                } else if (bkey == "side") {
                    std::string_view s;
                    if (bv.get_string().get(s)) shape_ok = false; else side = s;
                } else if (bkey == "price_dollars") {
                    auto t = decimal_text(bv);
                    if (t) delta_price = parse_price(*t);
                } else if (bkey == "delta_fp") {
                    auto t = decimal_text(bv);
                    if (t) delta_size = parse_size(*t);
                } else if (bkey == "ts_ms") {
                    std::int64_t x;
                    if (!bv.get_int64().get(x)) ts_ms = x;
                } else if (bkey == "yes_dollars_fp") {
                    have_yes = true;
                    if (!read_levels(bv, yes_levels)) shape_ok = false;
                } else if (bkey == "no_dollars_fp") {
                    have_no = true;
                    if (!read_levels(bv, no_levels)) shape_ok = false;
                } else if (bkey == "code") {
                    std::string_view raw_code = bv.raw_json_token();
                    error_code = std::string(raw_code);
                } else if (bkey == "msg") {
                    std::string_view s;
                    if (!bv.get_string().get(s)) error_message = s;
                }
            }
        }
    }
    // `kind` points into buffer_, which stays as it is until the next message.
    std::string type(kind);
    if (type == "error") return {Result::KalshiError, "", "Kalshi error " + error_code + ": " + error_message};
    if (type != "orderbook_snapshot" && type != "orderbook_delta") return out;
    if (!shape_ok || ticker.empty()) return {Result::Malformed, ticker, "book message without its fields"};
    if (sid && seq) {
        auto it = last_seq_.find(*sid);
        if (type == "orderbook_delta" && it != last_seq_.end() && *seq != it->second + 1)
            return {Result::Gap, ticker, "Kalshi order book skipped from " + std::to_string(it->second) + " to " + std::to_string(*seq)};
        last_seq_[*sid] = *seq;
    }
    auto found = books_.find(ticker);
    YesBook& book = found != books_.end() ? found->second : books_.emplace(ticker, YesBook{}).first->second;
    if (type == "orderbook_snapshot") {
        book.yes.replace(have_yes ? yes_levels : std::vector<Level>{});
        book.no.replace(have_no ? no_levels : std::vector<Level>{});
    } else {
        if (!delta_price || !delta_size || (side != "yes" && side != "no")) return {Result::Malformed, ticker, "delta without price, size or side"};
        (side == "yes" ? book.yes : book.no).add(*delta_price, *delta_size);
    }
    if (ts_ms) book.at_ms = ts_ms;
    return {Result::Updated, ticker, ""};
}

const YesBook* KalshiBookFeed::book(std::string_view ticker) const {
    auto it = books_.find(ticker);
    return it == books_.end() ? nullptr : &it->second;
}

}  // namespace engine
