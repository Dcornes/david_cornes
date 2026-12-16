// Read exchange answers to orders, one JSON case per input line:
//   {"exchange": "kalshi"|"polymarket", "status": 200, "body": "...", "quantity": 3, "is_yes": true}
// and print what the engine makes of each, one JSON line (tools/answers_reference.py compares them
// with the Python bot's own reading).
#include <cstdio>
#include <iostream>
#include <string>

#include <simdjson.h>

#include "engine/order_answers.hpp"

using namespace engine;

namespace {
std::string quoted(const std::string& s) {
    std::string out = "\"";
    for (char c : s) {
        if (c == '"' || c == '\\') { out += '\\'; out += c; }
        else if (static_cast<unsigned char>(c) < 0x20) { char b[8]; std::snprintf(b, sizeof b, "\\u%04x", c); out += b; }
        else out += c;
    }
    return out + "\"";
}
std::string num(std::optional<double> v) {
    if (!v) return "null";
    char b[40];
    std::snprintf(b, sizeof b, "%.17g", *v);
    return b;
}
}  // namespace

int main() {
    simdjson::dom::parser parser;
    std::string line;
    while (std::getline(std::cin, line)) {
        simdjson::dom::element c = parser.parse(line);
        HttpResponse response;
        response.status = static_cast<int>(int64_t(c["status"]));
        response.body = std::string(std::string_view(c["body"]));
        double quantity = double(c["quantity"]);
        LegResult r = std::string_view(c["exchange"]) == "kalshi" ? kalshi_answer(response, quantity)
                                                                 : polymarket_answer(response, quantity, bool(c["is_yes"]));
        std::cout << "{\"status\":" << quoted(to_string(r.status)) << ",\"quantity\":" << num(r.filled) << ",\"price\":" << num(r.price)
                  << ",\"fee\":" << num(r.fee) << ",\"order_id\":" << quoted(r.order_id) << ",\"message\":" << quoted(r.message) << "}\n";
    }
}
