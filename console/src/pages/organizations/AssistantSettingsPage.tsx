import { FormEvent, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";

import {
  getAssistantSettings,
  testAssistantSettings,
  updateAssistantSettings,
  type AssistantSettings,
  type AssistantSettingsUpdate,
} from "@/api/assistant";
import { ApiError } from "@/api/http";
import { useAuth } from "@/auth/AuthContext";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const PRESETS = [
  { name: "OpenAI", url: "", model: "" },
  { name: "Azure OpenAI", url: "https://YOUR-RESOURCE.openai.azure.com/openai/v1", model: "" },
  { name: "OpenRouter", url: "https://openrouter.ai/api/v1", model: "openai/gpt-4o-mini" },
  { name: "Ollama", url: "http://YOUR-SERVER:11434/v1", model: "" },
];

/** Owners and admins choose which AI provider answers Meteora, and with which key. */
export function AssistantSettingsPage() {
  const { organizationId = "" } = useParams();
  const { token } = useAuth();
  const settings = useQuery({
    queryKey: ["assistant-settings", organizationId, token],
    queryFn: () => getAssistantSettings(token!, organizationId),
    enabled: Boolean(token && organizationId),
    retry: false,
  });

  return (
    <section className="mx-auto max-w-xl space-y-6">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight">AI assistant</h1>
          <p className="mt-2 text-muted-foreground">
            Members ask about devices, alerts and how to do things. The assistant can only do what
            the member asking may do.
          </p>
        </div>
        <Button variant="secondary" asChild>
          <Link to={`/organizations/${organizationId}/settings`}>Back</Link>
        </Button>
      </div>
      {settings.isLoading && <p className="text-muted-foreground">Loading settings…</p>}
      {settings.error && (
        <p className="text-sm text-destructive" role="alert">
          {settings.error instanceof ApiError
            ? settings.error.message
            : "Could not load the assistant settings."}
        </p>
      )}
      {settings.data && (
        <SettingsForm key={organizationId} organizationId={organizationId} saved={settings.data} />
      )}
    </section>
  );
}

function SettingsForm({
  organizationId,
  saved,
}: {
  organizationId: string;
  saved: AssistantSettings;
}) {
  const { token } = useAuth();
  const queryClient = useQueryClient();
  // What the fields started from. Only changed ones are sent, so saving an old page does not
  // undo what another admin saved meanwhile.
  const [loaded, setLoaded] = useState(saved);
  // Before the first save the switch is on: saving a key is meant to turn the assistant on.
  const [enabled, setEnabled] = useState(saved.enabled || saved.updated_at === null);
  const [baseUrl, setBaseUrl] = useState(saved.base_url ?? "");
  const [model, setModel] = useState(saved.model ?? "");
  const [apiKey, setApiKey] = useState("");
  const [budget, setBudget] = useState(saved.daily_token_budget?.toString() ?? "");

  const provider = {
    base_url: baseUrl.trim() || null,
    model: model.trim() || null,
    ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
  };

  const test = useMutation({
    mutationFn: () => testAssistantSettings(token!, organizationId, provider),
  });
  const save = useMutation({
    mutationFn: (body: AssistantSettingsUpdate) =>
      updateAssistantSettings(token!, organizationId, body),
    onSuccess: (result) => {
      setApiKey("");
      setLoaded(result);
      setEnabled(result.enabled);
      setBaseUrl(result.base_url ?? "");
      setModel(result.model ?? "");
      setBudget(result.daily_token_budget?.toString() ?? "");
      queryClient.setQueryData(["assistant-settings", organizationId, token], result);
      void queryClient.invalidateQueries({ queryKey: ["assistant-status", organizationId] });
    },
  });
  const error = save.error ?? test.error;
  const clearResults = () => {
    save.reset();
    test.reset();
  };

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    test.reset();
    const body: AssistantSettingsUpdate = {};
    const dailyBudget = budget === "" ? null : Number(budget);
    if (provider.api_key) body.api_key = provider.api_key;
    // A key always goes with its server: another admin may have saved a different one meanwhile.
    if (provider.api_key || provider.base_url !== loaded.base_url)
      body.base_url = provider.base_url;
    if (provider.model !== loaded.model) body.model = provider.model;
    if (enabled !== loaded.enabled || loaded.updated_at === null) body.enabled = enabled;
    if (dailyBudget !== loaded.daily_token_budget) body.daily_token_budget = dailyBudget;
    save.mutate(body);
  }

  function onRemoveKey() {
    if (!window.confirm("Remove the API key? Meteora stops working until you enter a new one.")) {
      return;
    }
    test.reset();
    save.mutate({ clear_api_key: true });
  }

  const usedToday = saved.tokens_used_today.toLocaleString("en-US");
  const limit = saved.daily_token_budget ?? saved.default_daily_token_budget;

  return (
    <form
      className="rounded-lg border border-border bg-card p-6 shadow-glow"
      onSubmit={onSubmit}
      onChange={clearResults}
    >
      {/* What is typed while saving would be lost: the answer fills the form again. */}
      <fieldset className="min-w-0 space-y-5" disabled={save.isPending}>
        <label className="flex items-center gap-2 text-sm font-medium text-foreground">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(event) => setEnabled(event.target.checked)}
          />
          Show Meteora to members
        </label>

        <div>
          <p className="text-sm font-medium text-foreground">Provider</p>
          <div className="mt-2 flex flex-wrap gap-2">
            {PRESETS.map((preset) => (
              <Button
                key={preset.name}
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  setBaseUrl(preset.url);
                  setModel(preset.model);
                  clearResults();
                }}
              >
                {preset.name}
              </Button>
            ))}
          </div>
          <p className="mt-2 text-xs text-muted-foreground">
            Any server with the OpenAI chat API works. Questions, and the device and account data
            needed to answer them, are sent to it.
          </p>
        </div>

        <div>
          <Label htmlFor="assistant-key">API key</Label>
          <Input
            id="assistant-key"
            type="password"
            autoComplete="new-password"
            value={apiKey}
            placeholder={saved.api_key_set ? `••••${saved.api_key_last4 ?? ""}` : "sk-…"}
            onChange={(event) => setApiKey(event.target.value)}
          />
          <div className="mt-1 flex items-center justify-between gap-3 text-xs text-muted-foreground">
            <span>
              {saved.api_key_set
                ? "A key is saved. Type a new one to replace it."
                : "Stored encrypted and never shown again."}
            </span>
            {saved.api_key_set && (
              <button
                type="button"
                className="text-link hover:underline"
                disabled={save.isPending}
                onClick={onRemoveKey}
              >
                Remove key
              </button>
            )}
          </div>
        </div>

        <div>
          <Label htmlFor="assistant-url">Base URL</Label>
          <Input
            id="assistant-url"
            value={baseUrl}
            placeholder={saved.default_base_url}
            onChange={(event) => setBaseUrl(event.target.value)}
          />
        </div>

        <div>
          <Label htmlFor="assistant-model">Model</Label>
          <Input
            id="assistant-model"
            value={model}
            placeholder={saved.default_model}
            onChange={(event) => setModel(event.target.value)}
          />
          <p className="mt-1 text-xs text-muted-foreground">
            The model must support tool calls. On Azure this is the deployment name.
          </p>
        </div>

        <div>
          <Label htmlFor="assistant-budget">Daily token budget</Label>
          <Input
            id="assistant-budget"
            type="number"
            min={0}
            step={1}
            value={budget}
            placeholder={saved.default_daily_token_budget.toString()}
            onChange={(event) => setBudget(event.target.value)}
          />
          <p className="mt-1 text-xs text-muted-foreground">
            {usedToday} of {limit.toLocaleString("en-US")} tokens used today (UTC) by all members.
          </p>
        </div>

        {error && (
          <p className="text-sm text-destructive" role="alert">
            {error instanceof ApiError ? error.message : "Something went wrong. Try again."}
          </p>
        )}
        {test.data && !test.data.ok && (
          <p className="text-sm text-destructive" role="alert">
            {test.data.error}
          </p>
        )}
        {test.data?.ok && (
          <p className="text-sm text-foreground" role="status">
            The provider answered.
          </p>
        )}
        {save.isSuccess && (
          <p className="text-sm text-foreground" role="status">
            {save.data.available ? "Saved. Meteora is on." : "Saved. Meteora is off."}
          </p>
        )}

        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={save.isPending}>
            {save.isPending ? "Saving…" : "Save"}
          </Button>
          <Button
            type="button"
            variant="secondary"
            disabled={test.isPending}
            onClick={() => {
              save.reset();
              test.mutate();
            }}
          >
            {test.isPending ? "Testing…" : "Test connection"}
          </Button>
        </div>
      </fieldset>
    </form>
  );
}
