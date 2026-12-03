#pragma once

#include <nlohmann/json.hpp>

#include <chrono>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <initializer_list>
#include <string>
#include <utility>

// Structured logging: one compact JSON object per line on stderr.
//
//   {"ts":"2025-05-01T12:04:31.220Z","level":"info","node":"sensornode-2",
//    "msg":"peer connected","direction":"outbound","peers":2}
//
// LOG_LEVEL selects the threshold: debug | info | warn | error (default info).
// NODE_ID identifies the node; falls back to HOSTNAME when unset.
namespace slog {

enum class Level { debug = 0, info = 1, warn = 2, error = 3 };

inline const char* level_name(Level level) {
    switch (level) {
        case Level::debug: return "debug";
        case Level::info:  return "info";
        case Level::warn:  return "warn";
        case Level::error: return "error";
    }
    return "info";
}

inline Level threshold() {
    static const Level level = [] {
        const char* env = std::getenv("LOG_LEVEL");
        std::string s = env ? env : "info";
        for (char& c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
        if (s == "debug") return Level::debug;
        if (s == "warn" || s == "warning") return Level::warn;
        if (s == "error") return Level::error;
        return Level::info;
    }();
    return level;
}

inline const std::string& node_id() {
    static const std::string id = [] {
        for (const char* var : {"NODE_ID", "HOSTNAME"}) {
            const char* value = std::getenv(var);
            if (value && *value) return std::string(value);
        }
        return std::string("unknown");
    }();
    return id;
}

inline std::string utc_timestamp() {
    using namespace std::chrono;
    const auto now = system_clock::now();
    const long long ms = duration_cast<milliseconds>(now.time_since_epoch()).count() % 1000;
    const std::time_t secs = system_clock::to_time_t(now);
    std::tm tm{};
    gmtime_r(&secs, &tm);
    char buf[64];
    std::snprintf(buf, sizeof buf, "%04d-%02d-%02dT%02d:%02d:%02d.%03lldZ",
                  tm.tm_year + 1900, tm.tm_mon + 1, tm.tm_mday,
                  tm.tm_hour, tm.tm_min, tm.tm_sec, ms);
    return buf;
}

inline void event(Level level, const std::string& msg,
                  nlohmann::json fields = nlohmann::json::object()) {
    if (level < threshold()) return;

    nlohmann::json line = {
        {"ts", utc_timestamp()},
        {"level", level_name(level)},
        {"node", node_id()},
        {"msg", msg},
    };
    if (fields.is_object()) line.update(fields);

    // "replace" keeps logging alive even if a field holds invalid UTF-8.
    const std::string out = line.dump(-1, ' ', false, nlohmann::json::error_handler_t::replace);
    std::fprintf(stderr, "%s\n", out.c_str());
}

inline void debug(const std::string& msg, nlohmann::json fields = nlohmann::json::object()) {
    event(Level::debug, msg, std::move(fields));
}
inline void info(const std::string& msg, nlohmann::json fields = nlohmann::json::object()) {
    event(Level::info, msg, std::move(fields));
}
inline void warn(const std::string& msg, nlohmann::json fields = nlohmann::json::object()) {
    event(Level::warn, msg, std::move(fields));
}
inline void error(const std::string& msg, nlohmann::json fields = nlohmann::json::object()) {
    event(Level::error, msg, std::move(fields));
}

}  // namespace slog
