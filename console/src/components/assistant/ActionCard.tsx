import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { decideAction, type AssistantAction, type Conversation } from "@/api/assistant";
import { ApiError } from "@/api/http";
import { useAuth } from "@/auth/AuthContext";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const OUTCOME: Record<Exclude<AssistantAction["status"], "pending">, string> = {
  running: "Confirmed. The result is not known yet: check whether the change was made.",
  done: "Done",
  failed: "Not done",
  cancelled: "Cancelled",
  expired: "Too old to confirm. Ask again.",
};

type Props = {
  organizationId: string;
  /** Key of the conversation that holds the action. */
  queryKey: unknown[];
  action: AssistantAction;
  /** A new token. It comes once, also when this card is no longer on screen. */
  onSecret: (title: string, secret: string) => void;
};

/** A change the assistant prepared. It runs when the person confirms it here. */
export function ActionCard({ organizationId, queryKey, action, onSecret }: Props) {
  const { token } = useAuth();
  const queryClient = useQueryClient();
  const decide = useMutation({
    mutationFn: (decision: "confirm" | "cancel") =>
      decideAction(token!, organizationId, action.id, decision),
    onSuccess: async ({ secret: created, ...answer }) => {
      // Not into the cache.
      const decided = { ...answer, secret: null };
      if (created) onSecret(decided.title, created);
      await queryClient.cancelQueries({ queryKey });
      queryClient.setQueryData<Conversation>(
        queryKey,
        (old) =>
          old && {
            ...old,
            messages: old.messages.map((message) => ({
              ...message,
              actions: message.actions.map((item) => (item.id === decided.id ? decided : item)),
            })),
          },
      );
      // Whatever page is open may show what just changed.
      if (decided.status !== "cancelled") {
        void queryClient.invalidateQueries({
          predicate: (query) => !String(query.queryKey[0]).startsWith("assistant-conversation"),
        });
      }
    },
    // Decided in another tab, too old, or the connection was lost: show what the server knows.
    onError: () => queryClient.invalidateQueries({ queryKey }),
  });

  return (
    <section
      aria-label={action.title}
      className={cn(
        "space-y-3 rounded-lg border p-3 text-sm",
        action.danger ? "border-destructive" : "border-border",
      )}
    >
      <h3 className="break-words font-medium">{action.title}</h3>
      <dl className="space-y-2">
        {action.fields.map((field) => (
          <div key={field.label}>
            <dt className="text-xs text-muted-foreground">{field.label}</dt>
            <dd className="whitespace-pre-wrap break-words">{field.value}</dd>
          </div>
        ))}
      </dl>
      {decide.isError && (
        <p role="alert" className="text-destructive">
          {decide.error instanceof ApiError
            ? decide.error.message
            : "The connection was lost. Check whether the change was made."}
        </p>
      )}
      {action.status === "pending" ? (
        <div className="flex gap-2">
          <Button
            type="button"
            size="sm"
            variant={action.danger ? "outline" : "default"}
            className={cn(
              action.danger && "border-destructive text-destructive hover:bg-destructive/10",
            )}
            disabled={decide.isPending}
            onClick={() => decide.mutate("confirm")}
          >
            {decide.isPending && decide.variables === "confirm" ? "Working…" : "Confirm"}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={decide.isPending}
            onClick={() => decide.mutate("cancel")}
          >
            Cancel
          </Button>
        </div>
      ) : (
        <p role="status" className={cn(action.status === "failed" && "text-destructive")}>
          {OUTCOME[action.status]}
          {action.error && `: ${action.error}`}
          {action.note && `. ${action.note}`}
          {action.path && (
            <>
              {action.note?.endsWith(".") ? " " : ". "}
              <Link
                className="text-link hover:underline"
                to={`/organizations/${organizationId}${action.path}`}
              >
                Open
              </Link>
            </>
          )}
        </p>
      )}
    </section>
  );
}
