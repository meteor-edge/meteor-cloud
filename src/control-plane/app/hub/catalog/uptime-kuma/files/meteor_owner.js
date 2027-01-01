// MeteorHub: the Uptime Kuma login from the install form, set with Uptime Kuma's
// own code.
//
//   node meteor_owner.js check  exits 0 when the form's password is the one set
//                               last time (a bcrypt hash of it is kept in
//                               data/meteorhub-owner), 3 when it must be set.
//   node meteor_owner.js set    run by start.sh once Uptime Kuma has made its
//                               database, before its web page opens: creates the
//                               user admin (what the page's first "create your
//                               account" step does), or sets its password and
//                               signs everyone out.
//
// A password changed on Uptime Kuma's own page is kept until the form's changes.
process.chdir("/app");
const fs = require("fs");
const path = require("path");
const bcrypt = require(require.resolve("bcryptjs", { paths: ["/app"] }));

const USERNAME = "admin";
const MARKER = path.join("/app/data", "meteorhub-owner");

function unchanged(password) {
  if (!fs.existsSync(MARKER)) {
    return false;
  }
  return bcrypt.compareSync(password, fs.readFileSync(MARKER, "utf-8").trim());
}

async function setLogin(password) {
  const Database = require("/app/server/database");
  const { R } = require(require.resolve("redbean-node", { paths: ["/app"] }));
  const passwordHash = require("/app/server/password-hash");
  const { initJWTSecret } = require("/app/server/util-server");
  Database.initDataDir({});
  await Database.connect(false, false, true);
  try {
    const user = await R.findOne("user", " username = ? ", [USERNAME]);
    if (user) {
      const hash = await passwordHash.generate(password);
      await R.exec("UPDATE `user` SET password = ? WHERE id = ? ", [hash, user.id]);
      // Signs out every session, also when the account had this password already: it was changed on
      // the page first, or an earlier run stopped here.
      await initJWTSecret();
      console.log("meteorhub: admin password set, sessions signed out");
    } else if ((await R.knex("user").count("id as count").first()).count === 0) {
      const bean = R.dispense("user");
      bean.username = USERNAME;
      bean.password = await passwordHash.generate(password);
      await R.store(bean);
      console.log("meteorhub: user admin created");
    } else {
      console.log("meteorhub: no user admin (renamed?), password left as it is");
      return;
    }
  } finally {
    await Database.close();
  }
  // All or nothing: a stop in the middle leaves no half marker.
  fs.writeFileSync(`${MARKER}.new`, bcrypt.hashSync(password, 10), { mode: 0o600, flush: true });
  fs.renameSync(`${MARKER}.new`, MARKER);
}

async function main() {
  const password = process.env.WEB_PASSWORD;
  delete process.env.WEB_PASSWORD;
  if (!password) {
    throw new Error("WEB_PASSWORD is not set");
  }
  if (process.argv[2] === "check") {
    process.exit(unchanged(password) ? 0 : 3);
  }
  await setLogin(password);
}

main().catch((err) => {
  console.error(`meteorhub: ${err.message}`);
  process.exit(1);
});
