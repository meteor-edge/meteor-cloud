#include <gtest/gtest.h>
#include <unistd.h>

#include <cstdio>
#include <filesystem>
#include <fstream>
#include <thread>

#include "token.hpp"
#include <meteorcloud/errors.hpp>

namespace fs = std::filesystem;
using meteorcloud::detail::TokenSource;

namespace {

struct TempDir {
  fs::path path;
  TempDir() {
    char tmpl[] = "/tmp/meteorcloud-token-XXXXXX";
    path = ::mkdtemp(tmpl);
  }
  ~TempDir() { fs::remove_all(path); }
};

void write(const fs::path& p, const std::string& content) {
  // Replace the file the way a rotation does: a new file renamed over the old one.
  fs::path tmp = p.string() + ".tmp";
  std::ofstream(tmp) << content;
  fs::rename(tmp, p);
}

TEST(TokenFile, ReadsTheFileAgainWhenItChanges) {
  TempDir d;
  auto p = d.path / "token";
  write(p, "mca_one\n");
  TokenSource t("", p.string());
  EXPECT_EQ(t.get(), "mca_one");
  write(p, "mca_two_longer");
  EXPECT_EQ(t.get(), "mca_two_longer");
}

TEST(TokenFile, KeepsTheLastTokenWhileTheFileIsMissingOrEmpty) {
  TempDir d;
  auto p = d.path / "token";
  write(p, "mca_one");
  TokenSource t("", p.string());
  EXPECT_EQ(t.get(), "mca_one");
  fs::remove(p);
  EXPECT_EQ(t.get(), "mca_one");
  write(p, "  \n");
  EXPECT_EQ(t.get(), "mca_one");
  write(p, "mca_three");
  EXPECT_EQ(t.get(), "mca_three");
}

TEST(TokenFile, FailsWithoutAnyToken) {
  TempDir d;
  TokenSource missing("", (d.path / "none").string());
  EXPECT_THROW(missing.get(), meteorcloud::ConfigurationError);
  write(d.path / "empty", "");
  TokenSource empty("", (d.path / "empty").string());
  EXPECT_THROW(empty.get(), meteorcloud::ConfigurationError);
}

TEST(TokenFile, RefreshReportsAChangedToken) {
  TempDir d;
  auto p = d.path / "token";
  write(p, "mca_one");
  TokenSource t("", p.string());
  t.get();
  EXPECT_FALSE(t.refresh());
  write(p, "mca_two");
  EXPECT_TRUE(t.refresh());
  EXPECT_TRUE(t.fresh(std::chrono::seconds(60)));
  TokenSource fixed("mca_fixed", "");
  EXPECT_EQ(fixed.get(), "mca_fixed");
  EXPECT_FALSE(fixed.refresh());
}

}  // namespace
