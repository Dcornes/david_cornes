#include <gtest/gtest.h>

#include "engine/polymarket_book_feed.hpp"

using namespace engine;
using R = PolymarketBookFeed::Result;

namespace {
const char* kBook = R"({"marketData": {"marketSlug": "aec-nba-mil-dal-2026-12-14", "transactTime": "2026-12-14T20:00:01.5Z",
    "bids": [{"px": {"value": "0.41", "currency": "USD"}, "qty": "120"}, {"px": {"value": "0.40", "currency": "USD"}, "qty": "7.5"}],
    "offers": [{"px": {"value": "0.44", "currency": "USD"}, "qty": "30"}, {"px": "0.46", "qty": 12}]}})";
}

TEST(PolymarketBookFeed, AWholeBookPerMessage) {
    PolymarketBookFeed feed;
    auto out = feed.on_message(kBook);
    ASSERT_EQ(out.result, R::Updated);
    EXPECT_EQ(out.market, "aec-nba-mil-dal-2026-12-14");
    const MarketBook* b = feed.book(out.market);
    ASSERT_NE(b, nullptr);
    EXPECT_EQ(b->quote().bid, (Level{4100, 12000}));
    EXPECT_EQ(b->quote().ask, (Level{4400, 3000}));
    EXPECT_EQ(b->asks.top(5, false), (std::vector<Level>{{4400, 3000}, {4600, 1200}}));  // a bare price and number too
    EXPECT_TRUE(b->moved);
    feed.on_message(kBook);  // the same stamp again: a resend, not the exchange moving
    EXPECT_FALSE(feed.book(out.market)->moved);
    feed.on_message(R"({"marketData": {"marketSlug": "aec-nba-mil-dal-2026-12-14", "bids": [], "offers": []}})");
    EXPECT_FALSE(feed.book(out.market)->quote().bid);
}

TEST(PolymarketBookFeed, TheOtherTeamSeesTheMirror) {
    PolymarketBookFeed feed;
    feed.on_message(kBook);
    const MarketBook& b = *feed.book("aec-nba-mil-dal-2026-12-14");
    Quote other = team_quote(b, false);
    EXPECT_EQ(other.bid, (Level{5600, 3000}));  // 1 - the best offer
    EXPECT_EQ(other.ask, (Level{5900, 12000}));  // 1 - the best bid
    EXPECT_EQ(team_bids(b, false, 5), (std::vector<Level>{{5600, 3000}, {5400, 1200}}));
    EXPECT_EQ(team_asks(b, false, 5), (std::vector<Level>{{5900, 12000}, {6000, 750}}));
    EXPECT_EQ(team_quote(b, true).bid, b.quote().bid);
}

TEST(PolymarketBookFeed, ErrorsAndOtherMessages) {
    PolymarketBookFeed feed;
    auto err = feed.on_message(R"({"error": "unauthorized"})");
    EXPECT_EQ(err.result, R::ExchangeError);
    EXPECT_EQ(err.detail, "Polymarket US error: \"unauthorized\"");
    EXPECT_EQ(feed.on_message(R"({"heartbeat": {}})").result, R::Ignored);
    EXPECT_EQ(feed.on_message("{").result, R::Malformed);
    EXPECT_EQ(feed.on_message(R"({"marketData": {"marketSlug": "m", "bids": [{"qty": "1"}]}})").result, R::Malformed);
}
