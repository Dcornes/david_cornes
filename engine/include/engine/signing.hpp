// Request signing for both exchanges: Ed25519 over time (ms) + METHOD + path (no query string, no
// body), as prediction_markets/kalshi_ws.py and polymarket_us.py do. OpenSSL does the signing.
//
// Keys: Kalshi's private key as PEM or as the base64 text between the PEM lines (PKCS#8 DER);
// Polymarket US's secret as base64, its first 32 bytes the private key. Ed25519 only (Kalshi also
// allows RSA keys; the account's key is Ed25519).
#pragma once
#include <array>
#include <cstdint>
#include <memory>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace engine {

std::string base64_encode(std::span<const std::uint8_t> bytes);
std::optional<std::vector<std::uint8_t>> base64_decode(std::string_view text);  // whitespace ignored, padding optional

class Ed25519Key {
public:
    static std::optional<Ed25519Key> from_seed(std::span<const std::uint8_t> seed);  // the 32-byte private key
    static std::optional<Ed25519Key> from_pem_or_der(std::string_view text);         // PEM, or base64 PKCS#8 DER
    std::array<std::uint8_t, 64> sign(std::string_view message) const;
    std::array<std::uint8_t, 32> public_key() const;

private:
    struct Free { void operator()(void* key) const; };
    std::shared_ptr<void> key_;  // EVP_PKEY, shared: signing doesn't change it
};

using Headers = std::vector<std::pair<std::string, std::string>>;

std::int64_t now_ms();

class KalshiSigner {
public:
    KalshiSigner(std::string key_id, Ed25519Key key) : key_id_(std::move(key_id)), key_(std::move(key)) {}
    // KALSHI_API_KEY_ID (or KALSHI_PUBLIC_KEY) and KALSHI_PRIVATE_KEY; nothing if missing or unreadable.
    static std::optional<KalshiSigner> from_env();
    // `path` from /trade-api on.
    Headers sign(std::string_view method, std::string_view path, std::int64_t at_ms) const;
    Headers sign(std::string_view method, std::string_view path) const { return sign(method, path, now_ms()); }

private:
    std::string key_id_;
    Ed25519Key key_;
};

class PolymarketSigner {
public:
    PolymarketSigner(std::string key_id, Ed25519Key key) : key_id_(std::move(key_id)), key_(std::move(key)) {}
    // POLYMARKET_PUBLIC_KEY (or POLYMARKET_US_KEY_ID) and POLYMARKET_PRIVATE_KEY (or POLYMARKET_US_SECRET_KEY).
    static std::optional<PolymarketSigner> from_env();
    static std::optional<PolymarketSigner> from_secret(std::string key_id, std::string_view secret_base64);
    // `path` with /v1.
    Headers sign(std::string_view method, std::string_view path, std::int64_t at_ms) const;
    Headers sign(std::string_view method, std::string_view path) const { return sign(method, path, now_ms()); }

private:
    std::string key_id_;
    Ed25519Key key_;
};

}  // namespace engine
