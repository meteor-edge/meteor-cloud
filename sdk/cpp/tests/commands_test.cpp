// Commands against the fake server: sending, waiting, and handlers fed by polling.
#include <gtest/gtest.h>

#include <atomic>
#include <mutex>
#include <thread>

#include "fake_server.hpp"
#include <meteorcloud/meteorcloud.hpp>

using meteorcloud::Json;
using namespace std::chrono;
using namespace std::chrono_literals;

namespace {

Json command(const std::string& id, const std::string& name, const std::string& state = "DISPATCHED",
             Json payload = Json::object()) {
  return {{"id", id},
          {"organization_id", "org"},
          {"application_id", "app-id"},
          {"application", "meter"},
          {"name", name},
          {"payload", payload},
          {"state", state},
          {"issued_by", "app:dashboard"},
          {"attempts", 1},
          {"max_attempts", 0},
          {"timeout_seconds", 30},
          {"created_at", "2026-12-19T10:00:00Z"},
          {"updated_at", "2026-12-19T10:00:00Z"},
          {"expires_at", "2026-12-19T11:00:00Z"}};
}

meteorcloud::Config config(const FakeServer& s, milliseconds retry = 2s) {
  meteorcloud::Config c;
  c.endpoint = s.endpoint();
  c.token = "mca_test";
  c.retry_time = retry;
  c.timeout = 2s;
  c.poll_interval = 50ms;
  return c;
}

/** A target application: GET pending answers the queued commands until they are received. */
struct Target {
  std::mutex mu;
  std::vector<Json> pending;
  std::vector<std::pair<std::string, Json>> acks;  // command id, body
  std::string received_state = "RECEIVED";          // what the "received" ack answers
  std::atomic<int> polls{0};
  bool keep_after_received = false;                 // deliver again even after "received"

  FakeResponse operator()(const FakeRequest& r) {
    std::lock_guard<std::mutex> lock(mu);
    if (r.method == "GET" && r.path == "/v1/commands/pending") {
      polls++;
      return FakeResponse::json(200, {{"commands", pending}});
    }
    if (r.path == "/v1/whoami") return FakeResponse::json(200, {{"application", "meter"}});
    const std::string prefix = "/v1/commands/";
    if (r.method == "POST" && r.path.size() > prefix.size() + 4 && r.path.compare(r.path.size() - 4, 4, "/ack") == 0) {
      std::string id = r.path.substr(prefix.size(), r.path.size() - prefix.size() - 4);
      Json body = r.json();
      acks.emplace_back(id, body);
      std::string state = body["status"] == "received" ? received_state : "SUCCEEDED";
      if (body["status"] == "received" && !keep_after_received) {
        std::vector<Json> left;
        for (auto& c : pending) {
          if (c["id"] != id) left.push_back(c);
        }
        pending = left;
      }
      return FakeResponse::json(200, command(id, "x", state));
    }
    return FakeResponse::error(404, "not_found");
  }

  std::vector<std::string> statuses(const std::string& id) {
    std::lock_guard<std::mutex> lock(mu);
    std::vector<std::string> out;
    for (auto& [cid, body] : acks) {
      if (cid == id) out.push_back(body["status"].get<std::string>());
    }
    return out;
  }
  Json last_ack(const std::string& id) {
    std::lock_guard<std::mutex> lock(mu);
    for (auto it = acks.rbegin(); it != acks.rend(); ++it) {
      if (it->first == id) return it->second;
    }
    return nullptr;
  }
};

bool eventually(const std::function<bool()>& f, milliseconds limit = 5s) {
  auto deadline = steady_clock::now() + limit;
  while (steady_clock::now() < deadline) {
    if (f()) return true;
    std::this_thread::sleep_for(10ms);
  }
  return f();
}

TEST(Commands, SendSendsTheFieldsAndKeepsTheIdempotencyKeyAcrossRetries) {
  std::atomic<int> n{0};
  FakeServer server([&](const FakeRequest&) {
    if (n++ == 0) return FakeResponse::error(503, "overloaded");
    return FakeResponse::json(202, command("cmd-1", "set_mode", "PENDING"));
  });
  meteorcloud::Client client(config(server, 10s), meteorcloud::silent_logger());
  meteorcloud::SendOptions o;
  o.device_id = "dev-1";
  o.timeout = 30s;
  o.expires_in = 120s;
  o.max_attempts = 3;
  auto c = client.commands().send("meter", "set_mode", {{"mode", "eco"}}, o);
  EXPECT_EQ(c.id, "cmd-1");
  EXPECT_EQ(c.state, "PENDING");
  EXPECT_TRUE(c.expires_at.has_value());
  auto reqs = server.requests();
  ASSERT_EQ(reqs.size(), 2u);
  Json body = reqs[1].json();
  EXPECT_EQ(body["application"], "meter");
  EXPECT_EQ(body["name"], "set_mode");
  EXPECT_EQ(body["payload"], Json({{"mode", "eco"}}));
  EXPECT_EQ(body["device_id"], "dev-1");
  EXPECT_EQ(body["timeout_seconds"], 30);
  EXPECT_EQ(body["expires_in_seconds"], 120);
  EXPECT_EQ(body["max_attempts"], 3);
  EXPECT_EQ(body["idempotency_key"].get<std::string>().size(), 32u);
  EXPECT_EQ(body["idempotency_key"], reqs[0].json()["idempotency_key"]);
}

TEST(Commands, SendRefusesAPayloadThatIsNotAnObject) {
  FakeServer server([](const FakeRequest&) { return FakeResponse::json(202, command("c", "n")); });
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  EXPECT_THROW(client.commands().send("meter", "n", Json::array()), meteorcloud::ValidationError);
}

TEST(Commands, WaitReturnsTheFinalStateOrTimesOut) {
  std::atomic<int> gets{0};
  FakeServer server([&](const FakeRequest& r) {
    if (r.path == "/v1/commands/done") return FakeResponse::json(200, gets++ < 2 ? command("done", "n", "RECEIVED") : command("done", "n", "SUCCEEDED"));
    return FakeResponse::json(200, command("slow", "n", "EXECUTING"));
  });
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  EXPECT_EQ(client.commands().wait("done").state, "SUCCEEDED");
  auto start = steady_clock::now();
  try {
    client.commands().wait("slow", 500ms);
    FAIL();
  } catch (const meteorcloud::CommandTimeoutError& e) {
    EXPECT_EQ(e.kind(), meteorcloud::ErrorKind::CommandTimeout);
    ASSERT_TRUE(e.command().has_value());
    EXPECT_EQ(e.command()->state, "EXECUTING");
  }
  auto took = steady_clock::now() - start;
  EXPECT_GE(took, 450ms);
  EXPECT_LT(took, 2s);
}

TEST(Commands, CallReturnsTheResultOrThrowsCommandError) {
  FakeServer server([](const FakeRequest& r) {
    if (r.method == "POST") {
      std::string name = r.json()["name"];
      return FakeResponse::json(202, command(name, name, "PENDING"));
    }
    if (r.path == "/v1/commands/ok") {
      Json c = command("ok", "ok", "SUCCEEDED");
      c["result"] = {{"mode", "eco"}};
      return FakeResponse::json(200, c);
    }
    Json c = command("bad", "bad", "FAILED");
    c["error"] = "valve stuck";
    return FakeResponse::json(200, c);
  });
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  EXPECT_EQ(client.commands().call("meter", "ok"), Json({{"mode", "eco"}}));
  try {
    client.commands().call("meter", "bad");
    FAIL();
  } catch (const meteorcloud::CommandTimeoutError&) {
    FAIL() << "a failed command is not a timeout";
  } catch (const meteorcloud::CommandError& e) {
    EXPECT_EQ(e.code(), "failed");
    EXPECT_STREQ(e.what(), "valve stuck");
  }
}

TEST(Handlers, RunAPolledCommandAndAcknowledgeEachStep) {
  Target t;
  t.pending.push_back(command("c1", "set_mode", "DISPATCHED", {{"mode", "eco"}}));
  FakeServer server(std::ref(t));
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  std::atomic<int> calls{0};
  client.commands().handle("set_mode", [&](const meteorcloud::Command& c) -> Json {
    calls++;
    return c.payload;
  });
  client.start();
  ASSERT_TRUE(eventually([&] { return t.statuses("c1").size() == 3; }));
  EXPECT_EQ(t.statuses("c1"), (std::vector<std::string>{"received", "executing", "succeeded"}));
  EXPECT_EQ(t.last_ack("c1")["result"], Json({{"mode", "eco"}}));
  client.close();
  EXPECT_EQ(calls.load(), 1);
}

TEST(Handlers, AFailingHandlerMarksTheCommandFailed) {
  Target t;
  t.pending.push_back(command("c1", "broken"));
  FakeServer server(std::ref(t));
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  client.commands().handle("broken", [](const meteorcloud::Command&) -> Json { throw std::runtime_error("valve stuck"); });
  client.start();
  ASSERT_TRUE(eventually([&] { return t.statuses("c1").size() == 3; }));
  EXPECT_EQ(t.last_ack("c1")["status"], "failed");
  EXPECT_EQ(t.last_ack("c1")["error"], "valve stuck");
}

TEST(Handlers, ACommandWithoutAHandlerFails) {
  Target t;
  t.pending.push_back(command("c1", "unknown"));
  FakeServer server(std::ref(t));
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  client.commands().handle("other", [](const meteorcloud::Command&) -> Json { return nullptr; });
  client.start();
  ASSERT_TRUE(eventually([&] { return t.statuses("c1").size() == 2; }));
  EXPECT_EQ(t.statuses("c1"), (std::vector<std::string>{"received", "failed"}));
  EXPECT_NE(t.last_ack("c1")["error"].get<std::string>().find("no handler"), std::string::npos);
}

TEST(Handlers, TheWildcardHandlerTakesTheRestAndValuesBecomeObjects) {
  Target t;
  t.pending.push_back(command("c1", "anything"));
  FakeServer server(std::ref(t));
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  client.commands().handle("*", [](const meteorcloud::Command&) -> Json { return 42; });
  client.start();
  ASSERT_TRUE(eventually([&] { return t.statuses("c1").size() == 3; }));
  EXPECT_EQ(t.last_ack("c1")["result"], Json({{"value", 42}}));
}

TEST(Handlers, SkipACommandThatAlreadyEnded) {
  Target t;
  t.received_state = "TIMEOUT";
  t.pending.push_back(command("c1", "set_mode"));
  FakeServer server(std::ref(t));
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  std::atomic<int> calls{0};
  client.commands().handle("set_mode", [&](const meteorcloud::Command&) -> Json {
    calls++;
    return nullptr;
  });
  client.start();
  ASSERT_TRUE(eventually([&] { return t.statuses("c1").size() == 1; }));
  std::this_thread::sleep_for(200ms);
  client.close();
  EXPECT_EQ(calls.load(), 0);
  EXPECT_EQ(t.statuses("c1"), std::vector<std::string>{"received"});
}

TEST(Handlers, ARepeatedDeliveryIsAcknowledgedAgainWithoutRunningTwice) {
  Target t;
  t.keep_after_received = true;  // as if the receipt were lost: the command keeps coming
  t.pending.push_back(command("c1", "set_mode"));
  FakeServer server(std::ref(t));
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  std::atomic<int> calls{0};
  client.commands().handle("set_mode", [&](const meteorcloud::Command&) -> Json {
    calls++;
    return {{"ok", true}};
  });
  client.start();
  ASSERT_TRUE(eventually([&] { return t.statuses("c1").size() >= 5; }));
  client.close();
  EXPECT_EQ(calls.load(), 1);
  auto s = t.statuses("c1");
  EXPECT_EQ(std::vector<std::string>(s.begin(), s.begin() + 4),
            (std::vector<std::string>{"received", "executing", "succeeded", "succeeded"}));
}

TEST(Handlers, AtMostEightRunAtOnce) {
  Target t;
  for (int i = 0; i < 12; i++) t.pending.push_back(command("c" + std::to_string(i), "slow"));
  FakeServer server(std::ref(t));
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  std::atomic<int> now{0}, peak{0}, done{0};
  client.commands().handle("slow", [&](const meteorcloud::Command&) -> Json {
    int n = ++now;
    int p = peak.load();
    while (n > p && !peak.compare_exchange_weak(p, n)) {
    }
    std::this_thread::sleep_for(150ms);
    now--;
    done++;
    return nullptr;
  });
  client.start();
  ASSERT_TRUE(eventually([&] { return done.load() == 12; }));
  client.close();
  EXPECT_EQ(peak.load(), 8);
}

TEST(Handlers, CloseLetsARunningHandlerFinishAndReport) {
  Target t;
  t.pending.push_back(command("c1", "slow"));
  FakeServer server(std::ref(t));
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  std::atomic<bool> started{false};
  bool saw_closing = false;
  client.commands().handle("slow", [&](const meteorcloud::Command&) -> Json {
    started = true;
    std::this_thread::sleep_for(400ms);
    saw_closing = client.commands().closing();
    // The client still works while it drains.
    client.whoami();
    return {{"finished", true}};
  });
  client.start();
  ASSERT_TRUE(eventually([&] { return started.load(); }));
  client.close();
  EXPECT_TRUE(saw_closing);
  EXPECT_EQ(t.last_ack("c1")["status"], "succeeded");
  int polls = t.polls.load();
  std::this_thread::sleep_for(200ms);
  EXPECT_EQ(t.polls.load(), polls) << "polling stopped";
}

TEST(Handlers, AHandlerCanCloseTheClient) {
  Target t;
  t.pending.push_back(command("c1", "shutdown"));
  FakeServer server(std::ref(t));
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  client.commands().handle("shutdown", [&](const meteorcloud::Command&) -> meteorcloud::Json {
    client.close();
    return {{"bye", true}};
  });
  auto start = steady_clock::now();
  client.run(false);  // returns once the handler asked for the close, after it reported
  EXPECT_LT(steady_clock::now() - start, 3s);
  EXPECT_EQ(t.last_ack("c1")["status"], "succeeded");
  EXPECT_THROW(client.whoami(), meteorcloud::ClosedError);
}

TEST(Handlers, AnAnswerThatCannotBeSentStillEndsTheCommand) {
  Target t;
  t.pending.push_back(command("c1", "odd"));
  t.pending.push_back(command("c2", "long"));
  FakeServer server(std::ref(t));
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  client.commands().handle("odd", [](const meteorcloud::Command&) -> Json { return {{"name", std::string("\xff")}}; });
  client.commands().handle("long", [](const meteorcloud::Command&) -> Json {
    throw std::runtime_error(std::string(1999, 'a') + "\xc3\xa4 tail");  // "ä" across the 2000-byte cut
  });
  client.start();
  ASSERT_TRUE(eventually([&] { return t.statuses("c1").size() == 3 && t.statuses("c2").size() == 3; }));
  client.close();
  EXPECT_EQ(t.last_ack("c1")["status"], "succeeded");
  EXPECT_EQ(t.last_ack("c1")["result"]["name"], "\xef\xbf\xbd");  // U+FFFD
  EXPECT_EQ(t.last_ack("c2")["error"].get<std::string>(), std::string(1999, 'a'));
}

TEST(Handlers, NothingIsPolledWithoutHandlers) {
  Target t;
  FakeServer server(std::ref(t));
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  client.start();
  std::this_thread::sleep_for(200ms);
  EXPECT_EQ(t.polls.load(), 0);
}

TEST(Handlers, RunReturnsWhenAnotherThreadCloses) {
  Target t;
  FakeServer server(std::ref(t));
  meteorcloud::Client client(config(server), meteorcloud::silent_logger());
  client.commands().handle("x", [](const meteorcloud::Command&) -> Json { return nullptr; });
  std::thread closer([&] {
    std::this_thread::sleep_for(300ms);
    client.close();
  });
  auto start = steady_clock::now();
  client.run(false);
  EXPECT_LT(steady_clock::now() - start, 3s);
  EXPECT_GT(t.polls.load(), 0);
  closer.join();
  EXPECT_THROW(client.whoami(), meteorcloud::ClosedError);
}

}  // namespace
