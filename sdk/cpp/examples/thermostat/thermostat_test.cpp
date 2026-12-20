#include "thermostat.hpp"

#include <gtest/gtest.h>

namespace {

meteorcloud::Command set(meteorcloud::Json payload) {
  meteorcloud::Command c;
  c.name = "set_setpoint";
  c.payload = std::move(payload);
  return c;
}

TEST(Thermostat, SetsTheSetpointAndRefusesBadValues) {
  Thermostat t;
  EXPECT_EQ(t.set_setpoint(set({{"setpoint_c", 21.5}})), meteorcloud::Json({{"setpoint_c", 21.5}}));
  EXPECT_EQ(t.set_setpoint(set({{"setpoint_c", 21.5}})), meteorcloud::Json({{"setpoint_c", 21.5}}));  // safe to repeat
  EXPECT_THROW(t.set_setpoint(set({{"setpoint_c", 40}})), std::invalid_argument);
  EXPECT_THROW(t.set_setpoint(set({{"setpoint_c", "warm"}})), std::invalid_argument);
  EXPECT_THROW(t.set_setpoint(set(meteorcloud::Json::object())), std::invalid_argument);
  EXPECT_DOUBLE_EQ(t.setpoint_c(), 21.5);
}

TEST(Thermostat, WarnsAboutColdRooms) {
  Thermostat t;
  meteorcloud::Event ev;
  ev.device_id = "dev-1";
  ev.data = {{"room_temperature_c", 18.5}};
  ASSERT_TRUE(t.check(ev).has_value());
  EXPECT_NE(t.check(ev)->find("dev-1"), std::string::npos);
  ev.data = {{"room_temperature_c", 19.5}};
  EXPECT_FALSE(t.check(ev).has_value());
  ev.data = {{"other", 1}};
  EXPECT_FALSE(t.check(ev).has_value());
}

}  // namespace
