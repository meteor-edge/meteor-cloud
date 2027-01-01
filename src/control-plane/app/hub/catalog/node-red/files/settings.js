// MeteorHub: Node-RED settings. The login (user admin) is the password from the
// install form, hashed here at start and then removed from the environment, so
// flows cannot read it. It is never written to a file. The editor, the flows'
// HTTP endpoints and static files all ask for it. Flows and their credentials
// stay in /data.
const bcrypt = require(require.resolve("bcryptjs", { paths: ["/usr/src/node-red"] }));

const password = process.env.WEB_PASSWORD;
if (!password) {
  throw new Error("meteorhub: WEB_PASSWORD is not set");
}
delete process.env.WEB_PASSWORD;
const hash = bcrypt.hashSync(password, 10);

module.exports = {
  uiPort: 1880,
  flowFile: "flows.json",
  adminAuth: {
    type: "credentials",
    users: [{ username: "admin", password: hash, permissions: "*" }],
  },
  httpNodeAuth: { user: "admin", pass: hash },
  httpStaticAuth: { user: "admin", pass: hash },
  editorTheme: { projects: { enabled: false } },
  diagnostics: { enabled: false },
  logging: { console: { level: "info", metrics: false, audit: false } },
};
