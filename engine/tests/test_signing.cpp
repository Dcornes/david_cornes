#include <gtest/gtest.h>

#include "engine/signing.hpp"

using namespace engine;

namespace {
// RFC 8032's first Ed25519 test key (a published test value), as Kalshi's PKCS#8 DER in base64.
const char* kDer = "MC4CAQAwBQYDK2VwBCIEIJ1hsZ3v/VpguoRK9JLsLMREScVpezJpGXA7rAMcrn9g";
const std::vector<std::uint8_t> kSeed = {
    0x9d, 0x61, 0xb1, 0x9d, 0xef, 0xfd, 0x5a, 0x60, 0xba, 0x84, 0x4a, 0xf4, 0x92, 0xec, 0x2c, 0xc4,
    0x44, 0x49, 0xc5, 0x69, 0x7b, 0x32, 0x69, 0x19, 0x70, 0x3b, 0xac, 0x03, 0x1c, 0xae, 0x7f, 0x60};

std::string header(const Headers& h, std::string_view name) {
    for (const auto& [k, v] : h)
        if (k == name) return v;
    return "";
}
}  // namespace

TEST(Signing, Base64RoundTrips) {
    for (std::size_t n = 0; n < 40; n++) {
        std::vector<std::uint8_t> bytes(n);
        for (std::size_t i = 0; i < n; i++) bytes[i] = static_cast<std::uint8_t>(i * 37 + 11);
        auto back = base64_decode(base64_encode(bytes));
        ASSERT_TRUE(back);
        EXPECT_EQ(*back, bytes);
    }
    EXPECT_EQ(base64_encode(std::vector<std::uint8_t>{'h', 'i'}), "aGk=");
    EXPECT_FALSE(base64_decode("not*base64"));
}

TEST(Signing, TheRfcPublicKey) {
    auto key = Ed25519Key::from_seed(kSeed);
    ASSERT_TRUE(key);
    auto pub = key->public_key();
    EXPECT_EQ(base64_encode(pub), "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo=");
}

// Signatures the bot's own Python key classes make (prediction_markets kalshi_ws.KalshiKey and
// polymarket_us.PolymarketUSKey) for the same key, time and request.
TEST(Signing, KalshiMatchesPython) {
    auto key = Ed25519Key::from_pem_or_der(kDer);
    ASSERT_TRUE(key);
    KalshiSigner signer("kid", *key);
    auto h = signer.sign("post", "/trade-api/v2/portfolio/events/orders?x=1", 1700000000000);  // the query isn't signed
    EXPECT_EQ(header(h, "KALSHI-ACCESS-KEY"), "kid");
    EXPECT_EQ(header(h, "KALSHI-ACCESS-TIMESTAMP"), "1700000000000");
    EXPECT_EQ(header(h, "KALSHI-ACCESS-SIGNATURE"),
              "4BFywO0dNlep2RG9ZmPZ35o/gjWD28RZjAm9LeHYn2s3W+1GRE/8rGalXaZQB1bi/fUqe1/Ev5Fd/XIwXgccDQ==");
}

TEST(Signing, PolymarketMatchesPython) {
    std::vector<std::uint8_t> secret = kSeed;
    secret.resize(64);  // the secret is 64 bytes, the private key its first 32
    auto signer = PolymarketSigner::from_secret("pid", base64_encode(secret));
    ASSERT_TRUE(signer);
    auto h = signer->sign("POST", "/v1/orders", 1700000000000);
    EXPECT_EQ(header(h, "X-PM-Access-Key"), "pid");
    EXPECT_EQ(header(h, "X-PM-Signature"),
              "l/ry9TVLSH7BiT8MhbMrgAvrZzz61esR9V567RoRuEXADHNFk1rza0I+erHgAdQjTsT5Hke29D+9cYizzg01DA==");
}

TEST(Signing, BadKeysAreRefused) {
    EXPECT_FALSE(Ed25519Key::from_pem_or_der("bm90IGEga2V5"));
    EXPECT_FALSE(PolymarketSigner::from_secret("pid", "c2hvcnQ="));
}
