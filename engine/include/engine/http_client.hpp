// A kept-open HTTP/1.1 connection to one exchange's REST API (Boost.Beast), for the order sender's
// thread: requests go one at a time on the calling thread, over a connection kept warm between them.
// A connection the server has closed (or sent anything unasked on) is noticed before a request is
// written and replaced, so an order isn't lost to a stale connection. Nothing is retried after a
// request may have gone out: an order could be placed twice.
#pragma once
#include <chrono>
#include <memory>
#include <string>
#include <string_view>

#include "engine/signing.hpp"  // Headers

namespace engine {

struct HttpResponse {
    int status = 0;          // 0: no answer
    std::string body;
    double ms = 0;           // the round trip, connecting included if it had to
    std::string error;       // why there was no answer
    bool may_have_sent = false;  // no answer, but the request may have reached the exchange
    bool reconnected = false;    // a new connection was opened for it
};

class HttpClient {
public:
    // tls false: plain HTTP (the tests' local fake exchange).
    HttpClient(std::string host, std::string port = "443", bool tls = true);
    ~HttpClient();
    HttpClient(const HttpClient&) = delete;
    HttpClient& operator=(const HttpClient&) = delete;

    HttpResponse request(std::string_view method, std::string_view target, const Headers& headers, std::string_view body = {},
                         std::chrono::milliseconds timeout = std::chrono::seconds(10));
    // Open the connection now (or check it's still open), so the next request doesn't wait on it.
    bool warm(std::chrono::milliseconds timeout = std::chrono::seconds(10));
    long connections_opened() const;

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace engine
