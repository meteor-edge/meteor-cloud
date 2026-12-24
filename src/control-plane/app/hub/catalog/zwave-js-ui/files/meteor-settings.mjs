// MeteorHub: writes the broker, topic and login settings of Z-Wave JS UI before it
// starts. Everything else in the store (security keys, nodes, the user's own
// settings) is kept. Z-Wave JS UI reads MQTT settings only from its store, not
// from the environment, so this runs at every start.
import { randomBytes, scryptSync, timingSafeEqual } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";

const store = process.env.STORE_DIR || "/usr/src/app/store";
const read = (name, empty) => {
  const path = `${store}/${name}`;
  return existsSync(path) ? JSON.parse(readFileSync(path, "utf8")) : empty;
};
const write = (name, value) => {
  const path = `${store}/${name}`;
  writeFileSync(`${path}.meteor`, JSON.stringify(value, null, 2), { mode: 0o600 });
  renameSync(`${path}.meteor`, path);
};
const need = (name) => {
  const value = process.env[name];
  if (!value) {
    console.error(`meteor-settings: ${name} is not set`);
    process.exit(1);
  }
  return value;
};

mkdirSync(store, { recursive: true });
const settings = read("settings.json", {});
settings.mqtt = {
  ...settings.mqtt,
  name: "meteorhub",
  host: process.env.MQTT_HOST || "mosquitto",
  port: 1883,
  auth: true,
  username: process.env.MQTT_USER || "zwave",
  password: need("ZWAVE_MQTT_PASSWORD"),
  prefix: "zwave",
  qos: 1,
  retain: true,
  clean: true,
  store: false,
  disabled: false,
  reconnectPeriod: 3000,
};
// ValueID topics by node id with ValueID payloads: what the MeteorCloud Bridge reads.
settings.gateway = {
  ...settings.gateway,
  type: 0,
  payloadType: 1,
  nodeNames: false,
  ignoreLoc: true,
  ignoreStatus: false,
  includeNodeInfo: true,
  publishNodeDetails: true,
  hassDiscovery: false,
  authEnabled: true,
};
settings.zwave = { ...settings.zwave, enabled: true, port: process.env.ZWAVE_PORT || "/dev/zwave" };
write("settings.json", settings);

// The web page login: user admin with the password from the install form.
const password = need("WEB_PASSWORD");
const matches = (hash) => {
  const [salt, key] = String(hash || "").split(":");
  if (!salt || !key) return false;
  const want = Buffer.from(key, "hex");
  const got = scryptSync(password, salt, 64);
  return want.length === got.length && timingSafeEqual(want, got);
};
const users = read("users.json", []);
const admin = users.find((user) => user.username === "admin");
if (!admin || !matches(admin.passwordHash)) {
  const salt = randomBytes(8).toString("hex");
  const passwordHash = `${salt}:${scryptSync(password, salt, 64).toString("hex")}`;
  if (admin) admin.passwordHash = passwordHash;
  else users.push({ username: "admin", passwordHash });
  write("users.json", users);
}
console.log("meteor-settings: broker, topics and login set");
