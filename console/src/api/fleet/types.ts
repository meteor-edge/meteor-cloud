export type ConnectivityStatus = "online" | "offline" | "never_seen";

/** A hardware model (e.g. "Raspberry Pi 4"), not a physical device. */
export type DeviceType = {
  id: string;
  organization_id: string;
  name: string;
  slug: string;
  description: string | null;
  manufacturer: string | null;
  model: string | null;
  architecture: string | null;
  /** Board family (raspberry-pi, jetson, beagleboard, x86, other): picks the icon. */
  family?: string | null;
  /** Short model label on the icon ("5", "CM4"). */
  badge?: string | null;
  capabilities: Record<string, unknown>;
  metadata: Record<string, unknown>;
  device_count: number;
  artifact_count: number;
  created_at: string;
  updated_at: string;
};

/** A board family a device type can belong to (GET /device-type-families). */
export type DeviceTypeFamily = { key: string; label: string };

/** A logical collection of devices (e.g. "Production"). */
export type DeviceGroup = {
  id: string;
  organization_id: string;
  name: string;
  slug: string;
  description: string | null;
  labels: Record<string, unknown>;
  metadata: Record<string, unknown>;
  device_count: number;
  created_at: string;
  updated_at: string;
};

/** How a device applies an artifact. systemd: only from before it was removed. */
export type ArtifactKind = "os_image" | "os_update" | "docker" | "docker_compose" | "systemd";

/** Where an artifact's content is: an uploaded file, or a container image pinned by digest. */
export type ArtifactSource = "file" | "registry_image" | "external_image";

/** Artifact kinds a device installs as a workload: what a Deploy can install. */
/** os_update: an A/B OS update (docs/fleet/os-updates.md), always workload "os". */
export type WorkloadKind = "systemd" | "docker" | "docker_compose" | "os_update";

/** The artifact version a Deploy installs. */
export type DeploymentArtifactBrief = {
  id: string;
  name: string;
  version: string;
  kind: string;
  source: ArtifactSource;
  image_ref: string | null;
};

export type DeploymentStatus = "in_progress" | "paused" | "completed" | "cancelled" | "failed";

export type DeploymentDeviceStatus =
  | "pending"
  | "queued"
  | "updating"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "skipped"
  | "timed_out";

export type DeploymentCounts = {
  pending: number;
  queued: number;
  updating: number;
  succeeded: number;
  failed: number;
  cancelled: number;
  skipped: number;
  timed_out: number;
  total: number;
};

/** One phase of a phased rollout: exactly one of count or percent (cumulative share). */
export type RolloutPhase = {
  count?: number | null;
  percent?: number | null;
  /** Soak time after the previous phase became terminal. */
  delay_seconds?: number | null;
};

/** Rollout engine state the control plane keeps under rollout.state. */
export type RolloutState = {
  current_phase?: number;
  phase_started_at?: string | null;
  phase_completed_at?: string | null;
  paused_reason?: "failure_threshold" | "manual" | null;
  paused_at?: string | null;
};

export type DeploymentRollout = {
  strategy?: "immediate" | "batched" | "phased" | string;
  batch_size?: number | null;
  delay_seconds?: number | null;
  phases?: RolloutPhase[] | null;
  max_concurrent?: number | null;
  failure_threshold_percent?: number | null;
  pending_timeout_seconds?: number | null;
  activated_device_ids?: string[];
  batch_released_at?: string;
  state?: RolloutState;
  [key: string]: unknown;
};

export type DeploymentDevice = {
  id: string;
  deployment_id: string;
  device_id: string;
  device_name: string | null;
  status: DeploymentDeviceStatus;
  progress_percent: number | null;
  /** Runtime health the agent reports (healthy / unhealthy / unknown); null before any report. */
  health: string | null;
  reported_at: string | null;
  /** URL state, only when this Deploy created an endpoint for the device. */
  endpoint_availability: string | null;
  /** When desired software was written for this device; null while queued or skipped. */
  activated_at: string | null;
  device_last_seen_at: string | null;
  /** The Deploy this device ran before; a rollback goes back to it. */
  previous_deployment_id: string | null;
  last_error: string | null;
  /** After an Uninstall: its device action's state, and why it failed. */
  uninstall_state?: "pending" | "sent" | "done" | "failed" | null;
  uninstall_error?: string | null;
  created_at: string;
  updated_at: string;
};

export type Deployment = {
  id: string;
  organization_id: string;
  artifact_id: string;
  artifact: DeploymentArtifactBrief | null;
  kind: WorkloadKind;
  workload_key: string;
  /** The settings devices install with: the artifact's defaults plus overrides. Secret values are never in it. */
  spec: Record<string, unknown>;
  /** What this Deploy changed against the artifact's defaults. */
  overrides?: Record<string, unknown>;
  name: string | null;
  target: Record<string, unknown>;
  rollout: DeploymentRollout;
  status: DeploymentStatus;
  provider: string;
  provider_ref: string | null;
  counts: DeploymentCounts;
  created_by_user_id: string | null;
  rollback_of_deployment_id: string | null;
  /** A rollback was made from this Deploy; resume and retry are refused. */
  rolled_back?: boolean;
  /** A device that got this Deploy ran something before it; false for a first install (no rollback). */
  has_previous?: boolean;
  /** What this Deploy replaced on its devices, most devices first: where a rollback goes back to. */
  previous?: { deployment_id: string; name: string; version: string; devices: number }[];
  /** Names of the secret values stored with this Deploy (never the values). */
  secret_names?: string[];
  /** When an Uninstall removed this Deploy from its devices; rollback and retry are refused after. */
  uninstalled_at?: string | null;
  created_at: string;
  updated_at: string;
  devices?: DeploymentDevice[] | null;
};

export type UninstallDevice = { device_id: string; device_name: string; reason?: string | null };

export type UninstallPreview = {
  devices: UninstallDevice[];
  skipped: UninstallDevice[];
  blocked_code: string | null;
  blocked_reason: string | null;
};

export type UninstallResponse = { devices: UninstallDevice[]; skipped: UninstallDevice[] };

export type DeployedVersion = {
  deployment_id: string;
  artifact_id: string;
  name: string;
  version: string;
};

export type DeploymentPreview = {
  artifact: DeploymentArtifactBrief;
  kind: WorkloadKind;
  workload_key: string;
  spec: Record<string, unknown>;
  overrides: Record<string, unknown>;
  devices: {
    device_id: string;
    device_name: string;
    action: "install" | "skip";
    reason: string | null;
    current: DeployedVersion | null;
    /** The public address this device gets, when the Deploy publishes the app. */
    public_hostname?: string | null;
  }[];
  counts: { install: number; skip: number; total: number };
};

export type RollbackPreview = {
  groups: {
    previous_deployment_id: string;
    artifact: DeploymentArtifactBrief | null;
    device_ids: string[];
    device_names: string[];
  }[];
  skipped: { device_id: string; device_name: string; reason: string }[];
  blocked_code: string | null;
  blocked_reason: string | null;
};

export type RollbackResponse = {
  /** One Deploy per previous Deploy the devices ran; the largest group comes first. */
  deployments: Deployment[];
  /** Devices left as is because this Deploy was their first install. */
  skipped: { device_id: string; device_name: string; reason: string }[];
  /** Groups whose Deploy could not be created after an earlier group was; those devices did not roll back. */
  failed?: {
    previous_deployment_id: string;
    device_ids: string[];
    code: string;
    message: string;
  }[];
};

export type DeploymentListParams = {
  status?: string;
  artifact_id?: string;
  /** Every version of one artifact. */
  artifact_name?: string;
  /** Deploys that included this device. */
  device_id?: string;
  page?: number;
  page_size?: number;
};

export type DeploymentCreatePayload = {
  artifact_id: string;
  /** Settings on top of the artifact's install defaults (ports, env, ...). */
  overrides?: Record<string, unknown>;
  /** Environment values stored encrypted (single containers). */
  secrets?: Record<string, string>;
  /** Reuse the secret values stored with that Deploy; `secrets` add or replace. */
  secrets_from_deployment_id?: string | null;
  /** Names of those that are not taken over. */
  drop_secrets?: string[];
  name?: string | null;
  target: {
    device_ids?: string[];
    group_ids?: string[];
    device_type_ids?: string[];
  };
  rollout?: {
    strategy?: string;
    batch_size?: number | null;
    delay_seconds?: number | null;
    phases?: RolloutPhase[] | null;
    max_concurrent?: number | null;
    failure_threshold_percent?: number | null;
    pending_timeout_seconds?: number | null;
  };
  endpoint?: {
    /**
     * Empty: each device keeps its address or gets <app>-<public ID>. For several devices use
     * {public_id} (the public ID of each device): "shop-{public_id}.example.com".
     */
    hostname?: string | null;
    port: number;
    protocol?: string;
  } | null;
  /** Reinstall on devices that already run this version with these settings, instead of skipping them. */
  force?: boolean;
  /** False: leave the targeted groups' lists of apps as they are (they get this app by default). */
  save_to_groups?: boolean;
};

export type ApplicationEndpoint = {
  id: string;
  organization_id: string;
  device_id: string;
  deployment_id: string | null;
  device_software_id: string | null;
  workload_key: string | null;
  hostname: string;
  protocol: string;
  port: number;
  enabled: boolean;
  availability: string;
  /** HTTPS of the address; null when the platform does not check it. "delayed": failed, being retried. */
  certificate_status?: "ready" | "pending" | "delayed" | null;
  public_url: string;
  upstream_url: string | null;
  created_at: string;
  updated_at: string;
};

export type DeviceConnectivity = {
  device_id: string;
  organization_id: string;
  provider: string;
  wg_public_key: string | null;
  wg_address: string | null;
  status: string;
  last_handshake_at: string | null;
  connected: boolean;
  /** From recent evidence: the gateway's handshake, then the agent's check-in. */
  state?: "connected" | "reconnecting" | "offline" | "pending" | "revoked";
  agent_last_seen_at?: string | null;
  ssh_host_key_fingerprint?: string | null;
  /** "ca": short-lived certificates; "key": the shared gateway key. */
  ssh_auth?: "ca" | "key";
  last_ssh_ok_at?: string | null;
  last_ssh_error?: string | null;
  last_ssh_error_at?: string | null;
  server_address: string;
  ssh_user: string;
  ssh_port: number;
  revoked_at: string | null;
  created_at: string;
  updated_at: string;
};

export type ShellSession = {
  session_id: string;
  ticket: string;
  websocket_path: string;
  expires_at: string;
  device_id: string;
};

export type LogSourceKind = "journal" | "systemd" | "docker" | "file";

export type LogSource = {
  kind: LogSourceKind;
  name: string;
  state?: string | null;
  project?: string | null;
  size?: number | null;
};

export type LogSources = {
  sources: LogSource[];
  /** Keys of MeteorCloud workloads: "systemd:<unit>", "docker:<name>", "compose:<project>". */
  deployed: string[];
  /** When the device last listed its sources (listings are reused for about 30 s). */
  listed_at: string | null;
  /** Only deployed workloads are shown; system logs need terminal access. */
  restricted: boolean;
};

export type LogSessionRequest = {
  kind: LogSourceKind;
  name: string;
  /** Compose project of a docker container; the device checks the container belongs to it. */
  project: string | null;
  lines: number;
  since: "15m" | "1h" | "6h" | "24h" | "7d" | null;
  grep: string | null;
  follow: boolean;
};

/** The Deploy a workload points at and the artifact version it installs. */
export type DeploySummary = {
  deployment_id: string;
  deployment_name: string | null;
  artifact_id: string;
  name: string;
  version: string;
  kind: WorkloadKind;
  /** When that Deploy was made. */
  deployed_at?: string | null;
  /** The MeteorHub app it is an install of. */
  hub_app?: string | null;
};

export type DeviceSoftware = {
  id: string;
  organization_id: string;
  device_id: string;
  workload_key: string;
  kind: WorkloadKind;
  desired_deployment_id: string | null;
  desired_revision: number;
  desired_spec: Record<string, unknown>;
  desired: DeploySummary | null;
  installed_deployment_id: string | null;
  installed_version: string | null;
  installed: DeploySummary | null;
  /** The newest version of the deployed artifact when it is not the deployed one; absent from older servers. */
  newer?: { artifact_id: string; version: string } | null;
  /** The device had another Deploy of it before: Roll back may have something to go back to. */
  has_previous?: boolean;
  /** The Deploy that Uninstall acts on. */
  uninstall_deployment_id?: string | null;
  health: string;
  sync_status: string;
  progress_percent: number;
  /** OS updates: downloading, installing, rebooting, verifying or rolling_back while the update runs. */
  phase?: string | null;
  /** What it takes on the device's disk; null until measured, absent from older servers. */
  disk?: { images: number; data: number; logs: number } | null;
  attempt_count: number;
  last_error: string | null;
  /** A user stopped it from the console; absent from older servers. */
  stopped_by_user?: boolean;
  reported_at: string | null;
  created_at: string;
  updated_at: string;
};

export type Artifact = {
  id: string;
  organization_id: string;
  /** Device types the artifact is for; none means not hardware-specific. */
  device_type_ids?: string[];
  /** The only device type, or null with none or several. Prefer `device_type_ids`. */
  device_type_id: string | null;
  name: string;
  version: string;
  kind: ArtifactKind;
  source?: ArtifactSource;
  /** Install defaults (docker, docker_compose); null when none were given. */
  spec?: Record<string, unknown> | null;
  description: string | null;
  /** Null for image artifacts, which have no file. */
  file_name: string | null;
  content_type: string | null;
  size_bytes: number;
  checksum_sha256: string | null;
  /** Image artifacts: "registry/repository:tag" and its sha256 manifest digest. */
  image_ref?: string | null;
  image_digest?: string | null;
  /** Registry images: the tag was pushed again with other content; this version stays deployable. */
  tag_moved_at?: string | null;
  metadata: Record<string, unknown>;
  created_by_user_id: string | null;
  created_at: string;
  updated_at: string;
  /** Deploys that installed this version; a deployed version is kept for history and rollbacks. */
  deployment_count?: number;
  /** Devices that have this version installed now. */
  device_count?: number;
  /** OS images only: listed and downloadable without login in Meteor Imager. */
  published?: boolean;
};

export type ArtifactListParams = {
  kind?: ArtifactKind;
  source?: ArtifactSource;
  device_type_id?: string;
  version?: string;
  /** Match `version` exactly instead of as a substring. */
  version_exact?: boolean;
  search?: string;
  /** Exact name, case-insensitive: with kind, the versions of one artifact. */
  name?: string;
  page?: number;
  page_size?: number;
};

/** All versions of one artifact (same kind and name), summarized by the newest upload. */
export type ArtifactPackage = {
  name: string;
  kind: ArtifactKind;
  latest: Artifact;
  /** Versions that match the list's filters (a device type filter counts only its versions). */
  version_count: number;
  /** Every version, whatever the filters: what deleting the artifact removes. */
  all_version_count: number;
  /** Devices that have any version installed now. */
  device_count: number;
};

export type ArtifactPackageListParams = {
  kind?: ArtifactKind;
  device_type_id?: string;
  /** Only the versions that this device's type can run. */
  device_id?: string;
  search?: string;
  /** Exact name (case-insensitive): one artifact per kind. */
  name?: string;
  page?: number;
  page_size?: number;
};

export type RegistrationToken = {
  id: string;
  organization_id: string;
  name: string;
  token_prefix: string;
  device_type_id: string | null;
  device_group_id: string | null;
  expires_at: string | null;
  max_uses: number | null;
  use_count: number;
  revoked_at: string | null;
  created_by_user_id: string;
  created_at: string;
  updated_at: string;
};

export type RegistrationTokenWithSecret = RegistrationToken & {
  token: string;
};

export type Device = {
  id: string;
  organization_id: string;
  name: string;
  /** Names the device in app addresses: <name>-<public ID>.<apps domain>. */
  public_id: string;
  device_type_id: string | null;
  device_group_id: string | null;
  is_enabled: boolean;
  status: ConnectivityStatus;
  serial_number: string | null;
  mac_addresses: string[];
  hostname: string | null;
  os_name: string | null;
  os_version: string | null;
  kernel_version: string | null;
  architecture: string | null;
  cpu_model: string | null;
  cpu_cores: number | null;
  memory_mb: number | null;
  local_ip: string | null;
  /** meteor-<public ID>.local; older servers leave it out. */
  local_name?: string | null;
  /** <public ID>.<LAN_DNS_ZONE>, or null when the server has no zone. */
  lan_dns_name?: string | null;
  agent_version: string | null;
  labels: Record<string, unknown>;
  metadata: Record<string, unknown>;
  credential_prefix: string | null;
  last_seen_at: string | null;
  registered_at: string | null;
  /** Until when this hardware may register again without its device token; null = not allowed. */
  reregistration_allowed_until?: string | null;
  created_at: string;
  updated_at: string;
  mqtt_configured: boolean;
  mqtt_status: "online" | "offline" | null;
  mqtt_status_at: string | null;
  mqtt_metrics: Record<string, unknown> | null;
  mqtt_metrics_at: string | null;
};

export type DeviceCredential = {
  device_id: string;
  token: string;
  credential_prefix: string;
};

export type Page<T> = {
  items: T[];
  total: number;
  page: number;
  page_size: number;
};

export type DeviceListParams = {
  search?: string;
  /** Exact name, ignoring case. */
  name?: string;
  device_type_id?: string;
  device_group_id?: string;
  architecture?: string;
  enabled?: boolean;
  status?: ConnectivityStatus;
  sort?: "name" | "last_seen_at" | "created_at" | "registered_at";
  order?: "asc" | "desc";
  page?: number;
  page_size?: number;
};

export type EnrollmentApiKey = {
  id: string;
  organization_id: string;
  name: string;
  key_prefix: string;
  expires_at: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
  created_by_user_id: string;
  created_at: string;
  updated_at: string;
  /** Approves matching requests from this key without a person; null when off. */
  auto_approve_rule?: EnrollmentAutoApproveRuleState | null;
};

export type EnrollmentAutoApproveRule = {
  device_type_id?: string | null;
  device_group_id?: string | null;
  /** Serial numbers and MAC addresses; empty means any device (then max_devices is required). */
  allowlist?: string[];
  max_devices?: number | null;
  until?: string | null;
};

export type EnrollmentAutoApproveRuleState = Required<EnrollmentAutoApproveRule> & {
  approved_count: number;
};

export type EnrollmentApiKeyWithSecret = EnrollmentApiKey & {
  api_key: string;
};

export type EnrollmentStatus = "pending" | "approved" | "rejected" | "expired";

export type DeviceEnrollmentRequest = {
  id: string;
  organization_id: string;
  status: EnrollmentStatus;
  claim_secret_prefix: string;
  requested_name: string | null;
  assigned_name: string | null;
  suggested_name?: string | null;
  /** Set when the suggestion is `<kind>-<name_suffix>`: the kind follows the device type picked at approval. */
  name_suffix?: string | null;
  /** Catalog device type that fits the board model the device reported. */
  suggested_device_type_id?: string | null;
  hardware_model?: string | null;
  device_type_id: string | null;
  device_group_id: string | null;
  serial_number: string | null;
  mac_addresses: string[];
  hostname: string | null;
  os_name: string | null;
  os_version: string | null;
  kernel_version: string | null;
  architecture: string | null;
  cpu_model: string | null;
  cpu_cores: number | null;
  memory_mb: number | null;
  reviewed_by_user_id: string | null;
  reviewed_at: string | null;
  rejection_reason: string | null;
  /** Approved by the enrollment key's auto-approve rule rather than by a person. */
  auto_approved?: boolean;
  claimed_at: string | null;
  device_id: string | null;
  enrollment_key_id: string | null;
  enrollment_key_name: string | null;
  enrollment_key_prefix: string | null;
  expires_at: string | null;
  created_at: string;
  updated_at: string;
};

export type EnrollmentBulkResult = {
  updated: DeviceEnrollmentRequest[];
  skipped: { request_id: string; reason: "not_found" | "not_pending" }[];
};
