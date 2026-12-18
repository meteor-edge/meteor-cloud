import { familyLabel, familyLook } from "@/lib/deviceFamilies";
import { cn } from "@/lib/utils";

type Props = {
  family?: string | null;
  badge?: string | null;
  size?: "sm" | "md" | "lg";
  className?: string;
  /** Accessible name; defaults to the family and badge. */
  title?: string;
};

// The badge hangs over the tile's bottom edge, low enough to leave the centred logo free.
const SIZES = {
  sm: {
    box: "h-8 w-8 rounded-[10px]",
    icon: "h-[18px] w-[18px]",
    badge: "-bottom-[5px] h-[11px] min-w-[14px] px-[3px] text-[8px]",
  },
  md: {
    box: "h-11 w-11 rounded-xl",
    icon: "h-6 w-6",
    badge: "-bottom-1.5 h-3.5 min-w-[18px] px-1 text-[9px]",
  },
  lg: {
    box: "h-16 w-16 rounded-2xl",
    icon: "h-9 w-9",
    badge: "-bottom-2 h-[18px] min-w-6 px-1.5 text-[11px]",
  },
};

/** A device type's icon: the family's logo centred in a tinted tile, with the badge centred on its bottom edge. */
export function DeviceTypeIcon({ family, badge, size = "md", className, title }: Props) {
  const look = familyLook(family);
  const Icon = look.icon;
  const sizes = SIZES[size];
  const label = title ?? [familyLabel(family), badge].filter(Boolean).join(" ");
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className={cn(
        "relative inline-flex shrink-0 items-center justify-center",
        sizes.box,
        className,
      )}
      style={{
        color: look.color,
        backgroundColor: `color-mix(in srgb, ${look.color} 16%, transparent)`,
        boxShadow: `inset 0 0 0 1px color-mix(in srgb, ${look.color} 38%, transparent)`,
      }}
    >
      <Icon className={sizes.icon} aria-hidden="true" strokeWidth={1.8} />
      {badge && (
        <span
          data-testid="device-type-badge"
          className={cn(
            "absolute left-1/2 flex -translate-x-1/2 items-center justify-center whitespace-nowrap rounded-full font-bold tracking-tight text-midnight ring-2 ring-card",
            sizes.badge,
            // After the size: tailwind-merge drops a leading-* that comes before a text size.
            "leading-none",
          )}
          style={{ backgroundColor: look.color }}
          aria-hidden="true"
        >
          {badge}
        </span>
      )}
    </span>
  );
}

/** A device type's small icon and name, for tables; "—" without a type. */
export function DeviceTypeLabel({
  deviceType,
}: {
  deviceType: { name: string; family?: string | null; badge?: string | null } | undefined;
}) {
  if (!deviceType) return <>—</>;
  return (
    <span className="inline-flex items-center gap-2">
      <DeviceTypeIcon family={deviceType.family} badge={deviceType.badge} size="sm" />
      <span>{deviceType.name}</span>
    </span>
  );
}
