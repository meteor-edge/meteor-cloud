#include "sim.hpp"

#include <algorithm>
#include <cmath>
#include <cstring>

namespace heating {

namespace {

constexpr int kFaultDevice = 4;  // the fifth device
constexpr double kHysteresisC = 0.4;
constexpr double kCop = 3.0;  // heat out per kW of electricity
constexpr double kPi = 3.14159265358979323846;

// Matches the Python simulator, so both store the same history once.
constexpr std::uint8_t kIdNamespace[16] = {0x6f, 0x1c, 0x2d, 0x6e, 0x3b, 0x0a, 0x4c, 0x55,
                                           0x9a, 0x43, 0x0e, 0x4d, 0x1f, 0x7c, 0x8a, 0x21};

std::uint32_t rotl(std::uint32_t x, int n) { return (x << n) | (x >> (32 - n)); }
std::uint32_t rotr(std::uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }
std::uint32_t be32(const std::uint8_t* p) {
  return (std::uint32_t(p[0]) << 24) | (std::uint32_t(p[1]) << 16) | (std::uint32_t(p[2]) << 8) | p[3];
}

/** Pads a message the way SHA-1 and SHA-256 both do. */
std::string pad(const std::string& data) {
  std::string m = data;
  std::uint64_t bits = static_cast<std::uint64_t>(data.size()) * 8;
  m.push_back(static_cast<char>(0x80));
  while (m.size() % 64 != 56) m.push_back('\0');
  for (int i = 7; i >= 0; i--) m.push_back(static_cast<char>((bits >> (8 * i)) & 0xff));
  return m;
}

/** JavaScript's Math.round: halves round up. */
double js_round(double v) { return std::floor(v + 0.5); }
double round_to(double v, int digits) {
  double p = std::pow(10.0, digits);
  return js_round(v * p) / p;
}

}  // namespace

std::array<std::uint8_t, 32> sha256(const std::string& data) {
  static const std::uint32_t k[64] = {
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98,
      0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
      0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8,
      0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
      0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819,
      0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,
      0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
      0xc67178f2};
  std::uint32_t h[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
  const std::string m = pad(data);
  for (std::size_t off = 0; off < m.size(); off += 64) {
    std::uint32_t w[64];
    for (int i = 0; i < 16; i++) w[i] = be32(reinterpret_cast<const std::uint8_t*>(m.data() + off + 4 * i));
    for (int i = 16; i < 64; i++) {
      std::uint32_t s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
      std::uint32_t s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
      w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    std::uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], hh = h[7];
    for (int i = 0; i < 64; i++) {
      std::uint32_t t1 = hh + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + k[i] + w[i];
      std::uint32_t t2 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
      hh = g;
      g = f;
      f = e;
      e = d + t1;
      d = c;
      c = b;
      b = a;
      a = t1 + t2;
    }
    h[0] += a, h[1] += b, h[2] += c, h[3] += d, h[4] += e, h[5] += f, h[6] += g, h[7] += hh;
  }
  std::array<std::uint8_t, 32> out{};
  for (int i = 0; i < 32; i++) out[i] = static_cast<std::uint8_t>(h[i / 4] >> (24 - 8 * (i % 4)));
  return out;
}

std::array<std::uint8_t, 20> sha1(const std::string& data) {
  std::uint32_t h[5] = {0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476, 0xc3d2e1f0};
  const std::string m = pad(data);
  for (std::size_t off = 0; off < m.size(); off += 64) {
    std::uint32_t w[80];
    for (int i = 0; i < 16; i++) w[i] = be32(reinterpret_cast<const std::uint8_t*>(m.data() + off + 4 * i));
    for (int i = 16; i < 80; i++) w[i] = rotl(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);
    std::uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4];
    for (int i = 0; i < 80; i++) {
      std::uint32_t f, k;
      if (i < 20) {
        f = (b & c) | (~b & d), k = 0x5a827999;
      } else if (i < 40) {
        f = b ^ c ^ d, k = 0x6ed9eba1;
      } else if (i < 60) {
        f = (b & c) | (b & d) | (c & d), k = 0x8f1bbcdc;
      } else {
        f = b ^ c ^ d, k = 0xca62c1d6;
      }
      std::uint32_t t = rotl(a, 5) + f + e + k + w[i];
      e = d;
      d = c;
      c = rotl(b, 30);
      b = a;
      a = t;
    }
    h[0] += a, h[1] += b, h[2] += c, h[3] += d, h[4] += e;
  }
  std::array<std::uint8_t, 20> out{};
  for (int i = 0; i < 20; i++) out[i] = static_cast<std::uint8_t>(h[i / 4] >> (24 - 8 * (i % 4)));
  return out;
}

Rand::Rand(const std::string& seed) {
  auto h = sha256(seed);
  a_ = be32(h.data());
  b_ = be32(h.data() + 4);
  c_ = be32(h.data() + 8);
  d_ = be32(h.data() + 12);
  for (int i = 0; i < 12; i++) next();
}

double Rand::next() {
  std::uint32_t t = a_ + b_ + d_;
  d_ += 1;
  a_ = b_ ^ (b_ >> 9);
  b_ = c_ + (c_ << 3);
  c_ = (c_ << 21) | (c_ >> 11);
  c_ += t;
  return static_cast<double>(t) / 4294967296.0;
}

double Rand::normal() {
  double u = 1 - next();
  return std::sqrt(-2 * std::log(u)) * std::cos(2 * kPi * next());
}

House house_for(const std::string& device_id, int index) {
  Rand r(device_id);
  double raw[3];
  for (double& v : raw) v = r.uniform(0.8, 1.2);
  double total = raw[0] + raw[1] + raw[2];
  House h{};
  h.setpoint_c = round_to(19 + (3.0 * index) / 4 + r.uniform(-0.2, 0.2), 1);
  h.rated_kw = round_to(r.uniform(2, 6), 1);
  h.flow_target_c = round_to(r.uniform(35, 55), 1);
  h.loss_kw_per_k = r.uniform(0.12, 0.25);
  h.capacity_kwh_per_k = r.uniform(2.5, 4.5);
  h.outdoor_mean_c = r.uniform(-1, 6);
  h.outdoor_swing_c = r.uniform(3, 7);
  h.phase_split = {raw[0] / total, raw[1] / total, raw[2] / total};
  h.faulty = index == kFaultDevice;
  return h;
}

meteorcloud::Json Reading::to_json() const {
  return {{"flow_temperature_c", flow_temperature_c},
          {"return_temperature_c", return_temperature_c},
          {"room_temperature_c", room_temperature_c},
          {"outdoor_temperature_c", outdoor_temperature_c},
          {"power_kw", power_kw},
          {"energy_kwh", energy_kwh},
          {"heating", heating},
          {"phases", {{"l1", l1}, {"l2", l2}, {"l3", l3}}}};
}

HeatPump::HeatPump(const std::string& device_id, int index, meteorcloud::Time start, bool force_fault)
    : house_(house_for(device_id, index)),
      rnd_(device_id + "-" + meteorcloud::format_time(start)),
      force_fault_(force_fault && house_.faulty),
      time_(start) {
  room_c_ = house_.setpoint_c + rnd_.uniform(-0.6, 0.6);
  flow_c_ = room_c_ + 3;
  heating_ = room_c_ < house_.setpoint_c;
  fault_ = force_fault_;
  energy_kwh_ = round_to(rnd_.uniform(800, 6000), 3);
}

double HeatPump::outdoor_c(meteorcloud::Time at) const {
  // A slow daily wave: coldest around 05:00 UTC, warmest around 17:00.
  using namespace std::chrono;
  long long secs_of_day = duration_cast<seconds>(at.time_since_epoch()).count() % 86400;
  if (secs_of_day < 0) secs_of_day += 86400;
  double hours = static_cast<double>(secs_of_day) / 3600.0;
  return house_.outdoor_mean_c + house_.outdoor_swing_c * std::sin((2 * kPi * (hours - 11)) / 24);
}

std::pair<Reading, Change> HeatPump::step(meteorcloud::Time at) {
  using namespace std::chrono;
  double dt_s = std::max(1.0, static_cast<double>(duration_cast<milliseconds>(at - time_).count()) / 1000.0);
  double dt_h = dt_s / 3600;
  time_ = at;
  const House& h = house_;
  double outdoor = outdoor_c(at) + rnd_.normal() * 0.15;

  if (h.faulty && !force_fault_) {
    // A fault starts now and then and lasts a while: about 10 % of the time overall.
    if (fault_ && rnd_.next() < std::min(1.0, dt_s / 900)) {
      fault_ = false;
    } else if (!fault_ && rnd_.next() < std::min(1.0, dt_s / 8100)) {
      fault_ = true;
    }
  }
  bool was_heating = heating_;
  if (fault_) {
    heating_ = true;  // a stuck control keeps the compressor running
  } else if (room_c_ < h.setpoint_c - kHysteresisC) {
    heating_ = true;
  } else if (room_c_ > h.setpoint_c + kHysteresisC) {
    heating_ = false;
  }

  double power_kw, return_c, heat_in_kw = 0;
  if (heating_) {
    // Colder outside: the compressor runs harder.
    double load = 0.6 + 0.4 * std::min(1.0, std::max(0.0, (15 - outdoor) / 20));
    power_kw = std::min(6.0, std::max(2.0, h.rated_kw * load * rnd_.uniform(0.95, 1.05)));
    if (fault_) {
      // Circulation pump failed: the water overheats and little heat reaches the rooms.
      flow_c_ += (78 - flow_c_) * (1 - std::exp(-dt_s / 600));
      return_c = room_c_ + 3 * rnd_.uniform(0.8, 1.2);
      heat_in_kw = power_kw * kCop * 0.2;
    } else {
      flow_c_ += (h.flow_target_c - flow_c_) * (1 - std::exp(-dt_s / 600));
      return_c = flow_c_ - (4 + 4 * load) * rnd_.uniform(0.9, 1.1);
      heat_in_kw = power_kw * kCop;
    }
  } else {
    power_kw = 0.05 * rnd_.uniform(0.8, 1.2);  // controller and circulation pump
    flow_c_ += (room_c_ + 2 - flow_c_) * (1 - std::exp(-dt_s / 1800));
    return_c = flow_c_ - 1.5 * rnd_.uniform(0.8, 1.2);
  }
  double loss_kw = h.loss_kw_per_k * (room_c_ - outdoor);
  room_c_ += ((heat_in_kw - loss_kw) * dt_h) / h.capacity_kwh_per_k;

  long power_w = static_cast<long>(js_round(power_kw * 1000));
  energy_kwh_ = round_to(energy_kwh_ + (static_cast<double>(power_w) / 1000) * dt_h, 3);
  Reading r{};
  r.flow_temperature_c = round_to(flow_c_, 2);
  r.return_temperature_c = round_to(std::max(return_c, room_c_), 2);
  r.room_temperature_c = round_to(room_c_, 2);
  r.outdoor_temperature_c = round_to(outdoor, 2);
  r.power_kw = static_cast<double>(power_w) / 1000;
  r.energy_kwh = energy_kwh_;
  r.heating = heating_;
  r.l1 = static_cast<long>(js_round(static_cast<double>(power_w) * h.phase_split[0]));
  r.l2 = static_cast<long>(js_round(static_cast<double>(power_w) * h.phase_split[1]));
  r.l3 = power_w - r.l1 - r.l2;
  Change change;
  if (heating_ != was_heating) change = heating_ ? "compressor_start" : "compressor_stop";
  return {r, change};
}

std::string message_id(const std::string& device_id, const std::string& stream, meteorcloud::Time at) {
  // Python formats the time as 2026-12-19T10:00:00+00:00 (whole seconds).
  std::string name = device_id + "/" + stream + "/" + meteorcloud::format_time(at).substr(0, 19) + "+00:00";
  auto digest = sha1(std::string(reinterpret_cast<const char*>(kIdNamespace), 16) + name);
  digest[6] = static_cast<std::uint8_t>(0x50 | (digest[6] & 0x0f));
  digest[8] = static_cast<std::uint8_t>(0x80 | (digest[8] & 0x3f));
  static const char* hexd = "0123456789abcdef";
  std::string out;
  for (int i = 0; i < 16; i++) {
    if (i == 4 || i == 6 || i == 8 || i == 10) out.push_back('-');
    out.push_back(hexd[digest[i] >> 4]);
    out.push_back(hexd[digest[i] & 0x0f]);
  }
  return out;
}

}  // namespace heating
