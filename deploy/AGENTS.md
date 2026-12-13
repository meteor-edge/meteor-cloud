# Deploy (images, Compose, Ansible, Helm)

No business logic here. Two independent paths use the same images and settings:

- **Docker Compose + Ansible** (`deploy/compose/`, `deploy/ansible/`) for VMs, EC2 and on-prem servers. Ansible prepares the host and runs the repo's Compose files. It never deploys to Kubernetes. WireGuard VPN belongs to this path only.
- **Kubernetes + Helm** (`deploy/kubernetes/helm/meteorcloud/`) for clusters that already exist. Keep the chart portable: no cloud-specific resources, operators or CRDs.

Rules:
- Each dependency is bundled, external or off, selected by config. PostgreSQL is required. Don't deploy MinIO, Redis, Kafka or ClickHouse unless they're needed.
- Keep app config, secrets and infrastructure config separate: env files for Compose, ConfigMap/Secret for Kubernetes, `EDGE_PLATFORM_*`/vault for Ansible. Never commit real values.
- No hard-coded AWS account IDs, regions or endpoints. `edge-installer` and `infrastructure/terraform/aws` cover only the AWS EC2 Compose path.
- A new or upgraded image needs a license check (see `AGENTS.md`, Third-party licensing).
- Checks CI runs on these paths: `make compose-config`, `make helm-lint`, `make terraform-check`, `make ansible-check ansible-lint`.
