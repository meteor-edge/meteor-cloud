import { useQuery } from "@tanstack/react-query";

import { getDevice } from "@/api/fleet/devices";
import { useAuth } from "@/auth/AuthContext";
import { DevicePicker as SharedDevicePicker } from "@/components/fleet/DevicePicker";

/** The shared device picker, with the signed-in user's token. */
export function DevicePicker({
  organizationId,
  value,
  onChange,
  label,
  single,
  disabled,
}: {
  organizationId: string;
  value: string[];
  onChange: (ids: string[]) => void;
  label: string;
  single?: boolean;
  disabled?: boolean;
}) {
  const { token } = useAuth();
  return (
    <SharedDevicePicker
      token={token ?? ""}
      organizationId={organizationId}
      value={value}
      onChange={(ids) => onChange(ids)}
      label={label}
      single={single}
      disabled={disabled}
      compact={single}
      floating={!single}
    />
  );
}

export function DeviceName({ organizationId, id }: { organizationId: string; id: string }) {
  const { token } = useAuth();
  const device = useQuery({
    queryKey: ["device-picker-name", organizationId, token, id],
    queryFn: () => getDevice(token!, organizationId, id),
    enabled: Boolean(token),
    retry: false,
    staleTime: 60_000,
  });
  return <>{device.data?.name ?? `device ${id.slice(0, 8)}`}</>;
}
