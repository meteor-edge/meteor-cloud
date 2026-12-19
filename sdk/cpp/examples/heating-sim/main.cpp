// Simulates the heat pumps of a few houses and publishes their data with the
// MeteorCloud C++ SDK, one device-scoped credential per device, so each
// device's page in the console shows its own heating charts. It is the C++
// version of sdk/python/examples/heating-sim and uses the same streams, fields
// and message ids.
//
//   build/cpp/heating-sim --tokens sdk/python/examples/heating-sim/tokens --backfill 24
//
// Each *.token file (made by the Python example's setup.sh) is one device.
#include <algorithm>
#include <atomic>
#include <csignal>
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "sim.hpp"

namespace fs = std::filesystem;
using namespace std::chrono;

namespace {

std::atomic<bool> stopping{false};
std::mutex out_mu;

void on_signal(int) { stopping.store(true); }

void log(const std::string& device, const std::string& message, const meteorcloud::Json& fields = meteorcloud::Json::object()) {
  std::lock_guard<std::mutex> lock(out_mu);
  std::cout << meteorcloud::format_time(system_clock::now()) << " " << device << " " << message;
  if (!fields.empty()) std::cout << " " << fields.dump();
  std::cout << std::endl;
}

meteorcloud::Time whole_second(meteorcloud::Time t) { return time_point_cast<seconds>(t); }

struct Settings {
  std::string endpoint;
  milliseconds interval;
  bool fault;
  double backfill_hours;
  milliseconds backfill_step;
};

/** Sleeps d in short slices so Ctrl+C stops the simulator quickly. Returns false when stopping. */
bool nap(milliseconds d) {
  auto until = steady_clock::now() + d;
  while (!stopping.load()) {
    auto left = until - steady_clock::now();
    if (left <= milliseconds(0)) return true;
    std::this_thread::sleep_for(std::min<steady_clock::duration>(left, milliseconds(100)));
  }
  return false;
}

void backfill(meteorcloud::Client& client, const std::string& id, const std::string& label, heating::HeatPump& pump,
              meteorcloud::Time until, milliseconds step, std::int64_t& seq) {
  std::vector<meteorcloud::Message> metrics, events;
  for (auto t = pump.time() + step; t <= until; t += step) {
    auto [reading, change] = pump.step(t);
    meteorcloud::Message m;
    m.data = reading.to_json();
    m.time = t;
    m.seq = seq++;
    m.id = heating::message_id(id, heating::kMetricsStream, t);
    metrics.push_back(std::move(m));
    if (!change.empty()) {
      meteorcloud::Message e;
      e.data = {{"type", change}};
      e.type = change;
      e.time = t;
      e.id = heating::message_id(id, heating::kEventsStream, t);
      events.push_back(std::move(e));
    }
  }
  // publish_many sends 500 messages per request.
  struct Part {
    meteorcloud::Streams& streams;
    const char* name;
    const std::vector<meteorcloud::Message>& items;
  };
  for (const Part& p : {Part{client.telemetry(), heating::kMetricsStream, metrics},
                        Part{client.events(), heating::kEventsStream, events}}) {
    if (p.items.empty()) continue;
    try {
      auto results = p.streams.publish_many(p.name, p.items);
      std::size_t rejected = 0;
      for (const auto& r : results) rejected += r.ok() ? 0 : 1;
      if (rejected) log(label, "backfill messages rejected", {{"stream", p.name}, {"rejected", rejected}, {"of", results.size()}});
    } catch (const meteorcloud::Error& e) {
      log(label, "backfill not stored", {{"stream", p.name}, {"messages", p.items.size()}, {"error", e.what()}});
    }
  }
  log(label, "backfilled", {{"readings", metrics.size()}, {"events", events.size()}});
}

void run_device(meteorcloud::Client& client, const std::string& id, int index, const Settings& s) {
  auto now = whole_second(system_clock::now());
  auto start = s.backfill_hours > 0
                   ? now - duration_cast<system_clock::duration>(duration<double, std::ratio<3600>>(s.backfill_hours))
                   : now;
  start = whole_second(start);
  heating::HeatPump pump(id, index, start, s.fault);
  const std::string label = id.substr(0, 8);
  log(label, "device ready",
      {{"setpoint_c", pump.house().setpoint_c}, {"heat_pump_kw", pump.house().rated_kw}, {"fault_mode", pump.house().faulty}});
  std::int64_t seq = 0;
  if (s.backfill_hours > 0) backfill(client, id, label, pump, now, s.backfill_step, seq);
  while (nap(s.interval)) {
    auto at = whole_second(system_clock::now());
    auto [reading, change] = pump.step(at);
    try {
      // A publish that fails has already been retried by the SDK; log it and keep simulating.
      meteorcloud::PublishOptions m;
      m.time = at;
      m.seq = seq;
      m.id = heating::message_id(id, heating::kMetricsStream, at);
      client.telemetry().publish(heating::kMetricsStream, reading.to_json(), m);
      if (!change.empty()) {
        meteorcloud::PublishOptions e;
        e.type = change;
        e.time = at;
        e.id = heating::message_id(id, heating::kEventsStream, at);
        client.events().publish(heating::kEventsStream, {{"type", change}}, e);
        log(label, change);
      }
      seq++;
      log(label, "reading",
          {{"flow_c", reading.flow_temperature_c}, {"room_c", reading.room_temperature_c}, {"power_kw", reading.power_kw},
           {"fault", pump.fault()}});
    } catch (const meteorcloud::Error& e) {
      if (!stopping.load()) log(label, "reading not stored", {{"error", e.what()}});
    }
  }
}

int fail(const std::string& message) {
  std::cerr << message << "\n";
  return 2;
}

std::string env(const char* name, const std::string& fallback) {
  const char* v = std::getenv(name);
  return v && *v ? v : fallback;
}

bool number(const std::string& text, double& out) {
  char* end = nullptr;
  out = std::strtod(text.c_str(), &end);
  return end != text.c_str() && *end == '\0';
}

}  // namespace

int main(int argc, char** argv) {
  std::string tokens = env("TOKENS_DIR", "tokens"), devices_arg = "0", backfill_arg = "0", step_arg = "60";
  for (int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto value = [&](std::string& out) {
      if (i + 1 >= argc) return false;
      out = argv[++i];
      return true;
    };
    bool ok = (a == "--tokens" && value(tokens)) || (a == "--devices" && value(devices_arg)) ||
              (a == "--backfill" && value(backfill_arg)) || (a == "--backfill-step" && value(step_arg));
    if (!ok) {
      return fail("usage: heating-sim [--tokens DIR] [--devices N] [--backfill HOURS] [--backfill-step SECONDS]");
    }
  }
  double interval, backfill_hours, step_seconds, devices;
  if (!number(env("PUBLISH_INTERVAL_SECONDS", "10"), interval) || !(interval > 0)) {
    return fail("PUBLISH_INTERVAL_SECONDS must be a positive number");
  }
  if (!number(step_arg, step_seconds) || !(step_seconds > 0)) return fail("--backfill-step must be a positive number of seconds");
  if (!number(backfill_arg, backfill_hours) || !(backfill_hours >= 0 && backfill_hours <= 24 * 29)) {
    return fail("--backfill is 0 to 696 hours (the data API refuses readings older than 30 days)");
  }
  if (!number(devices_arg, devices) || devices < 0) return fail("--devices must be a number");
  std::string fault = env("FAULT", "");
  Settings s{env("METEORCLOUD_ENDPOINT", "http://localhost:8082"),
             milliseconds(static_cast<long long>(interval * 1000)),
             fault == "1" || fault == "true" || fault == "yes",
             backfill_hours,
             milliseconds(static_cast<long long>(step_seconds * 1000))};

  std::vector<fs::path> files;
  std::error_code ec;
  for (const auto& entry : fs::directory_iterator(tokens, ec)) {
    if (entry.path().extension() == ".token") files.push_back(entry.path());
  }
  std::sort(files.begin(), files.end());
  if (devices > 0 && files.size() > static_cast<std::size_t>(devices)) files.resize(static_cast<std::size_t>(devices));
  if (files.empty()) return fail("no token files in " + tokens + ": run sdk/python/examples/heating-sim/setup.sh first");

  std::signal(SIGINT, on_signal);
  std::signal(SIGTERM, on_signal);
  std::vector<std::unique_ptr<meteorcloud::Client>> clients;
  try {
    for (const auto& file : files) {
      // The token comes from this device's file, even when METEORCLOUD_TOKEN is set.
      meteorcloud::Config cfg;
      cfg.endpoint = s.endpoint;
      cfg.token_file = file.string();
      cfg.ca_file = env("METEORCLOUD_CA_FILE", "");
      cfg.allow_insecure = env("METEORCLOUD_ALLOW_INSECURE", "") == "true";
      clients.push_back(std::make_unique<meteorcloud::Client>(cfg));
    }
  } catch (const meteorcloud::Error& e) {
    return fail(e.what());
  }
  std::cout << "simulating " << files.size() << " device(s), publishing to " << s.endpoint << " every " << interval << " s"
            << std::endl;
  std::vector<std::thread> runs;
  for (std::size_t i = 0; i < files.size(); i++) {
    runs.emplace_back(run_device, std::ref(*clients[i]), files[i].stem().string(), static_cast<int>(i), std::cref(s));
  }
  // Ctrl+C: close the clients so a publish waiting to retry ends at once.
  while (!stopping.load()) std::this_thread::sleep_for(milliseconds(100));
  for (auto& c : clients) c->close();
  for (auto& t : runs) t.join();
  std::cout << "stopped" << std::endl;
  return 0;
}
