import { useQuery } from "@tanstack/react-query";

import { listDeviceTypeFamilies } from "@/api/fleet";
import { DeviceTypeIcon } from "@/components/fleet/DeviceTypeIcon";
import { FAMILY_LOOKS, familyLabel } from "@/lib/deviceFamilies";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const SELECT = "h-10 w-full rounded-md border border-input bg-field px-3 text-sm text-foreground";

/** "" means "not set": on create the server guesses the family from the name. */
export type FamilyFields = { family: string; badge: string };

/** Family select and badge input of the device type forms, with a live icon preview. */
export function DeviceTypeFamilyFields({
  token,
  organizationId,
  idPrefix,
  value,
  onChange,
  emptyLabel,
}: {
  token: string;
  organizationId: string;
  idPrefix: string;
  value: FamilyFields;
  onChange: (next: FamilyFields) => void;
  /** Label of the "no family" option. */
  emptyLabel: string;
}) {
  const familiesQuery = useQuery({
    queryKey: ["device-type-families", organizationId, token],
    queryFn: () => listDeviceTypeFamilies(token, organizationId),
    enabled: Boolean(token && organizationId),
    staleTime: Infinity,
  });
  // Until the list loads (or if it fails), offer the families this console knows.
  const families =
    familiesQuery.data ??
    Object.entries(FAMILY_LOOKS).map(([key, look]) => ({ key, label: look.label }));
  const known = families.some((family) => family.key === value.family);

  return (
    <>
      <div>
        <Label htmlFor={`${idPrefix}-family`}>Family</Label>
        <div className="flex items-center gap-3">
          <select
            id={`${idPrefix}-family`}
            className={SELECT}
            value={value.family}
            onChange={(event) => onChange({ ...value, family: event.target.value })}
          >
            <option value="">{emptyLabel}</option>
            {!known && value.family && (
              <option value={value.family}>{familyLabel(value.family)}</option>
            )}
            {families.map((family) => (
              <option key={family.key} value={family.key}>
                {family.label}
              </option>
            ))}
          </select>
          <DeviceTypeIcon family={value.family || null} badge={value.badge || null} />
        </div>
      </div>
      <div>
        <Label htmlFor={`${idPrefix}-badge`}>Badge</Label>
        <Input
          id={`${idPrefix}-badge`}
          value={value.badge}
          maxLength={6}
          onChange={(event) => onChange({ ...value, badge: event.target.value })}
          placeholder="Shown on the icon, e.g. 5 or CM4"
        />
      </div>
    </>
  );
}
