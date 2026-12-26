// MeteorHub: Node-RED settings. The login (user admin) is the password from the
// install form, hashed here at start and then removed from process.env, so flows
// do not show it by accident. It is no secret from people who can edit flows: an
// exec node can still find it under /proc. The editor, the flows' HTTP and
// WebSocket endpoints and static files all ask for it. Flows and their
// credentials stay in /data.
const bcrypt = require(require.resolve("bcryptjs", { paths: ["/usr/src/node-red"] }));

const password = process.env.WEB_PASSWORD;
if (!password) {
  throw new Error("meteorhub: WEB_PASSWORD is not set");
}
delete process.env.WEB_PASSWORD;
const hash = bcrypt.hashSync(password, 10);

/** HTTP basic auth for WebSocket nodes, which httpNodeAuth does not cover. */
function signedIn(request) {
  const [kind, value = ""] = (request.headers.authorization || "").split(" ");
  const login = Buffer.from(value, "base64").toString();
  return (
    kind.toLowerCase() === "basic" &&
    login.startsWith("admin:") &&
    bcrypt.compareSync(login.slice("admin:".length), hash)
  );
}

module.exports = {
  uiPort: 1880,
  flowFile: "flows.json",
  adminAuth: {
    type: "credentials",
    users: [{ username: "admin", password: hash, permissions: "*" }],
  },
  httpNodeAuth: { user: "admin", pass: hash },
  webSocketNodeVerifyClient: ({ req }) => signedIn(req),
  httpStaticAuth: { user: "admin", pass: hash },
  editorTheme: { projects: { enabled: false } },
  diagnostics: { enabled: false },
  logging: { console: { level: "info", metrics: false, audit: false } },
};
