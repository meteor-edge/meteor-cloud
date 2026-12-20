#include <iostream>

#include "client_impl.hpp"

namespace meteorcloud {

Logger silent_logger() {
  return [](LogLevel, const std::string&) {};
}

namespace {
Logger stderr_logger() {
  return [](LogLevel level, const std::string& msg) {
    if (level == LogLevel::Warn) std::cerr << "meteorcloud: warning: " << msg << "\n";
    if (level == LogLevel::Error) std::cerr << "meteorcloud: error: " << msg << "\n";
  };
}

Config validated(Config c) {
  c.validate();
  return c;
}
}  // namespace

namespace detail {
ClientImpl::ClientImpl(Config c, Logger l)
    : config(validated(std::move(c))),
      log(l ? std::move(l) : stderr_logger()),
      tokens(config.token, config.token_file),
      http(config, tokens, log),
      telemetry(this, "telemetry"),
      events(this, "event"),
      inference(this, "inference") {}
}  // namespace detail

Client::Client(Config config, Logger logger) : impl_(std::make_unique<detail::ClientImpl>(std::move(config), std::move(logger))) {}
Client Client::from_env(Logger logger) { return Client(Config::from_env(), std::move(logger)); }
Client::~Client() {
  if (impl_) close();
}
Client::Client(Client&&) noexcept = default;
Client& Client::operator=(Client&&) noexcept = default;

const Config& Client::config() const { return impl_->config; }
Streams& Client::telemetry() { return impl_->telemetry; }
Streams& Client::events() { return impl_->events; }
Streams& Client::inference() { return impl_->inference; }

Identity Client::whoami() {
  impl_->check_open();
  return Identity::from_json(impl_->http.request("GET", "/v1/whoami"));
}

void Client::close() {
  impl_->closed.store(true);
  impl_->http.close();
}

}  // namespace meteorcloud
