// Exact decimal numbers for prices and sizes: no floating point anywhere in the books.
//   Price: dollars in ten-thousandths (0.4 -> 4000), as the Python books round prices to 4 places.
//   Size: contracts in hundredths (5 -> 500), as they round sizes to 2 places.
#pragma once
#include <cstdint>
#include <optional>
#include <string_view>

namespace engine {

using Price = std::int32_t;  // dollars x 10,000
using Size = std::int64_t;   // contracts x 100

inline constexpr Price kPriceScale = 10'000;
inline constexpr Price kOneDollar = kPriceScale;
inline constexpr Size kSizeScale = 100;

// "0.4", "0.4000", "12", "-3.5", "1e2" (no: exponents aren't accepted) -> the value x 10^places, rounded
// half away from zero past `places` digits. nullopt if it isn't a plain decimal number.
constexpr std::optional<std::int64_t> parse_decimal(std::string_view text, int places) {
    std::size_t i = 0;
    bool negative = false;
    if (i < text.size() && (text[i] == '-' || text[i] == '+')) negative = text[i++] == '-';
    std::int64_t whole = 0;
    bool digits = false;
    for (; i < text.size() && text[i] >= '0' && text[i] <= '9'; i++) {
        whole = whole * 10 + (text[i] - '0');
        digits = true;
        if (whole > 1'000'000'000'000LL) return std::nullopt;
    }
    std::int64_t fraction = 0;
    int taken = 0;
    bool round_up = false;
    if (i < text.size() && text[i] == '.') {
        i++;
        for (; i < text.size() && text[i] >= '0' && text[i] <= '9'; i++) {
            digits = true;
            if (taken < places) {
                fraction = fraction * 10 + (text[i] - '0');
                taken++;
            } else if (taken == places) {
                round_up = text[i] >= '5';
                taken++;  // only the first digit past `places` decides
            }
        }
    }
    if (!digits || i != text.size()) return std::nullopt;
    for (int k = taken < places ? taken : places; k < places; k++) fraction *= 10;
    std::int64_t scale = 1;
    for (int k = 0; k < places; k++) scale *= 10;
    std::int64_t value = whole * scale + fraction + (round_up ? 1 : 0);
    return negative ? -value : value;
}

constexpr std::optional<Price> parse_price(std::string_view text) {
    auto v = parse_decimal(text, 4);
    if (!v || *v < -kOneDollar * 100 || *v > kOneDollar * 100) return std::nullopt;
    return static_cast<Price>(*v);
}

constexpr std::optional<Size> parse_size(std::string_view text) { return parse_decimal(text, 2); }

}  // namespace engine
