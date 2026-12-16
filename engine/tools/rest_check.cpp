// The kept-open REST connection, live, with a read-only request: each exchange's balance (signed GET),
// a few times over one connection. Prints status codes and round trips only, never the balances.
// Places no orders. Keys from the environment.
#include <cstdio>
#include <thread>

#include "engine/http_client.hpp"
#include "engine/signing.hpp"

using namespace engine;

int main() {
    auto k = KalshiSigner::from_env();
    auto p = PolymarketSigner::from_env();
    if (!k || !p) { std::fprintf(stderr, "keys missing\n"); return 1; }
    HttpClient kalshi("api.elections.kalshi.com"), poly("api.polymarket.us");
    const char* kpath = "/trade-api/v2/portfolio/balance";
    const char* ppath = "/v1/account/balances";
    for (int i = 0; i < 6; i++) {
        auto a = kalshi.request("GET", kpath, k->sign("GET", kpath));
        auto b = poly.request("GET", ppath, p->sign("GET", ppath));
        std::printf("try %d  Kalshi HTTP %d %6.1f ms%s   Polymarket HTTP %d %6.1f ms%s%s%s\n", i + 1, a.status, a.ms,
                    a.reconnected ? " (new connection)" : "", b.status, b.ms, b.reconnected ? " (new connection)" : "",
                    a.error.empty() ? "" : ("  Kalshi: " + a.error).c_str(), b.error.empty() ? "" : ("  Polymarket: " + b.error).c_str());
        std::this_thread::sleep_for(std::chrono::milliseconds(500));
    }
    std::printf("connections opened: Kalshi %ld, Polymarket %ld\n", kalshi.connections_opened(), poly.connections_opened());
}
