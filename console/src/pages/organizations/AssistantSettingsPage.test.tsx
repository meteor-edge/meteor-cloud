import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "@/api/assistant";
import { ApiError } from "@/api/http";
import { AssistantSettingsPage } from "@/pages/organizations/AssistantSettingsPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "test-token" }) }));
vi.mock("@/api/assistant", () => ({
  getAssistantSettings: vi.fn(),
  updateAssistantSettings: vi.fn(),
  testAssistantSettings: vi.fn(),
}));

const settings: api.AssistantSettings = {
  enabled: false,
  available: false,
  connected: null,
  base_url: null,
  model: null,
  default_base_url: "https://api.openai.com/v1",
  default_model: "gpt-4o-mini",
  api_key_set: false,
  api_key_last4: null,
  daily_token_budget: null,
  default_daily_token_budget: 1_000_000,
  tokens_used_today: 12_345,
  updated_at: null,
};
const withKey: api.AssistantSettings = {
  ...settings,
  enabled: true,
  available: true,
  api_key_set: true,
  api_key_last4: "WXYZ",
  updated_at: "2026-12-22T12:00:00Z",
};

function renderPage() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={["/organizations/org-1/assistant"]}>
        <Routes>
          <Route
            path="/organizations/:organizationId/assistant"
            element={<AssistantSettingsPage />}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("AssistantSettingsPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getAssistantSettings).mockResolvedValue(settings);
    vi.mocked(api.updateAssistantSettings).mockImplementation(async () => {
      vi.mocked(api.getAssistantSettings).mockResolvedValue(withKey);
      return withKey;
    });
    vi.mocked(api.testAssistantSettings).mockResolvedValue({ ok: true, error: null });
  });

  it("fills in the defaults, and tests a new key as soon as it is saved", async () => {
    renderPage();
    expect(await screen.findByLabelText("Model")).toHaveValue("gpt-4o-mini");
    expect(screen.getByLabelText("Base URL")).toHaveValue("https://api.openai.com/v1");
    expect(screen.getByLabelText("Daily token budget")).toHaveValue(1_000_000);
    expect(screen.queryByText("Connected")).not.toBeInTheDocument();

    vi.mocked(api.testAssistantSettings).mockImplementation(async () => {
      vi.mocked(api.getAssistantSettings).mockResolvedValue({ ...withKey, connected: true });
      return { ok: true, error: null };
    });
    fireEvent.change(screen.getByLabelText("API key"), { target: { value: "sk-abc" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Connected")).toBeInTheDocument();
    expect(api.testAssistantSettings).toHaveBeenCalledWith("test-token", "org-1", {
      base_url: null,
      model: null,
    });
  });

  it("goes back to the defaults with the OpenAI button", async () => {
    vi.mocked(api.getAssistantSettings).mockResolvedValue({ ...withKey, model: "gpt-4.1" });
    renderPage();
    const model = await screen.findByLabelText("Model");
    expect(model).toHaveValue("gpt-4.1");
    fireEvent.click(screen.getByRole("button", { name: "OpenAI" }));
    expect(model).toHaveValue("gpt-4o-mini");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.updateAssistantSettings).toHaveBeenCalled());
    expect(vi.mocked(api.updateAssistantSettings).mock.calls[0][2]).toEqual({ model: null });
  });

  it("saves a first key and turns the assistant on, then forgets the typed key", async () => {
    renderPage();
    const key = await screen.findByLabelText("API key");
    fireEvent.change(key, { target: { value: " sk-abc " } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved. Meteora is on.")).toBeInTheDocument();
    expect(api.updateAssistantSettings).toHaveBeenCalledWith("test-token", "org-1", {
      api_key: "sk-abc",
      base_url: null,
      enabled: true,
    });
    expect(key).toHaveValue("");
    expect(key).toHaveAttribute("placeholder", "••••WXYZ");
  });

  it("sends an unchecked switch on the first save", async () => {
    renderPage();
    fireEvent.click(await screen.findByLabelText("Show Meteora to members"));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.updateAssistantSettings).toHaveBeenCalled());
    expect(vi.mocked(api.updateAssistantSettings).mock.calls[0]![2]).toEqual({ enabled: false });
  });

  it("cannot be edited while it is saved", async () => {
    vi.mocked(api.updateAssistantSettings).mockReturnValueOnce(new Promise(() => {}));
    renderPage();
    const model = await screen.findByLabelText("Model");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(model).toBeDisabled());
    expect(screen.getByRole("button", { name: "Test connection" })).toBeDisabled();
  });

  it("sends only what changed", async () => {
    vi.mocked(api.getAssistantSettings).mockResolvedValue(withKey);
    renderPage();
    fireEvent.change(await screen.findByLabelText("Daily token budget"), {
      target: { value: "5000" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.updateAssistantSettings).toHaveBeenCalled());
    expect(vi.mocked(api.updateAssistantSettings).mock.calls[0][2]).toEqual({
      daily_token_budget: 5000,
    });
  });

  it("shows why a connection test failed", async () => {
    vi.mocked(api.testAssistantSettings).mockResolvedValue({ ok: false, error: "Key refused." });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "OpenRouter" }));
    fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText("Key refused.")).toBeInTheDocument();
    expect(api.testAssistantSettings).toHaveBeenCalledWith("test-token", "org-1", {
      base_url: "https://openrouter.ai/api/v1",
      model: "openai/gpt-4o-mini",
    });
    expect(api.updateAssistantSettings).not.toHaveBeenCalled();
  });

  it("removes the key only after a confirmation", async () => {
    vi.mocked(api.getAssistantSettings).mockResolvedValue(withKey);
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
    renderPage();
    const remove = await screen.findByRole("button", { name: "Remove key" });
    fireEvent.click(remove);
    expect(api.updateAssistantSettings).not.toHaveBeenCalled();
    fireEvent.click(remove);
    await waitFor(() =>
      expect(api.updateAssistantSettings).toHaveBeenCalledWith("test-token", "org-1", {
        clear_api_key: true,
      }),
    );
    confirm.mockRestore();
  });

  it("tells members without the permission why there is no form", async () => {
    vi.mocked(api.getAssistantSettings).mockRejectedValue(
      new ApiError(403, "insufficient_permission", "You do not have permission."),
    );
    renderPage();
    expect(await screen.findByText("You do not have permission.")).toBeInTheDocument();
    expect(screen.queryByLabelText("API key")).not.toBeInTheDocument();
  });
});
