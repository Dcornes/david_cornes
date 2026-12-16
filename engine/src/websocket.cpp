#include "engine/websocket.hpp"

#include <stdexcept>

#include <boost/asio/co_spawn.hpp>
#include <boost/asio/detached.hpp>
#include <boost/asio/io_context.hpp>
#include <boost/asio/ssl.hpp>
#include <boost/asio/steady_timer.hpp>
#include <boost/asio/use_awaitable.hpp>
#include <boost/beast/core.hpp>
#include <boost/beast/ssl.hpp>
#include <boost/beast/websocket.hpp>
#include <boost/beast/websocket/ssl.hpp>

namespace engine {

namespace asio = boost::asio;
namespace beast = boost::beast;
namespace ws = beast::websocket;
using tcp = asio::ip::tcp;
using Stream = ws::stream<beast::ssl_stream<beast::tcp_stream>>;

namespace {

asio::awaitable<void> session(Stream& stream, const WebsocketOptions& options,
                              const std::function<bool(std::string_view)>& on_message, bool& stopped) {
    auto executor = co_await asio::this_coro::executor;
    tcp::resolver resolver(executor);
    auto endpoints = co_await resolver.async_resolve(options.host, options.port, asio::use_awaitable);
    auto& tcp_layer = beast::get_lowest_layer(stream);
    tcp_layer.expires_after(std::chrono::seconds(15));
    co_await tcp_layer.async_connect(endpoints, asio::use_awaitable);
    tcp_layer.socket().set_option(tcp::no_delay(true));
    if (!SSL_set_tlsext_host_name(stream.next_layer().native_handle(), options.host.c_str()))
        throw std::runtime_error("couldn't set the TLS server name");
    stream.next_layer().set_verify_callback(asio::ssl::host_name_verification(options.host));
    co_await stream.next_layer().async_handshake(asio::ssl::stream_base::client, asio::use_awaitable);
    tcp_layer.expires_never();  // the websocket's own timeouts from here
    ws::stream_base::timeout timeouts{};
    timeouts.handshake_timeout = std::chrono::seconds(15);
    timeouts.idle_timeout = options.idle_timeout;
    timeouts.keep_alive_pings = true;
    stream.set_option(timeouts);
    stream.set_option(ws::stream_base::decorator([&options](ws::request_type& request) {
        for (const auto& [name, value] : options.headers) request.set(name, value);
    }));
    stream.read_message_max(64 * 1024 * 1024);
    co_await stream.async_handshake(options.host, options.path, asio::use_awaitable);
    if (!options.subscribe.empty()) {
        stream.text(true);
        co_await stream.async_write(asio::buffer(options.subscribe), asio::use_awaitable);
    }
    beast::flat_buffer buffer;
    for (;;) {
        buffer.clear();
        co_await stream.async_read(buffer, asio::use_awaitable);
        auto data = buffer.cdata();
        if (!on_message(std::string_view(static_cast<const char*>(data.data()), data.size()))) {
            stopped = true;
            co_return;
        }
    }
}

}  // namespace

void run_websocket(const WebsocketOptions& options, const std::function<bool(std::string_view)>& on_message,
                   const std::atomic<bool>& stop) {
    asio::io_context io;
    asio::ssl::context tls(asio::ssl::context::tls_client);
    tls.set_default_verify_paths();
    tls.set_verify_mode(asio::ssl::verify_peer);
    Stream stream(io, tls);
    bool stopped = false;
    std::exception_ptr failure;
    asio::co_spawn(io, session(stream, options, on_message, stopped), [&](std::exception_ptr e) { failure = e; });
    // Watch for a stop from another thread: close the connection, which ends the read.
    asio::steady_timer watch(io);
    std::function<void()> check = [&] {
        watch.expires_after(std::chrono::milliseconds(100));
        watch.async_wait([&](beast::error_code ec) {
            if (ec) return;
            if (stop.load(std::memory_order_relaxed)) {
                stopped = true;
                beast::get_lowest_layer(stream).close();
                return;
            }
            check();
        });
    };
    check();
    while (io.run_one()) {
        if (failure || (stopped && !failure)) {
            // the session is over: stop watching
            watch.cancel();
        }
    }
    if (stopped) return;
    if (failure) {
        try {
            std::rethrow_exception(failure);
        } catch (const std::exception& e) {
            throw std::runtime_error(std::string("websocket ") + options.host + options.path + ": " + e.what());
        }
    }
}

}  // namespace engine
