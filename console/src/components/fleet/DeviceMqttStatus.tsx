import { latest, mqttStateOf, type MqttFields, type MqttState } from "@/lib/mqttStatus";
import { formatDateTime } from "@/lib/utils";

const STATES: Record<MqttState, { label: string; dot: string; hint: string }> = {
  connected: { label: "Connected", dot: "bg-green-500", hint: "" },
  stale: {
    label: "No recent messages",
    dot: "bg-amber-500",
    hint: "The device reported online but has not published for a few minutes. The broker marks it offline if the connection is lost.",
  },
  disconnected: {
    label: "Disconnected",
    dot: "bg-destructive",
    hint: "The device left the broker. The agent reconnects on its own.",
  },
  waiting: {
    label: "Waiting for the device",
    dot: "bg-muted-foreground",
    hint: "The agent connects to MQTT on its next heartbeat and fetches new credentials if needed.",
  },
  not_configured: {
    label: "Not configured",
    dot: "bg-muted-foreground",
    hint: "This device has no MQTT credentials yet.",
  },
};

/** One line: broker connection state and the last message, with a hint when it is not healthy. */
export function DeviceMqttStatus({ device, now }: { device: MqttFields; now?: number }) {
  const state = mqttStateOf(device, now);
  const shown = STATES[state];
  const last = latest(device.mqtt_status_at, device.mqtt_metrics_at);
  return (
    <div className="space-y-1">
      <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm">
        <span className={`h-2 w-2 rounded-full ${shown.dot}`} />
        <span className="font-medium">{shown.label}</span>
        <span className="text-muted-foreground">
          · Last message {last ? formatDateTime(last) : "never"}
        </span>
      </p>
      {shown.hint && <p className="text-sm text-muted-foreground">{shown.hint}</p>}
    </div>
  );
}
