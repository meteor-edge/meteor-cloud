// Runs the SDK against the real data plane (in-memory storage).
#include <gtest/gtest.h>

#include <memory>
#include <thread>

#include "../examples/heating-sim/sim.hpp"
#include "plane.hpp"
#include <meteorcloud/meteorcloud.hpp>

using meteorcloud::Json;
using namespace std::chrono;

namespace {

class Integration : public ::testing::Test {
 protected:
  static void SetUpTestSuite() {
    if (Plane::skip()) return;
    plane = new Plane();
    plane->add_app("heating", {{"publish", {"heating.*"}}, {"read", {"heating.*"}}, {"subscribe", {"heating.*"}}});
    plane->add_app("viewer", {{"read", {"heating.*"}}});
    plane->add_app("meter", {{"receive_commands", true}});
    plane->add_app("dashboard", {{"send_commands", {"meter"}}});
  }
  static void TearDownTestSuite() {
    delete plane;
    plane = nullptr;
  }
  void SetUp() override {
    if (Plane::skip()) GTEST_SKIP() << "METEORCLOUD_SKIP_INTEGRATION is set";
  }

  static std::unique_ptr<meteorcloud::Client> client(const std::string& token) {
    meteorcloud::Config c;
    c.endpoint = plane->endpoint();
    c.token = token;
    c.retry_time = seconds(3);
    c.poll_interval = milliseconds(200);
    return std::make_unique<meteorcloud::Client>(c, meteorcloud::silent_logger());
  }

  static Plane* plane;
};
Plane* Integration::plane = nullptr;

TEST_F(Integration, PublishesQueriesAndAggregates) {
  auto c = client(plane->token("heating", "dev-1"));
  auto base = time_point_cast<seconds>(system_clock::now()) - minutes(30);
  std::vector<meteorcloud::Message> msgs;
  for (int i = 0; i < 12; i++) {
    meteorcloud::Message m;
    m.data = {{"room_temperature_c", 20 + i * 0.5}, {"heating", i % 2 == 0}};
    m.time = base + minutes(i);
    m.seq = i;
    m.id = heating::message_id("dev-1", heating::kMetricsStream, *m.time);
    msgs.push_back(m);
  }
  auto results = c->telemetry().publish_many(heating::kMetricsStream, msgs);
  ASSERT_EQ(results.size(), 12u);
  for (const auto& r : results) EXPECT_TRUE(r.ok()) << r.status << " " << r.error_code;
  // The same ids again are stored once.
  auto again = c->telemetry().publish_many(heating::kMetricsStream, msgs);
  for (const auto& r : again) EXPECT_TRUE(r.ok());

  meteorcloud::QueryOptions q;
  q.limit = 5;
  auto page = c->telemetry().query(heating::kMetricsStream, q);
  ASSERT_EQ(page.events.size(), 5u);
  EXPECT_FALSE(page.next_cursor.empty());
  EXPECT_EQ(page.events[0].device_id, "dev-1");
  EXPECT_EQ(page.events[0].application, "heating");
  EXPECT_EQ(page.events[0].seq, 0);

  std::size_t n = 0;
  q.where = {{"heating", true}};
  c->telemetry().query_all(heating::kMetricsStream, [&](const meteorcloud::Event& e) {
    EXPECT_EQ(e.data["heating"], true);
    n++;
    return true;
  }, q);
  EXPECT_EQ(n, 6u);

  meteorcloud::AggregateOptions a;
  a.field = "room_temperature_c";
  a.function = "max";
  a.bucket = "1h";
  a.start = base - minutes(1);
  auto buckets = c->telemetry().aggregate(heating::kMetricsStream, a);
  ASSERT_FALSE(buckets.empty());
  double max = 0;
  std::int64_t count = 0;
  for (const auto& b : buckets) {
    if (b.value) max = std::max(max, *b.value);
    count += b.count;
  }
  EXPECT_DOUBLE_EQ(max, 25.5);
  EXPECT_EQ(count, 12);
}

TEST_F(Integration, EventsKeepTheirType) {
  auto c = client(plane->token("heating", "dev-2"));
  meteorcloud::PublishOptions o;
  o.type = "compressor_start";
  c->events().publish(heating::kEventsStream, {{"type", "compressor_start"}}, o);
  meteorcloud::QueryOptions q;
  q.device_id = "dev-2";
  auto page = c->events().query(heating::kEventsStream, q);
  ASSERT_EQ(page.events.size(), 1u);
  EXPECT_EQ(page.events[0].kind, "event");
  EXPECT_EQ(page.events[0].type, "compressor_start");
}

TEST_F(Integration, WhoamiShowsTheIdentity) {
  auto me = client(plane->token("heating", "dev-3"))->whoami();
  EXPECT_EQ(me.organization_id, kOrg);
  EXPECT_EQ(me.application, "heating");
  EXPECT_EQ(me.device_id, "dev-3");
  EXPECT_EQ(me.environment, "test");
  EXPECT_EQ(me.permissions.publish, std::vector<std::string>{"heating.*"});
}

TEST_F(Integration, RefusesWhatTheApplicationMayNotDo) {
  auto viewer = client(plane->token("viewer"));
  try {
    viewer->telemetry().publish(heating::kMetricsStream, {{"a", 1}});
    FAIL() << "publish without permission succeeded";
  } catch (const meteorcloud::Error& e) {
    // Refused per message (PublishError) or for the whole request (PermissionDeniedError).
    EXPECT_TRUE(e.kind() == meteorcloud::ErrorKind::Publish || e.kind() == meteorcloud::ErrorKind::Permission) << e.what();
  }
  auto heater = client(plane->token("heating"));
  EXPECT_THROW(heater->telemetry().query("energy.meter"), meteorcloud::PermissionDeniedError);
  meteorcloud::QueryOptions q;
  q.limit = 100000;
  EXPECT_THROW(heater->telemetry().query(heating::kMetricsStream, q), meteorcloud::ValidationError);
}

TEST_F(Integration, LiveSubscriptionsGetEventsAsTheyAreStored) {
  auto c = client(plane->token("heating", "dev-live"));
  meteorcloud::SubscribeOptions o;
  o.device_id = "dev-live";
  auto sub = c->telemetry().subscribe("heating.*", o);
  for (int i = 1; i <= 3; i++) c->telemetry().publish("heating.live", {{"n", i}});
  for (int i = 1; i <= 3; i++) {
    auto ev = sub.next(seconds(5));
    ASSERT_TRUE(ev.has_value()) << i;
    EXPECT_EQ(ev->data["n"], i);
    EXPECT_EQ(ev->stream, "heating.live");
    EXPECT_EQ(ev->device_id, "dev-live");
  }
  EXPECT_THROW(c->telemetry().subscribe("energy.meter"), meteorcloud::PermissionDeniedError);
  auto viewer = client(plane->token("viewer"));
  EXPECT_THROW(viewer->telemetry().subscribe("heating.*"), meteorcloud::PermissionDeniedError);
}

TEST_F(Integration, CommandsGoFromSenderToHandlerAndBack) {
  auto meter = client(plane->token("meter", "dev-cmd"));
  meter->commands().handle("set_setpoint", [](const meteorcloud::Command& c) -> Json {
    return {{"setpoint_c", c.payload["setpoint_c"]}};
  });
  meter->commands().handle("explode", [](const meteorcloud::Command&) -> Json { throw std::runtime_error("valve stuck"); });
  meter->start();
  for (int i = 0; i < 100 && !meter->connected(); i++) std::this_thread::sleep_for(milliseconds(50));
  EXPECT_TRUE(meter->connected());  // commands come over the live connection
  auto dash = client(plane->token("dashboard"));
  meteorcloud::CallOptions o;
  o.device_id = "dev-cmd";
  o.timeout = seconds(10);
  EXPECT_EQ(dash->commands().call("meter", "set_setpoint", {{"setpoint_c", 21}}, o), Json({{"setpoint_c", 21}}));
  try {
    dash->commands().call("meter", "explode", Json::object(), o);
    FAIL() << "the command succeeded";
  } catch (const meteorcloud::CommandError& e) {
    EXPECT_EQ(e.code(), "failed");
    EXPECT_NE(std::string(e.what()).find("valve stuck"), std::string::npos);
  }
  meteorcloud::SendOptions s;
  s.idempotency_key = "k-1";
  auto sent = dash->commands().send("meter", "set_setpoint", {{"setpoint_c", 19}}, s);
  auto again = dash->commands().send("meter", "set_setpoint", {{"setpoint_c", 19}}, s);
  EXPECT_EQ(again.id, sent.id);
  EXPECT_EQ(dash->commands().wait(sent.id, seconds(10)).state, "SUCCEEDED");
  EXPECT_THROW(meter->commands().send("dashboard", "x"), meteorcloud::PermissionDeniedError);
  EXPECT_THROW(dash->commands().get("00000000-0000-0000-0000-000000000000"), meteorcloud::NotFoundError);
  meter->close();
}

TEST_F(Integration, ARevokedTokenFailsWithAuthenticationError) {
  auto token = plane->token("heating");
  auto c = client(token);
  c->whoami();
  plane->revoke(token);
  EXPECT_THROW(c->whoami(), meteorcloud::AuthenticationError);
}

}  // namespace
