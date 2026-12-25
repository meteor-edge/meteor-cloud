import { apiRequest } from "@/api/http";

/** `problem`: runs, but says it cannot do its work. `off`: not switched on for this installation. */
export type ServiceStatus = "working" | "problem" | "down" | "off";

export type ServiceHealth = {
  key: string;
  name: string;
  technical_name: string;
  description: string;
  /** What stops working without it. */
  impact: string;
  status: ServiceStatus;
};

export type SystemHealth = {
  checked_at: string;
  services: ServiceHealth[];
};

export function getSystemHealth(token: string): Promise<SystemHealth> {
  return apiRequest<SystemHealth>("/api/v1/system/services", { token });
}
