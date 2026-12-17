---
name: e2e-aws
description: Run the full-stack E2E environment on AWS (tests/e2e/meteorcloud-testenv) with real device machines, report the results, then destroy it. For changes to connectivity, rollouts/deploys, Traefik, WireGuard or the agent that unit tests and k3d can't prove.
disable-model-invocation: true
---

# Full E2E on AWS

Reference: `docs/e2e.md`. It creates paid EC2, EIP and Route53 resources. **Confirm with the user before `up`**, and destroy everything at the end unless they say to keep it.

## 1. Settings

Ask the user for: environment name, Route53 zone ID, domain, AWS region and device count. Use 5 devices for stages 9b/9c (rollouts); 2 is enough otherwise. Don't take them from earlier sessions without asking.

Pass them as environment variables: `tests/e2e/.env` may be only the placeholder copy.

```bash
export E2E_ENV_NAME=<env> E2E_DNS_ZONE_ID=<zone> E2E_DOMAIN=<domain> E2E_DEVICE_COUNT=5
tests/e2e/meteorcloud-testenv validate
```

## 2. Run

Start `tests/e2e/meteorcloud-testenv up` in the background (45–60 min). Wait for it to finish. Don't poll with sleeps.

- The SSH allow-list is your public IP at `up` time. If it changes mid-run, SSH checks fail: that is not a product bug.
- Don't read `.state/*/secrets.env` or `state.json`, and don't `docker inspect` the Traefik container: they hold secrets.

## 3. Report

Read `.state/<env>/reports/<run>/report.json`. Report pass/fail per stage, and give the check id and the evidence for each failure. The live log prints every result twice, so dedupe it. On failure, run `logs` before `down`, and read the journal and service logs before changing code. Re-run only the failing parts with `test --only "<stage or check id>"`.

## 4. Destroy

```bash
tests/e2e/meteorcloud-testenv down --yes
```

Then check with `aws ec2 describe-instances` / `describe-addresses` and the zone's Route53 records that nothing tagged with the environment name is left. Report what was removed.
