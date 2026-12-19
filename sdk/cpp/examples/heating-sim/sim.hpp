// The heat pump model of the heating simulator: the C++ version of
// sdk/python/examples/heating-sim, with the same streams, fields and message ids.
#pragma once

#include <array>
#include <chrono>
#include <cstdint>
#include <string>
#include <utility>

#include <meteorcloud/meteorcloud.hpp>

namespace heating {

inline constexpr const char* kMetricsStream = "heating.metrics";
inline constexpr const char* kEventsStream = "heating.events";

/** A small seeded random generator (sfc32), seeded from a SHA-256 of the seed text, like the TypeScript example. */
class Rand {
 public:
  explicit Rand(const std::string& seed);
  /** A number in [0, 1). */
  double next();
  double uniform(double lo, double hi) { return lo + next() * (hi - lo); }
  double normal();

 private:
  std::uint32_t a_, b_, c_, d_;
};

/** What makes each device different, derived from the device id so it keeps its character between runs. */
struct House {
  double setpoint_c, rated_kw, flow_target_c, loss_kw_per_k, capacity_kwh_per_k, outdoor_mean_c, outdoor_swing_c;
  std::array<double, 3> phase_split;
  bool faulty;
};

House house_for(const std::string& device_id, int index);

/** One heating.metrics message. */
struct Reading {
  double flow_temperature_c, return_temperature_c, room_temperature_c, outdoor_temperature_c, power_kw, energy_kwh;
  bool heating;
  long l1, l2, l3;  // watts per phase, adding up to power_kw exactly

  meteorcloud::Json to_json() const;
};

/** "compressor_start", "compressor_stop" or "". */
using Change = std::string;

/** The state of one device's heating, advanced in steps of simulated time. */
class HeatPump {
 public:
  HeatPump(const std::string& device_id, int index, meteorcloud::Time start, bool force_fault);
  /** Advances to at and returns the reading and whether the compressor started or stopped. */
  std::pair<Reading, Change> step(meteorcloud::Time at);

  const House& house() const { return house_; }
  meteorcloud::Time time() const { return time_; }
  bool fault() const { return fault_; }

 private:
  double outdoor_c(meteorcloud::Time at) const;

  House house_;
  Rand rnd_;
  bool force_fault_;
  meteorcloud::Time time_;
  double room_c_, flow_c_;
  bool heating_;
  bool fault_;
  double energy_kwh_;
};

/** A UUIDv5 of device, stream and time, like the Python simulator's, so publishing the same history twice stores it once. */
std::string message_id(const std::string& device_id, const std::string& stream, meteorcloud::Time at);

/** Digests used for the seed and the ids. */
std::array<std::uint8_t, 32> sha256(const std::string& data);
std::array<std::uint8_t, 20> sha1(const std::string& data);

}  // namespace heating
