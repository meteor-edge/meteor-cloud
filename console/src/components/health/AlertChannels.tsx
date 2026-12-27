import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import {
  addAlertChannel,
  deleteAlertChannel,
  listAlertChannels,
  testAlertChannel,
  type AlertChannel,
  type AlertChannelKind,
  type NewAlertChannel,
} from "@/api/systemHealth";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Loading } from "@/components/ui/loading";
import { KIND_LABEL } from "@/pages/rules/channelKinds";
import { errorText, selectClass } from "@/pages/rules/shared";

/** Who is told when a service stops working and when it works again. */
export function AlertChannels({ token }: { token: string }) {
  const [adding, setAdding] = useState(false);
  const queryClient = useQueryClient();
  const queryKey = ["service-alert-channels", token];
  const list = useQuery({ queryKey, queryFn: () => listAlertChannels(token) });
  const refresh = () => queryClient.invalidateQueries({ queryKey });
  const channels = list.data?.channels ?? [];

  return (
    <section
      aria-label="Alerts"
      className="rounded-lg border border-border bg-card p-5 shadow-glow"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-foreground">Alerts</h2>
          <p className="mt-1 text-sm text-muted-foreground">
            {channels.length > 0
              ? "You get a message when a service has not worked for about 3 minutes, and another when it works again."
              : "Get a message when a service stops working, and another when it works again."}
          </p>
        </div>
        {list.data && !adding && (
          <Button size="sm" variant="outline" onClick={() => setAdding(true)}>
            Add alert
          </Button>
        )}
      </div>
      {list.isLoading && <Loading size="sm" label="Loading alerts…" className="mt-3" />}
      {list.isError && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          {errorText(list.error, "The alerts could not be loaded.")}
        </p>
      )}
      {channels.length > 0 && (
        <ul className="mt-3 divide-y divide-border text-sm">
          {channels.map((channel) => (
            <Channel key={channel.id} token={token} channel={channel} onRemoved={refresh} />
          ))}
        </ul>
      )}
      {adding && (
        <AddForm
          token={token}
          emailAvailable={list.data?.email_available ?? false}
          onClose={() => setAdding(false)}
          onAdded={() => {
            setAdding(false);
            refresh();
          }}
        />
      )}
      <p className="mt-3 text-xs text-muted-foreground">
        If the main server itself stops, it can only tell you once it runs again.
      </p>
    </section>
  );
}

function Channel({
  token,
  channel,
  onRemoved,
}: {
  token: string;
  channel: AlertChannel;
  onRemoved: () => void;
}) {
  const test = useMutation({ mutationFn: () => testAlertChannel(token, channel.id) });
  const remove = useMutation({
    mutationFn: () => deleteAlertChannel(token, channel.id),
    onSuccess: onRemoved,
  });
  const error = test.error ?? remove.error;
  return (
    <li className="py-3">
      <div className="flex items-center justify-between gap-3">
        <p className="min-w-0 truncate" title={channel.label}>
          <span className="font-medium text-foreground">{KIND_LABEL[channel.kind]}</span>{" "}
          <span className="text-muted-foreground">{channel.label}</span>
        </p>
        <span className="flex shrink-0 gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={test.isPending}
            onClick={() => test.mutate()}
          >
            {test.isPending ? "Sending…" : "Send test"}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            aria-label={`Remove ${KIND_LABEL[channel.kind]} ${channel.label}`}
            disabled={remove.isPending}
            onClick={() => {
              if (window.confirm(`Stop sending alerts to ${channel.label}?`)) remove.mutate();
            }}
          >
            Remove
          </Button>
        </span>
      </div>
      {test.data && !error && (
        <p role="status" className={test.data.delivered ? "text-foreground" : "text-destructive"}>
          {test.data.delivered
            ? `Test message sent. ${test.data.error ?? ""}`
            : `Not delivered. ${test.data.error ?? ""}`}
        </p>
      )}
      {error && (
        <p role="alert" className="text-destructive">
          {errorText(error, "That did not work.")}
        </p>
      )}
    </li>
  );
}

function AddForm({
  token,
  emailAvailable,
  onClose,
  onAdded,
}: {
  token: string;
  emailAvailable: boolean;
  onClose: () => void;
  onAdded: () => void;
}) {
  const [kind, setKind] = useState<AlertChannelKind>(emailAvailable ? "email" : "telegram");
  const [recipients, setRecipients] = useState("");
  const [chatId, setChatId] = useState("");
  const [botToken, setBotToken] = useState("");
  const [url, setUrl] = useState("");
  const add = useMutation({
    mutationFn: () => {
      const body: NewAlertChannel = { kind };
      if (kind === "email") body.recipients = recipients.split(/[\s,;]+/).filter(Boolean);
      else if (kind === "telegram")
        Object.assign(body, { chat_id: chatId.trim(), secret: botToken.trim() });
      else body.url = url.trim();
      return addAlertChannel(token, body);
    },
    onSuccess: onAdded,
  });
  const blocked = kind === "email" && !emailAvailable;

  return (
    <form
      className="mt-4 space-y-3 border-t border-border pt-4"
      onSubmit={(event) => {
        event.preventDefault();
        add.mutate();
      }}
    >
      <div>
        <Label htmlFor="alert-kind">Send to</Label>
        <select
          id="alert-kind"
          className={selectClass}
          value={kind}
          onChange={(event) => setKind(event.target.value as AlertChannelKind)}
        >
          {(Object.keys(KIND_LABEL) as AlertChannelKind[]).map((option) => (
            <option key={option} value={option}>
              {KIND_LABEL[option]}
            </option>
          ))}
        </select>
      </div>
      {blocked && (
        <p className="text-sm text-muted-foreground">
          Email needs a mail server. Set RULES_SMTP_HOST and RULES_SMTP_FROM on the server first.
        </p>
      )}
      {kind === "email" && !blocked && (
        <div>
          <Label htmlFor="alert-recipients">Email addresses</Label>
          <Input
            id="alert-recipients"
            className="mt-1"
            value={recipients}
            onChange={(event) => setRecipients(event.target.value)}
            placeholder="you@example.com, team@example.com"
            required
          />
        </div>
      )}
      {kind === "telegram" && (
        <>
          <div className="grid gap-3 md:grid-cols-2">
            <div>
              <Label htmlFor="alert-token">Bot token</Label>
              <Input
                id="alert-token"
                className="mt-1"
                type="password"
                autoComplete="new-password"
                value={botToken}
                onChange={(event) => setBotToken(event.target.value)}
                placeholder="123456789:AA…"
                required
              />
            </div>
            <div>
              <Label htmlFor="alert-chat">Chat ID</Label>
              <Input
                id="alert-chat"
                className="mt-1"
                value={chatId}
                onChange={(event) => setChatId(event.target.value)}
                placeholder="-1001234567890 or @channelname"
                required
              />
            </div>
          </div>
          <p className="text-xs text-muted-foreground">
            Create a bot with @BotFather in Telegram and copy its token. Send the bot a message,
            then open https://api.telegram.org/bot&lt;token&gt;/getUpdates to read the chat ID.
          </p>
        </>
      )}
      {(kind === "slack" || kind === "webhook") && (
        <div>
          <Label htmlFor="alert-url">{kind === "slack" ? "Slack webhook URL" : "URL"}</Label>
          <Input
            id="alert-url"
            className="mt-1"
            type="url"
            value={url}
            onChange={(event) => setUrl(event.target.value)}
            placeholder={
              kind === "slack" ? "https://hooks.slack.com/services/…" : "https://example.com/hook"
            }
            required
          />
        </div>
      )}
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={add.isPending || blocked}>
          Save alert
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={onClose}>
          Cancel
        </Button>
      </div>
      {add.isError && (
        <p role="alert" className="text-sm text-destructive">
          {errorText(add.error, "The alert could not be saved.")}
        </p>
      )}
    </form>
  );
}
