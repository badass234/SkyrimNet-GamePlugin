#pragma once

#include <cstdint>
#include <map>
#include <string>
#include <string_view>
#include <vector>

namespace skylive {

struct YamlNode {
    enum class Kind { Null, Scalar, Sequence, Mapping };

    Kind kind = Kind::Null;
    std::string scalar;
    std::vector<YamlNode> seq;
    std::map<std::string, YamlNode, std::less<>> map;

    bool is_null() const { return kind == Kind::Null; }
    bool is_scalar() const { return kind == Kind::Scalar; }
    bool is_seq() const { return kind == Kind::Sequence; }
    bool is_map() const { return kind == Kind::Mapping; }

    const YamlNode* get(std::string_view key) const;
    std::string as_string(std::string_view fallback = "") const;
    int64_t as_int(int64_t fallback = 0) const;
    double as_double(double fallback = 0.0) const;
    bool as_bool(bool fallback = false) const;

    std::string get_string(std::string_view key, std::string_view fallback = "") const;
    int64_t get_int(std::string_view key, int64_t fallback = 0) const;
    double get_double(std::string_view key, double fallback = 0.0) const;
    bool get_bool(std::string_view key, bool fallback = false) const;

    static YamlNode parse(std::string_view content);
    static YamlNode parse_file(const std::string& path);
};

}  // namespace skylive
