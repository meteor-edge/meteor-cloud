#include <gtest/gtest.h>

#include <atomic>
#include <filesystem>
#include <fstream>
#include <regex>
#include <thread>

#include <sys/wait.h>
#include <unistd.h>

#include "client_impl.hpp"
#include "util.hpp"
#include "fake_server.hpp"
#include <meteorcloud/meteorcloud.hpp>

using meteorcloud::Json;
using namespace std::chrono;
using namespace std::chrono_literals;

namespace {

/** A client for the fake server whose waits between retries are recorded and only move a fake clock. */
struct Fixture {
  explicit Fixture(FakeServer::Handler h, milliseconds retry = 30s, std::string token_file = "")
      : server(std::move(h)), client(config(retry, std::move(token_file)), meteorcloud::silent_logger()) {
    auto& http = client.impl().http;
    http.sleep_hook = [this](milliseconds d) {
      std::lock_guard<std::mutex> lock(mu);
      delays.push_back(d);
      offset += d;
    };
    http.now = [this] {
      std::lock_guard<std::mutex> lock(mu);
      return steady_clock::now() + offset;
    };
  }

  meteorcloud::Config config(milliseconds retry, std::string token_file) {
    meteorcloud::Config c;
    c.endpoint = server.endpoint();
    if (token_file.empty()) {
      c.token = "mca_test";
    } else {
      c.token_file = std::move(token_file);
    }
    c.retry_time = retry;
    c.timeout = 2s;
    return c;
  }

  FakeServer server;
  meteorcloud::Client client;
  std::mutex mu;
  std::vector<milliseconds> delays;
  milliseconds offset{0};
};

/** Answers with each response in turn, then keeps answering with the last. */
FakeServer::Handler sequence(std::vector<std::function<FakeResponse(const FakeRequest&)>> steps) {
  auto n = std::make_shared<std::atomic<std::size_t>>(0);
  return [steps, n](const FakeRequest& r) {
    std::size_t i = n->fetch_add(1);
    return steps[std::min(i, steps.size() - 1)](r);
  };
}

FakeServer::Handler always(int status, const std::string& code) {
  return [status, code](const FakeRequest&) { return FakeResponse::error(status, code); };
}

auto stored = [](const FakeRequest& r) { return store_all(r); };

TEST(Publish, SendsTheTokenAUuidv7IdAndTheKind) {
  Fixture f(stored);
  auto res = f.client.telemetry().publish("heating.metrics", {{"t", 21.5}});
  EXPECT_EQ(res.status, "stored");
  EXPECT_TRUE(res.ok());
  auto reqs = f.server.requests();
  ASSERT_EQ(reqs.size(), 1u);
  EXPECT_EQ(reqs[0].method, "POST");
  EXPECT_EQ(reqs[0].path, "/v1/messages");
  EXPECT_EQ(reqs[0].headers["authorization"], "Bearer mca_test");
  EXPECT_TRUE(std::regex_match(reqs[0].headers["user-agent"], std::regex("meteorcloud-cpp/\\d+\\.\\d+\\.\\d+")));
  auto m = reqs[0].json()["messages"][0];
  EXPECT_EQ(m["kind"], "telemetry");
  EXPECT_EQ(m["stream"], "heating.metrics");
  EXPECT_EQ(m["data"], Json({{"t", 21.5}}));
  EXPECT_TRUE(std::regex_match(m["id"].get<std::string>(),
                               std::regex("[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")));
  EXPECT_EQ(res.id, m["id"]);
  EXPECT_FALSE(m.contains("time"));
}

TEST(Publish, SendsItsOwnFields) {
  Fixture f(stored);
  meteorcloud::PublishOptions m;
  m.id = "my-id";
  m.time = meteorcloud::parse_time("2026-12-19T10:00:00Z");
  m.seq = 7;
  m.type = "compressor_start";
  f.client.events().publish("heating.events", {{"type", "compressor_start"}}, m);
  auto w = f.server.requests()[0].json()["messages"][0];
  EXPECT_EQ(w["id"], "my-id");
  EXPECT_EQ(w["kind"], "event");
  EXPECT_EQ(w["time"], "2026-12-19T10:00:00.000Z");
  EXPECT_EQ(w["seq"], 7);
  EXPECT_EQ(w["type"], "compressor_start");
}

TEST(Publish, AcceptedCountsAsSuccess) {
  Fixture f([](const FakeRequest& r) { return store_all(r, "accepted"); });
  EXPECT_EQ(f.client.inference().publish("vision.detections", {{"n", 1}}).status, "accepted");
}

TEST(Publish, KeepsTheSameIdAcrossRetriesAndHonoursRetryAfter) {
  Fixture f(sequence({[](const FakeRequest&) {
                        auto r = FakeResponse::error(503, "overloaded");
                        r.headers["Retry-After"] = "2";
                        return r;
                      },
                      stored}));
  f.client.telemetry().publish("s", {{"a", 1}});
  auto reqs = f.server.requests();
  ASSERT_EQ(reqs.size(), 2u);
  EXPECT_EQ(reqs[0].json()["messages"][0]["id"], reqs[1].json()["messages"][0]["id"]);
  ASSERT_EQ(f.delays.size(), 1u);
  EXPECT_GE(f.delays[0], 2000ms);
}

TEST(Publish, CapsRetryAfterAndStopsAtTheRetryTime) {
  Fixture f(
      [](const FakeRequest&) {
        auto r = FakeResponse::error(429, "rate_limited");
        r.headers["Retry-After"] = "3600";
        return r;
      },
      40s);
  EXPECT_THROW(f.client.telemetry().publish("s", {{"a", 1}}), meteorcloud::RateLimitedError);
  ASSERT_FALSE(f.delays.empty());
  for (auto d : f.delays) EXPECT_LE(d, 30000ms);
  EXPECT_EQ(f.delays[0], 30000ms);
}

TEST(Publish, IgnoresARetryAfterTooLongToRead) {
  Fixture f(sequence({[](const FakeRequest&) {
                        auto r = FakeResponse::error(503, "overloaded");
                        r.headers["Retry-After"] = "99999999999999999999";
                        return r;
                      },
                      stored}));
  EXPECT_EQ(f.client.telemetry().publish("s", {{"a", 1}}).status, "stored");
  ASSERT_EQ(f.delays.size(), 1u);
  EXPECT_LT(f.delays[0], 30000ms);
}

TEST(Publish, ForkedProcessesMakeDifferentIds) {
  meteorcloud::detail::message_id();  // the parent has made ids before the fork
  int fds[2];
  ASSERT_EQ(::pipe(fds), 0);
  pid_t pid = ::fork();
  if (pid == 0) {
    std::string id = meteorcloud::detail::message_id();
    ssize_t n = ::write(fds[1], id.data(), id.size());
    ::_exit(n == static_cast<ssize_t>(id.size()) ? 0 : 1);
  }
  std::string mine = meteorcloud::detail::message_id();
  char buf[64] = {};
  ssize_t n = ::read(fds[0], buf, sizeof buf - 1);
  ::waitpid(pid, nullptr, 0);
  ::close(fds[0]);
  ::close(fds[1]);
  ASSERT_EQ(n, 36);
  // Same millisecond is likely, so the random part must differ.
  EXPECT_NE(std::string(buf).substr(14), mine.substr(14));
}

TEST(Publish, DoesNotRetryWithRetryTimeZero) {
  Fixture f(always(503, "overloaded"), 0ms);
  EXPECT_THROW(f.client.telemetry().publish("s", {{"a", 1}}), meteorcloud::UnavailableError);
  EXPECT_EQ(f.server.requests().size(), 1u);
}

TEST(Publish, RetriesNetworkErrors) {
  Fixture f(sequence({[](const FakeRequest&) {
                        FakeResponse r;
                        r.drop = true;
                        return r;
                      },
                      stored}));
  EXPECT_EQ(f.client.telemetry().publish("s", {{"a", 1}}).status, "stored");
  EXPECT_EQ(f.server.requests().size(), 2u);
}

TEST(Publish, GivesUpOnAnAttemptLongerThanTheTimeout) {
  Fixture f(
      [](const FakeRequest& r) {
        auto res = store_all(r);
        res.delay_ms = 3000;
        return res;
      },
      0ms);
  auto start = steady_clock::now();
  try {
    f.client.telemetry().publish("s", {{"a", 1}});
    FAIL();
  } catch (const meteorcloud::UnavailableError& e) {
    EXPECT_EQ(e.code(), "unreachable");
  }
  EXPECT_LT(steady_clock::now() - start, 2900ms);
}

TEST(Publish, ThrowsPublishErrorForARejectedMessage) {
  Fixture f([](const FakeRequest& r) {
    auto id = r.json()["messages"][0]["id"];
    return FakeResponse::json(
        200, {{"results", {{{"id", id}, {"status", "rejected"}, {"error", {{"code", "too_old"}, {"message", "old"}}}}}}});
  });
  try {
    f.client.telemetry().publish("s", {{"a", 1}});
    FAIL();
  } catch (const meteorcloud::PublishError& e) {
    EXPECT_EQ(e.code(), "too_old");
    EXPECT_STREQ(e.what(), "old");
  }
}

TEST(Publish, RefusesDataThatIsNotAJsonObject) {
  Fixture f(stored);
  EXPECT_THROW(f.client.telemetry().publish("s", Json::array({1, 2})), meteorcloud::ValidationError);
  EXPECT_THROW(f.client.telemetry().publish("s", Json(3)), meteorcloud::ValidationError);
  EXPECT_THROW(f.client.telemetry().publish("s", {{"x", std::nan("")}}), meteorcloud::ValidationError);
  EXPECT_THROW(f.client.telemetry().publish("s", {{"x", {{"y", HUGE_VAL}}}}), meteorcloud::ValidationError);
  EXPECT_TRUE(f.server.requests().empty());
}

TEST(Publish, PublishManySplitsInto500AndKeepsOrder) {
  Fixture f(stored);
  std::vector<meteorcloud::Message> msgs(1201);
  for (std::size_t i = 0; i < msgs.size(); i++) msgs[i].data = {{"i", i}};
  auto results = f.client.telemetry().publish_many("s", msgs);
  ASSERT_EQ(results.size(), 1201u);
  auto reqs = f.server.requests();
  ASSERT_EQ(reqs.size(), 3u);
  EXPECT_EQ(reqs[0].json()["messages"].size(), 500u);
  EXPECT_EQ(reqs[1].json()["messages"].size(), 500u);
  EXPECT_EQ(reqs[2].json()["messages"].size(), 201u);
  EXPECT_EQ(reqs[2].json()["messages"][200]["data"]["i"], 1200);
  EXPECT_EQ(results[1200].id, reqs[2].json()["messages"][200]["id"]);
}

TEST(Publish, PublishManyNamesTheBadMessage) {
  Fixture f(stored);
  std::vector<meteorcloud::Message> msgs(3);
  msgs[2].data = Json::array();
  try {
    f.client.telemetry().publish_many("s", msgs);
    FAIL();
  } catch (const meteorcloud::ValidationError& e) {
    EXPECT_NE(std::string(e.what()).find("message 2"), std::string::npos);
  }
}

TEST(Publish, AResultListOfTheWrongLengthIsAnError) {
  Fixture f([](const FakeRequest&) { return FakeResponse::json(200, {{"results", Json::array()}}); });
  try {
    f.client.telemetry().publish("s", {{"a", 1}});
    FAIL();
  } catch (const meteorcloud::UnavailableError& e) {
    EXPECT_EQ(e.code(), "bad_response");
  }
}

TEST(Errors, MapStatusesToClasses) {
  struct Case {
    int status;
    meteorcloud::ErrorKind kind;
  };
  for (auto c : {Case{400, meteorcloud::ErrorKind::Validation}, Case{401, meteorcloud::ErrorKind::Authentication},
                 Case{403, meteorcloud::ErrorKind::Permission}, Case{404, meteorcloud::ErrorKind::NotFound},
                 Case{413, meteorcloud::ErrorKind::Validation}, Case{500, meteorcloud::ErrorKind::Unavailable}}) {
    Fixture f(always(c.status, "the_code"), 0ms);
    try {
      f.client.whoami();
      FAIL() << c.status;
    } catch (const meteorcloud::Error& e) {
      EXPECT_EQ(e.kind(), c.kind) << c.status;
      EXPECT_EQ(e.code(), "the_code");
      EXPECT_EQ(e.status(), c.status);
    }
  }
  Fixture f(always(403, "forbidden_stream"), 0ms);
  EXPECT_THROW(f.client.telemetry().publish("s", {{"a", 1}}), meteorcloud::PermissionDeniedError);
}

TEST(Errors, AnAnswerThatIsNotJsonIsNotRetried) {
  Fixture f([](const FakeRequest&) { return FakeResponse{200, "<html>", {}, false, 0}; });
  try {
    f.client.whoami();
    FAIL();
  } catch (const meteorcloud::UnavailableError& e) {
    EXPECT_EQ(e.code(), "bad_response");
  }
  EXPECT_EQ(f.server.requests().size(), 1u);
}

struct TokenDir {
  std::filesystem::path dir;
  TokenDir() {
    char tmpl[] = "/tmp/meteorcloud-client-XXXXXX";
    dir = ::mkdtemp(tmpl);
  }
  ~TokenDir() { std::filesystem::remove_all(dir); }
  std::string file() const { return (dir / "token").string(); }
  void write(const std::string& t) const {
    std::ofstream(file() + ".tmp") << t;
    std::filesystem::rename(file() + ".tmp", file());
  }
};

TEST(Errors, A401WithAChangedTokenFileIsRetriedWithTheNewToken) {
  TokenDir d;
  d.write("mca_old");
  Fixture f(
      [&d](const FakeRequest& r) {
        if (r.headers.at("authorization") == "Bearer mca_old") {
          d.write("mca_new");
          return FakeResponse::error(401, "invalid_token");
        }
        return FakeResponse::json(200, {{"application", "app"}});
      },
      30s, d.file());
  EXPECT_EQ(f.client.whoami().application, "app");
  auto reqs = f.server.requests();
  ASSERT_EQ(reqs.size(), 2u);
  EXPECT_EQ(reqs[1].headers["authorization"], "Bearer mca_new");
}

TEST(Errors, A401ForATokenThatIsNotNewFailsWithinTheGrace) {
  Fixture f(always(401, "invalid_token"));
  EXPECT_THROW(f.client.whoami(), meteorcloud::AuthenticationError);
  // A token loaded just now may not have reached the data plane yet: retried for at most 15 s.
  milliseconds total{0};
  for (std::size_t i = 0; i + 1 < f.delays.size(); i++) total += f.delays[i];
  EXPECT_LT(total, 15000ms);
}

TEST(Errors, CloseEndsAWaitBetweenRetries) {
  meteorcloud::Config c;
  FakeServer server(always(503, "overloaded"));
  c.endpoint = server.endpoint();
  c.token = "t";
  c.retry_time = 60s;
  meteorcloud::Client client(c, meteorcloud::silent_logger());
  std::thread closer([&] {
    std::this_thread::sleep_for(300ms);
    client.close();
  });
  auto start = steady_clock::now();
  EXPECT_THROW(client.whoami(), meteorcloud::ClosedError);
  EXPECT_LT(steady_clock::now() - start, 5s);
  closer.join();
}

TEST(Errors, CallsAfterCloseThrowClosedError) {
  Fixture f(stored);
  f.client.close();
  EXPECT_THROW(f.client.telemetry().publish("s", {{"a", 1}}), meteorcloud::ClosedError);
  EXPECT_THROW(f.client.whoami(), meteorcloud::ClosedError);
  EXPECT_TRUE(f.server.requests().empty());
}

Json event(int i) {
  return {{"id", "e" + std::to_string(i)},
          {"schema_version", 1},
          {"kind", "telemetry"},
          {"stream", "heating.metrics"},
          {"organization_id", "org"},
          {"application_id", "app-id"},
          {"application", "app"},
          {"device_id", "dev-1"},
          {"environment", nullptr},
          {"time", "2026-12-19T10:00:00.000Z"},
          {"received_at", "2026-12-19T10:00:01.000Z"},
          {"seq", i},
          {"data", {{"i", i}}}};
}

TEST(Query, SendsFiltersAndMapsEvents) {
  Fixture f([](const FakeRequest&) { return FakeResponse::json(200, {{"events", {event(1)}}, {"next_cursor", "c2"}}); });
  meteorcloud::QueryOptions o;
  o.start = meteorcloud::parse_time("2026-12-19T09:00:00Z");
  o.device_id = "dev-1";
  o.application = "app";
  o.where = {{"heating", true}};
  o.limit = 10;
  o.order = "desc";
  auto page = f.client.telemetry().query("heating metrics/x", o);
  auto r = f.server.requests()[0];
  EXPECT_EQ(r.path, "/v1/streams/heating%20metrics%2Fx/data");
  EXPECT_EQ(r.param("kind"), "telemetry");
  EXPECT_EQ(r.param("start"), "2026-12-19T09:00:00.000Z");
  EXPECT_EQ(r.param("end"), "");
  EXPECT_EQ(r.param("device_id"), "dev-1");
  EXPECT_EQ(r.param("application"), "app");
  EXPECT_EQ(r.param("filter"), R"({"heating":true})");
  EXPECT_EQ(r.param("limit"), "10");
  EXPECT_EQ(r.param("order"), "desc");
  ASSERT_EQ(page.events.size(), 1u);
  const auto& e = page.events[0];
  EXPECT_EQ(e.id, "e1");
  EXPECT_EQ(e.device_id, "dev-1");
  EXPECT_EQ(e.environment, "");
  EXPECT_EQ(e.seq, 1);
  EXPECT_EQ(e.data["i"], 1);
  EXPECT_EQ(meteorcloud::format_time(e.time), "2026-12-19T10:00:00.000Z");
  ASSERT_TRUE(e.received_at.has_value());
  EXPECT_EQ(page.next_cursor, "c2");
}

TEST(Query, QueryAllFollowsCursorsAndStopsAtMaxEvents) {
  Fixture f([](const FakeRequest& r) {
    int page = r.param("cursor").empty() ? 0 : std::stoi(r.param("cursor"));
    Json events = {event(page * 2), event(page * 2 + 1)};
    return FakeResponse::json(200, {{"events", events}, {"next_cursor", page < 2 ? Json(std::to_string(page + 1)) : Json(nullptr)}});
  });
  std::vector<std::string> ids;
  f.client.telemetry().query_all("s", [&](const meteorcloud::Event& e) {
    ids.push_back(e.id);
    return true;
  });
  EXPECT_EQ(ids, (std::vector<std::string>{"e0", "e1", "e2", "e3", "e4", "e5"}));
  ids.clear();
  f.client.telemetry().query_all(
      "s",
      [&](const meteorcloud::Event& e) {
        ids.push_back(e.id);
        return true;
      },
      {}, 3);
  EXPECT_EQ(ids.size(), 3u);
  ids.clear();
  f.client.telemetry().query_all("s", [&](const meteorcloud::Event& e) {
    ids.push_back(e.id);
    return ids.size() < 2;
  });
  EXPECT_EQ(ids.size(), 2u);
}

TEST(Query, AggregateSendsFunctionBucketAndField) {
  Fixture f([](const FakeRequest&) {
    return FakeResponse::json(200, {{"buckets",
                                     {{{"start", "2026-12-19T10:00:00Z"}, {"value", 21.5}, {"count", 6}},
                                      {{"start", "2026-12-19T10:05:00Z"}, {"value", nullptr}, {"count", 0}}}}});
  });
  meteorcloud::AggregateOptions o;
  o.field = "room_temperature_c";
  o.function = "max";
  o.bucket = "5m";
  auto buckets = f.client.events().aggregate("s", o);
  auto r = f.server.requests()[0];
  EXPECT_EQ(r.param("kind"), "event");
  EXPECT_EQ(r.param("aggregate"), "max");
  EXPECT_EQ(r.param("bucket"), "5m");
  EXPECT_EQ(r.param("field"), "room_temperature_c");
  ASSERT_EQ(buckets.size(), 2u);
  EXPECT_EQ(buckets[0].value, 21.5);
  EXPECT_EQ(buckets[0].count, 6);
  EXPECT_FALSE(buckets[1].value.has_value());
}

TEST(Query, WhoamiMapsTheIdentity) {
  Fixture f([](const FakeRequest&) {
    return FakeResponse::json(200, {{"organization_id", "org"},
                                    {"application_id", "aid"},
                                    {"application", "app"},
                                    {"environment", "prod"},
                                    {"device_id", nullptr},
                                    {"credential_id", "cid"},
                                    {"expires_at", "2026-12-20T00:00:00Z"},
                                    {"permissions",
                                     {{"publish", {"heating.*"}},
                                      {"subscribe", Json::array()},
                                      {"read", {"**"}},
                                      {"receive_commands", true},
                                      {"send_commands", Json::array()}}}});
  });
  auto me = f.client.whoami();
  EXPECT_EQ(f.server.requests()[0].path, "/v1/whoami");
  EXPECT_EQ(me.application, "app");
  EXPECT_EQ(me.environment, "prod");
  EXPECT_EQ(me.device_id, "");
  EXPECT_TRUE(me.expires_at.has_value());
  EXPECT_EQ(me.permissions.publish, std::vector<std::string>{"heating.*"});
  EXPECT_TRUE(me.permissions.receive_commands);
}

TEST(Client, RefusesAnUnreadableCaFile) {
  meteorcloud::Config c;
  c.endpoint = "https://d.example.com";
  c.token = "t";
  c.ca_file = "/nonexistent/ca.pem";
  EXPECT_THROW(meteorcloud::Client(c, meteorcloud::silent_logger()), meteorcloud::ConfigurationError);
}

}  // namespace
