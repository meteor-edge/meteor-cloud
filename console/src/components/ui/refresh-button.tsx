import { RefreshCw } from "lucide-react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/** Icon button for pages whose data changes as devices report in. */
export function RefreshButton({
  label,
  spinning = false,
  disabled = false,
  onClick,
}: {
  label: string;
  spinning?: boolean;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <Button
      type="button"
      variant="outline"
      className="h-10 w-10 shrink-0 rounded-full p-0"
      aria-label={label}
      title={label}
      disabled={disabled || spinning}
      onClick={onClick}
    >
      <RefreshCw className={cn("h-4 w-4", spinning && "animate-spin")} aria-hidden />
    </Button>
  );
}
