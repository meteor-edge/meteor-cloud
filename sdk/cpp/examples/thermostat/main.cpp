// Live data and commands with the C++ SDK: watches heating.metrics of every
// device live and answers set_setpoint commands.
//
//   METEORCLOUD_ENDPOINT=http://localhost:8082 METEORCLOUD_TOKEN_FILE=./token build/cpp/thermostat
//
// The application needs subscribe on heating.** and receive_commands. Send it a
// command from another application with
//
//   client.commands().call("thermostat", "set_setpoint", {{"setpoint_c", 21}});
#include <atomic>
#include <csignal>
#include <iostream>

#include "thermostat.hpp"

namespace {
std::atomic<bool> stopping{false};
void on_signal(int) { stopping.store(true); }
}  // namespace

int main() {
  try {
    auto client = meteorcloud::Client::from_env();
    Thermostat thermostat;
    client.commands().handle("set_setpoint", [&](const meteorcloud::Command& cmd) {
      auto result = thermostat.set_setpoint(cmd);
      std::cout << "setpoint changed to " << result["setpoint_c"] << " by " << cmd.issued_by << std::endl;
      return result;
    });
    auto sub = client.telemetry().subscribe("heating.metrics");
    // Commands are handled in the background; this thread reads the live data.
    client.start();
    std::signal(SIGINT, on_signal);
    std::signal(SIGTERM, on_signal);
    while (!stopping.load()) {
      try {
        auto ev = sub.next(std::chrono::milliseconds(500));
        if (!ev) continue;
        if (auto warning = thermostat.check(*ev)) std::cerr << *warning << std::endl;
      } catch (const meteorcloud::Error& e) {
        std::cerr << "subscription ended: " << e.what() << std::endl;
        break;
      }
    }
    client.close();  // lets a running handler finish first
  } catch (const meteorcloud::Error& e) {
    std::cerr << e.what() << std::endl;
    return 1;
  }
  return 0;
}
