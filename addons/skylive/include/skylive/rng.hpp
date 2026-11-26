#pragma once

#include <array>
#include <cstdint>
#include <limits>
#include <stdexcept>

namespace skylive {

class DeterministicRng {
public:
    explicit DeterministicRng(uint64_t seed = 42ULL) { reseed(seed); }

    void reseed(uint64_t seed) {
        uint64_t z = seed + 0x9E3779B97F4A7C15ULL;
        for (size_t i = 0; i < 4; ++i) {
            z += 0x9E3779B97F4A7C15ULL;
            uint64_t x = z;
            x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9ULL;
            x = (x ^ (x >> 27)) * 0x94D049BB133111EBULL;
            s_[i] = x ^ (x >> 31);
        }
        if ((s_[0] | s_[1] | s_[2] | s_[3]) == 0ULL) {
            s_[0] = 0x123456789ABCDEF0ULL;
        }
    }

    uint64_t next_u64() {
        const uint64_t result = rotl(s_[1] * 5ULL, 7) * 9ULL;
        const uint64_t t = s_[1] << 17;
        s_[2] ^= s_[0];
        s_[3] ^= s_[1];
        s_[1] ^= s_[2];
        s_[0] ^= s_[3];
        s_[2] ^= t;
        s_[3] = rotl(s_[3], 45);
        return result;
    }

    uint32_t next_u32() { return static_cast<uint32_t>(next_u64() >> 32); }

    double next_unit() {
        // 53 bits of uniform precision in [0.0, 1.0)
        return static_cast<double>(next_u64() >> 11) * (1.0 / 9007199254740992.0);
    }

    bool chance(double p) {
        if (p <= 0.0) return false;
        if (p >= 1.0) return true;
        return next_unit() < p;
    }

    int32_t range_int(int32_t lo, int32_t hi) {
        if (hi <= lo) return lo;
        uint64_t span = static_cast<uint64_t>(hi) - static_cast<uint64_t>(lo) + 1ULL;
        return static_cast<int32_t>(static_cast<uint64_t>(lo) + (next_u64() % span));
    }

    size_t range_size(size_t lo, size_t hi) {
        if (hi <= lo) return lo;
        uint64_t span = static_cast<uint64_t>(hi - lo + 1);
        return lo + static_cast<size_t>(next_u64() % span);
    }

    double range_double(double lo, double hi) {
        if (hi <= lo) return lo;
        return lo + (hi - lo) * next_unit();
    }

    template <typename Container>
    const typename Container::value_type& pick(const Container& c) {
        if (c.empty()) {
            throw std::runtime_error("DeterministicRng::pick called on empty container");
        }
        return c[static_cast<size_t>(next_u64() % c.size())];
    }

    const std::array<uint64_t, 4>& state() const { return s_; }
    void set_state(const std::array<uint64_t, 4>& st) { s_ = st; }

private:
    std::array<uint64_t, 4> s_{};

    static constexpr uint64_t rotl(uint64_t x, int k) { return (x << k) | (x >> (64 - k)); }
};

}  // namespace skylive
