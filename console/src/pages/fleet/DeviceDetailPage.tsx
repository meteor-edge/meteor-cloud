import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import {
  allowDeviceReregistration,
  deleteDevice,
  getDevice,
  listDeviceGroups,
  listDeviceTypes,
  pingDevice,
  revokeDeviceCredential,
  rotateDeviceCredential,
  setDeviceEnabled,
  updateDevice,
} from "@/api/fleet";
import { getMyAccess } from "@/api/access";
import { ApiError } from "@/api/http";
import { getOrganization } from "@/api/organizations";
import { useAuth } from "@/auth/AuthContext";
import { DeviceEndpointsPanel } from "@/components/fleet/DeviceEndpointsPanel";
import { DeviceBoard } from "@/components/fleet/DeviceBoard";
import { DeviceLogs } from "@/components/fleet/DeviceLogs";
import { DeviceMqttStatus } from "@/components/fleet/DeviceMqttStatus";
import { DeviceLocalNamesPanel } from "@/components/fleet/DeviceLocalNamesPanel";
import { DeviceNetworkPanel } from "@/components/fleet/DeviceNetworkPanel";
import { DeviceUplinkPanel } from "@/components/fleet/DeviceUplinkPanel";
import { DeviceResourceMeters } from "@/components/fleet/DeviceResourceMeters";
import { RunAppSheet } from "@/components/apps/RunAppSheet";
import { DeviceSoftwarePanel } from "@/components/fleet/DeviceSoftwarePanel";
import { AppTelemetryCharts } from "@/components/fleet/AppTelemetryCharts";
import { DeviceTelemetryCharts } from "@/components/fleet/DeviceTelemetryCharts";
import {
  DeploymentHistoryPanel,
  DeviceAppsPanel,
  DeviceLogHistory,
} from "@/components/fleet/DeviceHistoryPanels";
import { DeviceTerminal } from "@/components/fleet/DeviceTerminal";
import { AgentModulesPanel } from "@/components/fleet/AgentModulesPanel";
import { AgentUpdatePanel } from "@/components/fleet/AgentUpdatePanel";
import { DeviceActionsPanel } from "@/components/fleet/DeviceActionsPanel";
import { DeviceWifiPanel } from "@/components/fleet/DeviceWifiPanel";
import { DeviceMqttTester } from "@/components/fleet/DeviceMqttTester";
import { OneTimeSecretDialog } from "@/components/fleet/OneTimeSecretDialog";
import { StatusBadge } from "@/components/fleet/StatusBadge";
import { Button } from "@/components/ui/button";
import { RefreshButton } from "@/components/ui/refresh-button";
import { useRefreshAction } from "@/components/ui/use-refresh-action";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Loading } from "@/components/ui/loading";
import { Tabs, type TabItem } from "@/components/ui/tabs";
import {
  canManageDashboards,
  canManageDeviceUsers,
  canManageDeviceWifi,
  canManageDeployments,
  canManageEndpoints,
  canManageFleet,
  canOpenDeviceShell,
  canRebootDevice,
  canUpdateDeviceAgent,
  canViewDeviceLogs,
} from "@/lib/permissions";
import { agentCapabilities, supportsAction } from "@/lib/agentCapabilities";
import { isWorkloadKind, matchesWorkloadLogs } from "@/lib/logSources";
import { deviceHas, deviceUnsupported } from "@/lib/deviceSupport";
import { osUpdateSupport } from "@/lib/osUpdate";
import { formatDateTime } from "@/lib/utils";

function Detail({ label, value }: { label: string; value: string | null | undefined }) {
  return (
    <div>
      <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{label}</p>
      <p className="mt-1 text-sm">{value || "—"}</p>
    </div>
  );
}

type DeviceTab = "overview" | "appdata" | "software" | "network" | "mqtt" | "access" | "settings";

export function DeviceDetailPage() {
  const { organizationId = "", deviceId = "" } = useParams();
  const { token } = useAuth();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState<string | null>(null);
  const [rotatedToken, setRotatedToken] = useState<string | null>(null);
  const [pingResult, setPingResult] = useState<string | null>(null);
  const [pinging, setPinging] = useState(false);
  const [searchParams, setSearchParams] = useSearchParams();
  // `?tab=logs` (a Deploy row or View logs) lands on Access with logs open.
  // `kind` and `workload` limit that window to one installed app.
  const logsRequested = searchParams.get("tab") === "logs";
  const logKind = searchParams.get("kind");
  const logWorkload = searchParams.get("workload");
  const workloadLogs =
    isWorkloadKind(logKind) && logWorkload ? matchesWorkloadLogs(logKind, logWorkload) : undefined;
  const [activeTab, setActiveTab] = useState<DeviceTab>(logsRequested ? "access" : "overview");
  // Logs are listed on the device over SSH, so nothing is asked until the user opens them.
  const [logsOpen, setLogsOpen] = useState(logsRequested);

  const orgQuery = useQuery({
    queryKey: ["organization", organizationId, token],
    queryFn: () => getOrganization(token!, organizationId),
    enabled: Boolean(token && organizationId),
  });
  const deviceQuery = useQuery({
    queryKey: ["device", organizationId, deviceId, token],
    queryFn: () => getDevice(token!, organizationId, deviceId),
    enabled: Boolean(token && organizationId && deviceId),
    // Keeps the MQTT status current, like the WireGuard panel.
    refetchInterval: 15_000,
  });
  const accessQuery = useQuery({
    queryKey: ["my-access", token],
    queryFn: () => getMyAccess(token!),
    enabled: Boolean(token),
    retry: false,
  });
  const typesQuery = useQuery({
    queryKey: ["device-types", organizationId, token],
    queryFn: () => listDeviceTypes(token!, organizationId),
    enabled: Boolean(token && organizationId),
  });
  const groupsQuery = useQuery({
    queryKey: ["device-groups", organizationId, token],
    queryFn: () => listDeviceGroups(token!, organizationId),
    enabled: Boolean(token && organizationId),
  });

  const canManage = canManageFleet(orgQuery.data?.current_user_role);
  const [runOpen, setRunOpen] = useState(false);
  const canDeploy = canManageDeployments(orgQuery.data?.current_user_role);
  const canEndpoints = canManageEndpoints(orgQuery.data?.current_user_role);
  // Effective permissions cover custom roles; the role check is the fallback.
  const orgAccess = accessQuery.data?.organizations.find(
    (entry) => entry.organization_id === organizationId,
  );
  const canShell = orgAccess
    ? orgAccess.permissions.includes("device.shell")
    : canOpenDeviceShell(orgQuery.data?.current_user_role);
  const canLogs = orgAccess
    ? orgAccess.permissions.includes("device.logs")
    : canViewDeviceLogs(orgQuery.data?.current_user_role);
  const canWifi = orgAccess
    ? orgAccess.permissions.includes("device.network")
    : canManageDeviceWifi(orgQuery.data?.current_user_role);
  const canPower = orgAccess
    ? orgAccess.permissions.includes("device.reboot")
    : canRebootDevice(orgQuery.data?.current_user_role);
  const canUsers = orgAccess
    ? orgAccess.permissions.includes("device.users")
    : canManageDeviceUsers(orgQuery.data?.current_user_role);
  // Custom roles may lack it; every system role has it.
  const canAppData = orgAccess ? orgAccess.permissions.includes("application.read") : true;
  const canDashboards = orgAccess
    ? orgAccess.permissions.includes("dashboard.manage")
    : canManageDashboards(orgQuery.data?.current_user_role);
  const canUpdateAgent = orgAccess
    ? orgAccess.permissions.includes("device.update_agent")
    : canUpdateDeviceAgent(orgQuery.data?.current_user_role);

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: ["device", organizationId, deviceId] });
  // Status, software, URLs, and history all key off this device and change as it reports.
  const { refreshing, refresh } = useRefreshAction(() =>
    queryClient.invalidateQueries({
      predicate: (query) => query.queryKey.includes(deviceId),
    }),
  );

  const enabledMutation = useMutation({
    mutationFn: (enabled: boolean) => setDeviceEnabled(token!, organizationId, deviceId, enabled),
    onSuccess: invalidate,
    onError: (err: unknown) =>
      setError(err instanceof ApiError ? err.message : "Could not update device."),
  });

  const reregisterMutation = useMutation({
    mutationFn: () => allowDeviceReregistration(token!, organizationId, deviceId),
    onSuccess: invalidate,
    onError: (err: unknown) =>
      setError(err instanceof ApiError ? err.message : "Could not allow re-registration."),
  });

  const rotateMutation = useMutation({
    mutationFn: () => rotateDeviceCredential(token!, organizationId, deviceId),
    onSuccess: async (credential) => {
      setRotatedToken(credential.token);
      await invalidate();
    },
    onError: (err: unknown) =>
      setError(err instanceof ApiError ? err.message : "Could not rotate credential."),
  });

  const permissionsKnown = !orgQuery.isLoading && !accessQuery.isLoading;
  const deviceLoaded = Boolean(deviceQuery.data);
  useEffect(() => {
    if (!logsRequested || !permissionsKnown) return;
    if (!canLogs) {
      // Direct link without the logs permission: don't strand the user on an empty tab.
      setLogsOpen(false);
      setActiveTab((tab) => (tab === "access" && !canShell ? "overview" : tab));
      return;
    }
    setActiveTab("access");
    setLogsOpen(true);
  }, [logsRequested, logKind, logWorkload, permissionsKnown, canLogs, canShell]);
  useEffect(() => {
    if (!logsRequested || !logsOpen || activeTab !== "access" || !deviceLoaded || !canLogs) return;
    document.getElementById("device-logs")?.scrollIntoView?.({ block: "start" });
  }, [logsRequested, logsOpen, activeTab, deviceLoaded, canLogs, logKind, logWorkload]);

  function selectTab(tab: DeviceTab) {
    setActiveTab(tab);
    if (tab !== "access" && searchParams.get("tab") === "logs") {
      setSearchParams(
        (current) => {
          const next = new URLSearchParams(current);
          next.delete("tab");
          next.delete("kind");
          next.delete("workload");
          return next;
        },
        { replace: true },
      );
    }
  }

  if (deviceQuery.isLoading) {
    return <Loading label="Loading device…" />;
  }
  if (!deviceQuery.data) {
    return (
      <p className="bg-ember text-midnight hover:bg-ember hover:text-midnight">
        Device was not found.
      </p>
    );
  }
  const device = deviceQuery.data;
  const currentName = name ?? device.name;
  const tabs: TabItem<DeviceTab>[] = [
    { id: "overview", label: "Overview" },
    ...(canAppData ? [{ id: "appdata" as const, label: "Data" }] : []),
    { id: "software", label: "Installed" },
    { id: "network", label: "Network" },
    { id: "mqtt", label: "MQTT" },
    ...(canShell || canLogs ? [{ id: "access" as const, label: "Access" }] : []),
    ...(canManage || canUpdateAgent || canPower || canUsers || canWifi
      ? [{ id: "settings" as const, label: "Settings" }]
      : []),
  ];

  async function onSave() {
    setError(null);
    try {
      await updateDevice(token!, organizationId, deviceId, { name: currentName });
      setName(null);
      await invalidate();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not update device.");
    }
  }

  async function onAssign(field: "device_type_id" | "device_group_id", value: string) {
    setError(null);
    const clearKey = field === "device_type_id" ? "clear_device_type" : "clear_device_group";
    try {
      await updateDevice(
        token!,
        organizationId,
        deviceId,
        value ? { [field]: value } : { [clearKey]: true },
      );
      await invalidate();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not update assignment.");
    }
  }

  async function onRevokeCredential() {
    if (!window.confirm("Revoke this device's credential? It will need to re-register.")) {
      return;
    }
    setError(null);
    try {
      await revokeDeviceCredential(token!, organizationId, deviceId);
      await invalidate();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not revoke credential.");
    }
  }

  async function onDelete() {
    if (!window.confirm(`Delete device "${device.name}"? This cannot be undone.`)) {
      return;
    }
    setError(null);
    try {
      await deleteDevice(token!, organizationId, deviceId);
      await queryClient.invalidateQueries({ queryKey: ["devices", organizationId] });
      navigate(`/organizations/${organizationId}/devices`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not delete the device.");
    }
  }

  async function onTestConnection() {
    setError(null);
    setPingResult(null);
    setPinging(true);
    try {
      const result = await pingDevice(token!, organizationId, deviceId);
      if (result.status === "completed") {
        setPingResult(
          `Connection test successful${
            result.round_trip_ms != null ? `. Round trip: ${result.round_trip_ms} ms` : ""
          }`,
        );
        await invalidate();
      } else {
        setError(result.message || "Connection test failed.");
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Connection test failed.");
    } finally {
      setPinging(false);
    }
  }

  return (
    <section className="mx-auto max-w-4xl space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-3">
            <h1 className="text-3xl font-semibold tracking-tight">{device.name}</h1>
            <StatusBadge status={device.status} />
          </div>
          <p className="mt-2 text-muted-foreground">
            {device.hostname ?? device.mac_addresses[0] ?? "—"}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <RefreshButton
            label="Refresh device"
            spinning={refreshing}
            onClick={() => void refresh()}
          />
          <Button variant="secondary" asChild>
            <Link to={`/organizations/${organizationId}/devices`}>Back to devices</Link>
          </Button>
        </div>
      </div>

      {error && (
        <p className="text-sm font-medium text-midnight bg-ember rounded-md px-2 py-1">{error}</p>
      )}

      <Tabs tabs={tabs} active={activeTab} onChange={selectTab} label="Device detail sections" />

      {activeTab === "software" && token && (
        <div className="rounded-lg border border-border bg-card p-6 shadow-glow">
          <DeviceSoftwarePanel
            token={token}
            organizationId={organizationId}
            deviceId={deviceId}
            canDeploy={canDeploy}
            deviceOnline={device.status === "online"}
            canViewLogs={canLogs}
            header={
              <>
                <h2 className="text-lg font-semibold">Installed software</h2>
                <p className="mt-1 text-sm text-muted-foreground">
                  What this device should run, and what it reports running.
                </p>
              </>
            }
            actions={
              canDeploy &&
              (deviceHas(device, "docker") === false ? (
                <span className="flex flex-col items-end gap-1">
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled
                    aria-describedby="run-app-unavailable"
                  >
                    Run an app
                  </Button>
                  <span id="run-app-unavailable" className="text-xs text-muted-foreground">
                    Docker is not installed on this device.
                  </span>
                </span>
              ) : (
                <Button size="sm" variant="secondary" onClick={() => setRunOpen(true)}>
                  Run an app
                </Button>
              ))
            }
          />
        </div>
      )}

      {runOpen && token && (
        <RunAppSheet
          token={token}
          organizationId={organizationId}
          deviceId={deviceId}
          canPublish={canEndpoints}
          onClose={() => setRunOpen(false)}
        />
      )}

      {activeTab === "software" && token && (
        <DeploymentHistoryPanel token={token} organizationId={organizationId} deviceId={deviceId} />
      )}

      {activeTab === "network" && (
        <>
          <div className="space-y-3 rounded-lg border border-border bg-card p-6 shadow-glow">
            <h2 className="text-lg font-semibold">Local network</h2>
            <p className="text-sm text-muted-foreground">
              Sensors on the same network (ESP modules, Shelly) reach this device by name, so a new
              IP from the router changes nothing.
            </p>
            <DeviceLocalNamesPanel device={device} />
          </div>
          {canWifi && token && (
            <div className="space-y-3 rounded-lg border border-border bg-card p-6 shadow-glow">
              <h2 className="text-lg font-semibold">Connection</h2>
              <DeviceUplinkPanel
                token={token}
                organizationId={organizationId}
                deviceId={deviceId}
              />
            </div>
          )}
          <div className="space-y-3 rounded-lg border border-border bg-card p-6 shadow-glow">
            <h2 className="text-lg font-semibold">Public URLs</h2>
            <p className="text-sm text-muted-foreground">
              Each application on this device can have its own hostname, including different ports
              such as 80 and 8080.
            </p>
            {token && (
              <DeviceEndpointsPanel
                token={token}
                organizationId={organizationId}
                deviceId={deviceId}
                canManage={canEndpoints}
              />
            )}
          </div>

          {token && (
            <div className="space-y-3 rounded-lg border border-border bg-card p-6 shadow-glow">
              <h2 className="text-lg font-semibold">WireGuard network</h2>
              <DeviceNetworkPanel
                token={token}
                organizationId={organizationId}
                deviceId={deviceId}
                canManage={canManage}
                canShell={canShell}
              />
            </div>
          )}
        </>
      )}

      {activeTab === "access" && canShell && token && (
        <div className="space-y-3 rounded-lg border border-border bg-card p-6 shadow-glow">
          <h2 className="text-lg font-semibold">Terminal</h2>
          <DeviceTerminal
            token={token}
            organizationId={organizationId}
            deviceId={deviceId}
            deviceName={device.name}
          />
        </div>
      )}

      {activeTab === "access" && canLogs && token && (
        <div
          id="device-logs"
          className="scroll-mt-6 space-y-3 rounded-lg border border-border bg-card p-6 shadow-glow"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-lg font-semibold">Logs</h2>
            {logsOpen && (
              <Button variant="outline" size="sm" onClick={() => setLogsOpen(false)}>
                Close logs
              </Button>
            )}
          </div>
          {logsOpen ? (
            <DeviceLogs
              key={workloadLogs ? `${logKind}:${logWorkload}` : "all"}
              token={token}
              organizationId={organizationId}
              deviceId={deviceId}
              deviceName={device.name}
              only={workloadLogs}
            />
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-sm text-muted-foreground">
                View and search service, container and system logs on this device.
              </p>
              <Button onClick={() => setLogsOpen(true)}>Open logs</Button>
            </div>
          )}
        </div>
      )}

      {activeTab === "access" && canLogs && token && (
        <DeviceLogHistory token={token} organizationId={organizationId} deviceId={deviceId} />
      )}

      {activeTab === "mqtt" && (
        <div className="space-y-4 rounded-lg border border-border bg-card p-6 shadow-glow">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="space-y-1">
              <h2 className="text-lg font-semibold">MQTT test</h2>
              <DeviceMqttStatus device={device} />
            </div>
            {canManage && (
              <Button variant="outline" onClick={onTestConnection} disabled={pinging}>
                {pinging ? "Pinging…" : "Ping device"}
              </Button>
            )}
          </div>
          {pingResult && (
            <p className="w-fit rounded-md bg-aurora px-2 py-1 text-sm font-medium text-midnight">
              {pingResult}
            </p>
          )}
          {token ? (
            <DeviceMqttTester
              key={device.id}
              token={token}
              organizationId={organizationId}
              deviceId={device.id}
              canPublish={canManage}
            />
          ) : null}
          <details className="rounded-md border border-border px-4 py-3 text-sm text-muted-foreground">
            <summary className="cursor-pointer font-medium text-foreground">How data moves</summary>
            <div className="mt-3 space-y-3">
              <p>
                The agent keeps one MQTT connection to the broker as <code>device_{device.id}</code>
                . It listens on <code>commands</code> only and publishes on the topics below. This
                page goes through the control plane, which publishes and listens for you; no device
                password is involved.
              </p>
              <ul className="space-y-1">
                <li>
                  <code>commands</code>: console → device. The agent acts on known commands (ping,
                  sync) and ignores other messages; <code>meteorcli mqtt-listen</code> shows them
                  all.
                </li>
                <li>
                  <code>status</code>: online/offline, kept by the broker.
                </li>
                <li>
                  <code>metrics</code>: CPU, memory, disk and temperature every 60 s.
                </li>
                <li>
                  <code>events</code>: app changes and warnings. A good topic for your own tests.
                </li>
                <li>
                  <code>commands/result</code>: answers to commands, such as ping.
                </li>
              </ul>
              <p>
                All topics start with <code>devices/{device.id}/</code>. On the device,{" "}
                <code>meteorcli mqtt-test [TOPIC] [MESSAGE]</code> needs the{" "}
                <code>meteorcli-admin</code> group (or sudo) because it speaks as the device.
              </p>
            </div>
          </details>
        </div>
      )}

      {activeTab === "overview" && (
        <div className="space-y-4">
          <div className="grid gap-4 rounded-lg border border-border bg-card p-6 shadow-glow sm:grid-cols-2">
            <Detail label="Public ID (in app URLs)" value={device.public_id} />
            <Detail label="Serial number" value={device.serial_number} />
            <Detail
              label="Operating system"
              value={[device.os_name, device.os_version].filter(Boolean).join(" ")}
            />
            <Detail label="Kernel" value={device.kernel_version} />
            <Detail label="Architecture" value={device.architecture} />
            <Detail label="CPU" value={device.cpu_model} />
            <Detail label="CPU cores" value={device.cpu_cores ? String(device.cpu_cores) : null} />
            <Detail
              label="Memory (MB)"
              value={device.memory_mb ? String(device.memory_mb) : null}
            />
            <Detail label="MAC address" value={device.mac_addresses.join(", ")} />
            <Detail label="Local IP" value={device.local_ip} />
            <Detail label="Agent version" value={device.agent_version} />
            <Detail label="Full OS updates" value={osUpdateSupport(device)} />
            <Detail
              label="Last seen"
              value={device.last_seen_at ? formatDateTime(device.last_seen_at) : "Never"}
            />
            <Detail label="Created" value={formatDateTime(device.created_at)} />
            <Detail
              label="Registered"
              value={device.registered_at ? formatDateTime(device.registered_at) : null}
            />
            <Detail label="Credential prefix" value={device.credential_prefix} />
          </div>
          <DeviceBoard
            device={device}
            deviceType={(typesQuery.data ?? []).find((type) => type.id === device.device_type_id)}
          />
          <DeviceResourceMeters
            unsupported={deviceUnsupported(device)}
            metrics={device.mqtt_metrics}
            updatedAt={device.mqtt_metrics_at ? formatDateTime(device.mqtt_metrics_at) : null}
            refreshing={refreshing}
            onRefresh={() => void refresh()}
          />
          {token ? (
            <DeviceTelemetryCharts
              token={token}
              organizationId={organizationId}
              deviceId={deviceId}
            />
          ) : null}
          {token ? (
            <DeviceAppsPanel token={token} organizationId={organizationId} deviceId={deviceId} />
          ) : null}
          {token ? (
            <AgentModulesPanel
              token={token}
              organizationId={organizationId}
              deviceId={deviceId}
              device={device}
              canRepair={canUpdateAgent}
            />
          ) : null}
        </div>
      )}

      {activeTab === "appdata" && canAppData && token && (
        <AppTelemetryCharts
          key={deviceId}
          token={token}
          organizationId={organizationId}
          deviceId={deviceId}
          canManageDashboards={canDashboards}
        />
      )}

      {activeTab === "settings" && canManage && (
        <div className="space-y-4 rounded-lg border border-border bg-card p-6 shadow-glow">
          <h2 className="text-lg font-semibold">Manage device</h2>

          <div className="grid gap-3 md:grid-cols-[1fr_auto]">
            <div>
              <Label htmlFor="device-name">Name</Label>
              <Input
                id="device-name"
                value={currentName}
                onChange={(event) => setName(event.target.value)}
              />
            </div>
            <div className="flex items-end">
              <Button onClick={onSave} disabled={currentName === device.name}>
                Save name
              </Button>
            </div>
          </div>

          <div className="grid gap-3 md:grid-cols-2">
            <div>
              <Label htmlFor="device-type">Device type</Label>
              <select
                id="device-type"
                className="flex h-10 w-full rounded-md border border-input bg-field text-foreground px-3 text-sm"
                value={device.device_type_id ?? ""}
                onChange={(event) => onAssign("device_type_id", event.target.value)}
              >
                <option value="">Unassigned</option>
                {(typesQuery.data ?? []).map((type) => (
                  <option key={type.id} value={type.id}>
                    {type.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <Label htmlFor="device-group">Device group</Label>
              <select
                id="device-group"
                className="flex h-10 w-full rounded-md border border-input bg-field text-foreground px-3 text-sm"
                value={device.device_group_id ?? ""}
                onChange={(event) => onAssign("device_group_id", event.target.value)}
              >
                <option value="">Unassigned</option>
                {(groupsQuery.data ?? []).map((group) => (
                  <option key={group.id} value={group.id}>
                    {group.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {device.reregistration_allowed_until && (
            <p className="text-sm text-muted-foreground">
              This hardware may register again with a registration token until{" "}
              {new Date(device.reregistration_allowed_until).toLocaleString()}.
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => enabledMutation.mutate(!device.is_enabled)}>
              {device.is_enabled ? "Disable device" : "Enable device"}
            </Button>
            <Button variant="secondary" onClick={() => rotateMutation.mutate()}>
              Rotate credential
            </Button>
            <Button
              variant="secondary"
              onClick={() => reregisterMutation.mutate()}
              title="After re-flashing this device's card: lets it register again with a registration token, for 24 hours"
            >
              Allow re-registration
            </Button>
            {device.credential_prefix && (
              <Button
                variant="ghost"
                className="bg-ember text-midnight hover:bg-ember hover:text-midnight"
                onClick={onRevokeCredential}
              >
                Revoke credential
              </Button>
            )}
            <Button
              variant="ghost"
              className="bg-ember text-midnight hover:bg-ember hover:text-midnight"
              onClick={onDelete}
            >
              Delete device
            </Button>
          </div>
        </div>
      )}

      {activeTab === "settings" && canUpdateAgent && token && (
        <AgentUpdatePanel
          token={token}
          organizationId={organizationId}
          deviceId={deviceId}
          agentVersion={device.agent_version}
          supported={supportsAction(agentCapabilities(device), "update_agent")}
        />
      )}

      {activeTab === "settings" && canManage && (canPower || canUsers) && token && (
        <DeviceActionsPanel
          token={token}
          organizationId={organizationId}
          deviceId={deviceId}
          canPower={canPower}
          canUsers={canUsers}
          supportedActions={agentCapabilities(device).actions}
        />
      )}

      {activeTab === "settings" && canManage && canWifi && token && (
        <>
          <div className="space-y-3 rounded-lg border border-border bg-card p-6 shadow-glow">
            <h2 className="text-lg font-semibold">Connection</h2>
            <DeviceUplinkPanel token={token} organizationId={organizationId} deviceId={deviceId} />
          </div>
          <DeviceWifiPanel token={token} organizationId={organizationId} deviceId={deviceId} />
        </>
      )}

      {rotatedToken && (
        <OneTimeSecretDialog
          title="Device credential rotated"
          description="Copy this credential now. It replaces the previous one and will not be shown again."
          secret={rotatedToken}
          onClose={() => setRotatedToken(null)}
        />
      )}
    </section>
  );
}
