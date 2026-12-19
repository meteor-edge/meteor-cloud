// Commands with the C++ SDK: answers set_setpoint commands and, every 30 s,
// warns about rooms colder than the setpoint in the latest heating.metrics.
//
//   METEORCLOUD_ENDPOINT=http://localhost:8082 METEORCLOUD_TOKEN_FILE=./token build/cpp/thermostat
//
// The application needs read on heating.** and receive_commands. Send it a
// command from another application with
//
//   client.commands().call("thermostat", "set_setpoint", {{"setpoint_c", 21}});
#include <atomic>
#include <csignal>
#include <iostream>
#include <thread>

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
    // Commands are polled in the background; this thread checks the rooms.
    client.start();
    std::signal(SIGINT, on_signal);
    std::signal(SIGTERM, on_signal);
    auto next = std::chrono::steady_clock::now();
    while (!stopping.load()) {
      if (std::chrono::steady_clock::now() >= next) {
        next += std::chrono::seconds(30);
        meteorcloud::QueryOptions q;
        q.start = std::chrono::system_clock::now() - std::chrono::seconds(30);
        try {
          client.telemetry().query_all("heating.metrics", [&](const meteorcloud::Event& ev) {
            if (auto warning = thermostat.check(ev)) std::cerr << *warning << std::endl;
            return true;
          }, q);
        } catch (const meteorcloud::Error& e) {
          std::cerr << "reading heating.metrics failed: " << e.what() << std::endl;
        }
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(200));
    }
    client.close();  // lets a running handler finish first
  } catch (const meteorcloud::Error& e) {
    std::cerr << e.what() << std::endl;
    return 1;
  }
  return 0;
}
