#include "telemetry.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "record.h"

namespace telemetry {

size_t encodeHeartbeat(const Heartbeat& hb, char* out, size_t size) {
  int n = std::snprintf(out, size,
                        "{\"v\":%d,\"type\":\"hb\",\"t_us\":%llu,\"uptime_s\":%lu,\"heap\":%lu,\"rssi\":%ld,"
                        "\"sd_free_mb\":%lu,\"q_drop\":%lu,\"sd_err\":%lu,\"net_drop\":%lu,\"fw\":\"%s\"}",
                        record::kProtocolVersion, static_cast<unsigned long long>(hb.tUs),
                        static_cast<unsigned long>(hb.uptimeS), static_cast<unsigned long>(hb.heap),
                        static_cast<long>(hb.rssi), static_cast<unsigned long>(hb.sdFreeMb),
                        static_cast<unsigned long>(hb.queueDrops), static_cast<unsigned long>(hb.sdErrors),
                        static_cast<unsigned long>(hb.netDrops), hb.fw ? hb.fw : "");
  return (n < 0 || static_cast<size_t>(n) >= size) ? 0 : static_cast<size_t>(n);
}

namespace {

const char* skipSpaces(const char* p) {
  while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') ++p;
  return p;
}

// Start of the value of "key" in a flat JSON object, or nullptr. Whitespace
// around ':' is allowed (any JSON writer may add it); an occurrence of the
// quoted key that is not followed by ':' (e.g. a string value) is skipped.
const char* findValue(const char* json, const char* key) {
  char quoted[40];
  const int n = std::snprintf(quoted, sizeof(quoted), "\"%s\"", key);
  if (n <= 0 || static_cast<size_t>(n) >= sizeof(quoted)) return nullptr;
  for (const char* p = std::strstr(json, quoted); p != nullptr; p = std::strstr(p + 1, quoted)) {
    const char* q = skipSpaces(p + n);
    if (*q == ':') return skipSpaces(q + 1);
  }
  return nullptr;
}

bool jsonStringIs(const char* json, const char* key, const char* expected) {
  const char* p = findValue(json, key);
  if (p == nullptr || *p != '"') return false;
  const size_t len = std::strlen(expected);
  return std::strncmp(p + 1, expected, len) == 0 && p[1 + len] == '"';
}

}  // namespace

bool jsonGetInt(const char* json, const char* key, int64_t& out) {
  const char* p = findValue(json, key);
  if (p == nullptr) return false;
  char* end = nullptr;
  long long v = std::strtoll(p, &end, 10);
  if (end == p) return false;
  out = v;
  return true;
}

bool parsePing(const char* json, Ping& out) {
  int64_t v = 0, id = 0, t1 = 0;
  if (!jsonStringIs(json, "type", "ping")) return false;
  if (!jsonGetInt(json, "v", v) || v != record::kProtocolVersion) return false;
  if (!jsonGetInt(json, "id", id) || !jsonGetInt(json, "t1", t1) || id < 0) return false;
  out.id = static_cast<uint32_t>(id);
  out.t1 = t1;
  return true;
}

size_t encodePong(const Ping& p, uint64_t t2, uint64_t t3, char* out, size_t size) {
  int n = std::snprintf(out, size, "{\"v\":%d,\"type\":\"pong\",\"id\":%lu,\"t1\":%lld,\"t2\":%llu,\"t3\":%llu}",
                        record::kProtocolVersion, static_cast<unsigned long>(p.id),
                        static_cast<long long>(p.t1), static_cast<unsigned long long>(t2),
                        static_cast<unsigned long long>(t3));
  return (n < 0 || static_cast<size_t>(n) >= size) ? 0 : static_cast<size_t>(n);
}

bool PeerTracker::onPing(uint32_t ipv4, uint64_t nowUs) {
  const bool changed = !hasPeer_ || peer_ != ipv4;
  hasPeer_ = true;
  peer_ = ipv4;
  lastPingUs_ = nowUs;
  return changed;
}

bool PeerTracker::expire(uint64_t nowUs) {
  // nowUs may predate the last ping (read before the ping was handled).
  if (!hasPeer_ || nowUs <= lastPingUs_ || nowUs - lastPingUs_ <= timeoutUs_) return false;
  hasPeer_ = false;
  return true;
}

}  // namespace telemetry
