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

const SIZES = {
  sm: { box: "h-7 w-7 rounded-md", icon: "h-4 w-4", badge: "text-[9px] px-1 -bottom-1.5 -right-2" },
  md: {
    box: "h-9 w-9 rounded-lg",
    icon: "h-5 w-5",
    badge: "text-[10px] px-1 -bottom-1.5 -right-2",
  },
  lg: {
    box: "h-14 w-14 rounded-xl",
    icon: "h-8 w-8",
    badge: "text-xs px-1.5 -bottom-2 -right-2.5",
  },
};

/** A device type's icon: the family's icon in a tinted tile, with the badge in a pill at the corner. */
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
            "absolute whitespace-nowrap rounded-full font-semibold leading-tight text-midnight shadow-sm",
            sizes.badge,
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
