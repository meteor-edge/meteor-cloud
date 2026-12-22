import { ApiError, apiEvents, apiRequest } from "@/api/http";

/** Meteora, the AI assistant (docs/assistant.md). The provider's API key is write-only: it is never returned. */

export type AssistantStatus = {
  available: boolean;
  /** Whether the last request to the provider worked. Null: none yet with these settings. */
  connected: boolean | null;
  can_manage: boolean;
};

export type AssistantSettings = {
  enabled: boolean;
  available: boolean;
  connected: boolean | null;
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

export type ConversationSummary = {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
};

/** A change the assistant prepared. Nothing runs until it is confirmed. */
export type AssistantAction = {
  id: string;
  title: string;
  fields: { label: string; value: string }[];
  danger: boolean;
  status: "pending" | "running" | "done" | "failed" | "cancelled" | "expired";
  error: string | null;
  /** Console page of what was changed, below /organizations/<id>. */
  path: string | null;
  /** More than "Done", such as a part that could not be done. */
  note: string | null;
  /** A new token, only in the answer to the confirmation that created it. */
  secret: string | null;
  expires_at: string;
};

export type AssistantMessage = {
  id: string;
  role: "user" | "assistant";
  /** Markdown for an answer, plain text for a question. */
  content: string;
  /** Names of the tools an answer is based on. */
  tools: string[];
  /** Changes proposed with an answer. */
  actions: AssistantAction[];
  created_at: string;
};

export type Conversation = ConversationSummary & { busy: boolean; messages: AssistantMessage[] };

/** The signed-in user's own conversations, latest first. */
export function listConversations(
  token: string,
  organizationId: string,
): Promise<ConversationSummary[]> {
  return apiRequest(`${base(organizationId)}/conversations`, { token });
}

export function createConversation(
  token: string,
  organizationId: string,
): Promise<ConversationSummary> {
  return apiRequest(`${base(organizationId)}/conversations`, { token, method: "POST" });
}

export function getConversation(
  token: string,
  organizationId: string,
  conversationId: string,
): Promise<Conversation> {
  return apiRequest(`${base(organizationId)}/conversations/${conversationId}`, { token });
}

export function deleteConversation(
  token: string,
  organizationId: string,
  conversationId: string,
): Promise<void> {
  return apiRequest(`${base(organizationId)}/conversations/${conversationId}`, {
    token,
    method: "DELETE",
  });
}

/** What happens while an answer is made. Text before a tool was not the answer yet. */
export type AnswerEvent =
  { type: "text"; text: string } | { type: "tool"; name: string | null; change: boolean };

/** Resolves when the answer is ready, with the question and the answer. `page` is the open page's path. */
export async function askAssistant(
  token: string,
  organizationId: string,
  conversationId: string,
  body: { content: string; page?: string },
  onEvent: (event: AnswerEvent) => void,
): Promise<{ messages: AssistantMessage[] }> {
  const path = `${base(organizationId)}/conversations/${conversationId}/messages?stream=1`;
  for await (const { event, data } of apiEvents(path, { token, body })) {
    if (event === "text") onEvent({ type: "text", ...(data as { text: string }) });
    if (event === "tool")
      onEvent({ type: "tool", ...(data as { name: string | null; change: boolean }) });
    if (event === "done") return data as { messages: AssistantMessage[] };
    if (event === "error") {
      const { status, code, message } = data as { status: number; code: string; message: string };
      throw new ApiError(status, code, message);
    }
  }
  throw new TypeError("The connection ended before the answer did");
}

/** Confirming runs the change as the signed-in user. A change that was refused comes back as "failed". */
export function decideAction(
  token: string,
  organizationId: string,
  actionId: string,
  decision: "confirm" | "cancel",
): Promise<AssistantAction> {
  return apiRequest(`${base(organizationId)}/actions/${actionId}/${decision}`, {
    token,
    method: "POST",
  });
}
