import { useQuery } from "@tanstack/react-query";

import { getAssistantStatus } from "@/api/assistant";
import { useAuth } from "@/auth/AuthContext";

/** Whether this organization has Meteora, the AI assistant, and whether the user may set it up. */
export function useAssistantStatus(organizationId: string | undefined) {
  const { token } = useAuth();
  return useQuery({
    queryKey: ["assistant-status", organizationId],
    queryFn: () => getAssistantStatus(token!, organizationId!),
    enabled: Boolean(token && organizationId),
    staleTime: 60_000,
    retry: false,
  }).data;
}
