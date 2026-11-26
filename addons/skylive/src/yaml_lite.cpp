#include "skylive/yaml_lite.hpp"

#include <charconv>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <stdexcept>

namespace skylive {

namespace {

struct Line {
    int indent = 0;
    std::string text;
};

std::string trim(std::string_view sv) {
    size_t a = 0;
    while (a < sv.size() && (sv[a] == ' ' || sv[a] == '\t' || sv[a] == '\r')) ++a;
    size_t b = sv.size();
    while (b > a && (sv[b - 1] == ' ' || sv[b - 1] == '\t' || sv[b - 1] == '\r')) --b;
    return std::string(sv.substr(a, b - a));
}

std::string strip_comment(std::string_view sv) {
    bool in_squote = false;
    bool in_dquote = false;
    for (size_t i = 0; i < sv.size(); ++i) {
        char c = sv[i];
        if (c == '\'' && !in_dquote) {
            in_squote = !in_squote;
        } else if (c == '"' && !in_squote) {
            in_dquote = !in_dquote;
        } else if (c == '#' && !in_squote && !in_dquote) {
            if (i == 0 || sv[i - 1] == ' ' || sv[i - 1] == '\t') {
                return trim(sv.substr(0, i));
            }
        }
    }
    return trim(sv);
}

std::string unquote(std::string s) {
    if (s.size() >= 2 && ((s.front() == '"' && s.back() == '"') || (s.front() == '\'' && s.back() == '\''))) {
        return s.substr(1, s.size() - 2);
    }
    return s;
}

std::vector<Line> tokenize_lines(std::string_view content) {
    std::vector<Line> out;
    size_t pos = 0;
    while (pos <= content.size()) {
        size_t nl = content.find('\n', pos);
        std::string_view raw = (nl == std::string_view::npos) ? content.substr(pos) : content.substr(pos, nl - pos);
        if (!raw.empty() && raw.back() == '\r') raw.remove_suffix(1);
        int ind = 0;
        while (ind < static_cast<int>(raw.size()) && raw[static_cast<size_t>(ind)] == ' ') {
            ++ind;
        }
        std::string cleaned = strip_comment(raw.substr(static_cast<size_t>(ind)));
        if (!cleaned.empty()) {
            out.push_back(Line{ind, std::move(cleaned)});
        }
        if (nl == std::string_view::npos) break;
        pos = nl + 1;
    }
    return out;
}

size_t find_colon_sep(std::string_view s) {
    bool in_sq = false, in_dq = false;
    for (size_t i = 0; i < s.size(); ++i) {
        char c = s[i];
        if (c == '\'' && !in_dq) in_sq = !in_sq;
        else if (c == '"' && !in_sq) in_dq = !in_dq;
        else if (c == ':' && !in_sq && !in_dq) {
            if (i + 1 == s.size() || s[i + 1] == ' ') return i;
        }
    }
    return std::string_view::npos;
}

YamlNode parse_block(const std::vector<Line>& lines, size_t& idx, int expected_indent);

YamlNode parse_scalar_node(std::string val) {
    val = trim(val);
    if (val == "{}") {
        YamlNode n;
        n.kind = YamlNode::Kind::Mapping;
        return n;
    }
    if (val == "[]") {
        YamlNode n;
        n.kind = YamlNode::Kind::Sequence;
        return n;
    }
    YamlNode n;
    n.kind = YamlNode::Kind::Scalar;
    n.scalar = unquote(std::move(val));
    return n;
}

YamlNode parse_block(const std::vector<Line>& lines, size_t& idx, int expected_indent) {
    if (idx >= lines.size()) return {};
    bool is_seq = lines[idx].text == "-" || lines[idx].text.rfind("- ", 0) == 0;
    YamlNode node;
    node.kind = is_seq ? YamlNode::Kind::Sequence : YamlNode::Kind::Mapping;

    while (idx < lines.size()) {
        const auto& ln = lines[idx];
        if (ln.indent < expected_indent) break;
        if (ln.indent > expected_indent) break;

        if (is_seq) {
            if (!(ln.text == "-" || ln.text.rfind("- ", 0) == 0)) break;
            std::string rest = ln.text.size() > 2 ? trim(std::string_view(ln.text).substr(2)) : "";
            ++idx;
            if (rest.empty()) {
                if (idx < lines.size() && lines[idx].indent > expected_indent) {
                    node.seq.push_back(parse_block(lines, idx, lines[idx].indent));
                } else {
                    node.seq.push_back(YamlNode{});
                }
            } else {
                node.seq.push_back(parse_scalar_node(rest));
            }
        } else {
            if (ln.text == "-" || ln.text.rfind("- ", 0) == 0) break;
            size_t col = find_colon_sep(ln.text);
            if (col == std::string_view::npos) {
                ++idx;
                continue;
            }
            std::string key = unquote(trim(std::string_view(ln.text).substr(0, col)));
            std::string val = trim(std::string_view(ln.text).substr(col + 1));
            ++idx;
            if (!val.empty()) {
                node.map.emplace(std::move(key), parse_scalar_node(std::move(val)));
            } else if (idx < lines.size() && lines[idx].indent > expected_indent) {
                node.map.emplace(std::move(key), parse_block(lines, idx, lines[idx].indent));
            } else {
                YamlNode empty_map;
                empty_map.kind = YamlNode::Kind::Mapping;
                node.map.emplace(std::move(key), std::move(empty_map));
            }
        }
    }
    return node;
}

}  // namespace

const YamlNode* YamlNode::get(std::string_view key) const {
    if (kind != Kind::Mapping) return nullptr;
    auto it = map.find(key);
    return it == map.end() ? nullptr : &it->second;
}

std::string YamlNode::as_string(std::string_view fallback) const {
    if (kind == Kind::Scalar) return scalar;
    return std::string(fallback);
}

int64_t YamlNode::as_int(int64_t fallback) const {
    if (kind != Kind::Scalar || scalar.empty()) return fallback;
    int64_t val = 0;
    auto [ptr, ec] = std::from_chars(scalar.data(), scalar.data() + scalar.size(), val);
    if (ec == std::errc{} && ptr == scalar.data() + scalar.size()) return val;
    return static_cast<int64_t>(as_double(static_cast<double>(fallback)));
}

double YamlNode::as_double(double fallback) const {
    if (kind != Kind::Scalar || scalar.empty()) return fallback;
    char* end_ptr = nullptr;
    double d = std::strtod(scalar.c_str(), &end_ptr);
    if (end_ptr == scalar.c_str()) return fallback;
    return d;
}

bool YamlNode::as_bool(bool fallback) const {
    if (kind != Kind::Scalar) return fallback;
    if (scalar == "true" || scalar == "True" || scalar == "yes" || scalar == "1") return true;
    if (scalar == "false" || scalar == "False" || scalar == "no" || scalar == "0") return false;
    return fallback;
}

std::string YamlNode::get_string(std::string_view key, std::string_view fallback) const {
    auto p = get(key);
    return p ? p->as_string(fallback) : std::string(fallback);
}

int64_t YamlNode::get_int(std::string_view key, int64_t fallback) const {
    auto p = get(key);
    return p ? p->as_int(fallback) : fallback;
}

double YamlNode::get_double(std::string_view key, double fallback) const {
    auto p = get(key);
    return p ? p->as_double(fallback) : fallback;
}

bool YamlNode::get_bool(std::string_view key, bool fallback) const {
    auto p = get(key);
    return p ? p->as_bool(fallback) : fallback;
}

YamlNode YamlNode::parse(std::string_view content) {
    auto lines = tokenize_lines(content);
    if (lines.empty()) {
        YamlNode root;
        root.kind = YamlNode::Kind::Mapping;
        return root;
    }
    size_t idx = 0;
    return parse_block(lines, idx, lines[0].indent);
}

YamlNode YamlNode::parse_file(const std::string& path) {
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs) throw std::runtime_error("Cannot open YAML file: " + path);
    std::ostringstream oss;
    oss << ifs.rdbuf();
    return parse(oss.str());
}

}  // namespace skylive
