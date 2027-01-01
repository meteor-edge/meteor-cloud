import type { ReactNode } from "react";
import { X } from "lucide-react";
import { createPortal } from "react-dom";

import { useModal } from "@/components/ui/useModal";
import { cn } from "@/lib/utils";

/** A modal: Escape and the close button leave it, and focus returns to where it was. */
export function Dialog({
  title,
  description,
  onClose,
  className,
  children,
}: {
  title: string;
  description?: ReactNode;
  onClose: () => void;
  className?: string;
  children: ReactNode;
}) {
  const box = useModal(onClose);

  // On the body: a card's backdrop-filter would confine a fixed overlay to the card.
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-overlay p-4">
      <div
        ref={box}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
        className={cn(
          "max-h-full w-full max-w-lg overflow-y-auto rounded-lg border border-border bg-[var(--dialog)] p-6 shadow-glow outline-none",
          className,
        )}
      >
        <div className="mb-4 flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 className="text-lg font-semibold">{title}</h2>
            {description && <p className="mt-1 text-sm text-muted-foreground">{description}</p>}
          </div>
          <button
            type="button"
            className="shrink-0 rounded-md p-1 text-muted-foreground hover:bg-secondary hover:text-foreground"
            aria-label="Close"
            onClick={onClose}
          >
            <X className="h-4 w-4" aria-hidden />
          </button>
        </div>
        {children}
      </div>
    </div>,
    document.body,
  );
}
