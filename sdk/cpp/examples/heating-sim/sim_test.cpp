#include "sim.hpp"

#include <gtest/gtest.h>

#include <cmath>

using namespace std::chrono;

namespace {

std::string hex(const std::uint8_t* b, std::size_t n) {
  static const char* d = "0123456789abcdef";
  std::string s;
  for (std::size_t i = 0; i < n; i++) s += {d[b[i] >> 4], d[b[i] & 15]};
  return s;
}

TEST(HeatingSim, Digests) {
  auto s1 = heating::sha1("abc");
  EXPECT_EQ(hex(s1.data(), s1.size()), "a9993e364706816aba3e25717850c26c9cd0d89d");
  auto s256 = heating::sha256("abc");
  EXPECT_EQ(hex(s256.data(), s256.size()), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
  auto long1 = heating::sha1(std::string(1000, 'a'));
  EXPECT_EQ(hex(long1.data(), long1.size()), "291e9a6c66994949b57ba5e650361e98fc36b1ba");
}

TEST(HeatingSim, SameMessageIdsAsPython) {
  // uuid.uuid5(NAMESPACE, "dev-1/heating.metrics/2026-12-19T10:00:00+00:00") in sim.py
  EXPECT_EQ(heating::message_id("dev-1", heating::kMetricsStream, meteorcloud::parse_time("2026-12-19T10:00:00Z")),
            "cd80598f-c336-52e2-9af9-13b3fced27f5");
}

TEST(HeatingSim, SameHousesAsTypeScript) {
  // Values from the TypeScript example's Rand and houseFor, so a device keeps its character in every SDK.
  heating::Rand r("dev-1");
  EXPECT_DOUBLE_EQ(r.next(), 0.6787387782242149);
  EXPECT_DOUBLE_EQ(r.next(), 0.6611537458375096);
  auto h = heating::house_for("device-4", 4);
  EXPECT_DOUBLE_EQ(h.setpoint_c, 22);
  EXPECT_DOUBLE_EQ(h.rated_kw, 6);
  EXPECT_DOUBLE_EQ(h.flow_target_c, 50.3);
  EXPECT_DOUBLE_EQ(h.loss_kw_per_k, 0.16685429926263168);
  EXPECT_DOUBLE_EQ(h.phase_split[0], 0.36384620445663024);
  EXPECT_TRUE(h.faulty);
  auto a = heating::house_for("device-0", 0), b = heating::house_for("device-0", 0);
  EXPECT_EQ(a.setpoint_c, b.setpoint_c);
  EXPECT_NEAR(a.phase_split[0] + a.phase_split[1] + a.phase_split[2], 1.0, 1e-9);
}

TEST(HeatingSim, StaysPlausibleForTwoDays) {
  auto start = meteorcloud::parse_time("2026-12-19T00:00:00Z");
  for (int index = 0; index < 5; index++) {
    heating::HeatPump pump("device-" + std::to_string(index), index, start, false);
    int starts = 0;
    for (auto t = start + minutes(1); t < start + hours(48); t += minutes(1)) {
      auto [r, change] = pump.step(t);
      if (change == "compressor_start") starts++;
      ASSERT_GT(r.room_temperature_c, 5);
      ASSERT_LT(r.room_temperature_c, 35);
      ASSERT_GE(r.power_kw, 0);
      ASSERT_LE(r.power_kw, 6.1);
      ASSERT_EQ(r.l1 + r.l2 + r.l3, std::lround(r.power_kw * 1000));
    }
    EXPECT_GT(starts, 0) << "device " << index;
  }
}

}  // namespace
