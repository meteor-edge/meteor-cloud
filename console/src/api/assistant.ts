import { apiRequest } from "@/api/http";

/** Ask AI (docs/assistant.md). The provider's API key is write-only: it is never returned. */

export type AssistantStatus = { available: boolean; can_manage: boolean };

export type AssistantSettings = {
  enabled: boolean;
  available: boolean;
  base_url: string | null;
  model: string | null;
  default_base_url: string;
  default_model: string;
  api_key_set: boolean;
  api_key_last4: string | null;
  daily_token_budget: number | null;
  default_daily_token_budget: number;
  tokens_used_today: number;
  updated_at: string | null;
};

export type ProviderFields = {
  base_url: string | null;
  model: string | null;
  api_key?: string;
};

export type AssistantSettingsUpdate = Partial<ProviderFields> & {
  enabled?: boolean;
  clear_api_key?: boolean;
  daily_token_budget?: number | null;
};

const base = (organizationId: string) => `/api/v1/organizations/${organizationId}/assistant`;

export function getAssistantStatus(
  token: string,
  organizationId: string,
): Promise<AssistantStatus> {
  return apiRequest(`${base(organizationId)}/status`, { token });
}

export function getAssistantSettings(
  token: string,
  organizationId: string,
): Promise<AssistantSettings> {
  return apiRequest(`${base(organizationId)}/settings`, { token });
}

export function updateAssistantSettings(
  token: string,
  organizationId: string,
  body: AssistantSettingsUpdate,
): Promise<AssistantSettings> {
  return apiRequest(`${base(organizationId)}/settings`, { token, method: "PUT", body });
}

/** Asks the provider one tiny question with these settings, without saving them. */
export function testAssistantSettings(
  token: string,
  organizationId: string,
  body: ProviderFields,
): Promise<{ ok: boolean; error: string | null }> {
  return apiRequest(`${base(organizationId)}/settings/test`, { token, body });
}
