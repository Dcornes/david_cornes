// The HTTP client against a local fake exchange (plain HTTP on 127.0.0.1): nothing leaves the machine.
#include <gtest/gtest.h>

#include <atomic>
#include <mutex>
#include <thread>
#include <vector>

#include <boost/asio.hpp>
#include <boost/beast/core.hpp>
#include <boost/beast/http.hpp>

#include "engine/http_client.hpp"

using namespace engine;
namespace asio = boost::asio;
namespace beast = boost::beast;
namespace http = beast::http;
using tcp = asio::ip::tcp;

namespace {

// Answers each request with {"echo": <its body>}; close_after: close the connection after that many
// answers on it; silent: read requests and never answer.
class FakeExchange {
public:
    explicit FakeExchange(int close_after = 0, bool silent = false) : close_after_(close_after), silent_(silent) {
        acceptor_.open(tcp::v4());
        acceptor_.set_option(asio::socket_base::reuse_address(true));
        acceptor_.bind({asio::ip::make_address("127.0.0.1"), 0});
        acceptor_.listen();
        port_ = acceptor_.local_endpoint().port();
        thread_ = std::thread([this] { serve(); });
    }
    ~FakeExchange() {
        stop_ = true;
        {  // wake the blocked accept with a connection of our own (closing the acceptor from here doesn't)
            asio::io_context io;
            tcp::socket wake(io);
            beast::error_code ec;
            wake.connect({asio::ip::make_address("127.0.0.1"), port_}, ec);
        }
        thread_.join();
    }
    std::string port() const { return std::to_string(port_); }
    int connections() const { return connections_; }
    std::vector<std::string> seen() {
        std::lock_guard g(lock_);
        return seen_;
    }

private:
    void serve() {
        while (!stop_) {
            beast::error_code ec;
            tcp::socket socket(io_);
            acceptor_.accept(socket, ec);
            if (ec || stop_) return;
            connections_++;
            beast::flat_buffer buffer;
            for (int answered = 0;; answered++) {
                http::request<http::string_body> req;
                http::read(socket, buffer, req, ec);
                if (ec) break;
                {
                    std::lock_guard g(lock_);
                    seen_.push_back(std::string(req.method_string()) + " " + std::string(req.target()) + " " +
                                    std::string(req["X-Test"]) + " " + req.body());
                }
                if (silent_) {
                    std::this_thread::sleep_for(std::chrono::milliseconds(400));
                    break;
                }
                http::response<http::string_body> res{http::status::ok, 11};
                res.set(http::field::content_type, "application/json");
                res.body() = "{\"echo\": \"" + req.body() + "\"}";
                res.keep_alive(true);
                res.prepare_payload();
                http::write(socket, res, ec);
                if (ec || (close_after_ && answered + 1 >= close_after_)) break;
            }
            socket.shutdown(tcp::socket::shutdown_both, ec);
            socket.close(ec);
        }
    }

    asio::io_context io_;
    tcp::acceptor acceptor_{io_};
    unsigned short port_ = 0;
    int close_after_;
    bool silent_;
    std::atomic<bool> stop_{false};
    std::atomic<int> connections_{0};
    std::mutex lock_;
    std::vector<std::string> seen_;
    std::thread thread_;
};

}  // namespace

TEST(HttpClient, OneConnectionKeptForManyRequests) {
    FakeExchange fake;
    HttpClient client("127.0.0.1", fake.port(), false);
    ASSERT_TRUE(client.warm());
    for (int i = 0; i < 5; i++) {
        auto r = client.request("POST", "/v1/orders", {{"X-Test", "t" + std::to_string(i)}}, "b" + std::to_string(i));
        ASSERT_EQ(r.status, 200) << r.error;
        EXPECT_EQ(r.body, "{\"echo\": \"b" + std::to_string(i) + "\"}");
        EXPECT_FALSE(r.reconnected);  // warmed first
    }
    EXPECT_EQ(fake.connections(), 1);
    EXPECT_EQ(client.connections_opened(), 1);
    EXPECT_EQ(fake.seen()[2], "POST /v1/orders t2 b2");
}

TEST(HttpClient, AConnectionTheServerClosedIsReplacedBeforeSending) {
    FakeExchange fake(1);  // closes after every answer
    HttpClient client("127.0.0.1", fake.port(), false);
    for (int i = 0; i < 3; i++) {
        auto first = client.request("GET", "/x", {}, "");
        ASSERT_EQ(first.status, 200) << first.error;
        std::this_thread::sleep_for(std::chrono::milliseconds(50));  // the close reaches us
    }
    EXPECT_EQ(fake.connections(), 3);
    EXPECT_EQ(fake.seen().size(), 3u);  // each sent once, none lost to a dead connection
}

TEST(HttpClient, NoAnswerMayHaveBeenSent) {
    FakeExchange fake(0, true);
    HttpClient client("127.0.0.1", fake.port(), false);
    auto r = client.request("POST", "/v1/orders", {}, "{}", std::chrono::milliseconds(150));
    EXPECT_EQ(r.status, 0);
    EXPECT_TRUE(r.may_have_sent);
    EXPECT_FALSE(r.error.empty());
}

TEST(HttpClient, NoConnectionNothingSent) {
    unsigned short port;
    {
        asio::io_context io;
        tcp::acceptor a(io, {asio::ip::make_address("127.0.0.1"), 0});
        port = a.local_endpoint().port();
    }  // closed: nothing listens there now
    HttpClient client("127.0.0.1", std::to_string(port), false);
    auto r = client.request("POST", "/v1/orders", {}, "{}", std::chrono::milliseconds(500));
    EXPECT_EQ(r.status, 0);
    EXPECT_FALSE(r.may_have_sent);
}
