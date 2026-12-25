import { useId } from "react";

import { cn } from "@/lib/utils";

/** The logo's meteor in flight. Decorative: put the words next to it (see Loading). */
export function MeteorLoader({ className }: { className?: string }) {
  const id = useId();
  const tail = `${id}-tail`;
  const streak = `${id}-streak`;
  const head = `${id}-head`;
  const glow = `${id}-glow`;
  return (
    <svg
      viewBox="0 0 96 64"
      fill="none"
      strokeLinecap="round"
      className={cn("meteor-loader h-16 w-24 shrink-0", className)}
      aria-hidden
    >
      <defs>
        {/* User space units: a horizontal line has no height for a box gradient to fill. */}
        <linearGradient id={tail} gradientUnits="userSpaceOnUse" x1="6" y1="0" x2="68" y2="0">
          <stop offset="0" stopColor="var(--meteor-cyan)" stopOpacity="0" />
          <stop offset="0.55" stopColor="var(--meteor-cyan)" />
          <stop offset="1" stopColor="var(--cloud-blue)" />
        </linearGradient>
        <linearGradient id={streak} gradientUnits="userSpaceOnUse" x1="14" y1="0" x2="70" y2="0">
          <stop offset="0" stopColor="var(--meteor-cyan)" stopOpacity="0" />
          <stop offset="0.5" stopColor="var(--meteor-cyan)" />
          <stop offset="1" stopColor="var(--sky-blue)" stopOpacity="0" />
        </linearGradient>
        <linearGradient id={head} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="var(--meteor-cyan)" />
          <stop offset="0.55" stopColor="var(--cloud-blue)" />
          <stop offset="1" stopColor="var(--cosmic-blue)" />
        </linearGradient>
        <radialGradient id={glow}>
          <stop offset="0.35" stopColor="var(--meteor-cyan)" stopOpacity="0.6" />
          <stop offset="1" stopColor="var(--meteor-cyan)" stopOpacity="0" />
        </radialGradient>
      </defs>
      <g transform="rotate(-15 48 32)">
        <g stroke={`url(#${streak})`} strokeWidth="3.5">
          <path className="meteor-loader-streak" d="M14 20H66" strokeDasharray="16 28" />
          <path
            className="meteor-loader-streak meteor-loader-streak-2"
            d="M14 44H70"
            strokeDasharray="12 32"
          />
          <path
            className="meteor-loader-streak meteor-loader-streak-3"
            d="M22 53H70"
            strokeDasharray="18 26"
          />
        </g>
        <g className="meteor-loader-body">
          <path d="M8 32H66" stroke={`url(#${tail})`} strokeWidth="5" />
          <circle
            className="meteor-loader-glow"
            cx="70"
            cy="32"
            r="17"
            fill={`url(#${glow})`}
            opacity="0.7"
          />
          <circle cx="70" cy="32" r="9" fill={`url(#${head})`} />
        </g>
      </g>
    </svg>
  );
}

/**
 * Shown while data loads. "md" fills an empty page or table; "sm" is one line for
 * panels, dialogs and menus.
 */
export function Loading({
  label = "Loading…",
  size = "md",
  className,
}: {
  label?: string;
  size?: "sm" | "md";
  className?: string;
}) {
  return (
    <div
      role="status"
      className={cn(
        "loading-appear flex items-center text-sm text-muted-foreground",
        // On a phone a table is wider than the screen: stay centered in the part that shows.
        size === "md" ? "max-w-[calc(100vw-2rem)] flex-col justify-center gap-2 py-10" : "gap-2",
        className,
      )}
    >
      <MeteorLoader className={size === "sm" ? "h-6 w-9" : undefined} />
      <span>{label}</span>
    </div>
  );
}

/** Loading as the only row of a table. */
export function LoadingRow({ colSpan, label }: { colSpan: number; label?: string }) {
  return (
    <tr>
      <td colSpan={colSpan} className="px-4">
        <Loading label={label} />
      </td>
    </tr>
  );
}
