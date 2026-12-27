// Idempotent single-node replica-set initialisation for the LOCAL Compose stack.
//
// Run with:  mongosh --quiet --host mongo:27017 --file /scripts/mongo-init.js
// The one-shot `mongo-init` service runs this after MongoDB accepts
// connections; api-server / orchestrator-worker / migrate wait for it to exit
// successfully. It is safe to run repeatedly (fresh boot, restart with an
// existing data volume, or by hand during operations):
//   * already-initialised set  -> skipped, only waits for PRIMARY;
//   * fresh set                -> rs.initiate({_id: "rs0", members: [...]});
//   * concurrent start         -> a losing rs.initiate is tolerated, the loop
//                                 below waits for the winner's PRIMARY.
//
// This script ONLY initialises the replica set. Collection indexes and schema
// migrations are owned by the application migration CLI:
//   python -m app.infra.migrate upgrade
// It intentionally does not create application users or collections; the
// local Compose stack runs MongoDB without authentication and binds it to
// 127.0.0.1 only. Production must use an authenticated, TLS-enabled replica
// set / managed service (see docs/deployment.md and docs/operations.md).
//
// Environment overrides (all optional):
//   MONGO_REPLICA_SET       replica set name              (default: rs0)
//   MONGO_REPLICA_MEMBER    advertised member host:port   (default: mongo:27017)
//   MONGO_RS_WAIT_SECONDS   seconds to wait for PRIMARY   (default: 60)

const env = (typeof process !== "undefined" && process.env) ? process.env : {};
const rsName = env.MONGO_REPLICA_SET || "rs0";
const memberHost = env.MONGO_REPLICA_MEMBER || "mongo:27017";
const waitSeconds = parseInt(env.MONGO_RS_WAIT_SECONDS || "60", 10) || 60;

print("mongo-init: target replica set '" + rsName + "', member '" + memberHost + "'");

let existingSet = null;
try {
  const status = rs.status();
  if (status && status.ok === 1) {
    existingSet = status.set || null;
  } else {
    print("mongo-init: rs.status() was not ok, will attempt rs.initiate");
  }
} catch (err) {
  // Expected on first boot: NotYetInitialized (code 94) / "no replset config".
  print("mongo-init: replica set not initialised yet (" + err.message + ")");
}

if (existingSet !== null) {
  if (existingSet !== rsName) {
    throw new Error(
      "mongo-init: existing data volume belongs to replica set '" + existingSet +
      "', expected '" + rsName + "'. Refusing to re-initiate; fix MONGO_REPLICA_SET " +
      "or use a fresh volume."
    );
  }
  print("mongo-init: replica set '" + existingSet + "' already initialised; waiting for PRIMARY");
} else {
  const config = {
    _id: rsName,
    members: [{ _id: 0, host: memberHost }],
  };
  try {
    const result = rs.initiate(config);
    printjson(result);
    if (!result || result.ok !== 1) {
      print("mongo-init: rs.initiate did not report ok; continuing to wait for PRIMARY");
    }
  } catch (err) {
    // Tolerate a concurrent initialiser: the wait loop validates the result.
    print("mongo-init: rs.initiate error (" + err.message + "); verifying actual state");
  }
}

// rs.initiate is asynchronous. Wait until this member is the writable PRIMARY
// so that migrations and the API can use transactions / replica-set reads.
const deadline = Date.now() + waitSeconds * 1000;
let lastState = "<not polled>";
let ready = false;
while (Date.now() < deadline) {
  try {
    const hello = db.hello();
    if (hello.setName && hello.setName !== rsName) {
      throw new Error(
        "mongo-init: replica set name mismatch: expected '" + rsName +
        "', found '" + hello.setName + "'"
      );
    }
    if (hello.setName === rsName && hello.isWritablePrimary === true) {
      ready = true;
      break;
    }
    lastState = "set=" + (hello.setName || "<none>") +
      ", isWritablePrimary=" + String(hello.isWritablePrimary);
  } catch (err) {
    if (err.message && err.message.indexOf("replica set name mismatch") !== -1) {
      throw err;
    }
    lastState = "error: " + err.message;
  }
  sleep(1000);
}

if (!ready) {
  let configHint = "";
  try {
    const cfg = rs.conf();
    if (cfg && cfg.members) {
      configHint = "; configured members: " + cfg.members.map(function (m) { return m.host; }).join(", ");
    }
  } catch (err) {
    configHint = "; rs.conf() unavailable: " + err.message;
  }
  throw new Error(
    "mongo-init: timed out after " + waitSeconds + "s waiting for " + rsName +
    " PRIMARY on " + memberHost + " (last state: " + lastState + ")" + configHint +
    ". If an old data volume was created with a different member host, use a fresh volume " +
    "or re-initiate it deliberately (see docs/operations.md)."
  );
}

print("mongo-init: replica set '" + rsName + "' is ready (" + memberHost + " is PRIMARY)");
