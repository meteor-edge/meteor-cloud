import { CircleAlert, CircleCheck, CircleMinus, CircleX, type LucideIcon } from "lucide-react";

import type { ServiceStatus } from "@/api/systemHealth";
import { cn } from "@/lib/utils";

const STATUS: Record<ServiceStatus, { label: string; icon: LucideIcon; className: string }> = {
  working: { label: "Working", icon: CircleCheck, className: "bg-aurora text-midnight" },
  problem: { label: "Has a problem", icon: CircleAlert, className: "bg-ember text-midnight" },
  down: { label: "Not running", icon: CircleX, className: "bg-ember text-midnight" },
  off: { label: "Switched off", icon: CircleMinus, className: "bg-muted text-muted-foreground" },
};

export function ServiceStatusBadge({ status }: { status: ServiceStatus }) {
  const { label, icon: Icon, className } = STATUS[status];
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-1 text-xs font-semibold",
        className,
      )}
    >
      <Icon className="h-3.5 w-3.5" aria-hidden />
      {label}
    </span>
  );
}
