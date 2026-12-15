#include "engine/levels.hpp"

#include <algorithm>

namespace engine {

namespace {
auto find(std::vector<Level>& v, Price price) {
    return std::lower_bound(v.begin(), v.end(), price, [](const Level& l, Price p) { return l.price < p; });
}
}  // namespace

void Levels::replace(std::span<const Level> levels) {
    levels_.clear();
    for (const Level& l : levels) set(l.price, l.size);
}

void Levels::set(Price price, Size size) {
    auto it = find(levels_, price);
    bool here = it != levels_.end() && it->price == price;
    if (size > 0) {
        if (here) it->size = size;
        else levels_.insert(it, Level{price, size});
    } else if (here) {
        levels_.erase(it);
    }
}

void Levels::add(Price price, Size delta) {
    auto it = find(levels_, price);
    bool here = it != levels_.end() && it->price == price;
    set(price, (here ? it->size : 0) + delta);
}

std::vector<Level> Levels::top(std::size_t count, bool highest) const {
    std::size_t n = std::min(count, levels_.size());
    std::vector<Level> out;
    out.reserve(n);
    if (highest) out.assign(levels_.rbegin(), levels_.rbegin() + static_cast<std::ptrdiff_t>(n));
    else out.assign(levels_.begin(), levels_.begin() + static_cast<std::ptrdiff_t>(n));
    return out;
}

std::optional<Size> Levels::at(Price price) const {
    auto it = std::lower_bound(levels_.begin(), levels_.end(), price, [](const Level& l, Price p) { return l.price < p; });
    if (it != levels_.end() && it->price == price) return it->size;
    return std::nullopt;
}

}  // namespace engine
