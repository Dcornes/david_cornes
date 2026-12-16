#include "engine/http_client.hpp"

#include <optional>
#include <stdexcept>

#include <sys/socket.h>

#include <boost/asio/co_spawn.hpp>
#include <boost/asio/io_context.hpp>
#include <boost/asio/ssl.hpp>
#include <boost/asio/use_awaitable.hpp>
#include <boost/beast/core.hpp>
#include <boost/beast/http.hpp>
#include <boost/beast/ssl.hpp>

namespace engine {

namespace asio = boost::asio;
namespace beast = boost::beast;
namespace http = beast::http;
using tcp = asio::ip::tcp;
using Clock = std::chrono::steady_clock;

struct HttpClient::Impl {
    std::string host, port;
    bool tls;
    asio::io_context io;
    asio::ssl::context ssl_context{asio::ssl::context::tls_client};
    std::optional<beast::tcp_stream> plain;
    std::optional<beast::ssl_stream<beast::tcp_stream>> secure;
    beast::flat_buffer buffer;
    long opened = 0;

    beast::tcp_stream& lowest() { return tls ? beast::get_lowest_layer(*secure) : *plain; }
    bool open() { return tls ? secure.has_value() : plain.has_value(); }

    void drop() {
        beast::error_code ignored;
        if (open()) lowest().socket().close(ignored);
        plain.reset();
        secure.reset();
        buffer.clear();
    }

    // Whether the open connection can take a request: nothing waiting to be read (no close, no
    // close_notify, nothing unasked).
    bool still_good() {
        if (!open()) return false;
        char byte;
        auto fd = lowest().socket().native_handle();
        ssize_t n = ::recv(fd, &byte, 1, MSG_PEEK | MSG_DONTWAIT);
        return n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK);
    }

    asio::awaitable<void> connect(std::chrono::milliseconds timeout) {
        drop();
        tcp::resolver resolver(io);
        auto endpoints = co_await resolver.async_resolve(host, port, asio::use_awaitable);
        if (tls) secure.emplace(io, ssl_context);
        else plain.emplace(io);
        lowest().expires_after(timeout);
        co_await lowest().async_connect(endpoints, asio::use_awaitable);
        lowest().socket().set_option(tcp::no_delay(true));
        if (tls) {
            if (!SSL_set_tlsext_host_name(secure->native_handle(), host.c_str())) throw std::runtime_error("couldn't set the TLS server name");
            secure->set_verify_callback(asio::ssl::host_name_verification(host));
            co_await secure->async_handshake(asio::ssl::stream_base::client, asio::use_awaitable);
        }
        opened++;
    }

    template <typename Stream>
    static asio::awaitable<void> exchange(Stream& stream, beast::flat_buffer& buffer, http::request<http::string_body>& req,
                                          http::response<http::string_body>& res) {
        co_await http::async_write(stream, req, asio::use_awaitable);
        co_await http::async_read(stream, buffer, res, asio::use_awaitable);
    }

    // Run one coroutine to completion on this thread; rethrows what it threw.
    void run(asio::awaitable<void> work) {
        std::exception_ptr failure;
        asio::co_spawn(io, std::move(work), [&](std::exception_ptr e) { failure = e; });
        io.restart();
        io.run();
        if (failure) std::rethrow_exception(failure);
    }
};

HttpClient::HttpClient(std::string host, std::string port, bool tls) : impl_(std::make_unique<Impl>()) {
    impl_->host = std::move(host);
    impl_->port = std::move(port);
    impl_->tls = tls;
    impl_->ssl_context.set_default_verify_paths();
    impl_->ssl_context.set_verify_mode(asio::ssl::verify_peer);
}

HttpClient::~HttpClient() = default;

long HttpClient::connections_opened() const { return impl_->opened; }

bool HttpClient::warm(std::chrono::milliseconds timeout) {
    if (impl_->still_good()) return true;
    try {
        impl_->run(impl_->connect(timeout));
        return true;
    } catch (const std::exception&) {
        impl_->drop();
        return false;
    }
}

HttpResponse HttpClient::request(std::string_view method, std::string_view target, const Headers& headers, std::string_view body,
                                 std::chrono::milliseconds timeout) {
    Impl& s = *impl_;
    HttpResponse out;
    auto started = Clock::now();
    auto elapsed = [&] { return std::chrono::duration<double, std::milli>(Clock::now() - started).count(); };
    if (!s.still_good()) {
        try {
            s.run(s.connect(timeout));
            out.reconnected = true;
        } catch (const std::exception& e) {
            s.drop();
            out.error = std::string("couldn't connect: ") + e.what();
            out.ms = elapsed();
            return out;  // nothing went out
        }
    }
    http::request<http::string_body> req{http::string_to_verb(method), std::string(target), 11};
    req.set(http::field::host, s.host);
    req.set(http::field::user_agent, "davidcornes.com trading engine");
    req.keep_alive(true);
    for (const auto& [name, value] : headers) req.set(name, value);
    if (!body.empty()) {
        req.set(http::field::content_type, "application/json");
        req.body() = std::string(body);
    }
    req.prepare_payload();
    http::response<http::string_body> res;
    s.lowest().expires_after(timeout);
    try {
        if (s.tls) s.run(Impl::exchange(*s.secure, s.buffer, req, res));
        else s.run(Impl::exchange(*s.plain, s.buffer, req, res));
        s.lowest().expires_never();
    } catch (const std::exception& e) {
        s.drop();
        out.error = e.what();
        out.may_have_sent = true;  // once writing started, even a part-written request may have been acted on
        out.ms = elapsed();
        return out;
    }
    out.status = static_cast<int>(res.result_int());
    out.body = std::move(res.body());
    out.ms = elapsed();
    if (!res.keep_alive()) s.drop();
    return out;
}

}  // namespace engine
