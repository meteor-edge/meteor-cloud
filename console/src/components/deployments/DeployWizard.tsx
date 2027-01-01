import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import {
  createArtifactVersion,
  createDeployment,
  listDeviceGroups,
  listEndpoints,
  getAppPage,
  getArtifact,
  getDeployment,
  listArtifacts,
  listDevices,
  listRunningDevices,
  previewDeployment,
  type Deployment,
  type DeploymentCreatePayload,
  type Device,
  type RolloutPhase,
  type AppSetting,
} from "@/api/fleet";
import {
  deployableOf,
  deployedArtifactLabel,
  type Deployable,
} from "@/components/deployments/deployLinks";
import {
  buildSettings,
  settingsForm,
  requiredSecrets,
  supportsSecrets,
  type SettingsForm,
} from "@/components/deployments/deploySettings";
import { AppSettingsFields } from "@/components/workloads/AppSettingsFields";
import {
  settingsProblem,
  withPageDefaults,
  withSettingDefaults,
} from "@/components/workloads/appSettings";
import { WorkloadSettingsFields } from "@/components/workloads/WorkloadSettingsFields";
import {
  hasVersionNumber,
  nextFreeVersion,
  versionTaken,
} from "@/components/artifacts/artifactTypes";
import { ApiError } from "@/api/http";
import { AppAddressPicker } from "@/components/fleet/AppAddressPicker";
import { DevicePicker } from "@/components/fleet/DevicePicker";
import { GroupAddressPicker, type GroupAddress } from "@/components/deployments/GroupAddressPicker";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  checkEndpointPort,
  existingEndpointFor,
  publishablePorts,
  suggestedEndpointPort,
} from "@/components/deployments/ports";
import { Loading } from "@/components/ui/loading";
import { agentCapabilities, supportsDeployKind } from "@/lib/agentCapabilities";
import { skipsOsUpdate } from "@/lib/osUpdate";
import { parseYamlObject, toYaml } from "@/lib/yaml";

const NO_SETTINGS: AppSetting[] = [];

const KIND_LABELS: Record<string, string> = {
  systemd: "systemd service",
  docker: "Container",
  docker_compose: "Multi-container",
  os_update: "OS update",
};

const KIND_CAPABILITY: Record<string, string> = {
  systemd: "systemd",
  docker: "docker",
  docker_compose: "docker_compose",
};

type Strategy = "immediate" | "batched" | "phased";

const STRATEGIES: { value: Strategy; label: string; hint: string }[] = [
  {
    value: "immediate",
    label: "Immediate",
    hint: "All selected devices get the new version at once. Fastest, but a bad version hits every device together.",
  },
  {
    value: "batched",
    label: "Batched",
    hint: "Opens a fixed number of devices at a time; the next batch starts when the current one finishes. Use for paced waves without a failure budget.",
  },
  {
    value: "phased",
    label: "Phased",
    hint: "Canary first, then larger shares after a soak delay. Pauses automatically if too many fail. Prefer for production fleets.",
  },
];

const PHASED_PRESETS: Record<string, { label: string; hint: string; phases: RolloutPhase[] }> = {
  canary: {
    label: "Canary 1, then all",
    hint: "One device installs first. If it succeeds, every other device follows after a 1 hour soak. Good for small fleets (up to ~10 devices).",
    phases: [{ count: 1 }, { percent: 100, delay_seconds: 3600 }],
  },
  tiered: {
    label: "1 / 10% / 100%",
    hint: "One canary device, then 10% of the targets after a 1 hour soak, then everyone after another 24 hours. Each step only starts if the failure % stays under the limit. Good for 10+ devices.",
    phases: [
      { count: 1 },
      { percent: 10, delay_seconds: 3600 },
      { percent: 100, delay_seconds: 86400 },
    ],
  },
};

const DEFAULT_BATCH_SIZE = "5";
// Only binds when a phase holds more devices than this; caps parallel artifact downloads.
const DEFAULT_MAX_CONCURRENT = "50";

const NUMBER_OR_NULL = (value: unknown): number | null => {
  if (value == null) {
    return null;
  }
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) {
    throw new Error(`Expected a number, got ${JSON.stringify(value)}.`);
  }
  return parsed;
};

type DeployWizardProps = {
  token: string;
  organizationId: string;
  /** Artifact version to preselect (the Deploy button of an artifact). */
  initialArtifactId?: string | null;
  initialDeviceId?: string | null;
  /** Start from an earlier Deploy: its artifact version, settings, secrets and targets ("Deploy again"). */
  fromDeploymentId?: string | null;
  /** Said above the steps, such as "Saved version 4": where the user came from. */
  notice?: string | null;
  onClose: () => void;
  onCreated: (deploymentId: string) => void;
};

export function DeployWizard({
  token,
  organizationId,
  initialArtifactId = null,
  initialDeviceId = null,
  fromDeploymentId = null,
  notice = null,
  onClose,
  onCreated,
}: DeployWizardProps) {
  const [mode, setMode] = useState<"wizard" | "yaml">("wizard");
  const [step, setStep] = useState(1);
  const [artifactId, setArtifactId] = useState(initialArtifactId ?? "");
  const [deviceIds, setDeviceIds] = useState<string[]>(initialDeviceId ? [initialDeviceId] : []);
  const [pickedDevices, setPickedDevices] = useState<Map<string, Device>>(() => new Map());
  const [groupIds, setGroupIds] = useState<string[]>([]);
  // Device-type targets of an earlier Deploy: the guided steps cannot pick them, but they are kept.
  const [deviceTypeIds, setDeviceTypeIds] = useState<string[]>([]);
  const [name, setName] = useState("");
  // A version without a number ("latest") gets one before it is deployed; null: the suggestion.
  const [typedVersion, setTypedVersion] = useState<string | null>(null);
  const madeVersion = useRef<{ from: string; version: string; id: string } | null>(null);
  const [strategy, setStrategy] = useState<Strategy>("immediate");
  const [batchSize, setBatchSize] = useState(DEFAULT_BATCH_SIZE);
  const [preset, setPreset] = useState("canary");
  // The phases of an earlier Deploy ("Deploy again"), offered as the "source" preset.
  const [sourcePhases, setSourcePhases] = useState<RolloutPhase[] | null>(null);
  const [failureThreshold, setFailureThreshold] = useState("10");
  const [maxConcurrent, setMaxConcurrent] = useState(DEFAULT_MAX_CONCURRENT);
  const [pendingTimeout, setPendingTimeout] = useState("86400");
  const [force, setForce] = useState(false);
  const [saveToGroups, setSaveToGroups] = useState(true);
  const [publish, setPublish] = useState(false);
  // The workload whose existing address already ticked Publish (once, so a user's untick stays).
  const [publishFollowed, setPublishFollowed] = useState<string | null>(null);
  const [endpointHostname, setEndpointHostname] = useState<string | null>(null);
  const [endpointPort, setEndpointPort] = useState("");
  const [groupAddress, setGroupAddress] = useState<GroupAddress>({ ready: false, hostname: null });
  // "Map a port" for a container that maps none: device port → container port.
  const [mapContainerPort, setMapContainerPort] = useState("80");
  const [settings, setSettings] = useState<SettingsForm>(settingsForm("docker", {}));
  // Settings carried over from an earlier Deploy, applied on top of the version's defaults.
  const [baseOverrides, setBaseOverrides] = useState<Record<string, unknown>>({});
  const [secretsFrom, setSecretsFrom] = useState<{ id: string; names: string[] } | null>(null);
  const [copiedFrom, setCopiedFrom] = useState<string | null>(null);
  const [yamlText, setYamlText] = useState(
    [
      "artifact_id: ",
      "# Settings on top of the artifact's defaults, e.g. env: {LOG_LEVEL: debug}",
      "overrides: {}",
      "name: null",
      "target:",
      "  device_ids: []",
      "  group_ids: []",
      "rollout:",
      "  strategy: immediate",
    ].join("\n"),
  );
  // Once edited by hand, the YAML is kept until the user fills it from the wizard again.
  const [yamlEdited, setYamlEdited] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const fromQuery = useQuery({
    queryKey: ["deployment", organizationId, fromDeploymentId, token],
    queryFn: () => getDeployment(token, organizationId, fromDeploymentId!),
    enabled: Boolean(fromDeploymentId),
  });
  const artifactsQuery = useQuery({
    queryKey: ["artifacts", organizationId, "deploy-wizard", token],
    // Only kinds a device installs as a workload can be deployed.
    queryFn: async () => {
      const pages = await Promise.all(
        (["docker", "docker_compose", "os_update"] as const).map((kind) =>
          listArtifacts(token, organizationId, { kind, page_size: 100 }),
        ),
      );
      return pages
        .flatMap((page) => page.items)
        .map(deployableOf)
        .filter((item): item is Deployable => item !== null);
    },
  });
  const devicesQuery = useQuery({
    queryKey: ["devices", organizationId, "deploy-wizard", token],
    queryFn: () => listDevices(token, organizationId, { page_size: 100, enabled: true }),
  });
  const groupsQuery = useQuery({
    queryKey: ["device-groups", organizationId, "deploy-wizard", token],
    queryFn: () => listDeviceGroups(token, organizationId),
  });

  // A version older than the first 100: load it by its id.
  const sourceArtifactId = initialArtifactId ?? fromQuery.data?.artifact_id ?? null;
  const sourceMissing = Boolean(
    sourceArtifactId &&
    artifactsQuery.data &&
    !artifactsQuery.data.some((item) => item.id === sourceArtifactId),
  );
  const sourceArtifactQuery = useQuery({
    queryKey: ["artifact", organizationId, sourceArtifactId, token],
    queryFn: () => getArtifact(token, organizationId, sourceArtifactId!),
    enabled: sourceMissing,
  });
  const deployables = useMemo(() => {
    const list = artifactsQuery.data ?? [];
    const extra = sourceArtifactQuery.data ? deployableOf(sourceArtifactQuery.data) : null;
    return extra && !list.some((item) => item.id === extra.id) ? [...list, extra] : list;
  }, [artifactsQuery.data, sourceArtifactQuery.data]);
  // One group per artifact, newest version first (the list comes newest first).
  const deployableGroups = useMemo(() => {
    const byName = new Map<string, Deployable[]>();
    for (const item of deployables) {
      const key = `${item.name} · ${KIND_LABELS[item.kind] ?? item.kind}`;
      byName.set(key, [...(byName.get(key) ?? []), item]);
    }
    return [...byName.entries()];
  }, [deployables]);
  const selected: Deployable | undefined = useMemo(
    () => deployables.find((item) => item.id === artifactId),
    [deployables, artifactId],
  );
  // An image tag like "latest" says nothing about what runs: the Deploy saves it as a numbered
  // version first (same image), suggested from the artifact's newest number and never a duplicate.
  const siblingVersions = useMemo(
    () =>
      selected
        ? deployables
            .filter((item) => item.kind === selected.kind && item.name === selected.name)
            .map((item) => item.version)
        : [],
    [deployables, selected],
  );
  const needsNumber = Boolean(selected && !hasVersionNumber(selected.version));
  const versionNumber = (typedVersion ?? nextFreeVersion(siblingVersions)).trim();
  const versionProblem = !needsNumber
    ? null
    : !versionNumber
      ? "Enter a version number."
      : !hasVersionNumber(versionNumber)
        ? "The version needs a number, e.g. 1.0.4."
        : versionTaken(versionNumber, siblingVersions)
          ? `${selected!.name} ${versionNumber} already exists. Choose another number.`
          : null;
  const shownVersion = selected ? (needsNumber ? versionNumber : selected.version) : "";

  // A new version starts from its own install defaults.
  const selectedId = selected?.id;
  // The app's own questions and web page, from its page. Without them the form asks by variable.
  const pageQuery = useQuery({
    queryKey: ["app-page", organizationId, selectedId, token],
    queryFn: () => getAppPage(token, organizationId, selectedId!),
    enabled: selected?.kind === "docker" || selected?.kind === "docker_compose",
  });
  // Going on without them would leave out required values.
  const pageMissing = pageQuery.isError && !pageQuery.data;
  const appSettings = pageQuery.data?.settings ?? NO_SETTINGS;
  // What the form was last filled for, until the user changes something in it.
  const filledFor = useRef<unknown[]>([]);
  const edited = useRef(false);
  const asked = useRef<AppSetting[]>([]);
  function editSettings(next: SettingsForm) {
    edited.current = true;
    setSettings(next);
  }
  useEffect(() => {
    const source = [selectedId, baseOverrides, secretsFrom];
    const before = asked.current;
    asked.current = appSettings;
    if (edited.current && source.every((part, at) => part === filledFor.current[at])) {
      // The app page was loaded again and has other settings: what was typed stays, and only the
      // new ones start with their defaults.
      setSettings((current) => {
        const names = [...current.workload.env.map((row) => row.key), ...before.map((s) => s.name)];
        const known = Object.fromEntries(names.map((name) => [name, true]));
        return { ...current, workload: withSettingDefaults(current.workload, appSettings, known) };
      });
      return;
    }
    edited.current = false;
    filledFor.current = source;
    if (selected) {
      const form = settingsForm(
        selected.kind,
        selected.spec,
        baseOverrides,
        secretsFrom?.names ?? [],
      );
      setSettings({
        ...form,
        workload: withSettingDefaults(
          form.workload,
          appSettings,
          (baseOverrides.env as Record<string, unknown> | undefined) ?? {},
        ),
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId, baseOverrides, secretsFrom, appSettings]);

  /** Carry over an earlier Deploy's settings and secrets (not its version). */
  function copySettingsFrom(source: Deployment) {
    setBaseOverrides(source.overrides ?? {});
    setSecretsFrom(
      source.secret_names?.length ? { id: source.id, names: source.secret_names } : null,
    );
    setCopiedFrom(source.name || deployedArtifactLabel(source));
  }

  const [prefilled, setPrefilled] = useState(false);
  useEffect(() => {
    const source = fromQuery.data;
    if (!source || prefilled) return;
    setPrefilled(true);
    if (!initialArtifactId) setArtifactId(source.artifact_id);
    const target = source.target as {
      device_ids?: string[];
      group_ids?: string[];
      device_type_ids?: string[];
    };
    if (initialDeviceId) {
      // "Update" on a device page: that device only, with the settings of its current Deploy.
      setDeviceIds([initialDeviceId]);
      setGroupIds([]);
      setDeviceTypeIds([]);
    } else {
      setDeviceIds(target.device_ids ?? []);
      setGroupIds(target.group_ids ?? []);
      setDeviceTypeIds(target.device_type_ids ?? []);
    }
    // The whole rollout, not only its strategy: a smaller batch or slower phases stay as they were.
    const rollout = source.rollout;
    const previous = rollout.strategy;
    if (STRATEGIES.some((item) => item.value === previous)) setStrategy(previous as Strategy);
    if (rollout.batch_size) setBatchSize(String(rollout.batch_size));
    if (rollout.phases?.length) {
      setSourcePhases(rollout.phases);
      setPreset("source");
    }
    const text = (value: number | null | undefined) => (value == null ? "" : String(value));
    if (previous === "phased") {
      setFailureThreshold(text(rollout.failure_threshold_percent));
      setMaxConcurrent(text(rollout.max_concurrent));
      setPendingTimeout(text(rollout.pending_timeout_seconds));
    }
    copySettingsFrom(source);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fromQuery.data, prefilled]);

  const [runningNote, setRunningNote] = useState<string | null>(null);
  // Set when the settings of the artifact's last Deploy were copied without asking (see below).
  const [autoNote, setAutoNote] = useState<string | null>(null);
  // The artifact (name and kind) whose last Deploy was looked up: once per artifact, not per version.
  const autoCopiedFor = useRef<string | null>(null);
  const targetsRef = useRef({ deviceIds, groupIds, deviceTypeIds });
  targetsRef.current = { deviceIds, groupIds, deviceTypeIds };

  // Picking an artifact that is already deployed starts from the settings of its newest Deploy
  // (on the chosen devices, if any), so a new version only needs Next. "Deploy again" and
  // "Update" (fromDeploymentId) bring their own.
  useEffect(() => {
    if (!selected || fromDeploymentId) return;
    const key = `${selected.kind}:${selected.name.toLowerCase()}`;
    if (autoCopiedFor.current === key) return;
    autoCopiedFor.current = key;
    const started = selected;
    void (async () => {
      try {
        const rows = (await listRunningDevices(token, organizationId, started.id)) ?? [];
        const { deviceIds: chosen, groupIds: groups, deviceTypeIds: types } = targetsRef.current;
        const relevant = chosen.length
          ? rows.filter((row) => chosen.includes(row.device_id))
          : rows;
        if (relevant.length === 0) return;
        const newest = await getDeployment(token, organizationId, relevant[0].deployment_id);
        if (autoCopiedFor.current !== key) return;
        copySettingsFrom(newest);
        const label = newest.name || deployedArtifactLabel(newest);
        const current = targetsRef.current;
        const noTargets =
          current.deviceIds.length + current.groupIds.length + current.deviceTypeIds.length === 0 &&
          chosen.length + groups.length + types.length === 0;
        if (noTargets) {
          const devicesOfNewest = [
            ...new Set(
              relevant.filter((row) => row.deployment_id === newest.id).map((row) => row.device_id),
            ),
          ];
          setDeviceIds(devicesOfNewest);
          setAutoNote(
            `Settings and ${devicesOfNewest.length} device(s) copied from ${label}. Change them in the next steps, or just press Next.`,
          );
        } else {
          setAutoNote(
            `Settings copied from ${label}. Change them in the next step, or just press Next.`,
          );
        }
      } catch {
        // Nothing copied: the artifact's own defaults stay, as before.
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected?.id, fromDeploymentId]);
  // The artifact version now selected, read after each request of the lookup below.
  const selectedRef = useRef<string | undefined>(undefined);
  selectedRef.current = selected?.id;
  async function selectRunningDevices() {
    if (!selected) return;
    const started = selected;
    setRunningNote(null);
    try {
      const rows = await listRunningDevices(token, organizationId, started.id);
      if (selectedRef.current !== started.id) return;
      if (rows.length === 0) {
        setRunningNote(`No device runs ${started.name} yet.`);
        return;
      }
      // One Deploy has one set of settings: take the devices on the newest Deploy (rows come
      // newest first) and name the others, so nobody gets settings that are not theirs.
      const newestId = rows[0].deployment_id;
      const same = rows.filter((row) => row.deployment_id === newestId);
      const others = rows.filter((row) => row.deployment_id !== newestId);
      // Settings first: if this fails, the targets and settings stay as they were.
      const newest = await getDeployment(token, organizationId, newestId);
      if (selectedRef.current !== started.id) return;
      setDeviceIds([...new Set(same.map((row) => row.device_id))]);
      setGroupIds([]);
      setDeviceTypeIds([]);
      setEndpointHostname(null);
      copySettingsFrom(newest);
      const versions = [...new Set(same.map((row) => row.version))].join(", ");
      const label = newest.name || deployedArtifactLabel(newest);
      const rest = others.length
        ? ` ${new Set(others.map((row) => row.device_id)).size} other device(s) (${[...new Set(others.map((row) => row.device_name))].join(", ")}) run other settings: deploy them from their own Deploy with Deploy again.`
        : "";
      setRunningNote(
        `Selected ${new Set(same.map((row) => row.device_id)).size} device(s) running ${started.name} ${versions}; settings copied from ${label}.${rest}`,
      );
    } catch (err) {
      if (selectedRef.current !== started.id) return;
      setRunningNote(err instanceof ApiError ? err.message : "Could not list the devices.");
    }
  }
  const settingsResult = useMemo(() => {
    if (!selected) return { overrides: {}, secrets: {}, error: null as string | null };
    try {
      const problem = settingsProblem(settings.workload, appSettings);
      if (problem) throw new Error(problem);
      return {
        ...buildSettings(
          selected.kind,
          withPageDefaults(selected.spec, appSettings),
          settings,
          appSettings.some((setting) => setting.default),
        ),
        error: null,
      };
    } catch (err) {
      return {
        overrides: {},
        secrets: {},
        error: err instanceof Error ? err.message : "Invalid settings.",
      };
    }
  }, [selected, settings, appSettings]);
  const unlabelledSecrets = selected
    ? requiredSecrets(selected.kind, selected.spec).filter(
        (secret) => !appSettings.some((setting) => setting.name === secret),
      )
    : [];
  const workloadFields = selected && (
    <WorkloadSettingsFields
      // A new version starts the fields again (Advanced opens when it is used).
      key={selected.id}
      kind={selected.kind}
      idPrefix="deploy"
      value={settings.workload}
      onChange={(workload) => editSettings({ ...settings, workload })}
      knownPorts={Array.isArray(selected.spec.ports) ? selected.spec.ports.map(String) : []}
      lockStoredSecrets
      requiredSecrets={unlabelledSecrets}
      askedElsewhere={appSettings.map((setting) => setting.name)}
    />
  );
  // Publish checks the ports devices will actually get: artifact defaults + this Deploy's overrides.
  const installWorkload = useMemo(() => {
    if (!selected) return undefined;
    return { kind: selected.kind, spec: { ...selected.spec, ...settingsResult.overrides } };
  }, [selected, settingsResult.overrides]);
  // The first page of devices plus every device picked from the list, for the skip checks.
  const devices = useMemo(() => {
    const byId = new Map(pickedDevices);
    for (const device of devicesQuery.data?.items ?? []) byId.set(device.id, device);
    return [...byId.values()];
  }, [devicesQuery.data, pickedDevices]);
  const groups = groupsQuery.data ?? [];

  const skippedDevices = useMemo(() => {
    if (!selected || deviceIds.length === 0) {
      return [];
    }
    const capKey = KIND_CAPABILITY[selected.kind];
    return devices.filter((device) => {
      if (!deviceIds.includes(device.id)) {
        return false;
      }
      // OS updates: the same checks as the API (engine, board, agent version, an update in progress).
      if (selected.kind === "os_update") {
        return skipsOsUpdate(device, selected.spec);
      }
      // The agent's code cannot install this kind (the API skips it too).
      if (!supportsDeployKind(agentCapabilities(device), selected.kind)) {
        return true;
      }
      if (!capKey) {
        return false;
      }
      const caps = device.metadata?.capabilities;
      if (!caps || typeof caps !== "object" || Array.isArray(caps)) {
        return false;
      }
      const record = caps as Record<string, unknown>;
      if (!(capKey in record)) {
        return false;
      }
      return record[capKey] === false;
    });
  }, [selected, deviceIds, devices]);

  const singleDevice = deviceIds.length === 1 && groupIds.length === 0;
  // Only containers declare a port to route to: OS updates are never published.
  const publishableKind = selected?.kind === "docker" || selected?.kind === "docker_compose";
  const hasTargets = deviceIds.length + groupIds.length + deviceTypeIds.length > 0;
  // One device: pick its address. Several (or a group): one name, and each device adds its public ID.
  const canPublish = hasTargets && publishableKind;
  const endpointsQuery = useQuery({
    queryKey: ["endpoints", organizationId, deviceIds[0], token],
    queryFn: () => listEndpoints(token, organizationId, deviceIds[0]),
    // Also before Publish is ticked: an app that is already public starts ticked.
    enabled: canPublish && singleDevice,
  });
  const deviceEndpoints = singleDevice ? (endpointsQuery.data ?? []) : [];
  // Redeploying an app that is already public keeps its address (the API reuses it too).
  const currentEndpoint = existingEndpointFor(installWorkload, deviceEndpoints);
  const currentKey = currentEndpoint?.workload_key ?? null;
  useEffect(() => {
    // An update of a published app: keep it published on the port it has, unless changed here.
    if (!currentEndpoint || !currentKey || publishFollowed === currentKey) return;
    setPublishFollowed(currentKey);
    setPublish(true);
    setEndpointPort(String(currentEndpoint.port));
  }, [currentEndpoint, currentKey, publishFollowed]);
  const effectiveHostname = currentEndpoint?.hostname ?? endpointHostname;
  const portCheck = endpointPort.trim()
    ? checkEndpointPort(installWorkload, Number(endpointPort), deviceEndpoints)
    : null;
  const appPorts = publishablePorts(installWorkload);

  /** Add "device port:container port" to the container's settings, and publish that device port. */
  function mapPort(hostPort: string, containerPort: string) {
    editSettings({
      ...settings,
      workload: {
        ...settings.workload,
        ports: [...settings.workload.ports, { host: hostPort, container: containerPort }],
      },
    });
    setEndpointPort(hostPort);
  }

  function toggleId(list: string[], id: string, setList: (next: string[]) => void) {
    setList(list.includes(id) ? list.filter((value) => value !== id) : [...list, id]);
  }

  function buildRollout(): DeploymentCreatePayload["rollout"] {
    if (strategy === "batched") {
      const size = batchSize.trim() ? Number(batchSize) : null;
      return size && size > 0
        ? { strategy: "batched", batch_size: size }
        : { strategy: "immediate" };
    }
    if (strategy === "phased") {
      return {
        strategy: "phased",
        phases: preset === "source" && sourcePhases ? sourcePhases : PHASED_PRESETS[preset].phases,
        ...(failureThreshold.trim() ? { failure_threshold_percent: Number(failureThreshold) } : {}),
        ...(maxConcurrent.trim() ? { max_concurrent: Number(maxConcurrent) } : {}),
        ...(pendingTimeout.trim() ? { pending_timeout_seconds: Number(pendingTimeout) } : {}),
      };
    }
    return { strategy: "immediate" };
  }

  // Secrets of the earlier Deploy whose row was removed, or is a plain value now.
  const droppedSecrets = (secretsFrom?.names ?? []).filter(
    (secret) => !settings.workload.env.some((row) => row.secret && row.key === secret),
  );

  // An OS update is not an app of the group.
  const canSaveToGroups = groupIds.length > 0 && selected?.kind !== "os_update";

  function buildPayload(): DeploymentCreatePayload {
    const rollout = buildRollout();
    const port = endpointPort.trim() ? Number(endpointPort) : null;
    return {
      artifact_id: artifactId,
      ...(Object.keys(settingsResult.overrides).length
        ? { overrides: settingsResult.overrides }
        : {}),
      ...(Object.keys(settingsResult.secrets).length ? { secrets: settingsResult.secrets } : {}),
      ...(secretsFrom && selected && supportsSecrets(selected.kind)
        ? {
            secrets_from_deployment_id: secretsFrom.id,
            ...(droppedSecrets.length ? { drop_secrets: droppedSecrets } : {}),
          }
        : {}),
      name: name.trim() || null,
      target: {
        device_ids: deviceIds,
        group_ids: groupIds,
        ...(deviceTypeIds.length ? { device_type_ids: deviceTypeIds } : {}),
      },
      rollout,
      endpoint: !(canPublish && publish && port)
        ? null
        : singleDevice
          ? effectiveHostname
            ? { hostname: effectiveHostname, port, protocol: "http" }
            : null
          : groupAddress.ready
            ? { hostname: groupAddress.hostname, port, protocol: "http" }
            : null,
      force,
      ...(canSaveToGroups && !saveToGroups ? { save_to_groups: false } : {}),
    };
  }

  async function submitPayload(payload: DeploymentCreatePayload) {
    setSubmitting(true);
    setError(null);
    try {
      if (needsNumber && selected && payload.artifact_id === selected.id) {
        // Saved once: a retry after a failed Deploy reuses the version made the first time.
        const numbered =
          madeVersion.current?.from === selected.id && madeVersion.current.version === versionNumber
            ? madeVersion.current.id
            : (
                await createArtifactVersion(token, organizationId, selected.id, {
                  version: versionNumber,
                })
              ).id;
        madeVersion.current = { from: selected.id, version: versionNumber, id: numbered };
        payload = { ...payload, artifact_id: numbered };
      }
      const deployment = await createDeployment(token, organizationId, payload);
      onCreated(deployment.id);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not start the deployment.");
    } finally {
      setSubmitting(false);
    }
  }

  async function onDeploy() {
    if (!artifactId) {
      setError("Select an artifact version.");
      return;
    }
    if (versionProblem) {
      setError(versionProblem);
      setStep(1);
      return;
    }
    if (deviceIds.length === 0 && groupIds.length === 0 && deviceTypeIds.length === 0) {
      setError("Select at least one device or group.");
      return;
    }
    if (strategy === "batched" && !(Number(batchSize) > 0)) {
      setError("Enter a batch size.");
      return;
    }
    if (publish && canPublish) {
      if (!endpointPort.trim()) {
        setError("Enter the port the app listens on.");
        return;
      }
      if (portCheck?.level === "error") {
        setError(portCheck.message);
        return;
      }
      if (singleDevice ? !effectiveHostname : !groupAddress.ready) {
        setError("Choose an available public address.");
        return;
      }
      // Same trap as the API: the only selected device is capability-skipped → no publish target.
      if (
        deviceIds.length === 1 &&
        skippedDevices.length === 1 &&
        skippedDevices[0]?.id === deviceIds[0]
      ) {
        const device = skippedDevices[0];
        if (selected && !supportsDeployKind(agentCapabilities(device), selected.kind)) {
          // The runtime may be there; the agent itself cannot install this kind.
          setError(
            `The agent on ${device.name} cannot install this kind of software. Update meteorcli on the device (Manage device), then deploy again.`,
          );
          return;
        }
        const need = selected ? KIND_CAPABILITY[selected.kind] : "runtime";
        setError(
          `${device.name} reported no ${need} support. Install that runtime on the device, wait for a heartbeat, then deploy again.`,
        );
        return;
      }
    }
    await submitPayload(buildPayload());
  }

  async function onDeployYaml() {
    try {
      const raw = parseYamlObject(yamlText);
      const target = (raw.target as Record<string, unknown> | undefined) ?? {};
      const rolloutRaw = (raw.rollout as Record<string, unknown> | undefined) ?? {};
      // The API trims and lowercases the strategy; match it so phased fields are kept.
      const yamlStrategy = String(rolloutRaw.strategy ?? "immediate")
        .trim()
        .toLowerCase();
      const payload: DeploymentCreatePayload = {
        artifact_id: String(raw.artifact_id ?? ""),
        overrides:
          raw.overrides && typeof raw.overrides === "object" && !Array.isArray(raw.overrides)
            ? (raw.overrides as Record<string, unknown>)
            : {},
        ...(raw.secrets && typeof raw.secrets === "object" && !Array.isArray(raw.secrets)
          ? { secrets: raw.secrets as Record<string, string> }
          : {}),
        ...(raw.secrets_from_deployment_id
          ? { secrets_from_deployment_id: String(raw.secrets_from_deployment_id) }
          : {}),
        ...(Array.isArray(raw.drop_secrets) ? { drop_secrets: raw.drop_secrets.map(String) } : {}),
        name: raw.name == null ? null : String(raw.name),
        target: {
          device_ids: Array.isArray(target.device_ids) ? target.device_ids.map(String) : [],
          group_ids: Array.isArray(target.group_ids) ? target.group_ids.map(String) : [],
          device_type_ids: Array.isArray(target.device_type_ids)
            ? target.device_type_ids.map(String)
            : [],
        },
        rollout: {
          strategy: yamlStrategy,
          batch_size: NUMBER_OR_NULL(rolloutRaw.batch_size),
          delay_seconds: NUMBER_OR_NULL(rolloutRaw.delay_seconds),
          ...(yamlStrategy === "phased"
            ? {
                phases: Array.isArray(rolloutRaw.phases)
                  ? (rolloutRaw.phases as RolloutPhase[])
                  : null,
                max_concurrent: NUMBER_OR_NULL(rolloutRaw.max_concurrent),
                failure_threshold_percent: NUMBER_OR_NULL(rolloutRaw.failure_threshold_percent),
                pending_timeout_seconds: NUMBER_OR_NULL(rolloutRaw.pending_timeout_seconds),
              }
            : {}),
        },
        endpoint: (raw.endpoint as DeploymentCreatePayload["endpoint"]) ?? null,
        force: raw.force === true,
        ...(raw.save_to_groups === false ? { save_to_groups: false } : {}),
      };
      if (!payload.artifact_id) {
        setError("YAML must include artifact_id.");
        return;
      }
      await submitPayload(payload);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Invalid YAML.");
    }
  }

  // What the server would do with this Deploy, refreshed as the choices change.
  const previewPayload: DeploymentCreatePayload | null =
    step === 4 && !settingsResult.error
      ? (() => {
          const payload = buildPayload();
          // The preview also checks the public addresses, once the port looks right.
          return portCheck?.level === "error" ? { ...payload, endpoint: null } : payload;
        })()
      : null;
  const previewQuery = useQuery({
    queryKey: ["deploy-preview", organizationId, JSON.stringify(previewPayload), token],
    queryFn: () => previewDeployment(token, organizationId, previewPayload!),
    enabled: previewPayload !== null,
    retry: false,
  });
  const preview = previewQuery.data;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-overlay p-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="deploy-wizard-title"
        className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-lg border border-border bg-dialog p-6 shadow-lg"
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 id="deploy-wizard-title" className="text-xl font-semibold">
              Deploy
            </h2>
            <p className="mt-1 text-sm text-muted-foreground">
              Choose an artifact version and targets. Devices pick up desired software on the next
              heartbeat.
            </p>
          </div>
          <Button type="button" variant="outline" size="sm" onClick={onClose}>
            Close
          </Button>
        </div>

        {notice && (
          <p role="status" className="mt-3 rounded-md border border-border px-3 py-2 text-sm">
            {notice}
          </p>
        )}

        <div className="mt-4 flex gap-2">
          <Button
            type="button"
            size="sm"
            variant={mode === "wizard" ? "default" : "outline"}
            onClick={() => setMode("wizard")}
          >
            Wizard
          </Button>
          <Button
            type="button"
            size="sm"
            variant={mode === "yaml" ? "default" : "outline"}
            onClick={() => {
              // The YAML editor starts from what the wizard has chosen so far.
              if (mode === "wizard" && !yamlEdited) {
                setYamlText(toYaml(buildPayload()));
              }
              setMode("yaml");
            }}
          >
            Advanced YAML
          </Button>
        </div>

        {mode === "yaml" ? (
          <div className="mt-6 space-y-3">
            <label className="block text-sm font-medium" htmlFor="deploy-yaml">
              Deploy body (YAML)
            </label>
            <textarea
              id="deploy-yaml"
              className="min-h-[220px] w-full rounded-md border border-input bg-field px-3 py-2 font-mono text-sm"
              value={yamlText}
              onChange={(event) => {
                setYamlText(event.target.value);
                setYamlEdited(true);
              }}
              spellCheck={false}
            />
            {error && <p className="text-sm text-destructive">{error}</p>}
            <div className="flex justify-end gap-2 pt-2">
              <Button
                type="button"
                variant="outline"
                disabled={submitting}
                onClick={() => {
                  setYamlText(toYaml(buildPayload()));
                  setYamlEdited(false);
                }}
              >
                Fill from wizard
              </Button>
              <Button type="button" disabled={submitting} onClick={() => void onDeployYaml()}>
                {submitting ? "Deploying…" : "Deploy"}
              </Button>
            </div>
          </div>
        ) : (
          <>
            <div className="mt-4 flex gap-2 text-sm text-muted-foreground">
              <span className={step === 1 ? "font-medium text-foreground" : ""}>1. Artifact</span>
              <span aria-hidden>→</span>
              <span className={step === 2 ? "font-medium text-foreground" : ""}>2. Settings</span>
              <span aria-hidden>→</span>
              <span className={step === 3 ? "font-medium text-foreground" : ""}>3. Targets</span>
              <span aria-hidden>→</span>
              <span className={step === 4 ? "font-medium text-foreground" : ""}>4. Review</span>
            </div>

            {step === 1 && (
              <div className="mt-6 space-y-3">
                <label className="block text-sm font-medium" htmlFor="deploy-artifact">
                  Artifact version
                </label>
                <select
                  id="deploy-artifact"
                  className="h-10 w-full rounded-md border border-input bg-field px-3 text-sm"
                  value={artifactId}
                  onChange={(event) => {
                    setArtifactId(event.target.value);
                    setTypedVersion(null);
                    // The address was picked for the old version; step 3 picks a new one.
                    setEndpointHostname(null);
                  }}
                >
                  <option value="">Select an artifact version…</option>
                  {deployableGroups.map(([groupName, versions]) => (
                    <optgroup key={groupName} label={groupName}>
                      {versions.map((item, index) => (
                        <option key={item.id} value={item.id}>
                          {item.name} {item.version}
                          {index === 0 ? " (latest)" : ""}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </select>
                {needsNumber && selected && (
                  <div className="space-y-1 rounded-md border border-border bg-muted/30 p-3">
                    <label className="block text-sm font-medium" htmlFor="deploy-version-number">
                      Version number
                    </label>
                    <p className="text-xs text-muted-foreground">
                      &quot;{selected.version}&quot; is an image tag, not a version. This Deploy
                      saves the same image as {selected.name} {versionNumber || "…"}, so you can
                      tell versions apart and roll back to one.
                    </p>
                    <div className="flex items-center gap-2">
                      <Input
                        id="deploy-version-number"
                        className="max-w-[12rem] font-mono"
                        value={typedVersion ?? nextFreeVersion(siblingVersions)}
                        aria-invalid={Boolean(versionProblem)}
                        onChange={(event) => setTypedVersion(event.target.value)}
                      />
                      {typedVersion !== null && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          onClick={() => setTypedVersion(null)}
                        >
                          Use {nextFreeVersion(siblingVersions)}
                        </Button>
                      )}
                    </div>
                    {versionProblem && (
                      <p role="alert" className="text-xs text-destructive">
                        {versionProblem}
                      </p>
                    )}
                  </div>
                )}
                <Input
                  placeholder="Optional name for this deploy"
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                />
                {sourceMissing && sourceArtifactQuery.isLoading && (
                  <Loading size="sm" label="Loading the version of the earlier Deploy…" />
                )}
                {sourceMissing && sourceArtifactQuery.isError && (
                  <p className="text-sm text-destructive">
                    Could not load the version of the earlier Deploy.{" "}
                    <button
                      type="button"
                      className="underline"
                      onClick={() => void sourceArtifactQuery.refetch()}
                    >
                      Try again
                    </button>{" "}
                    or pick a version above.
                  </p>
                )}
                {autoNote && (
                  <p className="rounded-md bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                    {autoNote}
                  </p>
                )}
                {pageMissing && (
                  <p role="alert" className="text-sm text-destructive">
                    Could not load the settings this app asks for.{" "}
                    <button
                      type="button"
                      className="underline"
                      onClick={() => void pageQuery.refetch()}
                    >
                      Try again
                    </button>
                  </p>
                )}
                <div className="flex justify-end gap-2 pt-2">
                  <Button
                    type="button"
                    disabled={
                      !selected || Boolean(versionProblem) || pageQuery.isLoading || pageMissing
                    }
                    onClick={() => setStep(2)}
                  >
                    Next
                  </Button>
                </div>
              </div>
            )}

            {step === 2 && selected && (
              <div className="mt-6 space-y-4">
                <p className="text-sm text-muted-foreground">
                  Starts from the install defaults of {selected.name} {selected.version}
                  {copiedFrom ? `, with the settings of ${copiedFrom}` : ""}. Changes apply to this
                  Deploy only; the artifact stays as it is.
                </p>
                {secretsFrom && supportsSecrets(selected.kind) && (
                  <p className="rounded-md bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                    Secrets {secretsFrom.names.join(", ")} are reused from {copiedFrom}. Type a
                    value to replace one, or remove its row.
                  </p>
                )}
                {appSettings.length > 0 ? (
                  <>
                    <AppSettingsFields
                      settings={appSettings}
                      idPrefix="deploy"
                      value={settings.workload}
                      onChange={(workload) => editSettings({ ...settings, workload })}
                    />
                    <details
                      key={selected.id}
                      className="rounded-md border border-border p-3"
                      // A secret nobody labelled must be found.
                      open={unlabelledSecrets.length > 0 || undefined}
                    >
                      <summary className="cursor-pointer text-sm font-medium">
                        More settings
                      </summary>
                      <div className="mt-3">{workloadFields}</div>
                    </details>
                  </>
                ) : (
                  workloadFields
                )}
                <details className="rounded-md border border-border p-3">
                  <summary className="cursor-pointer text-sm font-medium">
                    Artifact defaults
                  </summary>
                  <pre className="mt-2 overflow-x-auto text-xs">
                    {JSON.stringify(selected.spec, null, 2)}
                  </pre>
                </details>
                {settingsResult.error && (
                  <p className="text-sm text-destructive">{settingsResult.error}</p>
                )}
                <div className="flex justify-between gap-2 pt-2">
                  <Button type="button" variant="outline" onClick={() => setStep(1)}>
                    Back
                  </Button>
                  <Button
                    type="button"
                    disabled={Boolean(settingsResult.error)}
                    onClick={() => setStep(3)}
                  >
                    Next
                  </Button>
                </div>
              </div>
            )}

            {step === 3 && (
              <div className="mt-6 space-y-6">
                {deviceTypeIds.length > 0 && (
                  <p className="rounded-md bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                    Also targets {deviceTypeIds.length} device type(s) from the earlier Deploy. Use
                    Advanced YAML to change them.
                  </p>
                )}
                {selected && (
                  <div className="space-y-1">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => void selectRunningDevices()}
                    >
                      Devices running {selected.name}
                    </Button>
                    <p className="text-xs text-muted-foreground">
                      Picks every device with a version of {selected.name} installed and keeps their
                      current settings: how you move them to a newer or a previous version.
                    </p>
                    {runningNote && <p className="text-xs">{runningNote}</p>}
                  </div>
                )}
                <div>
                  <p className="text-sm font-medium">Device groups</p>
                  <div className="mt-2 max-h-40 space-y-2 overflow-y-auto rounded-md border border-border p-3">
                    {groupsQuery.isLoading && <Loading size="sm" label="Loading groups…" />}
                    {!groupsQuery.isLoading && groups.length === 0 && (
                      <p className="text-sm text-muted-foreground">No groups yet.</p>
                    )}
                    {groups.map((group) => (
                      <label key={group.id} className="flex items-center gap-2 text-sm">
                        <input
                          type="checkbox"
                          checked={groupIds.includes(group.id)}
                          onChange={() => toggleId(groupIds, group.id, setGroupIds)}
                        />
                        {group.name}
                        <span className="text-muted-foreground">({group.device_count})</span>
                      </label>
                    ))}
                  </div>
                  {canSaveToGroups && (
                    <label className="mt-2 flex items-start gap-2 text-sm">
                      <input
                        type="checkbox"
                        className="mt-1"
                        checked={saveToGroups}
                        onChange={(event) => setSaveToGroups(event.target.checked)}
                      />
                      <span>
                        Add to the group's apps
                        <span className="block text-xs text-muted-foreground">
                          A device that joins later shows this app as not installed, with a button
                          to install it.
                        </span>
                      </span>
                    </label>
                  )}
                </div>
                <div>
                  <p className="text-sm font-medium">Devices</p>
                  <div className="mt-2">
                    <DevicePicker
                      token={token}
                      organizationId={organizationId}
                      label="Devices"
                      enabledOnly
                      emptyText="No enabled devices."
                      value={deviceIds}
                      onChange={(ids, picked) => {
                        setDeviceIds(ids);
                        setPickedDevices((known) => {
                          const next = new Map(known);
                          for (const device of picked) next.set(device.id, device);
                          return next;
                        });
                        setEndpointHostname(null);
                      }}
                    />
                  </div>
                </div>
                <div className="flex justify-between gap-2 pt-2">
                  <Button type="button" variant="outline" onClick={() => setStep(2)}>
                    Back
                  </Button>
                  <Button
                    type="button"
                    disabled={
                      deviceIds.length === 0 && groupIds.length === 0 && deviceTypeIds.length === 0
                    }
                    onClick={() => setStep(4)}
                  >
                    Next
                  </Button>
                </div>
              </div>
            )}

            {step === 4 && (
              <div className="mt-6 space-y-4">
                <dl className="space-y-2 text-sm">
                  <div className="flex justify-between gap-4">
                    <dt className="text-muted-foreground">Artifact</dt>
                    <dd className="font-medium">
                      {selected ? `${selected.name} ${shownVersion}` : artifactId}
                      {needsNumber && selected && (
                        <span className="block text-xs font-normal text-muted-foreground">
                          new version, the image of {selected.name} {selected.version}
                        </span>
                      )}
                    </dd>
                  </div>
                  <div className="flex justify-between gap-4">
                    <dt className="text-muted-foreground">Groups</dt>
                    <dd>{groupIds.length}</dd>
                  </div>
                  <div className="flex justify-between gap-4">
                    <dt className="text-muted-foreground">Devices</dt>
                    <dd>{deviceIds.length}</dd>
                  </div>
                </dl>
                <section
                  aria-label="Preview"
                  className="space-y-2 rounded-md border border-border p-3"
                >
                  <p className="text-sm font-medium">What happens</p>
                  {previewQuery.isFetching && !preview && (
                    <Loading size="sm" label="Checking the devices…" />
                  )}
                  {previewQuery.isError && (
                    <p className="text-sm text-destructive">
                      {previewQuery.error instanceof ApiError
                        ? previewQuery.error.message
                        : "Could not check this Deploy."}
                    </p>
                  )}
                  {preview && (
                    <>
                      <p className="text-sm">
                        {preview.counts.install} of {preview.counts.total} device
                        {preview.counts.total === 1 ? "" : "s"} install{" "}
                        <strong>
                          {preview.artifact.name} {preview.artifact.version}
                        </strong>
                        {preview.counts.skip > 0 ? `; ${preview.counts.skip} skipped` : ""}.
                      </p>
                      <table className="w-full text-left text-xs">
                        <thead className="text-muted-foreground">
                          <tr>
                            <th className="py-1 pr-2 font-medium">Device</th>
                            <th className="py-1 pr-2 font-medium">Now</th>
                            <th className="py-1 pr-2 font-medium">Result</th>
                            {preview.devices.some((row) => row.public_hostname) && (
                              <th className="py-1 font-medium">Public address</th>
                            )}
                          </tr>
                        </thead>
                        <tbody>
                          {preview.devices.map((row) => (
                            <tr key={row.device_id} className="border-t border-border">
                              <td className="py-1 pr-2">{row.device_name}</td>
                              <td className="py-1 pr-2 text-muted-foreground">
                                {row.current ? `${row.current.name} ${row.current.version}` : "—"}
                              </td>
                              <td className="py-1 pr-2">
                                {row.action === "install" ? "Install" : `Skip: ${row.reason ?? ""}`}
                              </td>
                              {preview.devices.some((item) => item.public_hostname) && (
                                <td className="break-all py-1 font-mono">
                                  {row.public_hostname ? `https://${row.public_hostname}` : "—"}
                                </td>
                              )}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      <details>
                        <summary className="cursor-pointer text-xs text-muted-foreground">
                          Settings devices get
                        </summary>
                        <pre className="mt-1 overflow-x-auto text-xs">
                          {JSON.stringify(preview.spec, null, 2)}
                        </pre>
                      </details>
                    </>
                  )}
                </section>
                <fieldset className="space-y-2">
                  <legend className="text-sm font-medium">Rollout</legend>
                  <div className="flex flex-wrap gap-2">
                    {STRATEGIES.map((item) => (
                      <Button
                        key={item.value}
                        type="button"
                        size="sm"
                        variant={strategy === item.value ? "default" : "outline"}
                        aria-pressed={strategy === item.value}
                        onClick={() => setStrategy(item.value)}
                      >
                        {item.label}
                      </Button>
                    ))}
                  </div>
                  <p className="text-xs text-muted-foreground">
                    {STRATEGIES.find((item) => item.value === strategy)?.hint}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    Devices apply on their next heartbeat; progress updates as they check in.
                  </p>
                  {strategy === "batched" && (
                    <>
                      <label className="block text-sm font-medium" htmlFor="deploy-batch">
                        Batch size
                      </label>
                      <Input
                        id="deploy-batch"
                        type="number"
                        min={1}
                        value={batchSize}
                        onChange={(event) => setBatchSize(event.target.value)}
                      />
                      <p className="text-xs text-muted-foreground">
                        The next batch starts when every device in the current one has finished.
                        Default {DEFAULT_BATCH_SIZE}
                        {singleDevice ||
                        (groupIds.length === 0 && deviceIds.length <= Number(batchSize))
                          ? "; with this few devices it behaves like Immediate."
                          : "."}
                      </p>
                    </>
                  )}
                  {strategy === "phased" && (
                    <>
                      <label className="block text-sm font-medium" htmlFor="deploy-preset">
                        Phases
                      </label>
                      <select
                        id="deploy-preset"
                        className="h-10 w-full rounded-md border border-input bg-field px-3 text-sm"
                        value={preset}
                        onChange={(event) => setPreset(event.target.value)}
                      >
                        {sourcePhases && (
                          <option value="source">As in {copiedFrom ?? "the earlier Deploy"}</option>
                        )}
                        {Object.entries(PHASED_PRESETS).map(([key, item]) => (
                          <option key={key} value={key}>
                            {item.label}
                          </option>
                        ))}
                      </select>
                      <p className="text-xs text-muted-foreground">
                        {preset === "source" && sourcePhases
                          ? `${sourcePhases.length} phase(s), copied from the earlier Deploy.`
                          : PHASED_PRESETS[preset].hint}
                      </p>
                      <details className="rounded-md border border-border p-3">
                        <summary className="cursor-pointer text-sm font-medium">Advanced</summary>
                        <div className="mt-3 grid gap-3 sm:grid-cols-3">
                          <label className="space-y-1 text-sm">
                            <span>Pause at failure %</span>
                            <Input
                              type="number"
                              min={0}
                              max={100}
                              value={failureThreshold}
                              onChange={(event) => setFailureThreshold(event.target.value)}
                            />
                          </label>
                          <label className="space-y-1 text-sm">
                            <span>Max concurrent</span>
                            <Input
                              type="number"
                              min={1}
                              placeholder="No limit"
                              value={maxConcurrent}
                              onChange={(event) => setMaxConcurrent(event.target.value)}
                            />
                          </label>
                          <label className="space-y-1 text-sm">
                            <span>Pending timeout (s)</span>
                            <Input
                              type="number"
                              min={60}
                              placeholder="No timeout"
                              value={pendingTimeout}
                              onChange={(event) => setPendingTimeout(event.target.value)}
                            />
                          </label>
                        </div>
                        <p className="mt-2 text-xs text-muted-foreground">
                          Max concurrent (default {DEFAULT_MAX_CONCURRENT}) caps how many devices
                          download and install at once; it only matters when a phase holds more
                          devices than that. Clear it for no limit.
                        </p>
                        <p className="mt-2 text-xs text-muted-foreground">
                          Offline devices stay pending and are marked timed out after the timeout;
                          they still install when they come back.
                        </p>
                      </details>
                    </>
                  )}
                </fieldset>
                <div className="space-y-1">
                  <label className="flex items-center gap-2 text-sm font-medium">
                    <input
                      type="checkbox"
                      checked={force}
                      onChange={(event) => setForce(event.target.checked)}
                    />
                    Reinstall where already installed
                  </label>
                  <p className="text-xs text-muted-foreground">
                    Devices already running this version with these settings healthily are skipped
                    by default, so they don't restart. Turn this on to reinstall on them too.
                  </p>
                </div>
                {hasTargets && !publishableKind && (
                  <p className="text-xs text-muted-foreground">
                    Publishing on the internet is available for apps (one or several containers).
                  </p>
                )}
                {canPublish && (
                  <div className="space-y-2 rounded-md border border-border p-3">
                    <label className="flex items-center gap-2 text-sm font-medium">
                      <input
                        type="checkbox"
                        checked={publish}
                        onChange={(event) => {
                          if (currentKey) setPublishFollowed(currentKey);
                          setPublish(event.target.checked);
                          if (event.target.checked && !endpointPort.trim()) {
                            setEndpointPort(
                              suggestedEndpointPort(installWorkload, pageQuery.data?.web),
                            );
                          }
                        }}
                      />
                      Publish on the internet
                    </label>
                    {!publish && currentEndpoint && (
                      <p className="text-xs text-muted-foreground">
                        It stays published at <strong>{currentEndpoint.hostname}</strong> (port{" "}
                        {currentEndpoint.port}): a Deploy does not unpublish an app. To stop
                        publishing it, Disable its address on the device page.
                      </p>
                    )}
                    {publish && (
                      <>
                        <p className="text-sm font-medium">Port on the device</p>
                        {appPorts && appPorts.some((p) => !p.loopbackOnly) && (
                          <div className="flex flex-wrap gap-2" aria-label="Ports the app maps">
                            {appPorts
                              .filter((p) => !p.loopbackOnly)
                              .map((p) => (
                                <Button
                                  key={`${p.service ?? ""}-${p.port}`}
                                  type="button"
                                  size="sm"
                                  variant={endpointPort === String(p.port) ? "default" : "outline"}
                                  className="h-7 px-2 font-mono text-xs"
                                  onClick={() => setEndpointPort(String(p.port))}
                                >
                                  {p.port} → {p.containerPort}
                                  {p.service ? ` (${p.service})` : ""}
                                </Button>
                              ))}
                          </div>
                        )}
                        <Input
                          type="number"
                          min={1}
                          max={65535}
                          placeholder="Port the app listens on (80, 8080, …)"
                          value={endpointPort}
                          onChange={(event) => setEndpointPort(event.target.value)}
                          aria-label="Port the app listens on"
                        />
                        <p className="text-xs text-muted-foreground">
                          Visitors reach this port on each device. For a container it is the device
                          side of <code>device:container</code> (<code>8080:80</code> → publish{" "}
                          <code>8080</code>). Each port can only be published once per device.
                        </p>
                        {selected?.kind === "docker" && appPorts?.length === 0 && (
                          <div className="space-y-1 rounded-md bg-muted/40 px-3 py-2 text-xs">
                            <p>
                              This container maps no port on the device yet. Which port does the app
                              listen on inside the container?
                            </p>
                            <div className="flex flex-wrap items-center gap-1">
                              <Input
                                type="number"
                                min={1}
                                max={65535}
                                aria-label="Port inside the container"
                                className="h-7 w-24 text-xs"
                                value={mapContainerPort}
                                onChange={(event) => setMapContainerPort(event.target.value)}
                              />
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                className="h-7 px-2 text-xs"
                                disabled={!(Number(mapContainerPort) > 0)}
                                onClick={() =>
                                  mapPort(
                                    endpointPort.trim() ||
                                      (mapContainerPort === "80" ? "8080" : mapContainerPort),
                                    mapContainerPort,
                                  )
                                }
                              >
                                Map it to device port{" "}
                                {endpointPort.trim() ||
                                  (mapContainerPort === "80" ? "8080" : mapContainerPort)}
                              </Button>
                            </div>
                          </div>
                        )}
                        {portCheck && (
                          <p
                            className={
                              portCheck.level === "error"
                                ? "text-xs text-destructive"
                                : "text-xs text-muted-foreground"
                            }
                          >
                            {portCheck.message}
                          </p>
                        )}
                        <p className="text-sm font-medium">Public address</p>
                        {!singleDevice ? (
                          <GroupAddressPicker
                            token={token}
                            organizationId={organizationId}
                            appName={selected?.name ?? "app"}
                            onChange={setGroupAddress}
                          />
                        ) : currentEndpoint ? (
                          <p className="rounded-md bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                            Already published at <strong>{currentEndpoint.hostname}</strong>. This
                            Deploy keeps that address and points it at the new version.
                          </p>
                        ) : (
                          <AppAddressPicker
                            token={token}
                            organizationId={organizationId}
                            deviceId={deviceIds[0]}
                            appName={selected?.name ?? "app"}
                            onChange={setEndpointHostname}
                          />
                        )}
                        <p className="text-xs text-muted-foreground">
                          The address goes live once the app is healthy on the device.
                        </p>
                      </>
                    )}
                  </div>
                )}
                {!preview && skippedDevices.length > 0 && (
                  <p className="rounded-md border border-border bg-muted/40 px-3 py-2 text-sm text-muted-foreground">
                    {skippedDevices.length} selected device
                    {skippedDevices.length === 1 ? "" : "s"}{" "}
                    {selected?.kind === "os_update"
                      ? "cannot take this OS update (no A/B image, another engine or board, an agent too old, or an OS update in progress)"
                      : `cannot install ${selected?.kind ?? "this"} workloads (no runtime, or an agent without that deploy kind)`}{" "}
                    and will be skipped: {skippedDevices.map((d) => d.name).join(", ")}.
                  </p>
                )}
                {error && <p className="text-sm text-destructive">{error}</p>}
                <div className="flex justify-between gap-2 pt-2">
                  <Button type="button" variant="outline" onClick={() => setStep(3)}>
                    Back
                  </Button>
                  <Button type="button" disabled={submitting} onClick={() => void onDeploy()}>
                    {submitting ? "Deploying…" : "Deploy"}
                  </Button>
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
