#include <gtest/gtest.h>

#include <meteorcloud/meteorcloud.hpp>

using meteorcloud::Config;
using meteorcloud::ConfigurationError;
using namespace std::chrono_literals;

namespace {

TEST(Config, ReadsTheEnvironmentWithDefaults) {
  auto c = Config::from_map({{"METEORCLOUD_ENDPOINT", " https://data.example.com/ "}});
  EXPECT_EQ(c.endpoint, "https://data.example.com");
  EXPECT_EQ(c.token_file, meteorcloud::kDefaultTokenFile);
  EXPECT_EQ(c.token, "");
  EXPECT_EQ(c.timeout, 10s);
  EXPECT_EQ(c.retry_time, 30s);
  EXPECT_FALSE(c.allow_insecure);
}

TEST(Config, AnExplicitTokenMeansNoTokenFile) {
  auto c = Config::from_map({{"METEORCLOUD_ENDPOINT", "https://d.example.com"},
                             {"METEORCLOUD_TOKEN", "mca_x"},
                             {"METEORCLOUD_TOKEN_FILE", "/tmp/t"}});
  EXPECT_EQ(c.token, "mca_x");
  EXPECT_EQ(c.token_file, "");
}

TEST(Config, ParsesSecondsAndRetryTimeZero) {
  auto c = Config::from_map({{"METEORCLOUD_ENDPOINT", "https://d.example.com"},
                             {"METEORCLOUD_TIMEOUT", "2.5"},
                             {"METEORCLOUD_RETRY_TIME", "0"}});
  EXPECT_EQ(c.timeout, 2500ms);
  EXPECT_EQ(c.retry_time, 0ms);
}

TEST(Config, RefusesBadNumbers) {
  for (const char* bad : {"abc", "-1", "1s", "nan", "inf"}) {
    EXPECT_THROW(Config::from_map({{"METEORCLOUD_ENDPOINT", "https://d.example.com"}, {"METEORCLOUD_TIMEOUT", bad}}),
                 ConfigurationError)
        << bad;
  }
}

TEST(Config, RefusesAMissingOrMalformedEndpoint) {
  try {
    Config::from_map({});
    FAIL();
  } catch (const ConfigurationError& e) {
    EXPECT_EQ(e.code(), "no_endpoint");
  }
  EXPECT_THROW(Config::from_map({{"METEORCLOUD_ENDPOINT", "ftp://x"}}), ConfigurationError);
  EXPECT_THROW(Config::from_map({{"METEORCLOUD_ENDPOINT", "https://"}}), ConfigurationError);
}

TEST(Config, RefusesHttpToAPublicAddressUnlessAllowed) {
  try {
    Config::from_map({{"METEORCLOUD_ENDPOINT", "http://data.example.com"}});
    FAIL();
  } catch (const ConfigurationError& e) {
    EXPECT_EQ(e.code(), "insecure_endpoint");
  }
  auto c = Config::from_map({{"METEORCLOUD_ENDPOINT", "http://data.example.com"}, {"METEORCLOUD_ALLOW_INSECURE", "TRUE"}});
  EXPECT_TRUE(c.allow_insecure);
  EXPECT_NO_THROW(Config::from_map({{"METEORCLOUD_ENDPOINT", "http://127.0.0.1:8082"}}));
  EXPECT_NO_THROW(Config::from_map({{"METEORCLOUD_ENDPOINT", "http://[::1]:8082"}}));
}

TEST(Config, KnowsWhichHostsAreLocal) {
  for (const char* h : {"localhost", "api.localhost", "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.5", "169.254.1.1",
                        "::1", "fd00::1", "fe80::1", "fe80::1%eth0", "::ffff:10.0.0.1", "dataplane", "2130706433"}) {
    EXPECT_TRUE(meteorcloud::is_local_host(h)) << h;
  }
  for (const char* h : {"8.8.8.8", "172.32.0.1", "data.example.com", "2001:db8::1", "2001:db8::1%eth0", "::ffff:8.8.8.8", "134744072",
                        "0x08080808", ""}) {
    EXPECT_FALSE(meteorcloud::is_local_host(h)) << h;
  }
}

TEST(Config, ValidateFixesZeroValues) {
  Config c;
  c.endpoint = "https://d.example.com//";
  c.token = " t ";
  c.timeout = 0ms;
  c.subscription_buffer = 0;
  c.validate();
  EXPECT_EQ(c.endpoint, "https://d.example.com");
  EXPECT_EQ(c.token, "t");
  EXPECT_EQ(c.timeout, 10s);
  EXPECT_EQ(c.subscription_buffer, 1000u);
}

TEST(Config, NeedsATokenOrTokenFile) {
  Config c;
  c.endpoint = "https://d.example.com";
  try {
    c.validate();
    FAIL();
  } catch (const ConfigurationError& e) {
    EXPECT_EQ(e.code(), "no_credentials");
  }
}

TEST(Models, FormatsAndParsesTimes) {
  auto t = meteorcloud::parse_time("2026-12-19T10:00:00.123456Z");
  EXPECT_EQ(meteorcloud::format_time(t), "2026-12-19T10:00:00.123Z");
  EXPECT_EQ(meteorcloud::parse_time("2026-12-19T12:00:00+02:00"), meteorcloud::parse_time("2026-12-19T10:00:00Z"));
  EXPECT_EQ(meteorcloud::format_time(meteorcloud::parse_time("1969-12-31T23:59:59.5Z")), "1969-12-31T23:59:59.500Z");
  EXPECT_EQ(meteorcloud::format_time(meteorcloud::parse_time("2024-02-29T00:00:00Z")), "2024-02-29T00:00:00.000Z");
  for (const char* bad : {"", "2026-12-19", "2026-12-19T10:00:00", "2026-13-01T00:00:00Z", "2026-12-19T10:00:00Zx",
                          "2026-12-19T10:00:00.Z"}) {
    EXPECT_THROW(meteorcloud::parse_time(bad), meteorcloud::ValidationError) << bad;
  }
}

}  // namespace
