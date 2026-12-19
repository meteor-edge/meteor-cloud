// The logic of the thermostat example, kept apart from main.cpp so it can be tested.
#pragma once

#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>

#include <meteorcloud/meteorcloud.hpp>

class Thermostat {
 public:
  /** A command can arrive twice, so it sets a value instead of adding to it. */
  meteorcloud::Json set_setpoint(const meteorcloud::Command& cmd) {
    auto v = cmd.payload.find("setpoint_c");
    if (v == cmd.payload.end() || !v->is_number() || v->get<double>() < 5 || v->get<double>() > 30) {
      throw std::invalid_argument("setpoint_c must be a number from 5 to 30");
    }
    std::lock_guard<std::mutex> lock(mu_);
    setpoint_c_ = v->get<double>();
    return {{"setpoint_c", setpoint_c_}};
  }

  double setpoint_c() {
    std::lock_guard<std::mutex> lock(mu_);
    return setpoint_c_;
  }

  /** A warning when a room is more than 1 °C below the setpoint. */
  std::optional<std::string> check(const meteorcloud::Event& ev) {
    auto room = ev.data.find("room_temperature_c");
    if (room == ev.data.end() || !room->is_number()) return std::nullopt;
    double setpoint = setpoint_c();
    if (room->get<double>() >= setpoint - 1) return std::nullopt;
    return "room too cold on " + ev.device_id + ": " + room->dump() + " °C, setpoint " + meteorcloud::Json(setpoint).dump() +
           " °C";
  }

 private:
  std::mutex mu_;
  double setpoint_c_ = 20;
};
