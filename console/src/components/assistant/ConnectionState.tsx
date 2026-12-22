import { cn } from "@/lib/utils";

/** Whether the AI provider answered the last request. Shows nothing before the first one. */
export function ConnectionState({ connected }: { connected: boolean | null }) {
  if (connected === null) return null;
  return (
    <span
      className="inline-flex items-center gap-1.5 text-xs text-muted-foreground"
      title={
        connected
          ? "The AI provider answered the last request."
          : "The last request to the AI provider failed."
      }
    >
      <span
        className={cn("size-2 rounded-full", connected ? "bg-emerald-500" : "bg-destructive")}
        aria-hidden
      />
      {connected ? "Connected" : "Not connected"}
    </span>
  );
}
