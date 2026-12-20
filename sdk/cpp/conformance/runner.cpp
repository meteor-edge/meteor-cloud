// Drives the C++ SDK through the shared conformance cases (sdk/conformance).
// The harness starts it with a resolved case file and a result path; it writes
// what each step returned and the harness compares.
//
//   meteorcloud-conformance-runner --capabilities
//   meteorcloud-conformance-runner <case.json> <result.json>
#include <curl/curl.h>
#include <sys/stat.h>

#include <chrono>
#include <cmath>
#include <fstream>
#include <iostream>
#include <map>
#include <mutex>
#include <memory>
#include <sstream>
#include <string>
#include <thread>

#include "meteorcloud/meteorcloud.hpp"

using meteorcloud::Json;

namespace {

struct Unsupported : std::runtime_error {
  using std::runtime_error::runtime_error;
};

const char* class_of(meteorcloud::ErrorKind k) {
  using K = meteorcloud::ErrorKind;
  switch (k) {
    case K::Configuration: return "configuration";
    case K::Authentication: return "authentication";
    case K::Permission: return "permission";
    case K::Validation: return "validation";
    case K::NotFound: return "not_found";
    case K::RateLimited: return "rate_limited";
    case K::Unavailable: return "unavailable";
    case K::Publish: return "publish";
    case K::Command: return "command";
    case K::CommandTimeout: return "command_timeout";
    case K::Closed: return "closed";
  }
  return "other";
}

std::string str(const Json& s, const char* k) {
  auto it = s.find(k);
  return it != s.end() && it->is_string() ? it->get<std::string>() : std::string();
}

Json or_null(const std::string& v) { return v.empty() ? Json(nullptr) : Json(v); }

Json command_map(const meteorcloud::Command& c) {
  return {{"id", c.id},
          {"name", c.name},
          {"payload", c.payload},
          {"state", c.state},
          {"application", c.application},
          {"device_id", or_null(c.device_id)},
          {"result", c.result ? *c.result : Json(nullptr)},
          {"error", or_null(c.error)},
          {"attempts", c.attempts}};
}

std::chrono::seconds whole_seconds(const Json& s, const char* k) {
  auto it = s.find(k);
  if (it == s.end() || !it->is_number()) return std::chrono::seconds(0);
  return std::chrono::seconds(std::max<long long>(1, static_cast<long long>(it->get<double>())));
}

double secs(std::chrono::milliseconds d) { return static_cast<double>(d.count()) / 1000.0; }

std::chrono::milliseconds ms_of_seconds(const Json& v, std::chrono::milliseconds fallback) {
  if (!v.is_number()) return fallback;
  return std::chrono::milliseconds(static_cast<long long>(std::llround(v.get<double>() * 1000)));
}

Json event_map(const meteorcloud::Event& e) {
  Json m = {{"id", e.id},
            {"stream", e.stream},
            {"kind", e.kind},
            {"type", e.type},
            {"data", e.data},
            {"application", or_null(e.application)},
            {"device_id", or_null(e.device_id)},
            {"environment", or_null(e.environment)},
            {"organization_id", e.organization_id},
            {"time", meteorcloud::format_time(e.time)}};
  if (e.seq) m["seq"] = *e.seq;
  return m;
}

meteorcloud::Message message_of(const Json& s) {
  meteorcloud::Message m;
  if (s.contains("data")) m.data = s["data"];
  m.id = str(s, "id");
  if (!str(s, "time").empty()) m.time = meteorcloud::parse_time(str(s, "time"));
  if (s.contains("seq") && s["seq"].is_number_integer()) m.seq = s["seq"].get<std::int64_t>();
  m.type = str(s, "type");
  return m;
}

void fill_filters(const Json& s, meteorcloud::Filters& f) {
  if (!str(s, "start").empty()) f.start = meteorcloud::parse_time(str(s, "start"));
  if (!str(s, "end").empty()) f.end = meteorcloud::parse_time(str(s, "end"));
  f.device_id = str(s, "device_id");
  f.application = str(s, "application");
  if (s.contains("where") && s["where"].is_object()) f.where = s["where"];
}

size_t collect(char* p, size_t size, size_t n, void* user) {
  static_cast<std::string*>(user)->append(p, size * n);
  return size * n;
}

class Runner {
 public:
  Runner(std::string control, Json specs) : control_(std::move(control)), specs_(std::move(specs)) {}

  ~Runner() {
    for (auto& [name, c] : clients_) c->close();
  }

  Json run(const Json& steps) {
    Json out = Json::array();
    for (const auto& s : steps) out.push_back(run_step(s));
    return out;
  }

 private:
  meteorcloud::Client& client(const std::string& name) {
    auto it = clients_.find(name);
    if (it != clients_.end()) return *it->second;
    if (!specs_.contains(name)) throw std::runtime_error("unknown client " + name);
    const Json& spec = specs_[name];
    meteorcloud::Config cfg;
    cfg.endpoint = str(spec, "endpoint");
    cfg.token = str(spec, "token");
    cfg.token_file = str(spec, "token_file");
    cfg.retry_time = ms_of_seconds(spec.value("retry_time", Json()), cfg.retry_time);
    cfg.timeout = ms_of_seconds(spec.value("timeout", Json()), cfg.timeout);
    if (spec.contains("buffer") && spec["buffer"].is_number_integer()) {
      cfg.subscription_buffer = spec["buffer"].get<std::size_t>();
    }
    cfg.poll_interval = ms_of_seconds(spec.value("poll_interval", Json()), cfg.poll_interval);
    auto logger = [](meteorcloud::LogLevel level, const std::string& msg) {
      if (level >= meteorcloud::LogLevel::Warn) std::cerr << "log: " << msg << "\n";
    };
    auto c = std::make_unique<meteorcloud::Client>(cfg, logger);
    auto& ref = *c;
    clients_.emplace(name, std::move(c));
    return ref;
  }

  meteorcloud::Streams& streams(const Json& s) {
    auto& c = client(str(s, "client"));
    auto kind = str(s, "kind");
    if (kind == "event") return c.events();
    if (kind == "inference") return c.inference();
    return c.telemetry();
  }

  std::string command_id(const Json& s) const {
    auto id = str(s, "id");
    return id.empty() || id == "$last" ? last_command_ : id;
  }

  Json nested(const Json& s) { return s.contains("during") && s["during"].is_array() ? run(s["during"]) : Json::array(); }

  Json run_step(const Json& s) {
    Json outcome = {{"op", s.value("op", "")}};
    auto start = std::chrono::steady_clock::now();
    try {
      outcome["value"] = op(s);
    } catch (const Unsupported& e) {
      outcome["error"] = {{"class", "unsupported"}, {"code", e.what()}, {"message", "op not supported"}};
    } catch (const meteorcloud::Error& e) {
      outcome["error"] = {{"class", class_of(e.kind())}, {"code", e.code()}, {"message", e.what()}};
    } catch (const std::exception& e) {
      outcome["error"] = {{"class", "other"}, {"code", ""}, {"message", e.what()}};
    }
    if (during_.count(&s)) {
      outcome["during"] = during_[&s];
      during_.erase(&s);
    }
    outcome["elapsed_ms"] = std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - start).count();
    return outcome;
  }

  Json op(const Json& s) {
    const std::string name = str(s, "op");
    if (name == "configure") {
      std::map<std::string, std::string> env;
      if (s.contains("env") && s["env"].is_object()) {
        for (const auto& [k, v] : s["env"].items()) env[k] = v.is_string() ? v.get<std::string>() : v.dump();
      }
      auto cfg = meteorcloud::Config::from_map(env);
      return {{"endpoint", cfg.endpoint},
              {"token_file", or_null(cfg.token_file)},
              {"has_token", !cfg.token.empty()},
              {"timeout", secs(cfg.timeout)},
              {"retry_time", secs(cfg.retry_time)},
              {"allow_insecure", cfg.allow_insecure}};
    }
    if (name == "whoami") {
      auto me = client(str(s, "client")).whoami();
      return {{"organization_id", me.organization_id},
              {"application", me.application},
              {"application_id", me.application_id},
              {"environment", or_null(me.environment)},
              {"device_id", or_null(me.device_id)},
              {"permissions",
               {{"publish", me.permissions.publish},
                {"subscribe", me.permissions.subscribe},
                {"read", me.permissions.read},
                {"receive_commands", me.permissions.receive_commands},
                {"send_commands", me.permissions.send_commands}}}};
    }
    if (name == "publish") {
      auto m = message_of(s);
      auto res = streams(s).publish(str(s, "stream"), m.data, m);
      return {{"id", res.id}, {"status", res.status}};
    }
    if (name == "publish_many") {
      std::vector<meteorcloud::Message> msgs;
      if (s.contains("generate") && s["generate"].is_object()) {
        const Json& gen = s["generate"];
        Json base = gen.contains("data") && gen["data"].is_object() ? gen["data"] : Json::object();
        int count = gen.value("count", 0);
        for (int i = 0; i < count; i++) {
          meteorcloud::Message m;
          m.data = base;
          m.data["i"] = i;
          msgs.push_back(std::move(m));
        }
      }
      const Json items = s.value("items", Json::array()), list_in = s.value("messages", Json::array());
      for (const auto& it : items) {
        meteorcloud::Message m;
        m.data = it;
        msgs.push_back(std::move(m));
      }
      for (const auto& it : list_in) msgs.push_back(message_of(it));
      auto results = streams(s).publish_many(str(s, "stream"), msgs);
      Json statuses = Json::object();
      Json list = Json::array();
      for (const auto& r : results) {
        statuses[r.status] = statuses.value(r.status, 0) + 1;
        list.push_back({{"id", r.id}, {"status", r.status}, {"error_code", or_null(r.error_code)}});
      }
      return {{"count", results.size()}, {"statuses", statuses}, {"results", list}};
    }
    if (name == "query") {
      meteorcloud::QueryOptions o;
      fill_filters(s, o);
      if (s.contains("limit") && s["limit"].is_number_integer()) o.limit = s["limit"].get<int>();
      if (!str(s, "order").empty()) o.order = str(s, "order");
      o.cursor = str(s, "cursor");
      if (o.cursor == "$last") o.cursor = last_cursor_;
      auto page = streams(s).query(str(s, "stream"), o);
      last_cursor_ = page.next_cursor;
      Json events = Json::array();
      for (const auto& e : page.events) events.push_back(event_map(e));
      return {{"events", events}, {"next_cursor", or_null(page.next_cursor)}};
    }
    if (name == "query_all") {
      meteorcloud::QueryOptions o;
      fill_filters(s, o);
      o.limit = s.contains("page_size") && s["page_size"].is_number_integer() ? s["page_size"].get<int>() : 500;
      if (!str(s, "order").empty()) o.order = str(s, "order");
      std::size_t max = s.contains("max_events") && s["max_events"].is_number_integer()
                            ? s["max_events"].get<std::size_t>()
                            : 0;
      Json events = Json::array();
      streams(s).query_all(
          str(s, "stream"),
          [&](const meteorcloud::Event& e) {
            events.push_back(event_map(e));
            return true;
          },
          o, max);
      return {{"events", events}};
    }
    if (name == "aggregate") {
      meteorcloud::AggregateOptions o;
      fill_filters(s, o);
      o.field = str(s, "field");
      if (!str(s, "function").empty()) o.function = str(s, "function");
      if (!str(s, "bucket").empty()) o.bucket = str(s, "bucket");
      Json buckets = Json::array();
      for (const auto& b : streams(s).aggregate(str(s, "stream"), o)) {
        buckets.push_back({{"start", meteorcloud::format_time(b.start)},
                           {"value", b.value ? Json(*b.value) : Json(nullptr)},
                           {"count", b.count}});
      }
      return {{"buckets", buckets}};
    }
    if (name == "send_command") {
      meteorcloud::SendOptions o;
      o.device_id = str(s, "device_id");
      o.timeout = whole_seconds(s, "timeout_s");
      o.expires_in = whole_seconds(s, "expires_in_s");
      o.max_attempts = s.value("max_attempts", 0);
      o.idempotency_key = str(s, "idempotency_key");
      auto c = client(str(s, "client")).commands().send(str(s, "application"), str(s, "name"),
                                                        s.value("payload", Json::object()), o);
      last_command_ = c.id;
      return command_map(c);
    }
    if (name == "get_command") return command_map(client(str(s, "client")).commands().get(command_id(s)));
    if (name == "wait_command") {
      std::optional<std::chrono::milliseconds> timeout;
      if (s.contains("timeout_ms") && s["timeout_ms"].is_number()) {
        timeout = std::chrono::milliseconds(s["timeout_ms"].get<long long>());
      }
      return command_map(client(str(s, "client")).commands().wait(command_id(s), timeout));
    }
    if (name == "call_command") {
      meteorcloud::CallOptions o;
      o.device_id = str(s, "device_id");
      auto t = whole_seconds(s, "timeout_s");
      if (t.count() > 0) o.timeout = t;
      return {{"result", client(str(s, "client")).commands().call(str(s, "application"), str(s, "name"),
                                                                   s.value("payload", Json::object()), o)}};
    }
    if (name == "handle_commands") return handle_commands(s);
    if (name == "subscribe") {
      meteorcloud::SubscribeOptions o;
      o.device_id = str(s, "device_id");
      o.application = str(s, "application");
      auto sub = streams(s).subscribe(str(s, "stream"), o);
      during_[&s] = nested(s);
      auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(s.value("timeout_ms", 5000));
      auto want = static_cast<std::size_t>(s.value("count", 1));
      Json events = Json::array();
      while (events.size() < want) {
        auto left = std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now());
        if (left.count() <= 0) break;
        auto ev = sub.next(left);
        if (!ev) break;
        events.push_back(event_map(*ev));
        std::this_thread::sleep_for(std::chrono::milliseconds(s.value("read_delay_ms", 0)));
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(s.value("hold_ms", 0)));
      sub.close();
      return {{"events", events}};
    }
    if (name == "harness") return harness(s);
    if (name == "sleep") {
      std::this_thread::sleep_for(std::chrono::milliseconds(s.value("ms", 0)));
      return nullptr;
    }
    if (name == "close") {
      auto it = clients_.find(str(s, "client"));
      if (it != clients_.end()) {
        it->second->close();
        clients_.erase(it);
      }
      return nullptr;
    }
    throw Unsupported(name);
  }

  Json handle_commands(const Json& s) {
    const std::string name = str(s, "client");
    auto& c = client(name);
    auto calls = std::make_shared<std::vector<Json>>();
    auto mu = std::make_shared<std::mutex>();
    const Json handlers = s.value("handlers", Json::object());
    for (const auto& [cmd_name, raw] : handlers.items()) {
      Json spec = raw;
      c.commands().handle(cmd_name, [calls, mu, spec](const meteorcloud::Command& cmd) -> Json {
        {
          std::lock_guard<std::mutex> lock(*mu);
          calls->push_back({{"name", cmd.name}, {"id", cmd.id}, {"payload", cmd.payload}});
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(spec.value("sleep_ms", 0)));
        if (spec.contains("fail")) {
          throw std::runtime_error(spec["fail"].is_string() ? spec["fail"].get<std::string>() : spec["fail"].dump());
        }
        if (spec.value("echo", false)) return cmd.payload;
        return spec.value("result", Json());
      });
    }
    c.start();
    auto count = [&] {
      std::lock_guard<std::mutex> lock(*mu);
      return calls->size();
    };
    try {
      during_[&s] = nested(s);
      auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(s.value("timeout_ms", 5000));
      auto want = static_cast<std::size_t>(s.value("count", 1));
      while (std::chrono::steady_clock::now() < deadline && count() < want) {
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(s.value("hold_ms", 0)));
    } catch (...) {
      c.close();
      clients_.erase(name);
      throw;
    }
    c.close();
    clients_.erase(name);
    std::lock_guard<std::mutex> lock(*mu);
    return {{"calls", *calls}};
  }

  Json harness(const Json& s) {
    Json body = {{"action", s.value("action", Json())}, {"client", s.value("client", Json())},
                 {"content", s.value("content", Json(""))}};
    std::string payload = body.dump(), answer;
    std::string url = control_ + "/action";
    CURL* h = curl_easy_init();
    struct curl_slist* headers = curl_slist_append(nullptr, "Content-Type: application/json");
    curl_easy_setopt(h, CURLOPT_URL, url.c_str());
    curl_easy_setopt(h, CURLOPT_HTTPHEADER, headers);
    curl_easy_setopt(h, CURLOPT_POSTFIELDS, payload.c_str());
    curl_easy_setopt(h, CURLOPT_WRITEFUNCTION, collect);
    curl_easy_setopt(h, CURLOPT_WRITEDATA, &answer);
    CURLcode rc = curl_easy_perform(h);
    long status = 0;
    curl_easy_getinfo(h, CURLINFO_RESPONSE_CODE, &status);
    curl_slist_free_all(headers);
    curl_easy_cleanup(h);
    if (rc != CURLE_OK) throw std::runtime_error(std::string("harness action: ") + curl_easy_strerror(rc));
    if (status != 200) throw std::runtime_error("harness action: " + answer);
    return answer.empty() ? Json(nullptr) : Json::parse(answer);
  }

  std::string control_;
  Json specs_;
  std::map<std::string, std::unique_ptr<meteorcloud::Client>> clients_;
  std::string last_cursor_;
  std::string last_command_;
  std::map<const Json*, Json> during_;
};

}  // namespace

int main(int argc, char** argv) {
  if (argc == 2 && std::string(argv[1]) == "--capabilities") {
    std::cout << Json::array({"commands", "live", "ws_commands"}).dump() << "\n";
    return 0;
  }
  if (argc != 3) {
    std::cerr << "usage: meteorcloud-conformance-runner --capabilities | <case.json> <result.json>\n";
    return 2;
  }
  curl_global_init(CURL_GLOBAL_DEFAULT);
  std::ifstream in(argv[1]);
  Json c = Json::parse(in);
  Json steps;
  {
    Runner r(c["context"].value("control", ""), c["context"].value("clients", Json::object()));
    steps = r.run(c["steps"]);
  }
  umask(077);
  std::ofstream out(argv[2]);
  out << Json{{"steps", steps}}.dump();
  return out ? 0 : 1;
}
