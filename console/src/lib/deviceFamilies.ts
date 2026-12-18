import type { ComponentType } from "react";
import { Cpu, PcCase } from "lucide-react";

import type { DeviceType } from "@/api/fleet";
import {
  BeagleBoardLogo,
  NvidiaLogo,
  RaspberryPiLogo,
  type FamilyIconProps,
} from "@/components/fleet/BrandIcons";

export type FamilyLook = { icon: ComponentType<FamilyIconProps>; color: string; label: string };

/**
 * How each board family looks. The board maker's logo, or a neutral icon without one.
 * A family missing here (a newer server) gets the generic look, so adding a family
 * on the server never breaks the console; add an entry here to give it its own icon.
 */
export const FAMILY_LOOKS: Record<string, FamilyLook> = {
  "raspberry-pi": { icon: RaspberryPiLogo, color: "#e0306a", label: "Raspberry Pi" },
  jetson: { icon: NvidiaLogo, color: "#76b900", label: "NVIDIA Jetson" },
  beagleboard: { icon: BeagleBoardLogo, color: "#ff8a3d", label: "BeagleBoard" },
  x86: { icon: PcCase, color: "#0498fd", label: "x86 PC" },
  other: { icon: Cpu, color: "#9db0d0", label: "Other" },
};

const GENERIC: FamilyLook = { icon: Cpu, color: "#9db0d0", label: "Other" };

/** Own keys only: a reported board such as "constructor" must not find Object's members. */
function lookFor(family: string | null | undefined): FamilyLook | undefined {
  return family && Object.hasOwn(FAMILY_LOOKS, family) ? FAMILY_LOOKS[family] : undefined;
}

export function familyLook(family: string | null | undefined): FamilyLook {
  return lookFor(family) ?? GENERIC;
}

/** The family's label, or the key itself for a family this console does not know yet. */
export function familyLabel(family: string | null | undefined): string {
  if (!family) return "Other";
  return lookFor(family)?.label ?? family;
}

/** Types grouped by family, in the server's family order; no family goes with "other", unknown families before it. */
export function groupByFamily(
  types: DeviceType[],
  order: string[],
): Array<{ family: string; types: DeviceType[] }> {
  const byFamily = new Map<string, DeviceType[]>();
  for (const type of types) {
    const family = type.family || "other";
    byFamily.set(family, [...(byFamily.get(family) ?? []), type]);
  }
  const rank = (family: string) => {
    if (family === "other") return order.length + 1;
    const index = order.indexOf(family);
    return index === -1 ? order.length : index;
  };
  return [...byFamily.entries()]
    .sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
    .map(([family, grouped]) => ({ family, types: grouped }));
}
