#include <unity.h>

#include <cstdio>
#include <cstring>

#include "telemetry.h"

void setUp() {}
void tearDown() {}

void test_heartbeat_format() {
  telemetry::Heartbeat hb{43100000, 43, 182344, -61, 7420, 0, 1, 2, "0.2.0"};
  char buf[256];
  TEST_ASSERT_TRUE(telemetry::encodeHeartbeat(hb, buf, sizeof(buf)) > 0);
  TEST_ASSERT_EQUAL_STRING(
      "{\"v\":1,\"type\":\"hb\",\"t_us\":43100000,\"uptime_s\":43,\"heap\":182344,\"rssi\":-61,"
      "\"sd_free_mb\":7420,\"q_drop\":0,\"sd_err\":1,\"net_drop\":2,\"fw\":\"0.2.0\"}",
      buf);
  char small[20];
  TEST_ASSERT_EQUAL_UINT(0, telemetry::encodeHeartbeat(hb, small, sizeof(small)));
}

void test_ping_parse_and_pong() {
  telemetry::Ping p;
  TEST_ASSERT_TRUE(telemetry::parsePing("{\"v\":1,\"type\":\"ping\",\"id\":7,\"t1\":1700000000123456}", p));
  TEST_ASSERT_EQUAL_UINT32(7, p.id);
  TEST_ASSERT_EQUAL_INT64(1700000000123456LL, p.t1);
  char buf[160];
  TEST_ASSERT_TRUE(telemetry::encodePong(p, 5000000, 5000150, buf, sizeof(buf)) > 0);
  TEST_ASSERT_EQUAL_STRING(
      "{\"v\":1,\"type\":\"pong\",\"id\":7,\"t1\":1700000000123456,\"t2\":5000000,\"t3\":5000150}", buf);
}

void test_ping_rejects_other_packets() {
  telemetry::Ping p;
  TEST_ASSERT_FALSE(telemetry::parsePing("{\"v\":1,\"type\":\"hb\",\"id\":7,\"t1\":1}", p));
  TEST_ASSERT_FALSE(telemetry::parsePing("{\"v\":2,\"type\":\"ping\",\"id\":7,\"t1\":1}", p));
  TEST_ASSERT_FALSE(telemetry::parsePing("{\"v\":1,\"type\":\"ping\",\"id\":7}", p));
  TEST_ASSERT_FALSE(telemetry::parsePing("garbage", p));
}

void test_json_get_int_does_not_confuse_keys() {
  int64_t v;
  // "t1" must not match inside "xt1"
  TEST_ASSERT_TRUE(telemetry::jsonGetInt("{\"xt1\":5,\"t1\":-9}", "t1", v));
  TEST_ASSERT_EQUAL_INT64(-9, v);
  TEST_ASSERT_FALSE(telemetry::jsonGetInt("{\"t1\":\"a\"}", "t1", v));
}

// The PC's ping (pc/surveypc/protocol.py encode_ping) must be accepted.
void test_ping_golden_from_pc() {
  char path[256], line[160] = "";
  std::snprintf(path, sizeof(path), "%s/ping_example.json", GOLDEN_DIR);
  FILE* f = std::fopen(path, "r");
  TEST_ASSERT_NOT_NULL(f);
  TEST_ASSERT_NOT_NULL(std::fgets(line, sizeof(line), f));
  std::fclose(f);
  line[std::strcspn(line, "\r\n")] = '\0';
  telemetry::Ping p;
  TEST_ASSERT_TRUE(telemetry::parsePing(line, p));
  TEST_ASSERT_EQUAL_UINT32(7, p.id);
  TEST_ASSERT_EQUAL_INT64(1700000000123456LL, p.t1);
}

// Any JSON writer may add spaces (Python's json.dumps does by default).
void test_ping_tolerates_json_whitespace() {
  telemetry::Ping p;
  TEST_ASSERT_TRUE(telemetry::parsePing("{\"v\": 1, \"type\": \"ping\", \"id\": 7, \"t1\": 367017034490}", p));
  TEST_ASSERT_EQUAL_UINT32(7, p.id);
  TEST_ASSERT_EQUAL_INT64(367017034490LL, p.t1);
  TEST_ASSERT_TRUE(telemetry::parsePing("{ \"type\" : \"ping\" , \"v\" : 1 , \"id\" : 8 , \"t1\" : 5 }", p));
  TEST_ASSERT_EQUAL_UINT32(8, p.id);
  TEST_ASSERT_FALSE(telemetry::parsePing("{\"v\": 1, \"type\": \"pong\", \"id\": 7, \"t1\": 1}", p));
}

constexpr uint32_t kPcA = 0x0A14AC10;  // any two IPv4 addresses
constexpr uint32_t kPcB = 0x0B14AC10;

void test_peer_starts_on_default_target() {
  telemetry::PeerTracker peer(5000000);
  TEST_ASSERT_FALSE(peer.hasPeer());
  TEST_ASSERT_FALSE(peer.expire(100000000));
}

void test_peer_switches_to_pinging_pc() {
  telemetry::PeerTracker peer(5000000);
  TEST_ASSERT_TRUE(peer.onPing(kPcA, 1000000));   // new PC -> unicast
  TEST_ASSERT_TRUE(peer.hasPeer());
  TEST_ASSERT_EQUAL_HEX32(kPcA, peer.peer());
  TEST_ASSERT_FALSE(peer.onPing(kPcA, 2000000));  // same PC, nothing to report
  TEST_ASSERT_TRUE(peer.onPing(kPcB, 3000000));   // another dashboard took over
  TEST_ASSERT_EQUAL_HEX32(kPcB, peer.peer());
}

// Dashboard closed or laptop got a new address: without this the device would
// keep unicasting to a dead address and no PC could ever discover it again.
void test_peer_falls_back_when_pings_stop() {
  telemetry::PeerTracker peer(5000000);
  peer.onPing(kPcA, 1000000);
  TEST_ASSERT_FALSE(peer.expire(999000));   // 'now' read just before the ping was handled
  TEST_ASSERT_TRUE(peer.hasPeer());
  TEST_ASSERT_FALSE(peer.expire(5900000));  // last ping 4.9 s ago: keep it
  TEST_ASSERT_TRUE(peer.hasPeer());
  TEST_ASSERT_TRUE(peer.expire(6100000));   // 5.1 s: back to the default target, reported once
  TEST_ASSERT_FALSE(peer.hasPeer());
  TEST_ASSERT_FALSE(peer.expire(9000000));
  TEST_ASSERT_TRUE(peer.onPing(kPcA, 9500000));  // same PC pings again -> unicast again
}

int main() {
  UNITY_BEGIN();
  RUN_TEST(test_heartbeat_format);
  RUN_TEST(test_ping_parse_and_pong);
  RUN_TEST(test_ping_rejects_other_packets);
  RUN_TEST(test_json_get_int_does_not_confuse_keys);
  RUN_TEST(test_ping_golden_from_pc);
  RUN_TEST(test_ping_tolerates_json_whitespace);
  RUN_TEST(test_peer_starts_on_default_target);
  RUN_TEST(test_peer_switches_to_pinging_pc);
  RUN_TEST(test_peer_falls_back_when_pings_stop);
  return UNITY_END();
}
