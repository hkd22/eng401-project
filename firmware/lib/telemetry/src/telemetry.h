#pragma once

// Telemetry packets other than 'data' (which record::toJson encodes), see
// docs/ICD.md section 3. Pure functions, no networking.

#include <cstddef>
#include <cstdint>

namespace telemetry {

constexpr uint16_t kPcPort = 5005;      // ESP32 -> PC
constexpr uint16_t kDevicePort = 5006;  // PC -> ESP32 (ping)

struct Heartbeat {
  uint64_t tUs;
  uint32_t uptimeS;
  uint32_t heap;
  int32_t rssi;        // dBm
  uint32_t sdFreeMb;
  uint32_t queueDrops;
  uint32_t sdErrors;
  uint32_t netDrops;   // records the net task could not send
  const char* fw;
};

size_t encodeHeartbeat(const Heartbeat& hb, char* out, size_t size);

struct Ping {
  uint32_t id;
  int64_t t1;  // PC clock, µs (opaque to the device, echoed back)
};

// Parses {"v":1,"type":"ping","id":7,"t1":123}. Returns false for anything else.
bool parsePing(const char* json, Ping& out);

// t2 = device clock at ping reception, t3 = device clock just before sending.
size_t encodePong(const Ping& p, uint64_t t2, uint64_t t3, char* out, size_t size);

// Minimal JSON integer lookup ("key":123) for flat objects. Exposed for tests.
bool jsonGetInt(const char* json, const char* key, int64_t& out);

// Where telemetry goes (ICD 3, discovery): the configured default host
// (broadcast) until a PC pings, then unicast to that PC. When its pings stop
// for timeoutUs (dashboard closed, laptop got a new address, another laptop
// took over) the device falls back to the default host, so any PC can
// discover it again without rebooting the device. Addresses are opaque IPv4
// values (Arduino IPAddress converts to/from uint32_t).
constexpr uint64_t kPeerTimeoutUs = 5000000;  // PC pings every second

class PeerTracker {
 public:
  explicit PeerTracker(uint64_t timeoutUs = kPeerTimeoutUs) : timeoutUs_(timeoutUs) {}

  // A valid ping arrived from ipv4. Returns true if the target changed.
  bool onPing(uint32_t ipv4, uint64_t nowUs);
  // Returns true once, when the PC has been silent for longer than timeoutUs.
  bool expire(uint64_t nowUs);

  bool hasPeer() const { return hasPeer_; }
  uint32_t peer() const { return peer_; }

 private:
  uint64_t timeoutUs_;
  bool hasPeer_ = false;
  uint32_t peer_ = 0;
  uint64_t lastPingUs_ = 0;
};

}  // namespace telemetry
