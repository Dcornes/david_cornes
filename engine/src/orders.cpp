#include "engine/orders.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>

namespace engine {

namespace {

double dollars(Price p) { return static_cast<double>(p) / kPriceScale; }

// Python's round(x, places): the double's exact value rounded to `places` decimals. glibc's printf
// rounds the exact binary value correctly, as Python does.
double round_exact(double x, int places) {
    char text[64];
    std::snprintf(text, sizeof text, "%.*f", places, x);
    return std::strtod(text, nullptr);
}

Price to_price(double d) { return static_cast<Price>(std::llround(d * kPriceScale)); }

std::string fixed(double d, int places) {
    char text[64];
    std::snprintf(text, sizeof text, "%.*f", places, d);
    return text;
}

void append_string(std::string& out, std::string_view s) {
    out += '"';
    for (char c : s) {
        if (c == '"' || c == '\\') {
            out += '\\';
            out += c;
        } else if (static_cast<unsigned char>(c) < 0x20) {
            char escaped[8];
            std::snprintf(escaped, sizeof escaped, "\\u%04x", c);
            out += escaped;
        } else {
            out += c;
        }
    }
    out += '"';
}

std::string contracts(Size quantity, bool always_decimals) {
    char text[32];
    long long whole = quantity / kSizeScale, part = quantity % kSizeScale;
    if (!always_decimals && part == 0) std::snprintf(text, sizeof text, "%lld", whole);
    else std::snprintf(text, sizeof text, "%lld.%02lld", whole, part);
    return text;
}

double limit_dollars(Action action, double price, double cushion) {
    double limit = action == Action::Buy ? price + cushion : price - cushion;
    return round_exact(std::min(0.99, std::max(0.01, limit)), 2);
}

}  // namespace

Price limit_price(Action action, Price price, Price cushion) {
    return to_price(limit_dollars(action, dollars(price), dollars(cushion)));
}

OrderRequest kalshi_order(std::string_view ticker, std::string_view client_order_id, Action action, Price price,
                          Size quantity, Price cushion, std::string_view time_in_force) {
    double limit = limit_dollars(action, dollars(price), dollars(cushion));
    std::string body = "{\"ticker\":";
    append_string(body, ticker);
    body += ",\"client_order_id\":";
    append_string(body, client_order_id);
    body += action == Action::Buy ? ",\"side\":\"bid\"" : ",\"side\":\"ask\"";
    body += ",\"count\":\"" + contracts(quantity, true) + "\"";
    body += ",\"price\":\"" + fixed(limit, 4) + "\"";
    body += ",\"time_in_force\":";
    append_string(body, time_in_force);
    body += ",\"self_trade_prevention_type\":\"taker_at_cross\"}";
    return {"/trade-api/v2/portfolio/events/orders", std::move(body), to_price(limit)};
}

OrderRequest polymarket_order(std::string_view market, bool is_yes, Action action, Price price, Size quantity, Price cushion) {
    bool buy_yes = (action == Action::Buy) == is_yes;
    double yes = is_yes ? dollars(price) : round_exact(1 - dollars(price), 4);
    double limit_yes = limit_dollars(buy_yes ? Action::Buy : Action::Sell, yes, dollars(cushion));
    double limit = is_yes ? limit_yes : round_exact(1 - limit_yes, 4);
    std::string body = "{\"marketSlug\":";
    append_string(body, market);
    body += ",\"type\":\"ORDER_TYPE_LIMIT\"";
    body += ",\"price\":{\"value\":\"" + fixed(limit_yes, 4) + "\",\"currency\":\"USD\"}";
    body += ",\"quantity\":" + contracts(quantity, false);
    body += ",\"tif\":\"TIME_IN_FORCE_IMMEDIATE_OR_CANCEL\"";
    body += buy_yes ? ",\"intent\":\"ORDER_INTENT_BUY_LONG\"" : ",\"intent\":\"ORDER_INTENT_SELL_LONG\"";
    body += ",\"manualOrderIndicator\":\"MANUAL_ORDER_INDICATOR_AUTOMATIC\",\"synchronousExecution\":true,\"maxBlockTime\":5}";
    return {"/v1/orders", std::move(body), to_price(limit)};
}

}  // namespace engine
