// The WebSocket client and live subscriptions against a scripted server.
#include <gtest/gtest.h>

#include <atomic>
#include <thread>

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include "ws_fake.hpp"
#include <meteorcloud/meteorcloud.hpp>

using meteorcloud::Json;
using namespace std::chrono;
using namespace std::chrono_literals;

namespace {

meteorcloud::Config config(const WsFake& f, std::size_t buffer = 1000) {
  meteorcloud::Config c;
  c.endpoint = f.endpoint();
  c.token = "mca_test";
  c.timeout = 3s;
  c.retry_time = 1s;
  c.reconnect_max_delay = 200ms;
  c.subscription_buffer = buffer;
  c.poll_interval = 100ms;
  return c;
}

Json event(const std::string& sub, int n) {
  return {{"type", "event"},
          {"subscription", sub},
          {"event",
           {{"id", "e" + std::to_string(n)},
            {"kind", "telemetry"},
            {"stream", "heating.metrics"},
            {"device_id", "dev-1"},
            {"time", "2026-12-19T10:00:00Z"},
            {"data", {{"n", n}}}}}};
}

/** Sends ready, confirms the next subscribe, and returns its id. */
std::string accept_subscribe(WsPeer& p) {
  p.send_json({{"type", "ready"}, {"identity", Json::object()}});
  Json sub = p.expect("subscribe");
  if (sub.is_null()) return "";
  p.send_json({{"type", "subscribed"}, {"id", sub["id"]}});
  return sub["id"];
}

TEST(Live, SubscribesAndReceivesEventsWithTheTokenAndFilters) {
  Json frame;
  WsFake f({[&](WsPeer& p) {
    p.send_json({{"type", "ready"}});
    frame = p.expect("subscribe");
    p.send_json({{"type", "subscribed"}, {"id", frame["id"]}});
    for (int i = 0; i < 3; i++) p.send_json(event(frame["id"], i));
    p.read(3000);  // until the client closes
  }});
  meteorcloud::Client client(config(f), meteorcloud::silent_logger());
  meteorcloud::SubscribeOptions o;
  o.device_id = "dev-1";
  auto sub = client.telemetry().subscribe("heating.*", o);
  for (int i = 0; i < 3; i++) {
    auto ev = sub.next(3s);
    ASSERT_TRUE(ev.has_value());
    EXPECT_EQ(ev->data["n"], i);
    EXPECT_EQ(ev->device_id, "dev-1");
  }
  EXPECT_FALSE(sub.next(100ms).has_value());
  EXPECT_EQ(frame["stream"], "heating.*");
  EXPECT_EQ(frame["kind"], "telemetry");
  EXPECT_EQ(frame["device_id"], "dev-1");
  EXPECT_TRUE(client.connected());
}

TEST(Live, LargeAndFragmentedMessagesArrive) {
  std::string big(200000, 'x');
  WsFake f({[&](WsPeer& p) {
    std::string id = accept_subscribe(p);
    Json e = event(id, 1);
    e["event"]["data"]["blob"] = big;
    p.send_text(e.dump(), 4);
    p.send_text(event(id, 2).dump(), 3);
    p.read(3000);
  }});
  meteorcloud::Client client(config(f), meteorcloud::silent_logger());
  auto sub = client.telemetry().subscribe("s");
  auto a = sub.next(3s);
  ASSERT_TRUE(a.has_value());
  EXPECT_EQ(a->data["blob"].get<std::string>().size(), big.size());
  auto b = sub.next(3s);
  ASSERT_TRUE(b.has_value());
  EXPECT_EQ(b->data["n"], 2);
}

TEST(Live, AnswersPings) {
  std::atomic<bool> pong{false};
  WsFake f({[&](WsPeer& p) {
    accept_subscribe(p);
    p.ping("hello");
    auto deadline = steady_clock::now() + 2s;
    while (!p.got_pong() && steady_clock::now() < deadline) p.read(100);
    pong = p.got_pong();
    p.read(1000);
  }});
  meteorcloud::Client client(config(f), meteorcloud::silent_logger());
  auto sub = client.telemetry().subscribe("s");
  std::this_thread::sleep_for(500ms);
  EXPECT_TRUE(pong.load());
}

TEST(Live, ARefusalThrowsPermissionDenied) {
  WsFake f({[&](WsPeer& p) {
    p.send_json({{"type", "ready"}});
    Json s = p.expect("subscribe");
    p.send_json({{"type", "error"}, {"id", s["id"]}, {"code", "forbidden_stream"}, {"message", "no"}});
    p.read(2000);
  }});
  meteorcloud::Client client(config(f), meteorcloud::silent_logger());
  try {
    client.telemetry().subscribe("alerts.door");
    FAIL();
  } catch (const meteorcloud::PermissionDeniedError& e) {
    EXPECT_EQ(e.code(), "forbidden_stream");
  }
}

TEST(Live, ARefusalAfterAReconnectEndsTheSubscription) {
  WsFake f({[&](WsPeer& p) {
              accept_subscribe(p);
              p.close(1011, "restart");
            },
            [&](WsPeer& p) {
              p.send_json({{"type", "ready"}});
              Json s = p.expect("subscribe");
              p.send_json({{"type", "error"}, {"id", s["id"]}, {"code", "forbidden_stream"}, {"message", "gone"}});
              p.read(2000);
            }});
  meteorcloud::Client client(config(f), meteorcloud::silent_logger());
  auto sub = client.telemetry().subscribe("s");
  EXPECT_THROW(sub.next(5s), meteorcloud::PermissionDeniedError);
  EXPECT_TRUE(sub.closed());
  EXPECT_TRUE(sub.error() != nullptr);
}

TEST(Live, AnUnreachableServerStillReturnsTheSubscription) {
  meteorcloud::Config c;
  c.endpoint = "http://127.0.0.1:9";  // nothing listens
  c.token = "t";
  c.timeout = 500ms;
  c.reconnect_max_delay = 100ms;
  meteorcloud::Client client(c, meteorcloud::silent_logger());
  auto start = steady_clock::now();
  auto sub = client.telemetry().subscribe("s");
  EXPECT_LT(steady_clock::now() - start, 2s);
  EXPECT_FALSE(sub.closed());
  EXPECT_FALSE(client.connected());
}

TEST(Live, CloseEndsAReaderAndADeliveryWaitingForSpace) {
  WsFake f({[&](WsPeer& p) {
    std::string id = accept_subscribe(p);
    for (int i = 0; i < 10; i++) p.send_json(event(id, i));  // more than the buffer holds
    p.read(5000);
  }});
  meteorcloud::Client client(config(f, 2), meteorcloud::silent_logger());
  auto sub = client.telemetry().subscribe("s");
  std::this_thread::sleep_for(300ms);  // the buffer fills and the SDK stops reading
  auto start = steady_clock::now();
  client.close();
  EXPECT_LT(steady_clock::now() - start, 2s);
  // Buffered events are still returned, then ClosedError.
  int got = 0;
  try {
    while (sub.next(1s)) got++;
  } catch (const meteorcloud::ClosedError&) {
  }
  EXPECT_EQ(got, 2);
}

TEST(Live, BackpressureKeepsEveryEventInOrder) {
  WsFake f({[&](WsPeer& p) {
    std::string id = accept_subscribe(p);
    for (int i = 0; i < 50; i++) p.send_json(event(id, i));
    p.read(5000);
  }});
  meteorcloud::Client client(config(f, 3), meteorcloud::silent_logger());
  auto sub = client.telemetry().subscribe("s");
  for (int i = 0; i < 50; i++) {
    auto ev = sub.next(3s);
    ASSERT_TRUE(ev.has_value()) << i;
    EXPECT_EQ(ev->data["n"], i);
    if (i % 10 == 0) std::this_thread::sleep_for(50ms);
  }
}

TEST(Live, ClosingASubscriptionSendsUnsubscribe) {
  std::atomic<bool> unsubscribed{false};
  WsFake f({[&](WsPeer& p) {
    std::string id = accept_subscribe(p);
    Json u = p.expect("unsubscribe", 3000);
    unsubscribed = !u.is_null() && u["id"] == id;
    p.read(1000);
  }});
  meteorcloud::Client client(config(f), meteorcloud::silent_logger());
  {
    auto sub = client.telemetry().subscribe("s");
  }  // destroyed: closed
  std::this_thread::sleep_for(500ms);
  EXPECT_TRUE(unsubscribed.load());
}

TEST(Live, ASubscriptionMayOutliveItsClient) {
  WsFake f({[&](WsPeer& p) {
    accept_subscribe(p);
    p.read(2000);
  }});
  std::optional<meteorcloud::Subscription> sub;
  {
    meteorcloud::Client client(config(f), meteorcloud::silent_logger());
    sub.emplace(client.telemetry().subscribe("s"));
  }
  EXPECT_TRUE(sub->closed());
  EXPECT_THROW(sub->next(10ms), meteorcloud::ClosedError);
  sub->close();
}

TEST(Live, AtMost64Subscriptions) {
  WsFake f({[&](WsPeer& p) {
    p.send_json({{"type", "ready"}});
    for (;;) {
      Json s = p.expect("subscribe", 3000);
      if (s.is_null()) return;
      p.send_json({{"type", "subscribed"}, {"id", s["id"]}});
    }
  }});
  meteorcloud::Client client(config(f), meteorcloud::silent_logger());
  std::vector<meteorcloud::Subscription> subs;
  for (int i = 0; i < 64; i++) subs.push_back(client.telemetry().subscribe("s" + std::to_string(i)));
  try {
    client.telemetry().subscribe("one-more");
    FAIL();
  } catch (const meteorcloud::ValidationError& e) {
    EXPECT_EQ(e.code(), "too_many_subscriptions");
  }
}

TEST(Live, ARefused403UpgradeFailsAWaitingSubscribeAtOnce) {
  WsFake f({[](WsPeer&) {}}, {403, 403, 403});
  meteorcloud::Client client(config(f), meteorcloud::silent_logger());
  auto start = steady_clock::now();
  EXPECT_THROW(client.telemetry().subscribe("s"), meteorcloud::PermissionDeniedError);
  EXPECT_LT(steady_clock::now() - start, 2s);
}

TEST(Live, ASubscribeAfterARefusedConnectionFailsAtOnceToo) {
  WsFake f({[](WsPeer&) {}}, std::vector<int>(50, 401));
  auto c = config(f);
  c.reconnect_max_delay = 30s;  // the retry would come long after config.timeout
  meteorcloud::Client client(c, meteorcloud::silent_logger());
  EXPECT_THROW(client.telemetry().subscribe("a"), meteorcloud::AuthenticationError);
  std::this_thread::sleep_for(300ms);
  auto start = steady_clock::now();
  EXPECT_THROW(client.telemetry().subscribe("b"), meteorcloud::AuthenticationError);
  EXPECT_LT(steady_clock::now() - start, 2s);
}

TEST(Live, CloseDoesNotWaitForAnUnansweredUpgrade) {
  WsFake f({[](WsPeer&) {}});
  f.http = nullptr;
  // A server that accepts the connection but never answers the upgrade.
  int fd = ::socket(AF_INET, SOCK_STREAM, 0);
  sockaddr_in a{};
  a.sin_family = AF_INET;
  a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  ::bind(fd, reinterpret_cast<sockaddr*>(&a), sizeof a);
  ::listen(fd, 4);
  socklen_t len = sizeof a;
  ::getsockname(fd, reinterpret_cast<sockaddr*>(&a), &len);
  meteorcloud::Config c;
  c.endpoint = "http://127.0.0.1:" + std::to_string(ntohs(a.sin_port));
  c.token = "t";
  c.timeout = 10s;
  meteorcloud::Client client(c, meteorcloud::silent_logger());
  client.start();
  std::this_thread::sleep_for(300ms);  // the thread now waits for the 101
  auto start = steady_clock::now();
  client.close();
  EXPECT_LT(steady_clock::now() - start, 2s);
  ::close(fd);
}

TEST(Live, PendingCommandsAreFetchedWhenHandlersStartAfterTheConnection) {
  std::mutex mu;
  int acks = 0, pending_polls = 0;
  WsFake f({[&](WsPeer& p) {
    accept_subscribe(p);  // no command frame: it was sent before start() and dropped
    p.read(4000);
  }});
  f.http = [&](const std::string& method, const std::string& path) -> std::pair<int, std::string> {
    std::lock_guard<std::mutex> lock(mu);
    if (path == "/v1/commands/pending") {
      pending_polls++;
      return {200, R"({"commands":[{"id":"c1","name":"x","payload":{},"state":"DISPATCHED"}]})"};
    }
    if (method == "POST") {
      acks++;
      return {200, R"({"id":"c1","state":"RECEIVED"})"};
    }
    return {404, "{}"};
  };
  meteorcloud::Client client(config(f), meteorcloud::silent_logger());
  auto sub = client.telemetry().subscribe("s");  // opens the connection before start
  std::atomic<int> calls{0};
  client.commands().handle("x", [&](const meteorcloud::Command&) -> Json {
    calls++;
    return nullptr;
  });
  client.start();
  auto deadline = steady_clock::now() + 3s;
  while (calls.load() == 0 && steady_clock::now() < deadline) std::this_thread::sleep_for(20ms);
  std::this_thread::sleep_for(300ms);
  client.close();
  EXPECT_EQ(calls.load(), 1);
  std::lock_guard<std::mutex> lock(mu);
  EXPECT_EQ(pending_polls, 1) << "one catch-up poll, then the connection carries commands";
}

TEST(Live, CommandsArriveOverTheConnection) {
  std::mutex mu;
  std::vector<Json> acks;
  WsFake f({[&](WsPeer& p) {
    p.send_json({{"type", "ready"}});
    p.send_json({{"type", "command"},
                 {"command", {{"id", "c1"}, {"name", "set_mode"}, {"payload", {{"mode", "eco"}}}, {"state", "DISPATCHED"}}}});
    p.read(3000);
  }});
  f.http = [&](const std::string& method, const std::string& path) -> std::pair<int, std::string> {
    if (method == "POST" && path == "/v1/commands/c1/ack") {
      std::lock_guard<std::mutex> lock(mu);
      acks.push_back(path);
      return {200, R"({"id":"c1","state":"RECEIVED"})"};
    }
    return {404, R"({"error":{"code":"not_found"}})"};
  };
  meteorcloud::Client client(config(f), meteorcloud::silent_logger());
  std::atomic<int> calls{0};
  client.commands().handle("set_mode", [&](const meteorcloud::Command& c) -> Json {
    calls++;
    return c.payload;
  });
  client.start();
  auto deadline = steady_clock::now() + 3s;
  while (steady_clock::now() < deadline) {
    {
      std::lock_guard<std::mutex> lock(mu);
      if (acks.size() >= 3) break;
    }
    std::this_thread::sleep_for(20ms);
  }
  client.close();
  EXPECT_EQ(calls.load(), 1);
  std::lock_guard<std::mutex> lock(mu);
  EXPECT_EQ(acks.size(), 3u);  // received, executing, succeeded
}

}  // namespace
