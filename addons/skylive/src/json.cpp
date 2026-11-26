#include "skylive/json.hpp"

#include <cctype>
#include <charconv>
#include <cstdio>
#include <fstream>
#include <sstream>
#include <stdexcept>

namespace skylive {

namespace {

const JsonArray kEmptyArray{};
const JsonObject kEmptyObject{};

void append_utf8(std::string& out, uint32_t cp) {
    if (cp <= 0x7F) {
        out.push_back(static_cast<char>(cp));
    } else if (cp <= 0x7FF) {
        out.push_back(static_cast<char>(0xC0 | ((cp >> 6) & 0x1F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else if (cp <= 0xFFFF) {
        out.push_back(static_cast<char>(0xE0 | ((cp >> 12) & 0x0F)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else {
        out.push_back(static_cast<char>(0xF0 | ((cp >> 18) & 0x07)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    }
}

class Parser {
public:
    explicit Parser(std::string_view src) : src_(src) {}

    JsonValue parse_root() {
        skip_ws();
        auto v = parse_value();
        skip_ws();
        if (pos_ != src_.size()) {
            throw std::runtime_error("JSON trailing characters");
        }
        return v;
    }

private:
    std::string_view src_;
    size_t pos_ = 0;

    void skip_ws() {
        while (pos_ < src_.size() && (src_[pos_] == ' ' || src_[pos_] == '\t' || src_[pos_] == '\r' || src_[pos_] == '\n')) {
            ++pos_;
        }
    }

    char peek() const {
        if (pos_ >= src_.size()) throw std::runtime_error("Unexpected end of JSON");
        return src_[pos_];
    }

    char get() {
        char c = peek();
        ++pos_;
        return c;
    }

    uint32_t parse_hex4() {
        if (pos_ + 4 > src_.size()) throw std::runtime_error("Invalid \\uXXXX escape");
        uint32_t v = 0;
        for (int i = 0; i < 4; ++i) {
            char c = src_[pos_++];
            v <<= 4;
            if (c >= '0' && c <= '9') v |= static_cast<uint32_t>(c - '0');
            else if (c >= 'a' && c <= 'f') v |= static_cast<uint32_t>(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') v |= static_cast<uint32_t>(c - 'A' + 10);
            else throw std::runtime_error("Invalid hex digit in \\u escape");
        }
        return v;
    }

    std::string parse_string() {
        if (get() != '"') throw std::runtime_error("Expected '\"'");
        std::string out;
        while (pos_ < src_.size()) {
            char c = get();
            if (c == '"') return out;
            if (c == '\\') {
                char e = get();
                switch (e) {
                    case '"': out.push_back('"'); break;
                    case '\\': out.push_back('\\'); break;
                    case '/': out.push_back('/'); break;
                    case 'b': out.push_back('\b'); break;
                    case 'f': out.push_back('\f'); break;
                    case 'n': out.push_back('\n'); break;
                    case 'r': out.push_back('\r'); break;
                    case 't': out.push_back('\t'); break;
                    case 'u': {
                        uint32_t cp = parse_hex4();
                        if (cp >= 0xD800 && cp <= 0xDBFF && pos_ + 6 <= src_.size() && src_[pos_] == '\\' && src_[pos_ + 1] == 'u') {
                            pos_ += 2;
                            uint32_t low = parse_hex4();
                            if (low >= 0xDC00 && low <= 0xDFFF) {
                                cp = 0x10000 + (((cp - 0xD800) << 10) | (low - 0xDC00));
                            }
                        }
                        append_utf8(out, cp);
                        break;
                    }
                    default:
                        throw std::runtime_error("Unknown JSON escape");
                }
            } else {
                out.push_back(c);
            }
        }
        throw std::runtime_error("Unterminated JSON string");
    }

    JsonValue parse_number() {
        size_t start = pos_;
        if (src_[pos_] == '-') ++pos_;
        bool is_float = false;
        while (pos_ < src_.size() && std::isdigit(static_cast<unsigned char>(src_[pos_]))) ++pos_;
        if (pos_ < src_.size() && src_[pos_] == '.') {
            is_float = true;
            ++pos_;
            while (pos_ < src_.size() && std::isdigit(static_cast<unsigned char>(src_[pos_]))) ++pos_;
        }
        if (pos_ < src_.size() && (src_[pos_] == 'e' || src_[pos_] == 'E')) {
            is_float = true;
            ++pos_;
            if (pos_ < src_.size() && (src_[pos_] == '+' || src_[pos_] == '-')) ++pos_;
            while (pos_ < src_.size() && std::isdigit(static_cast<unsigned char>(src_[pos_]))) ++pos_;
        }
        std::string_view token = src_.substr(start, pos_ - start);
        if (!is_float) {
            int64_t val = 0;
            auto [ptr, ec] = std::from_chars(token.data(), token.data() + token.size(), val);
            if (ec == std::errc{} && ptr == token.data() + token.size()) {
                return JsonValue(val);
            }
        }
        std::string tmp(token);
        char* end_ptr = nullptr;
        double d = std::strtod(tmp.c_str(), &end_ptr);
        if (end_ptr == tmp.c_str()) {
            throw std::runtime_error("Invalid JSON number");
        }
        return JsonValue(d);
    }

    JsonValue parse_value() {
        skip_ws();
        char c = peek();
        if (c == '"') return JsonValue(parse_string());
        if (c == '{') {
            get();
            JsonObject obj;
            skip_ws();
            if (peek() == '}') {
                get();
                return JsonValue(std::move(obj));
            }
            while (true) {
                skip_ws();
                std::string k = parse_string();
                skip_ws();
                if (get() != ':') throw std::runtime_error("Expected ':' in JSON object");
                JsonValue v = parse_value();
                obj.emplace(std::move(k), std::move(v));
                skip_ws();
                char sep = get();
                if (sep == '}') break;
                if (sep != ',') throw std::runtime_error("Expected ',' or '}' in JSON object");
            }
            return JsonValue(std::move(obj));
        }
        if (c == '[') {
            get();
            JsonArray arr;
            skip_ws();
            if (peek() == ']') {
                get();
                return JsonValue(std::move(arr));
            }
            while (true) {
                arr.push_back(parse_value());
                skip_ws();
                char sep = get();
                if (sep == ']') break;
                if (sep != ',') throw std::runtime_error("Expected ',' or ']' in JSON array");
            }
            return JsonValue(std::move(arr));
        }
        if (c == 't' && src_.substr(pos_, 4) == "true") {
            pos_ += 4;
            return JsonValue(true);
        }
        if (c == 'f' && src_.substr(pos_, 5) == "false") {
            pos_ += 5;
            return JsonValue(false);
        }
        if (c == 'n' && src_.substr(pos_, 4) == "null") {
            pos_ += 4;
            return JsonValue(nullptr);
        }
        if (c == '-' || std::isdigit(static_cast<unsigned char>(c))) {
            return parse_number();
        }
        throw std::runtime_error("Unexpected token in JSON");
    }
};

void escape_json_str(std::string& out, std::string_view s) {
    out.push_back('"');
    for (unsigned char uc : s) {
        switch (uc) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (uc < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(uc));
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(uc));
                }
                break;
        }
    }
    out.push_back('"');
}

void dump_impl(const JsonValue& v, std::string& out, int indent, int depth) {
    auto nl_indent = [&](int d) {
        if (indent >= 0) {
            out.push_back('\n');
            out.append(static_cast<size_t>(indent * d), ' ');
        }
    };
    if (v.is_null()) {
        out += "null";
    } else if (v.is_bool()) {
        out += v.as_bool() ? "true" : "false";
    } else if (v.is_int()) {
        out += std::to_string(v.as_int());
    } else if (v.is_number()) {
        char buf[64];
        std::snprintf(buf, sizeof(buf), "%.6g", v.as_double());
        out += buf;
    } else if (v.is_string()) {
        escape_json_str(out, v.as_string());
    } else if (v.is_array()) {
        const auto& arr = v.as_array();
        if (arr.empty()) {
            out += "[]";
            return;
        }
        out.push_back('[');
        for (size_t i = 0; i < arr.size(); ++i) {
            if (i > 0) out.push_back(',');
            nl_indent(depth + 1);
            dump_impl(arr[i], out, indent, depth + 1);
        }
        nl_indent(depth);
        out.push_back(']');
    } else if (v.is_object()) {
        const auto& obj = v.as_object();
        if (obj.empty()) {
            out += "{}";
            return;
        }
        out.push_back('{');
        size_t i = 0;
        for (const auto& [k, val] : obj) {
            if (i++ > 0) out.push_back(',');
            nl_indent(depth + 1);
            escape_json_str(out, k);
            out.push_back(':');
            if (indent >= 0) out.push_back(' ');
            dump_impl(val, out, indent, depth + 1);
        }
        nl_indent(depth);
        out.push_back('}');
    }
}

}  // namespace

bool JsonValue::as_bool(bool fallback) const {
    if (auto p = std::get_if<bool>(&data)) return *p;
    if (auto pi = std::get_if<int64_t>(&data)) return *pi != 0;
    return fallback;
}

int64_t JsonValue::as_int(int64_t fallback) const {
    if (auto p = std::get_if<int64_t>(&data)) return *p;
    if (auto pd = std::get_if<double>(&data)) return static_cast<int64_t>(*pd);
    if (auto pb = std::get_if<bool>(&data)) return *pb ? 1 : 0;
    return fallback;
}

double JsonValue::as_double(double fallback) const {
    if (auto pd = std::get_if<double>(&data)) return *pd;
    if (auto pi = std::get_if<int64_t>(&data)) return static_cast<double>(*pi);
    return fallback;
}

std::string JsonValue::as_string(std::string_view fallback) const {
    if (auto ps = std::get_if<std::string>(&data)) return *ps;
    return std::string(fallback);
}

const JsonArray& JsonValue::as_array() const {
    if (auto pa = std::get_if<JsonArray>(&data)) return *pa;
    return kEmptyArray;
}

const JsonObject& JsonValue::as_object() const {
    if (auto po = std::get_if<JsonObject>(&data)) return *po;
    return kEmptyObject;
}

JsonArray& JsonValue::as_array_mut() {
    if (!is_array()) data = JsonArray{};
    return std::get<JsonArray>(data);
}

JsonObject& JsonValue::as_object_mut() {
    if (!is_object()) data = JsonObject{};
    return std::get<JsonObject>(data);
}

const JsonValue* JsonValue::get(std::string_view key) const {
    auto po = std::get_if<JsonObject>(&data);
    if (!po) return nullptr;
    auto it = po->find(key);
    return it == po->end() ? nullptr : &it->second;
}

std::string JsonValue::get_string(std::string_view key, std::string_view fallback) const {
    auto p = get(key);
    return p ? p->as_string(fallback) : std::string(fallback);
}

int64_t JsonValue::get_int(std::string_view key, int64_t fallback) const {
    auto p = get(key);
    return p ? p->as_int(fallback) : fallback;
}

double JsonValue::get_double(std::string_view key, double fallback) const {
    auto p = get(key);
    return p ? p->as_double(fallback) : fallback;
}

bool JsonValue::get_bool(std::string_view key, bool fallback) const {
    auto p = get(key);
    return p ? p->as_bool(fallback) : fallback;
}

JsonValue JsonValue::parse(std::string_view text) {
    Parser p(text);
    return p.parse_root();
}

JsonValue JsonValue::parse_file(const std::string& path) {
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs) throw std::runtime_error("Cannot open JSON file: " + path);
    std::ostringstream oss;
    oss << ifs.rdbuf();
    return parse(oss.str());
}

std::string JsonValue::dump(int indent) const {
    std::string out;
    dump_impl(*this, out, indent, 0);
    return out;
}

void JsonValue::write_file(const std::string& path, int indent) const {
    std::ofstream ofs(path, std::ios::binary | std::ios::trunc);
    if (!ofs) throw std::runtime_error("Cannot write JSON file: " + path);
    ofs << dump(indent) << '\n';
}

}  // namespace skylive
