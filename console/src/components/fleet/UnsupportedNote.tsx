import { Info } from "lucide-react";

import { cn } from "@/lib/utils";

/**
 * A quiet note that says why something is missing or unavailable on this device, so the
 * console never shows an empty spot or a broken widget. One component keeps the wording
 * and style the same everywhere.
 */
export function UnsupportedNote({
  children,
  reason,
  className,
}: {
  /** What is missing, e.g. "Temperature: not available on this device". */
  children: React.ReactNode;
  /** Why, as the device or server said it; shown below and as the tooltip. */
  reason?: string | null;
  className?: string;
}) {
  return (
    <p
      className={cn("flex items-start gap-1.5 text-sm text-muted-foreground", className)}
      title={reason ?? undefined}
      data-testid="unsupported-note"
    >
      <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      <span>
        {children}
        {reason ? <span className="block text-xs text-muted-foreground/80">{reason}</span> : null}
      </span>
    </p>
  );
}
