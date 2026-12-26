# Device agent: `meteorcli` (Go)

- Contract: `contracts/device-agent-v1.md`. Docs: `docs/meteorcli-go.md`, `docs/meteorcli.md`. Change the contract, its suite (`make agent-contract-test`) and the agent together.
- Standard library first. Third-party modules: `eclipse/paho.golang` (MQTT) and `golang.org/x/net` (mDNS, `internal/localname`); see `docs/licensing.md`. Don't import `src/data-plane/go/internal`.
- Builds static binaries for linux arm64, armv6 and amd64 (`make agent-go-build`). Pi kernels and 32-bit ARM can't run the race detector: on a Pi, use `make agent-go-test GO_RACE=`.
- Tests: `make agent-go-test` (gofmt, vet, `go test -race`, OS image test). Changes to units, sockets, sudoers or the installer: also `make agent-go-systemd-test` and `make agent-go-install-test` (Docker, privileged).
- Releases: every merge to `master` that changes the agent is released as `agent-v<patch+1>`. Bump `VERSION` only for a new minor or major version. The manifest is signed with the release key.
- Unit and container tests don't cover real boards (Pi camera, Mender A/B slots, real network and systemd). Test a finished change on a Pi (Claude Code: the `pi-agent-test` skill).
