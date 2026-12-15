#include <gtest/gtest.h>

#include "engine/kalshi_book_feed.hpp"

using namespace engine;
using R = KalshiBookFeed::Result;

namespace {
const char* kSnapshot = R"({"type": "orderbook_snapshot", "sid": 1, "seq": 1, "msg": {"market_ticker": "KX-A",
    "yes_dollars_fp": [["0.40", "5"], ["0.38", "12.5"]], "no_dollars_fp": [["0.55", "5"], ["0.50", "7"]]}})";
std::string delta(int seq, const char* side, const char* price, const char* size, const char* extra = "") {
    return std::string(R"({"type": "orderbook_delta", "sid": 1, "seq": )") + std::to_string(seq) +
           R"(, "msg": {"market_ticker": "KX-A", "side": ")" + side + R"(", "price_dollars": ")" + price +
           R"(", "delta_fp": ")" + size + "\"" + extra + "}}";
}
}  // namespace

TEST(KalshiBookFeed, TheYesAskIsOneMinusTheBestNoBid) {
    KalshiBookFeed feed;
    ASSERT_EQ(feed.on_message(kSnapshot).result, R::Updated);
    const YesBook* book = feed.book("KX-A");
    ASSERT_NE(book, nullptr);
    Quote q = book->quote();
    EXPECT_EQ(q.bid, (Level{4000, 500}));
    EXPECT_EQ(q.ask, (Level{4500, 500}));  // 1 - 0.55
    EXPECT_EQ(book->bids(5), (std::vector<Level>{{4000, 500}, {3800, 1250}}));
    EXPECT_EQ(book->asks(5), (std::vector<Level>{{4500, 500}, {5000, 700}}));
}

TEST(KalshiBookFeed, DeltasChangeLevelsAndRemoveEmptiedOnes) {
    KalshiBookFeed feed;
    feed.on_message(kSnapshot);
    EXPECT_EQ(feed.on_message(delta(2, "yes", "0.40", "1")).result, R::Updated);
    EXPECT_EQ(feed.book("KX-A")->quote().bid, (Level{4000, 600}));
    EXPECT_EQ(feed.on_message(delta(3, "yes", "0.40", "-6")).result, R::Updated);
    EXPECT_EQ(feed.book("KX-A")->quote().bid, (Level{3800, 1250}));
    EXPECT_EQ(feed.on_message(delta(4, "no", "0.56", "2", R"(, "ts_ms": 1797300000123)")).result, R::Updated);
    EXPECT_EQ(feed.book("KX-A")->quote().ask, (Level{4400, 200}));
    EXPECT_EQ(feed.book("KX-A")->at_ms, 1797300000123);
}

TEST(KalshiBookFeed, ASkippedSequenceNumberIsAGap) {
    KalshiBookFeed feed;
    feed.on_message(kSnapshot);
    auto out = feed.on_message(delta(3, "yes", "0.40", "1"));
    EXPECT_EQ(out.result, R::Gap);
    EXPECT_EQ(out.detail, "Kalshi order book skipped from 1 to 3");
}

TEST(KalshiBookFeed, ErrorsAndOtherMessages) {
    KalshiBookFeed feed;
    auto err = feed.on_message(R"({"type": "error", "msg": {"code": 6, "msg": "Already subscribed"}})");
    EXPECT_EQ(err.result, R::KalshiError);
    EXPECT_EQ(err.detail, "Kalshi error 6: Already subscribed");
    EXPECT_EQ(feed.on_message(R"({"type": "subscribed", "id": 1, "msg": {"channel": "orderbook_delta", "sid": 1}})").result, R::Ignored);
    EXPECT_EQ(feed.on_message("not json").result, R::Malformed);
    EXPECT_EQ(feed.on_message(R"({"type": "orderbook_delta", "sid": 9, "seq": 1, "msg": {"market_ticker": "KX-B"}})").result, R::Malformed);
}

TEST(KalshiBookFeed, AFreshSnapshotReplacesTheBook) {
    KalshiBookFeed feed;
    feed.on_message(kSnapshot);
    feed.on_message(R"({"type": "orderbook_snapshot", "sid": 1, "seq": 2, "msg": {"market_ticker": "KX-A", "yes_dollars_fp": [["0.10", "1"]], "no_dollars_fp": null}})");
    Quote q = feed.book("KX-A")->quote();
    EXPECT_EQ(q.bid, (Level{1000, 100}));
    EXPECT_FALSE(q.ask);
}
