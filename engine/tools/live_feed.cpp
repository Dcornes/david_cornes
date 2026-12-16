// Read both exchanges' market data for a while and report: messages, book updates, gaps, errors,
// and the time to apply a message to the books. Market data only: sends no orders.
// Keys from the environment (KALSHI_*, POLYMARKET_*). Usage:
//   live_feed <seconds> <kalshi tickers, comma separated> <polymarket slugs, comma separated>
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "engine/kalshi_book_feed.hpp"
#include "engine/polymarket_book_feed.hpp"
#include "engine/signing.hpp"
#include "engine/websocket.hpp"

using namespace engine;
using Clock = std::chrono::steady_clock;

namespace {

std::vector<std::string> split(const std::string& s) {
    std::vector<std::string> out;
    std::size_t start = 0;
    while (start <= s.size()) {
        std::size_t end = s.find(',', start);
        if (end == std::string::npos) end = s.size();
        if (end > start) out.push_back(s.substr(start, end - start));
        start = end + 1;
    }
    return out;
}

std::string json_list(const std::vector<std::string>& items) {
    std::string out = "[";
    for (std::size_t i = 0; i < items.size(); i++) out += (i ? ",\"" : "\"") + items[i] + "\"";
    return out + "]";
}

struct Tally {
    long messages = 0, updates = 0, gaps = 0, errors = 0, malformed = 0;
    std::vector<std::int64_t> ns;
    std::string last_error;
};

void report(const char* name, Tally& t) {
    std::sort(t.ns.begin(), t.ns.end());
    auto at = [&](double q) { return t.ns.empty() ? 0 : t.ns[static_cast<std::size_t>(q * static_cast<double>(t.ns.size() - 1))]; };
    std::printf("%-10s messages %6ld  updates %6ld  gaps %ld  errors %ld  malformed %ld   apply p50 %5lld ns  p99 %6lld ns  max %7lld ns\n",
                name, t.messages, t.updates, t.gaps, t.errors, t.malformed, static_cast<long long>(at(0.5)),
                static_cast<long long>(at(0.99)), static_cast<long long>(at(1.0)));
    if (!t.last_error.empty()) std::printf("           last error: %s\n", t.last_error.c_str());
}

template <typename Feed, typename Result>
void stream(const char* name, WebsocketOptions options, Feed& feed, Tally& tally, std::atomic<bool>& stop, std::mutex& print) {
    try {
        run_websocket(options, [&](std::string_view raw) {
            auto start = Clock::now();
            auto out = feed.on_message(raw);
            tally.ns.push_back(std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - start).count());
            tally.messages++;
            switch (out.result) {
                case Result::Updated: tally.updates++; break;
                case Result::Malformed: tally.malformed++; tally.last_error = out.detail; break;
                case Result::Ignored: break;
                default:
                    if constexpr (requires { Result::Gap; })
                        if (out.result == Result::Gap) { tally.gaps++; break; }
                    tally.errors++;
                    tally.last_error = out.detail;
            }
            return true;
        }, stop);
    } catch (const std::exception& e) {
        std::lock_guard lock(print);
        std::printf("%s: %s\n", name, e.what());
    }
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 4) {
        std::fprintf(stderr, "usage: live_feed seconds kalshi_tickers polymarket_slugs\n");
        return 2;
    }
    int seconds = std::atoi(argv[1]);
    auto tickers = split(argv[2]), slugs = split(argv[3]);
    auto kalshi_key = KalshiSigner::from_env();
    auto poly_key = PolymarketSigner::from_env();
    if (!kalshi_key || !poly_key) {
        std::fprintf(stderr, "keys missing from the environment (Kalshi %s, Polymarket %s)\n", kalshi_key ? "ok" : "missing", poly_key ? "ok" : "missing");
        return 1;
    }
    WebsocketOptions k{"api.elections.kalshi.com", "443", "/trade-api/ws/v2", kalshi_key->sign("GET", "/trade-api/ws/v2"),
                       R"({"id": 1, "cmd": "subscribe", "params": {"channels": ["orderbook_delta"], "market_tickers": )" + json_list(tickers) + "}}"};
    WebsocketOptions p{"api.polymarket.us", "443", "/v1/ws/markets", poly_key->sign("GET", "/v1/ws/markets"),
                       R"({"subscribe": {"requestId": "books", "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA", "marketSlugs": )" + json_list(slugs) + "}}"};
    KalshiBookFeed kalshi;
    PolymarketBookFeed polymarket;
    Tally kt, pt;
    std::atomic<bool> stop{false};
    std::mutex print;
    std::thread a([&] { stream<KalshiBookFeed, KalshiBookFeed::Result>("Kalshi", k, kalshi, kt, stop, print); });
    std::thread b([&] { stream<PolymarketBookFeed, PolymarketBookFeed::Result>("Polymarket", p, polymarket, pt, stop, print); });
    std::this_thread::sleep_for(std::chrono::seconds(seconds));
    stop = true;
    a.join();
    b.join();
    std::printf("%d seconds, %zu Kalshi markets asked (%zu books), %zu Polymarket markets asked (%zu books)\n", seconds, tickers.size(),
                kalshi.markets(), slugs.size(), polymarket.markets());
    report("Kalshi", kt);
    report("Polymarket", pt);
}
