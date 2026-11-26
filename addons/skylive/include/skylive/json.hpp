#pragma once

#include <cstdint>
#include <map>
#include <string>
#include <string_view>
#include <variant>
#include <vector>

namespace skylive {

struct JsonValue;
using JsonArray = std::vector<JsonValue>;
using JsonObject = std::map<std::string, JsonValue, std::less<>>;

struct JsonValue {
    using Storage = std::variant<std::nullptr_t, bool, int64_t, double, std::string, JsonArray, JsonObject>;
    Storage data{nullptr};

    JsonValue() = default;
    JsonValue(std::nullptr_t) : data(nullptr) {}
    JsonValue(bool b) : data(b) {}
    JsonValue(int i) : data(static_cast<int64_t>(i)) {}
    JsonValue(int64_t i) : data(i) {}
    JsonValue(uint32_t u) : data(static_cast<int64_t>(u)) {}
    JsonValue(uint64_t u) : data(static_cast<int64_t>(u)) {}
    JsonValue(double d) : data(d) {}
    JsonValue(const char* s) : data(std::string(s ? s : "")) {}
    JsonValue(std::string s) : data(std::move(s)) {}
    JsonValue(std::string_view sv) : data(std::string(sv)) {}
    JsonValue(JsonArray a) : data(std::move(a)) {}
    JsonValue(JsonObject o) : data(std::move(o)) {}

    bool is_null() const { return std::holds_alternative<std::nullptr_t>(data); }
    bool is_bool() const { return std::holds_alternative<bool>(data); }
    bool is_int() const { return std::holds_alternative<int64_t>(data); }
    bool is_number() const { return std::holds_alternative<int64_t>(data) || std::holds_alternative<double>(data); }
    bool is_string() const { return std::holds_alternative<std::string>(data); }
    bool is_array() const { return std::holds_alternative<JsonArray>(data); }
    bool is_object() const { return std::holds_alternative<JsonObject>(data); }

    bool as_bool(bool fallback = false) const;
    int64_t as_int(int64_t fallback = 0) const;
    double as_double(double fallback = 0.0) const;
    std::string as_string(std::string_view fallback = "") const;
    const JsonArray& as_array() const;
    const JsonObject& as_object() const;
    JsonArray& as_array_mut();
    JsonObject& as_object_mut();

    const JsonValue* get(std::string_view key) const;
    std::string get_string(std::string_view key, std::string_view fallback = "") const;
    int64_t get_int(std::string_view key, int64_t fallback = 0) const;
    double get_double(std::string_view key, double fallback = 0.0) const;
    bool get_bool(std::string_view key, bool fallback = false) const;

    static JsonValue object() { return JsonValue(JsonObject{}); }
    static JsonValue array() { return JsonValue(JsonArray{}); }
    static JsonValue parse(std::string_view text);
    static JsonValue parse_file(const std::string& path);

    std::string dump(int indent = -1) const;
    void write_file(const std::string& path, int indent = 2) const;
};

}  // namespace skylive
