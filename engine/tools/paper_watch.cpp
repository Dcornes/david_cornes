// Paper watch: both exchanges' market data into the books, and the auto trader's decision on every
// update of a pair, as the engine will trade it. Sends no orders: prints each change in a pair's
// decision and the time from a message arriving to its decision.
// Usage: paper_watch <seconds> <edge, ten-thousandths> <pairs file>
//   pairs file lines: <kalshi ticker> <polymarket market slug> <1|0 polymarket is yes> <kalshi rate> <polymarket rate>
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <mutex>
#include <optional>
#include <sstream>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include "engine/decide.hpp"
#include "engine/kalshi_book_feed.hpp"
#include "engine/polymarket_book_feed.hpp"
#include "engine/signing.hpp"
#include "engine/websocket.hpp"

using namespace engine;
using Clock = std::chrono::steady_clock;

namespace {

constexpr std::size_t kDepth = 50;  // MATCH_DEPTH

struct Pair {
    std::string ticker, market;
    bool is_yes = true;
    FeeRates rates;
    std::optional<Decision> last;
};

std::string json_list(const std::vector<std::string>& items) {
    std::string out = "[";
    for (std::size_t i = 0; i < items.size(); i++) out += (i ? ",\"" : "\"") + items[i] + "\"";
    return out + "]";
}

struct Engine {
    std::mutex lock;
    KalshiBookFeed kalshi;
    PolymarketBookFeed polymarket;
    std::vector<Pair> pairs;
    std::unordered_map<std::string, std::size_t> by_ticker, by_market;
    Price edge = 0;
    std::vector<std::int64_t> ns;
    long checks = 0, changes = 0, trades_due = 0, problems = 0;
    Clock::time_point started = Clock::now();

    void check(std::size_t i, Clock::time_point arrived) {
        Pair& p = pairs[i];
        const YesBook* k = kalshi.book(p.ticker);
        const MarketBook* m = polymarket.book(p.market);
        if (!k || !m) return;
        std::vector<Level> kb = k->bids(kDepth), ka = k->asks(kDepth);
        std::vector<Level> pb = team_bids(*m, p.is_yes, kDepth), pa = team_asks(*m, p.is_yes, kDepth);
        auto d = decide({kb, ka}, {pb, pa}, p.rates, edge);
        ns.push_back(std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - arrived).count());
        checks++;
        bool same = d.has_value() == p.last.has_value() &&
                    (!d || (d->side == p.last->side && d->limit == p.last->limit && d->past == p.last->past));
        if (same) return;
        changes++;
        if (d) trades_due++;
        double t = std::chrono::duration<double>(Clock::now() - started).count();
        if (d)
            std::printf("%7.2fs %-34s %s at %+.4f: %.4f past, %.2f contracts there (K %s / P %s)\n", t, p.ticker.c_str(),
                        d->side == Side::Buy ? "BUY " : "SELL", d->limit / 1e4, d->past / 1e4, static_cast<double>(d->available) / 100,
                        ka.empty() ? "-" : std::to_string(ka[0].price / 1e4).substr(0, 6).c_str(),
                        pb.empty() ? "-" : std::to_string(pb[0].price / 1e4).substr(0, 6).c_str());
        else
            std::printf("%7.2fs %-34s gone\n", t, p.ticker.c_str());
        p.last = d;
    }
};

}  // namespace

int main(int argc, char** argv) {
    if (argc < 4) {
        std::fprintf(stderr, "usage: paper_watch seconds edge pairs_file\n");
        return 2;
    }
    Engine e;
    int seconds = std::atoi(argv[1]);
    e.edge = static_cast<Price>(std::atoi(argv[2]));
    std::ifstream file(argv[3]);
    std::string line;
    while (std::getline(file, line)) {
        std::istringstream in(line);
        Pair p;
        int yes;
        double kr, pr;
        if (!(in >> p.ticker >> p.market >> yes >> kr >> pr)) continue;
        p.is_yes = yes != 0;
        p.rates = {kr, pr};
        e.by_ticker[p.ticker] = e.pairs.size();
        e.by_market[p.market] = e.pairs.size();
        e.pairs.push_back(p);
    }
    std::vector<std::string> tickers, markets;
    for (const Pair& p : e.pairs) {
        tickers.push_back(p.ticker);
        markets.push_back(p.market);
    }
    auto kalshi_key = KalshiSigner::from_env();
    auto poly_key = PolymarketSigner::from_env();
    if (!kalshi_key || !poly_key) {
        std::fprintf(stderr, "keys missing from the environment\n");
        return 1;
    }
    std::printf("%zu pairs, edge %.4f, %d s: market data only, no orders\n", e.pairs.size(), e.edge / 1e4, seconds);
    std::atomic<bool> stop{false};
    WebsocketOptions k{"api.elections.kalshi.com", "443", "/trade-api/ws/v2", kalshi_key->sign("GET", "/trade-api/ws/v2"),
                       R"({"id": 1, "cmd": "subscribe", "params": {"channels": ["orderbook_delta"], "market_tickers": )" + json_list(tickers) + "}}"};
    WebsocketOptions p{"api.polymarket.us", "443", "/v1/ws/markets", poly_key->sign("GET", "/v1/ws/markets"),
                       R"({"subscribe": {"requestId": "books", "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA", "marketSlugs": )" + json_list(markets) + "}}"};
    std::thread a([&] {
        try {
            run_websocket(k, [&](std::string_view raw) {
                auto arrived = Clock::now();
                std::lock_guard guard(e.lock);
                auto out = e.kalshi.on_message(raw);
                if (out.result == KalshiBookFeed::Result::Updated) {
                    if (auto it = e.by_ticker.find(out.ticker); it != e.by_ticker.end()) e.check(it->second, arrived);
                } else if (out.result != KalshiBookFeed::Result::Ignored) {
                    e.problems++;
                    std::printf("Kalshi: %s %s\n", out.ticker.c_str(), out.detail.c_str());
                }
                return true;
            }, stop);
        } catch (const std::exception& ex) { std::printf("Kalshi: %s\n", ex.what()); }
    });
    std::thread b([&] {
        try {
            run_websocket(p, [&](std::string_view raw) {
                auto arrived = Clock::now();
                std::lock_guard guard(e.lock);
                auto out = e.polymarket.on_message(raw);
                if (out.result == PolymarketBookFeed::Result::Updated) {
                    if (auto it = e.by_market.find(out.market); it != e.by_market.end()) e.check(it->second, arrived);
                } else if (out.result != PolymarketBookFeed::Result::Ignored) {
                    e.problems++;
                    std::printf("Polymarket: %s %s\n", out.market.c_str(), out.detail.c_str());
                }
                return true;
            }, stop);
        } catch (const std::exception& ex) { std::printf("Polymarket: %s\n", ex.what()); }
    });
    std::this_thread::sleep_for(std::chrono::seconds(seconds));
    stop = true;
    a.join();
    b.join();
    std::sort(e.ns.begin(), e.ns.end());
    auto at = [&](double q) { return e.ns.empty() ? 0LL : static_cast<long long>(e.ns[static_cast<std::size_t>(q * static_cast<double>(e.ns.size() - 1))]); };
    std::printf("\n%ld decisions checked, %ld changes (%ld trades due), %ld feed problems\n", e.checks, e.changes, e.trades_due, e.problems);
    std::printf("message arrived -> decision: p50 %lld ns, p99 %lld ns, max %lld ns\n", at(0.5), at(0.99), at(1.0));
}
