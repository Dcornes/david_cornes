#include <gtest/gtest.h>

#include "engine/fixed.hpp"

using namespace engine;

TEST(Fixed, PricesAreTenThousandthsOfADollar) {
    EXPECT_EQ(parse_price("0.40"), 4000);
    EXPECT_EQ(parse_price("0.4"), 4000);
    EXPECT_EQ(parse_price("0.4000"), 4000);
    EXPECT_EQ(parse_price("1"), 10000);
    EXPECT_EQ(parse_price("0.12345"), 1235);  // past four places: rounded half away from zero
    EXPECT_EQ(parse_price("0.12344"), 1234);
    EXPECT_EQ(parse_price("-0.01"), -100);
}

TEST(Fixed, SizesAreHundredthsOfAContract) {
    EXPECT_EQ(parse_size("5"), 500);
    EXPECT_EQ(parse_size("136.8"), 13680);
    EXPECT_EQ(parse_size("-1"), -100);
    EXPECT_EQ(parse_size("2012.01"), 201201);
}

TEST(Fixed, AnythingElseIsRefused) {
    for (const char* bad : {"", ".", "-", "1e2", "0.4x", "abc", " 1", "1 "}) EXPECT_FALSE(parse_decimal(bad, 4)) << bad;
}
