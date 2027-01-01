import { useEffect, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";

import { listenMqttEvents, publishMqttTest } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { cn, formatDateTime } from "@/lib/utils";

type Message = {
  direction: "sent" | "received";
  topic: string;
  payload: string;
  at: string;
};

/**
 * Topics a device publishes on (contracts/device-agent-v1.md, "MQTT"). The default, events, is
 * one the MQTT forwarder already takes, so watching it adds no broker subscription; "#" also
 * shows commands sent to the device, from here or from the platform (ping, sync).
 */
const RECEIVE_TOPICS = [
  { suffix: "events", label: "events" },
  { suffix: "status", label: "status" },
  { suffix: "metrics", label: "metrics (every 60 s)" },
  { suffix: "commands/result", label: "commands/result" },
  { suffix: "#", label: "Everything, including commands to the device" },
] as const;

const DEFAULT_PAYLOAD = '{"message": "hello from console"}';
const MAX_MESSAGES = 100;

type Props = {
  token: string;
  organizationId: string;
  deviceId: string;
  canPublish: boolean;
};

/**
 * A small MQTT test client for one device: send to the device's commands topic and watch
 * what the device publishes, with the matching meteorcli command next to each side.
 */
export function DeviceMqttTester({ token, organizationId, deviceId, canPublish }: Props) {
  const prefix = `devices/${deviceId}/`;
  const commandsTopic = `${prefix}commands`;
  const [payload, setPayload] = useState(DEFAULT_PAYLOAD);
  const [receiveSuffix, setReceiveSuffix] = useState<string>("events");
  // Paused until asked: a busy device would fill the list before anyone looks at it.
  const [live, setLive] = useState(false);
  const [messages, setMessages] = useState<Message[]>([]);
  const [error, setError] = useState<string | null>(null);
  const seenRef = useRef(new Set<string>());

  const receiveTopic = prefix + receiveSuffix;
  // When the stream carries the commands topic, a send comes back on it: show that copy only.
  const streamShowsSends = live && receiveSuffix === "#";

  useEffect(() => {
    if (!live) return;
    // A new stream replays the server's recent messages, so start from an empty list.
    setError(null);
    setMessages([]);
    seenRef.current = new Set();
    return listenMqttEvents(
      token,
      organizationId,
      receiveTopic,
      (event) => {
        const key = `${event.topic}\n${event.received_at}\n${event.payload}`;
        if (seenRef.current.has(key)) return;
        seenRef.current.add(key);
        add({
          direction: event.topic === commandsTopic ? "sent" : "received",
          topic: event.topic,
          payload: event.payload,
          at: event.received_at,
        });
      },
      (err) => {
        setError(err.message);
        setLive(false);
      },
    );
  }, [token, organizationId, receiveTopic, commandsTopic, live]);

  function add(message: Message) {
    setMessages((current) => [message, ...current].slice(0, MAX_MESSAGES));
  }

  const send = useMutation({
    mutationFn: () => publishMqttTest(token, organizationId, { topic: commandsTopic, payload }),
    onSuccess: (result) => {
      setError(null);
      if (streamShowsSends) return;
      add({
        direction: "sent",
        topic: result.topic,
        payload: result.payload,
        at: new Date().toISOString(),
      });
    },
    onError: (err: unknown) =>
      setError(err instanceof ApiError ? err.message : "Could not send the message."),
  });

  return (
    <div className="space-y-4">
      <div className={cn("grid gap-4", canPublish && "md:grid-cols-2")}>
        {canPublish && (
          <section className="space-y-3 rounded-md border border-border p-4">
            <div>
              <h3 className="font-semibold">Send to device</h3>
              <p className="mt-1 font-mono text-xs text-muted-foreground">{commandsTopic}</p>
            </div>
            <div className="space-y-2">
              <Label htmlFor="mqtt-send-payload">Message</Label>
              <textarea
                id="mqtt-send-payload"
                className="min-h-20 w-full rounded-md border border-input bg-field px-3 py-2 font-mono text-sm text-foreground"
                value={payload}
                onChange={(event) => setPayload(event.target.value)}
              />
            </div>
            <Button type="button" onClick={() => send.mutate()} disabled={send.isPending}>
              {send.isPending ? "Sending…" : "Send"}
            </Button>
            <CliHint label="Read it on the device" command="meteorcli mqtt-listen" />
          </section>
        )}

        <section className="space-y-3 rounded-md border border-border p-4">
          <div className="flex items-start justify-between gap-2">
            <div>
              <h3 className="font-semibold">Receive from device</h3>
              <p className="mt-1 flex items-center gap-2 text-xs text-muted-foreground">
                <span
                  className={cn(
                    "h-2 w-2 rounded-full",
                    live ? "animate-pulse bg-green-500" : "bg-muted-foreground",
                  )}
                />
                {live ? "Listening" : "Paused"}
              </p>
            </div>
            <Button
              type="button"
              variant={live ? "outline" : "default"}
              size="sm"
              onClick={() => setLive(!live)}
            >
              {live ? "Pause" : "Start listening"}
            </Button>
          </div>
          <div className="space-y-2">
            <Label htmlFor="mqtt-receive-topic">Topic</Label>
            <select
              id="mqtt-receive-topic"
              className="w-full rounded-md border border-input bg-field px-3 py-2 text-sm text-foreground"
              value={receiveSuffix}
              onChange={(event) => setReceiveSuffix(event.target.value)}
            >
              {RECEIVE_TOPICS.map((t) => (
                <option key={t.suffix} value={t.suffix}>
                  {t.label}
                </option>
              ))}
            </select>
            <p className="font-mono text-xs text-muted-foreground">{receiveTopic}</p>
          </div>
          <CliHint label="Send one from the device" command="meteorcli mqtt-test events 'hello'" />
        </section>
      </div>

      {error && (
        <p className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">{error}</p>
      )}

      <section>
        <div className="flex items-center justify-between">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            Messages
          </h3>
          {messages.length > 0 && (
            <Button type="button" variant="ghost" size="sm" onClick={() => setMessages([])}>
              Clear
            </Button>
          )}
        </div>
        {messages.length === 0 ? (
          <p className="mt-2 text-sm text-muted-foreground">
            {live
              ? "Nothing yet. Send a message, or run a command on the device."
              : "Paused. Press Start listening to see what the device sends."}
          </p>
        ) : (
          <ol className="mt-2 divide-y divide-border rounded-md border border-border">
            {messages.map((message, index) => (
              <li key={`${message.at}-${index}`} className="space-y-1 px-3 py-2">
                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs">
                  <span
                    className={cn(
                      "font-semibold uppercase tracking-wide",
                      message.direction === "sent" ? "text-nav" : "text-aurora",
                    )}
                  >
                    {message.direction === "sent" ? "↑ To device" : "↓ From device"}
                  </span>
                  <span className="font-mono text-foreground">
                    {message.topic.startsWith(prefix)
                      ? message.topic.slice(prefix.length)
                      : message.topic}
                  </span>
                  <span className="ml-auto text-muted-foreground">
                    {formatDateTime(message.at)}
                  </span>
                </div>
                <pre className="overflow-x-auto whitespace-pre-wrap break-all font-mono text-sm">
                  {pretty(message.payload)}
                </pre>
              </li>
            ))}
          </ol>
        )}
      </section>
    </div>
  );
}

function CliHint({ label, command }: { label: string; command: string }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    await navigator.clipboard.writeText(command);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  }
  return (
    <div className="space-y-1">
      <p className="text-xs text-muted-foreground">{label}</p>
      <div className="flex items-center gap-2 rounded-md bg-background px-3 py-2">
        <code className="min-w-0 flex-1 overflow-x-auto whitespace-nowrap font-mono text-xs">
          {command}
        </code>
        <Button type="button" variant="ghost" size="sm" onClick={copy}>
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
    </div>
  );
}

function pretty(payload: string): string {
  const raw = payload.trim();
  if (!raw.startsWith("{") && !raw.startsWith("[")) return payload;
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return payload;
  }
}
