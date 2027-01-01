import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { useModal } from "@/components/ui/useModal";
import { cn } from "@/lib/utils";

/** A modal panel at the right edge; Escape and the close button leave it. */
export function Sheet({
  title,
  onClose,
  busy,
  className,
  children,
}: {
  title: string;
  onClose: () => void;
  /** Something runs that closing would stop: Escape does nothing. */
  busy?: boolean;
  className?: string;
  children: ReactNode;
}) {
  const box = useModal(onClose, busy);
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/40">
      <div
        ref={box}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
        className={cn(
          "h-full w-full max-w-3xl overflow-y-auto border-l border-border bg-card p-6 shadow-lg outline-none",
          className,
        )}
      >
        <div className="mb-4 flex items-start justify-between gap-3">
          <h2 className="text-xl font-semibold">{title}</h2>
          <Button variant="ghost" size="sm" onClick={onClose} aria-label="Close">
            ✕
          </Button>
        </div>
        {children}
      </div>
    </div>
  );
}
