#include <cmath>

#include "client_impl.hpp"
#include "util.hpp"

namespace meteorcloud {

namespace detail {

namespace {
bool finite(const Json& j) {
  if (j.is_number_float()) return std::isfinite(j.get<double>());
  if (j.is_structured()) {
    for (const auto& v : j) {
      if (!finite(v)) return false;
    }
  }
  return true;
}
}  // namespace

void check_data(const Json& data) {
  if (!data.is_object()) throw ValidationError("invalid_payload", "data must be a JSON object");
  if (!finite(data)) throw ValidationError("invalid_payload", "data holds NaN or an infinite number, which JSON cannot carry");
}

}  // namespace detail

Json Streams::wire(const std::string& stream, const Message& m) const {
  detail::check_data(m.data);
  Json w = {{"id", m.id.empty() ? detail::message_id() : m.id}, {"kind", kind_}, {"stream", stream}, {"data", m.data}};
  if (m.time) w["time"] = format_time(*m.time);
  if (m.seq) w["seq"] = *m.seq;
  if (!m.type.empty()) w["type"] = m.type;
  return w;
}

PublishResult Streams::publish(const std::string& stream, const Json& data, const PublishOptions& options) {
  Message m;
  static_cast<PublishOptions&>(m) = options;
  m.data = data;
  // The id is chosen here, before the first try, so a retry never stores the message twice.
  auto results = send({wire(stream, m)});
  const auto& r = results.front();
  if (!r.ok()) {
    throw PublishError(r.error_code, r.error_message.empty() ? "The message was rejected" : r.error_message);
  }
  return r;
}

std::vector<PublishResult> Streams::publish_many(const std::string& stream, const std::vector<Message>& messages) {
  std::vector<Json> wires;
  wires.reserve(messages.size());
  for (std::size_t i = 0; i < messages.size(); i++) {
    try {
      wires.push_back(wire(stream, messages[i]));
    } catch (const ValidationError& e) {
      throw ValidationError(e.code(), "message " + std::to_string(i) + ": " + e.what());
    }
  }
  std::vector<PublishResult> results;
  results.reserve(wires.size());
  for (std::size_t start = 0; start < wires.size(); start += kMaxBatch) {
    std::vector<Json> batch(wires.begin() + static_cast<std::ptrdiff_t>(start),
                            wires.begin() + static_cast<std::ptrdiff_t>(std::min(wires.size(), start + kMaxBatch)));
    auto part = send(batch);
    results.insert(results.end(), part.begin(), part.end());
  }
  return results;
}

std::vector<PublishResult> Streams::send(const std::vector<Json>& wire) {
  impl_->check_open();
  Json answer = impl_->http.request("POST", "/v1/messages", {}, Json{{"messages", wire}});
  Json list = answer.is_object() && answer.contains("results") && answer["results"].is_array() ? answer["results"]
                                                                                                 : Json::array();
  if (list.size() != wire.size()) {
    throw UnavailableError("bad_response", "MeteorCloud answered " + std::to_string(list.size()) + " results for " +
                                               std::to_string(wire.size()) + " messages");
  }
  std::vector<PublishResult> out;
  out.reserve(list.size());
  for (std::size_t i = 0; i < list.size(); i++) {
    const Json& r = list[i];
    PublishResult p;
    p.id = r.is_object() && r.contains("id") && r["id"].is_string() && !r["id"].get<std::string>().empty()
               ? r["id"].get<std::string>()
               : wire[i]["id"].get<std::string>();
    if (r.is_object() && r.contains("status") && r["status"].is_string()) p.status = r["status"].get<std::string>();
    if (r.is_object() && r.contains("error") && r["error"].is_object()) {
      const Json& e = r["error"];
      if (e.contains("code") && e["code"].is_string()) p.error_code = e["code"].get<std::string>();
      if (e.contains("message") && e["message"].is_string()) p.error_message = e["message"].get<std::string>();
    }
    out.push_back(std::move(p));
  }
  return out;
}

std::map<std::string, std::string> Streams::filters(const Filters& f) const {
  std::map<std::string, std::string> q{{"kind", kind_}};
  if (f.start) q["start"] = format_time(*f.start);
  if (f.end) q["end"] = format_time(*f.end);
  if (!f.device_id.empty()) q["device_id"] = f.device_id;
  if (!f.application.empty()) q["application"] = f.application;
  if (!f.where.is_null() && !f.where.empty()) {
    if (!f.where.is_object()) throw ValidationError("invalid_parameter", "where must be a JSON object");
    q["filter"] = f.where.dump();
  }
  return q;
}

namespace {
std::string data_path(const std::string& stream) { return "/v1/streams/" + detail::url_encode(stream) + "/data"; }
detail::Query to_query(const std::map<std::string, std::string>& m) { return detail::Query(m.begin(), m.end()); }
}  // namespace

Page Streams::query(const std::string& stream, const QueryOptions& options) {
  impl_->check_open();
  auto q = filters(options);
  q["limit"] = std::to_string(options.limit > 0 ? options.limit : 100);
  q["order"] = options.order.empty() ? "asc" : options.order;
  if (!options.cursor.empty()) q["cursor"] = options.cursor;
  Json answer = impl_->http.request("GET", data_path(stream), to_query(q));
  Page page;
  if (answer.is_object()) {
    if (answer.contains("events") && answer["events"].is_array()) {
      for (const auto& e : answer["events"]) page.events.push_back(Event::from_json(e));
    }
    if (answer.contains("next_cursor") && answer["next_cursor"].is_string()) {
      page.next_cursor = answer["next_cursor"].get<std::string>();
    }
  }
  return page;
}

void Streams::query_all(const std::string& stream, const std::function<bool(const Event&)>& fn, QueryOptions options,
                        std::size_t max_events) {
  std::size_t n = 0;
  for (;;) {
    Page page = query(stream, options);
    for (const auto& ev : page.events) {
      if (!fn(ev)) return;
      if (max_events > 0 && ++n >= max_events) return;
    }
    if (page.next_cursor.empty()) return;
    options.cursor = page.next_cursor;
  }
}

Subscription Streams::subscribe(const std::string& stream, const SubscribeOptions& options) {
  impl_->check_open();
  return impl_->live->subscribe(kind_, stream, options);
}

std::vector<Bucket> Streams::aggregate(const std::string& stream, const AggregateOptions& options) {
  impl_->check_open();
  auto q = filters(options);
  q["aggregate"] = options.function.empty() ? "avg" : options.function;
  q["bucket"] = options.bucket.empty() ? "1m" : options.bucket;
  if (!options.field.empty()) q["field"] = options.field;
  Json answer = impl_->http.request("GET", data_path(stream), to_query(q));
  std::vector<Bucket> out;
  if (!answer.is_object() || !answer.contains("buckets") || !answer["buckets"].is_array()) return out;
  for (const auto& b : answer["buckets"]) {
    Bucket bucket;
    if (b.contains("start") && b["start"].is_string()) bucket.start = parse_time(b["start"].get<std::string>());
    if (b.contains("value") && b["value"].is_number()) bucket.value = b["value"].get<double>();
    if (b.contains("count") && b["count"].is_number()) bucket.count = b["count"].get<std::int64_t>();
    out.push_back(bucket);
  }
  return out;
}

}  // namespace meteorcloud
