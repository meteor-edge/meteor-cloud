import { apiRequest } from "@/api/http";
import type {
  Deployment,
  DeploymentCreatePayload,
  DeploymentListParams,
  DeploymentPreview,
  Page,
  RollbackPreview,
  RollbackResponse,
  UninstallPreview,
  UninstallResponse,
} from "@/api/fleet/types";

function buildQuery(params: DeploymentListParams): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      search.set(key, String(value));
    }
  }
  const query = search.toString();
  return query ? `?${query}` : "";
}

const onDevice = (deviceId?: string) =>
  deviceId ? `?device_id=${encodeURIComponent(deviceId)}` : "";

export function listDeployments(
  token: string,
  organizationId: string,
  params: DeploymentListParams = {},
): Promise<Page<Deployment>> {
  return apiRequest<Page<Deployment>>(
    `/api/v1/organizations/${organizationId}/deployments${buildQuery(params)}`,
    { token },
  );
}

export function getDeployment(
  token: string,
  organizationId: string,
  deploymentId: string,
): Promise<Deployment> {
  return apiRequest<Deployment>(
    `/api/v1/organizations/${organizationId}/deployments/${deploymentId}`,
    { token },
  );
}

export function createDeployment(
  token: string,
  organizationId: string,
  payload: DeploymentCreatePayload,
): Promise<Deployment> {
  return apiRequest<Deployment>(`/api/v1/organizations/${organizationId}/deployments`, {
    method: "POST",
    token,
    body: payload,
  });
}

export function cancelDeployment(
  token: string,
  organizationId: string,
  deploymentId: string,
): Promise<Deployment> {
  return apiRequest<Deployment>(
    `/api/v1/organizations/${organizationId}/deployments/${deploymentId}/cancel`,
    { method: "POST", token },
  );
}

export function pauseDeployment(
  token: string,
  organizationId: string,
  deploymentId: string,
): Promise<Deployment> {
  return apiRequest<Deployment>(
    `/api/v1/organizations/${organizationId}/deployments/${deploymentId}/pause`,
    { method: "POST", token },
  );
}

export function resumeDeployment(
  token: string,
  organizationId: string,
  deploymentId: string,
): Promise<Deployment> {
  return apiRequest<Deployment>(
    `/api/v1/organizations/${organizationId}/deployments/${deploymentId}/resume`,
    { method: "POST", token },
  );
}

export function retryFailedDeployment(
  token: string,
  organizationId: string,
  deploymentId: string,
): Promise<Deployment> {
  return apiRequest<Deployment>(
    `/api/v1/organizations/${organizationId}/deployments/${deploymentId}/retry-failed`,
    { method: "POST", token },
  );
}

/** ``deviceId``: this device only; the others keep the Deploy. */
export function rollbackDeployment(
  token: string,
  organizationId: string,
  deploymentId: string,
  deviceId?: string,
): Promise<RollbackResponse> {
  return apiRequest<RollbackResponse>(
    `/api/v1/organizations/${organizationId}/deployments/${deploymentId}/rollback${onDevice(deviceId)}`,
    { method: "POST", token },
  );
}

/**
 * Remove a Deploy's software from the devices where it is current (owners and admins).
 * deviceIds are the devices the operator confirmed (the preview's list): if another device
 * runs it now, the server refuses (409) and the preview must be looked at again.
 */
export function uninstallDeployment(
  token: string,
  organizationId: string,
  deploymentId: string,
  deleteData: boolean,
  deviceIds: string[],
  /** This device only; the others keep the Deploy. */
  deviceId?: string,
): Promise<UninstallResponse> {
  return apiRequest<UninstallResponse>(
    `/api/v1/organizations/${organizationId}/deployments/${deploymentId}/uninstall${onDevice(deviceId)}`,
    { method: "POST", token, body: { delete_data: deleteData, device_ids: deviceIds } },
  );
}

export function previewUninstall(
  token: string,
  organizationId: string,
  deploymentId: string,
  deviceId?: string,
): Promise<UninstallPreview> {
  return apiRequest<UninstallPreview>(
    `/api/v1/organizations/${organizationId}/deployments/${deploymentId}/uninstall-preview${onDevice(deviceId)}`,
    { token },
  );
}

/** Dry run of createDeployment: the settings and what each device would do. */
export function previewDeployment(
  token: string,
  organizationId: string,
  payload: DeploymentCreatePayload,
): Promise<DeploymentPreview> {
  return apiRequest<DeploymentPreview>(
    `/api/v1/organizations/${organizationId}/deployments/preview`,
    { method: "POST", token, body: payload },
  );
}

/** Where a rollback would send each device, and why it cannot run now (if so). */
export function previewRollback(
  token: string,
  organizationId: string,
  deploymentId: string,
  deviceId?: string,
): Promise<RollbackPreview> {
  return apiRequest<RollbackPreview>(
    `/api/v1/organizations/${organizationId}/deployments/${deploymentId}/rollback-preview${onDevice(deviceId)}`,
    { token },
  );
}
