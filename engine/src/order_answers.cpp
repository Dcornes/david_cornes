#include "engine/order_answers.hpp"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <vector>

#include <simdjson.h>

namespace engine {

namespace {

using simdjson::dom::element;
using simdjson::dom::element_type;

// Python's float(value): a number, a numeric string (spaces around allowed) or a bool; else nothing.
std::optional<double> number_of(element e) {
    switch (e.type()) {
        case element_type::DOUBLE: return double(e);
        case element_type::INT64: return static_cast<double>(int64_t(e));
        case element_type::UINT64: return static_cast<double>(uint64_t(e));
        case element_type::BOOL: return bool(e) ? 1.0 : 0.0;
        case element_type::STRING: {
            std::string s{std::string_view(e)};
            std::size_t a = s.find_first_not_of(" \t\n\r"), b = s.find_last_not_of(" \t\n\r");
            if (a == std::string::npos) return std::nullopt;
            s = s.substr(a, b - a + 1);
            char* end = nullptr;
            double v = std::strtod(s.c_str(), &end);
            if (end != s.c_str() + s.size()) return std::nullopt;
            return v;
        }
        default: return std::nullopt;
    }
}

std::optional<double> number(simdjson::simdjson_result<element> found) {
    element e;
    if (found.get(e)) return std::nullopt;
    return number_of(e);
}

// pm_us_number: an Amount ({"value": ...}) or a plain number.
std::optional<double> pm_number(simdjson::simdjson_result<element> found) {
    element e;
    if (found.get(e)) return std::nullopt;
    if (e.type() == element_type::OBJECT) return number(e["value"]);
    return number_of(e);
}

std::optional<double> first_number(element record, std::initializer_list<const char*> names) {
    if (record.type() != element_type::OBJECT) return std::nullopt;
    for (const char* name : names)
        if (auto v = pm_number(record[name])) return v;
    return std::nullopt;
}

// A string field ("" when missing, null or not a string).
std::string text(simdjson::simdjson_result<element> found) {
    element e;
    if (found.get(e) || e.type() != element_type::STRING) return "";
    return std::string(std::string_view(e));
}

// Python's round(x, places).
double round_exact(double x, int places) {
    char buffer[64];
    std::snprintf(buffer, sizeof buffer, "%.*f", places, x);
    return std::strtod(buffer, nullptr);
}

std::string lower(std::string s) {
    for (char& c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return s;
}

std::string replace_all(std::string s, std::string_view from, std::string_view to) {
    for (std::size_t at = 0; (at = s.find(from, at)) != std::string::npos; at += to.size()) s.replace(at, from.size(), to);
    return s;
}

bool ends_with(std::string_view s, std::string_view suffix) {
    return s.size() >= suffix.size() && s.substr(s.size() - suffix.size()) == suffix;
}

std::string clean(std::string s) {  // ORDER_STATE_/EXECUTION_TYPE_ dropped, underscores to spaces, lower case
    s = replace_all(replace_all(std::move(s), "ORDER_STATE_", ""), "EXECUTION_TYPE_", "");
    return lower(replace_all(std::move(s), "_", " "));
}

LegResult failed(std::string message, LegStatus status = LegStatus::Failed) {
    LegResult r;
    r.status = status;
    if (message.size() > 500) message.resize(500);
    r.message = std::move(message);
    return r;
}

LegStatus by_fill(double filled, double quantity) {
    if (filled >= quantity - 1e-9) return LegStatus::Filled;
    return filled > 0 ? LegStatus::Partial : LegStatus::Unfilled;
}

std::string status_text(int status, const std::string& body) { return "HTTP " + std::to_string(status) + " " + body; }

const std::vector<std::string> kFinalStates = {"ORDER_STATE_FILLED", "ORDER_STATE_CANCELED", "ORDER_STATE_REJECTED", "ORDER_STATE_EXPIRED"};

std::string execution_type(element e) { return e.type() == element_type::OBJECT ? text(e["type"]) : ""; }

}  // namespace

const char* to_string(LegStatus status) {
    switch (status) {
        case LegStatus::Filled: return "filled";
        case LegStatus::Partial: return "partial";
        case LegStatus::Unfilled: return "unfilled";
        case LegStatus::Unknown: return "unknown";
        case LegStatus::Failed: return "failed";
    }
    return "?";
}

LegResult kalshi_answer(const HttpResponse& response, double quantity) {
    if (response.status == 0)
        return failed("No answer from Kalshi (" + response.error + "); it may have been placed: check Kalshi.",
                      response.may_have_sent ? LegStatus::Unknown : LegStatus::Failed);
    if (response.status >= 400) return failed("Kalshi refused it: " + status_text(response.status, response.body));
    simdjson::dom::parser parser;
    element reply;
    if (parser.parse(response.body).get(reply) || reply.type() != element_type::OBJECT)
        return failed("Kalshi's answer wasn't JSON; check Kalshi.", LegStatus::Unknown);
    LegResult r;
    r.filled = number(reply["fill_count"]).value_or(0.0);
    r.order_id = text(reply["order_id"]);
    r.status = by_fill(r.filled, quantity);
    if (r.filled > 0) {
        r.price = number(reply["average_fill_price"]);
        if (auto fee = number(reply["average_fee_paid"])) r.fee = round_exact(*fee * r.filled, 6);
    }
    return r;
}

LegResult polymarket_answer(const HttpResponse& response, double quantity, bool is_yes) {
    if (response.status == 0)
        return failed("No answer from Polymarket US (" + response.error + "); it may have been placed: check it.",
                      response.may_have_sent ? LegStatus::Unknown : LegStatus::Failed);
    if (response.status >= 400) return failed("Polymarket US refused it: " + status_text(response.status, response.body));
    simdjson::dom::parser parser;
    element reply;
    if (parser.parse(response.body).get(reply) || reply.type() != element_type::OBJECT)
        return failed("Polymarket US's answer wasn't JSON; check it.", LegStatus::Unknown);
    LegResult r;
    r.order_id = text(reply["id"]);
    element executions_field;
    if (reply["executions"].get(executions_field)) {
        r.status = LegStatus::Unknown;
        r.message = "Polymarket US's answer had no executions; check the order there.";
        return r;
    }
    std::vector<element> executions;
    simdjson::dom::array list;
    if (!executions_field.get_array().get(list))
        for (element e : list) executions.push_back(e);

    // executions_summary
    double filled = 0, cost = 0, fees = 0;
    bool known = true;
    for (element e : executions) {
        element order;
        bool has_order = e.type() == element_type::OBJECT && !e["order"].get(order) && order.type() == element_type::OBJECT;
        double q = first_number(e, {"lastShares", "quantity", "qty"}).value_or(0.0);
        auto price = first_number(e, {"lastPx", "price", "px"});
        if (!price && has_order) price = first_number(order, {"avgPx"});
        filled += q;
        cost += q * price.value_or(0.0);
        known = known && price.has_value();
        fees += first_number(e, {"commissionNotionalCollected"}).value_or(0.0);
    }
    std::optional<double> average = filled != 0 && known ? std::optional(round_exact(cost / filled, 4)) : std::nullopt;
    std::optional<double> fee = filled != 0 ? std::optional(round_exact(fees, 6)) : std::nullopt;

    // polymarket_outcome
    std::string state, why;
    bool have_state = false, have_why = false;
    if (!executions.empty()) {
        element last = executions.back();
        element order;
        if (last.type() == element_type::OBJECT && !last["order"].get(order) && order.type() == element_type::OBJECT) state = text(order["state"]);
        std::string last_type = execution_type(last);
        if (last_type == "EXECUTION_TYPE_EXPIRED") state = "ORDER_STATE_EXPIRED";
        else if (last_type == "EXECUTION_TYPE_CANCELED") state = "ORDER_STATE_CANCELED";
        else if (last_type == "EXECUTION_TYPE_REJECTED") state = "ORDER_STATE_REJECTED";
        else if (last_type == "EXECUTION_TYPE_FILL") state = "ORDER_STATE_FILLED";
        std::string kind = last_type;
        std::vector<std::string> reasons;
        auto add = [&](std::string reason) {
            if (std::find(reasons.begin(), reasons.end(), reason) == reasons.end()) reasons.push_back(std::move(reason));
        };
        for (element e : executions) {
            if (e.type() != element_type::OBJECT) continue;
            std::string type = execution_type(e);
            for (auto [key, applies] : {std::pair{"orderRejectReason", "EXECUTION_TYPE_REJECTED"}, std::pair{"unsolicitedCancelReason", "EXECUTION_TYPE_CANCELED"}}) {
                std::string value = text(e[key]);
                if (type == applies && !value.empty() && !ends_with(value, "_UNDEFINED") && !ends_with(value, "_EXCHANGE_OPTION"))
                    add(lower(replace_all(replace_all(replace_all(value, "ORD_REJECT_REASON_", ""), "UNSOLICITED_CXL_REASON_", ""), "_", " ")));
            }
            std::string t = text(e["text"]);
            std::size_t a = t.find_first_not_of(" \t\n\r"), b = t.find_last_not_of(" \t\n\r");
            t = a == std::string::npos ? "" : t.substr(a, b - a + 1);
            std::string tl = lower(t);
            if (!t.empty() && tl != "undefined" && tl != "null" && tl != "none") add(t);
        }
        element final_execution = last;
        for (auto it = executions.rbegin(); it != executions.rend(); ++it) {
            std::string type = execution_type(*it);
            if (!type.empty() && type != "EXECUTION_TYPE_NEW") {
                final_execution = *it;
                break;
            }
        }
        if (std::string final_type = execution_type(final_execution); !final_type.empty()) kind = final_type;
        have_state = !state.empty();
        have_why = true;
        if ((kind == "EXECUTION_TYPE_EXPIRED" || kind == "EXECUTION_TYPE_CANCELED") && reasons.empty()) {
            why = "expired: nothing left at the limit when it arrived (immediate-or-cancel)";
        } else {
            std::string described = clean(!state.empty() ? state : !kind.empty() ? kind : "?");
            if (!kind.empty() && state == "ORDER_STATE_NEW" && kind != "EXECUTION_TYPE_NEW") described = clean(kind);
            why = described;
            if (!reasons.empty()) {
                why += ": ";
                for (std::size_t i = 0; i < reasons.size(); i++) why += (i ? "; " : "") + reasons[i];
            }
        }
    }

    r.filled = filled;
    r.status = by_fill(filled, quantity);
    if (r.status != LegStatus::Filled) {
        r.message = have_why && !why.empty() ? "Polymarket US: " + why : "Polymarket US gave no reason";
        if (have_state && std::find(kFinalStates.begin(), kFinalStates.end(), state) == kFinalStates.end()) {
            r.status = LegStatus::Unknown;
            r.message += " (not finished after 5 s; it may still fill: check it)";
        }
    }
    if (average) r.price = is_yes ? *average : round_exact(1 - *average, 4);
    r.fee = fee;
    return r;
}

}  // namespace engine
