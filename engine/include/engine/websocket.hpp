// A TLS websocket connection to an exchange's market data (Boost.Beast, C++20 coroutines), run on
// the calling thread: one thread per exchange. Uncompressed, as the Python streams are.
#pragma once
#include <atomic>
#include <chrono>
#include <functional>
#include <string>
#include <string_view>

#include "engine/signing.hpp"  // Headers

namespace engine {

struct WebsocketOptions {
    std::string host;
    std::string port = "443";
    std::string path;
    Headers headers;          // the signed handshake headers
    std::string subscribe;    // sent once connected
    std::chrono::seconds idle_timeout{20};  // pings when quiet; a connection silent past this is dropped
};

// Connect, subscribe, then call on_message for every message until it returns false, `stop` is set,
// or the connection ends. Throws std::runtime_error when connecting fails or the connection drops
// (the caller reconnects); returns normally after a stop.
void run_websocket(const WebsocketOptions& options, const std::function<bool(std::string_view)>& on_message,
                   const std::atomic<bool>& stop);

}  // namespace engine
