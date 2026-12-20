// Commands: send them to other applications and handle the ones sent to this one.
#pragma once

#include <chrono>
#include <functional>
#include <memory>
#include <optional>
#include <string>

#include "meteorcloud/errors.hpp"
#include "meteorcloud/models.hpp"

namespace meteorcloud {

/** A command did not succeed. code() is its final state in lower case ("failed", "timeout"). */
class CommandError : public Error {
 public:
  CommandError(std::string code, const std::string& message, std::optional<Command> command = std::nullopt)
      : CommandError(ErrorKind::Command, std::move(code), message, std::move(command)) {}
  /** The command as last seen. */
  const std::optional<Command>& command() const noexcept { return command_; }

 protected:
  CommandError(ErrorKind kind, std::string code, const std::string& message, std::optional<Command> command)
      : Error(kind, std::move(code), message), command_(std::move(command)) {}

 private:
  std::optional<Command> command_;
};

/** Waiting for a command took longer than allowed (code "wait_timeout"). It is also a CommandError. */
class CommandTimeoutError : public CommandError {
 public:
  CommandTimeoutError(std::string code, const std::string& message, std::optional<Command> command = std::nullopt)
      : CommandError(ErrorKind::CommandTimeout, std::move(code), message, std::move(command)) {}
};

struct SendOptions {
  /** Targets the copy of the application on one device. */
  std::string device_id;
  /** How long the target may take once it has the command (0: the service default, 60 s). */
  std::chrono::seconds timeout{0};
  /** How long MeteorCloud keeps trying to deliver it (0: the service default, 1 h). */
  std::chrono::seconds expires_in{0};
  /** Limits deliveries; 0 redelivers until the command expires. */
  int max_attempts = 0;
  /** Makes send safe to repeat; the same key returns the existing command. Empty: a new key, reused for the SDK's own retries. */
  std::string idempotency_key;
};

struct CallOptions {
  std::string device_id;
  /** Time for the whole call. */
  std::chrono::seconds timeout{60};
};

/**
 * Handles one command. The returned JSON becomes the command result (null: no
 * result; a value that is not an object is sent as {"value": ...}). A thrown
 * std::exception marks the command FAILED with its what().
 *
 * A command can be delivered more than once, so a handler should be safe to repeat.
 */
using CommandHandler = std::function<Json(const Command&)>;

class Client;
namespace detail {
struct ClientImpl;
struct CommandsState;
class Live;
}  // namespace detail

/** client.commands(). Safe to use from several threads. */
class Commands {
 public:
  ~Commands();

  /** Sends a command to an application of the same organization and returns at once. Follow it with wait, or use call. */
  Command send(const std::string& application, const std::string& name, const Json& payload = Json::object(),
               const SendOptions& options = {});
  /** A command, for its issuer or its target. */
  Command get(const std::string& id);
  /**
   * Waits until the command is SUCCEEDED, FAILED or TIMEOUT and returns it. With
   * a timeout it throws CommandTimeoutError after that long, with the command as
   * last seen.
   */
  Command wait(const std::string& id, std::optional<std::chrono::milliseconds> timeout = std::nullopt);
  /** Sends a command, waits for it and returns its result (an empty object when it has none). Throws CommandError unless it SUCCEEDED. */
  Json call(const std::string& application, const std::string& name, const Json& payload = Json::object(),
            const CallOptions& options = {});

  /**
   * Registers the handler for commands called name; "*" handles every command
   * without a handler of its own. Register handlers before client.start() or
   * client.run(), which begin taking commands: over the live connection, and by
   * polling every config.poll_interval while that connection is down.
   */
  void handle(const std::string& name, CommandHandler handler);

  /** True once the client is closing: a long handler can check it and finish early. */
  bool closing() const;

 private:
  friend struct detail::ClientImpl;
  friend class Client;
  friend class detail::Live;
  explicit Commands(detail::ClientImpl* impl);
  void start();
  void stop();
  /** A command delivered over the live connection. */
  void deliver(const Json& raw);
  void drain(std::chrono::milliseconds timeout);
  void join();

  detail::ClientImpl* impl_;
  std::unique_ptr<detail::CommandsState> state_;
};

}  // namespace meteorcloud
