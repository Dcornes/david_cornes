#include "engine/signing.hpp"

#include <chrono>
#include <cstdlib>
#include <stdexcept>

#include <openssl/evp.h>
#include <openssl/pem.h>
#include <openssl/x509.h>

namespace engine {

namespace {
constexpr char kAlphabet[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

int value_of(char c) {
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '+' || c == '-') return 62;
    if (c == '/' || c == '_') return 63;
    return -1;
}

std::string upper(std::string_view s) {
    std::string out(s);
    for (char& c : out)
        if (c >= 'a' && c <= 'z') c = static_cast<char>(c - 'a' + 'A');
    return out;
}

std::string_view without_query(std::string_view path) { return path.substr(0, path.find('?')); }

std::string env(const char* name) {
    const char* v = std::getenv(name);
    std::string s = v ? v : "";
    while (!s.empty() && (s.back() == ' ' || s.back() == '\n' || s.back() == '\r')) s.pop_back();
    std::size_t start = s.find_first_not_of(" \n\r");
    return start == std::string::npos ? std::string{} : s.substr(start);
}
}  // namespace

std::string base64_encode(std::span<const std::uint8_t> bytes) {
    std::string out;
    out.reserve((bytes.size() + 2) / 3 * 4);
    std::size_t i = 0;
    for (; i + 2 < bytes.size(); i += 3) {
        std::uint32_t n = (std::uint32_t{bytes[i]} << 16) | (std::uint32_t{bytes[i + 1]} << 8) | bytes[i + 2];
        out += kAlphabet[n >> 18 & 63]; out += kAlphabet[n >> 12 & 63]; out += kAlphabet[n >> 6 & 63]; out += kAlphabet[n & 63];
    }
    if (std::size_t left = bytes.size() - i) {
        std::uint32_t n = std::uint32_t{bytes[i]} << 16 | (left == 2 ? std::uint32_t{bytes[i + 1]} << 8 : 0u);
        out += kAlphabet[n >> 18 & 63]; out += kAlphabet[n >> 12 & 63];
        out += left == 2 ? kAlphabet[n >> 6 & 63] : '=';
        out += '=';
    }
    return out;
}

std::optional<std::vector<std::uint8_t>> base64_decode(std::string_view text) {
    std::vector<std::uint8_t> out;
    std::uint32_t acc = 0;
    int bits = 0;
    for (char c : text) {
        if (c == ' ' || c == '\n' || c == '\r' || c == '\t' || c == '=') continue;
        int v = value_of(c);
        if (v < 0) return std::nullopt;
        acc = acc << 6 | static_cast<std::uint32_t>(v);
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            out.push_back(static_cast<std::uint8_t>(acc >> bits & 0xFF));
        }
    }
    return out;
}

void Ed25519Key::Free::operator()(void* key) const { EVP_PKEY_free(static_cast<EVP_PKEY*>(key)); }

std::optional<Ed25519Key> Ed25519Key::from_seed(std::span<const std::uint8_t> seed) {
    if (seed.size() != 32) return std::nullopt;
    EVP_PKEY* key = EVP_PKEY_new_raw_private_key(EVP_PKEY_ED25519, nullptr, seed.data(), seed.size());
    if (!key) return std::nullopt;
    Ed25519Key out;
    out.key_ = std::shared_ptr<void>(key, Free{});
    return out;
}

std::optional<Ed25519Key> Ed25519Key::from_pem_or_der(std::string_view text) {
    EVP_PKEY* key = nullptr;
    if (text.starts_with("-----BEGIN")) {
        BIO* bio = BIO_new_mem_buf(text.data(), static_cast<int>(text.size()));
        if (!bio) return std::nullopt;
        key = PEM_read_bio_PrivateKey(bio, nullptr, nullptr, nullptr);
        BIO_free(bio);
    } else {
        auto der = base64_decode(text);
        if (!der) return std::nullopt;
        const unsigned char* p = der->data();
        key = d2i_AutoPrivateKey(nullptr, &p, static_cast<long>(der->size()));
    }
    if (!key) return std::nullopt;
    if (EVP_PKEY_get_id(key) != EVP_PKEY_ED25519) {  // an RSA key, say: not handled here
        EVP_PKEY_free(key);
        return std::nullopt;
    }
    Ed25519Key out;
    out.key_ = std::shared_ptr<void>(key, Free{});
    return out;
}

std::array<std::uint8_t, 64> Ed25519Key::sign(std::string_view message) const {
    std::array<std::uint8_t, 64> signature{};
    EVP_MD_CTX* ctx = EVP_MD_CTX_new();
    std::size_t length = signature.size();
    bool ok = ctx && EVP_DigestSignInit(ctx, nullptr, nullptr, nullptr, static_cast<EVP_PKEY*>(key_.get())) == 1 &&
              EVP_DigestSign(ctx, signature.data(), &length, reinterpret_cast<const unsigned char*>(message.data()), message.size()) == 1;
    EVP_MD_CTX_free(ctx);
    if (!ok || length != 64) throw std::runtime_error("Ed25519 signing failed");
    return signature;
}

std::array<std::uint8_t, 32> Ed25519Key::public_key() const {
    std::array<std::uint8_t, 32> out{};
    std::size_t length = out.size();
    EVP_PKEY_get_raw_public_key(static_cast<EVP_PKEY*>(key_.get()), out.data(), &length);
    return out;
}

std::int64_t now_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::system_clock::now().time_since_epoch()).count();
}

std::optional<KalshiSigner> KalshiSigner::from_env() {
    std::string id = env("KALSHI_API_KEY_ID");
    if (id.empty()) id = env("KALSHI_PUBLIC_KEY");
    std::string private_key = env("KALSHI_PRIVATE_KEY");
    if (id.empty() || private_key.empty()) return std::nullopt;
    auto key = Ed25519Key::from_pem_or_der(private_key);
    if (!key) return std::nullopt;
    return KalshiSigner(std::move(id), std::move(*key));
}

Headers KalshiSigner::sign(std::string_view method, std::string_view path, std::int64_t at_ms) const {
    std::string timestamp = std::to_string(at_ms);
    auto signature = key_.sign(timestamp + upper(method) + std::string(without_query(path)));
    return {{"KALSHI-ACCESS-KEY", key_id_}, {"KALSHI-ACCESS-TIMESTAMP", timestamp}, {"KALSHI-ACCESS-SIGNATURE", base64_encode(signature)}};
}

std::optional<PolymarketSigner> PolymarketSigner::from_secret(std::string key_id, std::string_view secret_base64) {
    auto raw = base64_decode(secret_base64);
    if (!raw || raw->size() < 32) return std::nullopt;
    auto key = Ed25519Key::from_seed(std::span(raw->data(), 32));
    if (!key) return std::nullopt;
    return PolymarketSigner(std::move(key_id), std::move(*key));
}

std::optional<PolymarketSigner> PolymarketSigner::from_env() {
    std::string id = env("POLYMARKET_PUBLIC_KEY");
    if (id.empty()) id = env("POLYMARKET_US_KEY_ID");
    std::string secret = env("POLYMARKET_PRIVATE_KEY");
    if (secret.empty()) secret = env("POLYMARKET_US_SECRET_KEY");
    if (id.empty() || secret.empty()) return std::nullopt;
    return from_secret(std::move(id), secret);
}

Headers PolymarketSigner::sign(std::string_view method, std::string_view path, std::int64_t at_ms) const {
    std::string timestamp = std::to_string(at_ms);
    auto signature = key_.sign(timestamp + upper(method) + std::string(without_query(path)));
    return {{"X-PM-Access-Key", key_id_}, {"X-PM-Timestamp", timestamp}, {"X-PM-Signature", base64_encode(signature)}};
}

}  // namespace engine
