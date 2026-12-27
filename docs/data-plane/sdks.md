# SDKs

Applications talk to the data plane through an SDK. All four speak the same protocol ([data plane v1](../../contracts/data-plane-v1.md)), read the same `METEORCLOUD_*` settings and pass the same [conformance cases](../../sdk/conformance/README.md) against the real data plane in CI, so a program behaves the same whichever language it is written in.

| Language | Install | Needs | Guide |
| --- | --- | --- | --- |
| Python | `pip install "meteorcloud @ git+https://github.com/meteor-edge/meteor-cloud#subdirectory=sdk/python"` | Python 3.10+, `httpx`, `websockets` | [sdk/python](../../sdk/python/README.md) |
| Go | `go get github.com/meteor-edge/meteor-cloud/sdk/go@latest` | Go 1.23+, `coder/websocket` | [sdk/go](../../sdk/go/README.md) |
| TypeScript | `npm install @meteorcloud/sdk` | Node.js 22+, no runtime dependencies | [sdk/typescript](../../sdk/typescript/README.md) |
| C++ | source tarball from a `sdk/cpp/v*` [release](https://github.com/meteor-edge/meteor-cloud/releases), then CMake | C++17 on Linux (x86_64, arm64, armv7), libcurl, nlohmann/json | [sdk/cpp](../../sdk/cpp/README.md) |

Until the first release of an SDK is tagged, install it from a checkout (each guide says how).

## What each SDK does

Every SDK has all of these; the conformance cases check them.

- **Config**: `METEORCLOUD_ENDPOINT`, `METEORCLOUD_TOKEN_FILE` (default `/run/secrets/meteorcloud-token`), `METEORCLOUD_TOKEN`, `METEORCLOUD_CA_FILE`, `METEORCLOUD_TIMEOUT`, `METEORCLOUD_RETRY_TIME`, `METEORCLOUD_ALLOW_INSECURE`. `http://` to a public address is refused.
- **Token**: the file is read again when it changes, so rotation needs no restart.
- **Publish** one message or up to 500 at once. The SDK sets the message id before the first try, so a retry is reported as `duplicate` and never stored twice.
- **Retries** on network errors, 429, 502, 503 and 504 with jittered backoff, honouring `Retry-After`, for up to `METEORCLOUD_RETRY_TIME`.
- **Query** with paging, query all, **aggregate** per time bucket, **whoami**.
- **Live data**: subscribe to a stream over one WebSocket; resubscribes after a reconnect, and a full buffer slows the connection instead of dropping events.
- **Commands**: send, get, wait, call, and a handler per command name (8 at a time). Handlers must tolerate a repeated command.

Differences between languages are only in style: Go takes a `context.Context`, TypeScript uses `async`/`await` and `for await`, C++ blocks and throws exceptions. The C++ SDK also polls for commands while the live connection is down.

Each SDK has a heating example (`examples/heating-sim`) that publishes the same readings as the Python one, for checking the charts on a device's Data tab by hand.

To show an app's data **in the app itself** (live charts and a CSV export on its own web page), see the container example [`sdk/python/examples/live-dashboard`](../../sdk/python/examples/live-dashboard/README.md): the service reads its data back with `aggregate`, `subscribe` and `query_all` and keeps the token out of the browser.

## Versions

Each SDK has its own version (`MAJOR.MINOR.PATCH`). Before 1.0.0 a minor version may change the API; a patch does not. `python scripts/sdk_versions.py` prints them and fails if the places that name one version disagree (CI runs it).

## Releasing an SDK

A release is a tag `sdk/<go|typescript|cpp>/v<version>` pushed from master. The [SDK release workflow](../../.github/workflows/sdk-release.yml) checks that the tag is on master and matches the files, runs that SDK's tests and conformance cases, then publishes:

| Tag | Publishes |
| --- | --- |
| `sdk/go/v0.1.0` | The Go module version (Go reads it straight from the tag), a GitHub Release, and a request to `proxy.golang.org` |
| `sdk/typescript/v0.1.0` | `@meteorcloud/sdk@0.1.0` on npm with signed provenance, and a GitHub Release with the package file |
| `sdk/cpp/v0.1.0` | A GitHub Release with `meteorcloud-cpp-0.1.0.tar.gz` and `SHA256SUMS`, after building and testing from the tarball |

SDK releases are never marked "latest", because devices install the agent from `releases/latest`. A Go or TypeScript version with a suffix (`0.2.0-rc.1`) is a pre-release and goes to the npm dist-tag `next`; C++ versions have no suffix (CMake allows numbers only). Go 2.0.0 and later need the module path to end in `/v2` first. Running the workflow again for the same tag does not publish twice.

Steps:

1. In a PR, set the new version in every place `scripts/sdk_versions.py` lists for that SDK (for TypeScript, `npm version 0.2.0 --no-git-tag-version` in `sdk/typescript` updates both package files), then merge it.
2. From master: `git tag sdk/go/v0.2.0 && git push origin sdk/go/v0.2.0`.

`scripts/sdk-cpp-tarball.sh 0.1.0 dist` builds the C++ tarball locally the same way.

### Before the first npm release

npm publishes with [trusted publishing](https://docs.npmjs.com/trusted-publishers): no long-lived token, and provenance is added by npm. One-time setup by an npm account owner:

1. Create the npm organization `meteorcloud` (the scope of `@meteorcloud/sdk`).
2. npm only lets you add a trusted publisher to a package that exists. For the very first release, add an npm automation token as the secret `NPM_TOKEN` of the GitHub environment `npm` (repository settings, Environments), push `sdk/typescript/v0.1.0`, then delete the secret.
3. On npmjs.com, package settings, Trusted publishing: GitHub Actions, repository `meteor-edge/meteor-cloud`, workflow `sdk-release.yml`, environment `npm`. From now on the workflow publishes with its OIDC token.

Protection rules on the `npm` environment (required reviewers) put a person's approval in front of every npm publish.
