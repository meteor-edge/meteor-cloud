#include "meteorcloud/models.hpp"

#include <cctype>
#include <cstdio>
#include <ctime>

#include "meteorcloud/errors.hpp"

namespace meteorcloud {

namespace {

// Days from 1970-01-01 to y-m-d in the proleptic Gregorian calendar (H. Hinnant).
long long days_from_civil(long long y, unsigned m, unsigned d) {
  y -= m <= 2;
  const long long era = (y >= 0 ? y : y - 399) / 400;
  const unsigned yoe = static_cast<unsigned>(y - era * 400);
  const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + static_cast<long long>(doe) - 719468;
}

void civil_from_days(long long z, int& y, unsigned& m, unsigned& d) {
  z += 719468;
  const long long era = (z >= 0 ? z : z - 146096) / 146097;
  const unsigned doe = static_cast<unsigned>(z - era * 146097);
  const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  const unsigned mp = (5 * doy + 2) / 153;
  d = doy - (153 * mp + 2) / 5 + 1;
  m = mp < 10 ? mp + 3 : mp - 9;
  y = static_cast<int>(static_cast<long long>(yoe) + era * 400 + (m <= 2));
}

[[noreturn]] void bad_time(const std::string& s) {
  throw ValidationError("invalid_parameter", "\"" + s + "\" is not an RFC 3339 time");
}

int digits(const std::string& s, std::size_t& i, int n) {
  int v = 0;
  for (int k = 0; k < n; k++, i++) {
    if (i >= s.size() || !std::isdigit(static_cast<unsigned char>(s[i]))) bad_time(s);
    v = v * 10 + (s[i] - '0');
  }
  return v;
}

void expect(const std::string& s, std::size_t& i, const char* any) {
  if (i >= s.size()) bad_time(s);
  for (const char* c = any; *c; c++) {
    if (s[i] == *c) {
      i++;
      return;
    }
  }
  bad_time(s);
}

std::string str(const Json& j, const char* key) {
  auto it = j.find(key);
  return it != j.end() && it->is_string() ? it->get<std::string>() : std::string();
}

std::optional<Time> time_of(const Json& j, const char* key) {
  auto s = str(j, key);
  if (s.empty()) return std::nullopt;
  try {
    return parse_time(s);
  } catch (const Error&) {
    return std::nullopt;
  }
}

std::vector<std::string> list(const Json& j, const char* key) {
  std::vector<std::string> out;
  auto it = j.find(key);
  if (it == j.end() || !it->is_array()) return out;
  for (const auto& v : *it) {
    if (v.is_string()) out.push_back(v.get<std::string>());
  }
  return out;
}

}  // namespace

std::string format_time(Time t) {
  using namespace std::chrono;
  const long long ms = duration_cast<milliseconds>(t.time_since_epoch()).count();
  long long days = ms / 86400000;
  long long rem = ms % 86400000;
  if (rem < 0) {
    rem += 86400000;
    days -= 1;
  }
  int y;
  unsigned mo, d;
  civil_from_days(days, y, mo, d);
  char buf[40];
  std::snprintf(buf, sizeof buf, "%04d-%02u-%02uT%02lld:%02lld:%02lld.%03lldZ", y, mo, d, rem / 3600000,
                (rem / 60000) % 60, (rem / 1000) % 60, rem % 1000);
  return buf;
}

Time parse_time(const std::string& s) {
  std::size_t i = 0;
  int y = digits(s, i, 4);
  expect(s, i, "-");
  int mo = digits(s, i, 2);
  expect(s, i, "-");
  int d = digits(s, i, 2);
  expect(s, i, "Tt ");
  int h = digits(s, i, 2);
  expect(s, i, ":");
  int mi = digits(s, i, 2);
  expect(s, i, ":");
  int se = digits(s, i, 2);
  if (mo < 1 || mo > 12 || d < 1 || d > 31 || h > 23 || mi > 59 || se > 60) bad_time(s);
  long long nanos = 0;
  if (i < s.size() && s[i] == '.') {
    i++;
    int n = 0;
    while (i < s.size() && std::isdigit(static_cast<unsigned char>(s[i]))) {
      if (n < 9) nanos = nanos * 10 + (s[i] - '0');
      n++;
      i++;
    }
    if (n == 0) bad_time(s);
    for (int k = n; k < 9; k++) nanos *= 10;
  }
  long long offset = 0;
  if (i < s.size() && (s[i] == 'Z' || s[i] == 'z')) {
    i++;
  } else if (i < s.size() && (s[i] == '+' || s[i] == '-')) {
    int sign = s[i] == '-' ? -1 : 1;
    i++;
    int oh = digits(s, i, 2);
    expect(s, i, ":");
    int om = digits(s, i, 2);
    offset = sign * (oh * 3600LL + om * 60LL);
  } else {
    bad_time(s);
  }
  if (i != s.size()) bad_time(s);
  long long secs = days_from_civil(y, static_cast<unsigned>(mo), static_cast<unsigned>(d)) * 86400LL + h * 3600LL +
                   mi * 60LL + se - offset;
  auto dur = std::chrono::seconds(secs) + std::chrono::nanoseconds(nanos);
  return Time(std::chrono::duration_cast<Time::duration>(dur));
}

Event Event::from_json(const Json& j) {
  Event e;
  if (!j.is_object()) return e;
  e.id = str(j, "id");
  if (auto it = j.find("schema_version"); it != j.end() && it->is_number_integer()) e.schema_version = it->get<int>();
  e.kind = str(j, "kind");
  e.type = str(j, "type");
  e.stream = str(j, "stream");
  e.organization_id = str(j, "organization_id");
  e.application_id = str(j, "application_id");
  e.application = str(j, "application");
  e.device_id = str(j, "device_id");
  e.environment = str(j, "environment");
  e.time = time_of(j, "time").value_or(Time{});
  e.received_at = time_of(j, "received_at");
  if (auto it = j.find("seq"); it != j.end() && it->is_number_integer()) e.seq = it->get<std::int64_t>();
  if (auto it = j.find("data"); it != j.end() && it->is_object()) e.data = *it;
  return e;
}

Identity Identity::from_json(const Json& j) {
  Identity id;
  if (!j.is_object()) return id;
  id.organization_id = str(j, "organization_id");
  id.application_id = str(j, "application_id");
  id.application = str(j, "application");
  id.environment = str(j, "environment");
  id.device_id = str(j, "device_id");
  id.credential_id = str(j, "credential_id");
  id.expires_at = time_of(j, "expires_at");
  auto p = j.find("permissions");
  if (p != j.end() && p->is_object()) {
    id.permissions.publish = list(*p, "publish");
    id.permissions.subscribe = list(*p, "subscribe");
    id.permissions.read = list(*p, "read");
    id.permissions.send_commands = list(*p, "send_commands");
    auto rc = p->find("receive_commands");
    id.permissions.receive_commands = rc != p->end() && rc->is_boolean() && rc->get<bool>();
  }
  return id;
}

Command Command::from_json(const Json& j) {
  Command c;
  if (!j.is_object()) return c;
  c.id = str(j, "id");
  c.organization_id = str(j, "organization_id");
  c.application_id = str(j, "application_id");
  c.application = str(j, "application");
  c.device_id = str(j, "device_id");
  c.name = str(j, "name");
  if (auto it = j.find("payload"); it != j.end() && it->is_object()) c.payload = *it;
  c.state = str(j, "state");
  c.issued_by = str(j, "issued_by");
  c.idempotency_key = str(j, "idempotency_key");
  auto num = [&](const char* k) {
    auto it = j.find(k);
    return it != j.end() && it->is_number_integer() ? it->get<int>() : 0;
  };
  c.attempts = num("attempts");
  c.max_attempts = num("max_attempts");
  c.timeout_seconds = num("timeout_seconds");
  c.created_at = time_of(j, "created_at");
  c.updated_at = time_of(j, "updated_at");
  c.expires_at = time_of(j, "expires_at");
  c.completed_at = time_of(j, "completed_at");
  if (auto it = j.find("result"); it != j.end() && it->is_object()) c.result = *it;
  c.error = str(j, "error");
  return c;
}

}  // namespace meteorcloud
