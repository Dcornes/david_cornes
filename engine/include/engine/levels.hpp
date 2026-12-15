// One side of an order book: price -> size, levels at size 0 dropped. The C++ port of
// prediction_markets/books.py Levels, with exact integer prices and sizes (engine/fixed.hpp).
//
// Kept as one sorted, contiguous vector (lowest price first): a side has tens of levels, so
// inserting with a short move beats any tree or hash map, and the best levels are just its ends.
#pragma once
#include <cstddef>
#include <optional>
#include <span>
#include <utility>
#include <vector>

#include "engine/fixed.hpp"

namespace engine {

struct Level {
    Price price;
    Size size;
    friend bool operator==(const Level&, const Level&) = default;
};

class Levels {
public:
    // Start over from a snapshot's levels (any order; later duplicates win, as in Python's dict).
    void replace(std::span<const Level> levels);
    // A level's size; 0 or less removes it.
    void set(Price price, Size size);
    // A level's size changed by `delta` (a Kalshi delta); a level that reaches 0 or less goes.
    void add(Price price, Size delta);

    std::optional<Level> highest() const { return levels_.empty() ? std::nullopt : std::optional{levels_.back()}; }
    std::optional<Level> lowest() const { return levels_.empty() ? std::nullopt : std::optional{levels_.front()}; }
    // The best `count` levels: the highest prices first, or the lowest.
    std::vector<Level> top(std::size_t count, bool highest) const;

    std::size_t size() const { return levels_.size(); }
    bool empty() const { return levels_.empty(); }
    const std::vector<Level>& ascending() const { return levels_; }
    std::optional<Size> at(Price price) const;

private:
    std::vector<Level> levels_;  // lowest price first, every size > 0
};

}  // namespace engine
