// Reading the exchanges' JSON (simdjson on-demand): shared by the feeds. Internal to the engine.
#pragma once
#include <optional>
#include <string_view>

#include <cstring>
#include <simdjson.h>

namespace engine::json {

// A decimal sent as a string ("0.40") or as a bare number, as its text.
inline std::optional<std::string_view> decimal_text(simdjson::ondemand::value v) {
    simdjson::ondemand::json_type t;
    if (v.type().get(t)) return std::nullopt;
    if (t == simdjson::ondemand::json_type::string) {
        std::string_view s;
        if (v.get_string().get(s)) return std::nullopt;
        return s;
    }
    if (t == simdjson::ondemand::json_type::number) {
        std::string_view raw = v.raw_json_token();
        while (!raw.empty() && (raw.back() == ' ' || raw.back() == '\n' || raw.back() == '\r' || raw.back() == '\t')) raw.remove_suffix(1);
        return raw;
    }
    return std::nullopt;
}

// A reusable buffer with the spare bytes simdjson reads past a message.
inline const char* padded(simdjson::padded_string& buffer, std::string_view raw) {
    if (buffer.size() < raw.size() + simdjson::SIMDJSON_PADDING) buffer = simdjson::padded_string(raw.size() * 2 + simdjson::SIMDJSON_PADDING);
    std::memcpy(buffer.data(), raw.data(), raw.size());
    return buffer.data();
}

}  // namespace engine::json
