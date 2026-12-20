// The one WebSocket that carries subscriptions and commands. Internal.
#pragma once

#include <atomic>
#include <condition_variable>
#include <deque>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <thread>

#include "meteorcloud/live.hpp"
#include "meteorcloud/models.hpp"

namespace meteorcloud::detail {

struct ClientImpl;

struct SubState {
  std::string id;
  std::string stream;
  Json frame;
  std::size_t capacity = 1000;
  std::mutex mu;
  std::condition_variable cv;
  std::deque<Event> buffer;
  bool ended = false;
  std::exception_ptr error;
  // The answer to a waiting subscribe.
  bool waiting = false;
  bool answered = false;
  std::exception_ptr answer;
};

/**
 * Reconnects on its own and subscribes again after every reconnect. Events
 * published while it was down are not replayed; they are in history (query).
 */
class Live : public std::enable_shared_from_this<Live> {
 public:
  explicit Live(ClientImpl* impl) : impl_(impl) {}
  ~Live();

  /** Starts the connection thread once. */
  void start();
  /** Subscribes and waits for the confirmation (at most config.timeout). */
  Subscription subscribe(const std::string& kind, const std::string& stream, const SubscribeOptions& options);
  void remove(const std::string& id);
  /** Ends every subscription and the connection, and joins the thread. */
  void close();
  bool connected() const { return connected_.load(); }
  /** Whether commands should be polled: started, not connected, and at least one attempt failed. */
  bool down() const { return started_.load() && !connected_.load() && failures_.load() > 0; }

  static constexpr std::size_t kMaxSubscriptions = 64;

 private:
  void run();
  std::string connect_once(int& attempt);
  void dispatch(const std::string& text, int& attempt);
  void deliver(const std::shared_ptr<SubState>& sub, Event ev);
  void refuse_waiting(std::exception_ptr err);
  void send(const Json& frame);
  void wake();

  ClientImpl* impl_;
  std::mutex mu_;
  std::condition_variable cv_;
  std::map<std::string, std::shared_ptr<SubState>> subs_;
  std::deque<std::string> outbox_;  // frames for the I/O thread to send
  std::atomic<bool> started_{false};
  std::atomic<bool> connected_{false};
  std::atomic<bool> stop_{false};
  std::atomic<int> failures_{0};
  std::thread thread_;
  int wake_fd_ = -1;
  std::exception_ptr last_refusal_;  // the connection's last refusal, until a connection is ready
  bool retry_now_ = false;           // a new subscribe after a refusal: dial again without waiting
};

/** Ends a subscription with err (null: closed). */
void end_subscription(SubState& s, std::exception_ptr err);

}  // namespace meteorcloud::detail
