import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  downloadArtifactText,
  getArtifact,
  listArtifacts,
  listDeviceTypes,
  previewStack,
  saveStack,
} from "@/api/fleet";
import { StackBuilderPage } from "@/pages/artifacts/StackBuilderPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "t" }) }));
vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return {
    ...actual,
    getArtifact: vi.fn(),
    downloadArtifactText: vi.fn(),
    listArtifacts: vi.fn(),
    listDeviceTypes: vi.fn(),
    previewStack: vi.fn(),
    saveStack: vi.fn(),
  };
});

const PASTED = `services:
  camera-app:
    image: registry.example.com/acme/camera-app:1.4
    build: .
    environment:
      MQTT_HOST: mqtt-bridge
    depends_on:
      mqtt-bridge:
        condition: service_healthy
  mqtt-bridge:
    image: eclipse-mosquitto:2.0
    expose: ["1883"]
`;

function renderPage(path = "/organizations/org-1/artifacts/stacks/new") {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route
            path="/organizations/:organizationId/artifacts/stacks/new"
            element={<StackBuilderPage />}
          />
          <Route
            path="/organizations/:organizationId/artifacts/:kind/:name"
            element={<p>Versions page</p>}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(listDeviceTypes).mockResolvedValue([]);
  vi.mocked(listArtifacts).mockResolvedValue({
    items: [{ image_ref: "registry.example.com/acme/camera-app:1.4" }],
    total: 1,
    page: 1,
    page_size: 100,
  } as never);
  vi.mocked(saveStack).mockReset();
  vi.mocked(previewStack).mockReset();
});

describe("StackBuilderPage", () => {
  it("shows form edits in the Compose YAML", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.clear(screen.getByLabelText("Image"));
    await user.type(screen.getByLabelText("Image"), "nginx:1.27");
    await user.type(screen.getByLabelText("Published on the device"), "8080:80");
    await user.click(screen.getByRole("tab", { name: "Compose YAML" }));
    const yaml = (screen.getByLabelText("Compose file") as HTMLTextAreaElement).value;
    expect(yaml).toContain("app:");
    expect(yaml).toContain("image: nginx:1.27");
    expect(yaml).toContain("8080:80");
  });

  it("fills the form from pasted YAML and lists what was left out", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Compose YAML" }));
    fireEvent.change(screen.getByLabelText("Compose file"), { target: { value: PASTED } });
    await act(async () => {
      vi.advanceTimersByTime(400);
    });
    expect(screen.getByLabelText("Stack warnings")).toHaveTextContent("build is not supported");
    await user.click(screen.getByRole("tab", { name: "Form" }));
    const names = screen.getAllByLabelText("Service name") as HTMLInputElement[];
    expect(names.map((input) => input.value)).toEqual(["camera-app", "mqtt-bridge"]);
    expect(screen.getByLabelText("Wait for mqtt-bridge")).toHaveValue("service_healthy");
    expect(
      screen.getByText(/Other services reach this as mqtt-bridge on port 1883/),
    ).toBeInTheDocument();
    vi.useRealTimers();
  });

  it("keeps the YAML tab open while the text does not parse", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Compose YAML" }));
    fireEvent.change(screen.getByLabelText("Compose file"), { target: { value: "not: compose" } });
    await user.click(screen.getByRole("tab", { name: "Form" }));
    expect(screen.getByRole("alert")).toHaveTextContent("services");
    expect(screen.getByLabelText("Compose file")).toBeInTheDocument();
  });

  it("saves the services and opens the new version", async () => {
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { kind: "docker_compose", name: "camera-stack", version: "1" },
      compose: "",
      warnings: [],
    } as never);
    const user = userEvent.setup();
    renderPage();
    await user.type(screen.getByLabelText("Name"), "camera-stack");
    await user.type(screen.getByLabelText("Image"), "nginx:1.27");
    await user.click(screen.getByRole("button", { name: "Save stack" }));
    await waitFor(() => expect(screen.getByText("Versions page")).toBeInTheDocument());
    expect(saveStack).toHaveBeenCalledWith("t", "org-1", {
      name: "camera-stack",
      version: undefined,
      services: [{ name: "app", image: "nginx:1.27" }],
      secret_env: [],
      device_type_ids: [],
      description: null,
    });
  });

  it("saves and checks the YAML as typed, before the form catches up", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(previewStack).mockResolvedValue({ spec: {}, compose: "", warnings: [] });
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { kind: "docker_compose", name: "s", version: "1" },
      compose: "",
      warnings: [],
    } as never);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderPage();
    await user.type(screen.getByLabelText("Name"), "s");
    await user.click(screen.getByRole("tab", { name: "Compose YAML" }));
    fireEvent.change(screen.getByLabelText("Compose file"), {
      target: { value: "services:\n  web:\n    image: nginx:1.27\n" },
    });
    // No time passes: the 300 ms parse has not run yet.
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
    await waitFor(() => expect(previewStack).toHaveBeenCalled());
    expect(vi.mocked(previewStack).mock.calls[0][2].services).toEqual([
      { name: "web", image: "nginx:1.27" },
    ]);
    fireEvent.change(screen.getByLabelText("Compose file"), {
      target: { value: "services:\n  db:\n    image: postgres:16\n" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save stack" }));
    await waitFor(() => expect(saveStack).toHaveBeenCalled());
    expect(vi.mocked(saveStack).mock.calls[0][2].services).toEqual([
      { name: "db", image: "postgres:16" },
    ]);
    vi.useRealTimers();
  });

  it("moves a plain-text password to a stack secret", async () => {
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { kind: "docker_compose", name: "db-stack", version: "1" },
      compose: "",
      warnings: [],
    } as never);
    const user = userEvent.setup();
    renderPage();
    await user.type(screen.getByLabelText("Name"), "db-stack");
    await user.type(screen.getByLabelText("Image"), "postgres:16");
    fireEvent.change(screen.getByLabelText("Environment"), {
      target: { value: "POSTGRES_PASSWORD=hunter2\nPOSTGRES_DB=app" },
    });
    await user.click(screen.getByRole("button", { name: "Move POSTGRES_PASSWORD to secret" }));
    await user.type(screen.getByLabelText("New secret name"), "API_TOKEN");
    await user.click(screen.getByRole("button", { name: "Add secret" }));
    await user.click(screen.getByRole("button", { name: "Save stack" }));
    await waitFor(() => expect(saveStack).toHaveBeenCalled());
    const sent = vi.mocked(saveStack).mock.calls[0][2];
    expect(sent.secret_env).toEqual(["API_TOKEN", "POSTGRES_PASSWORD"]);
    expect(sent.services[0].environment).toEqual({
      POSTGRES_PASSWORD: "${POSTGRES_PASSWORD}",
      POSTGRES_DB: "app",
    });
  });

  it("shows the server's checks and the file devices get", async () => {
    vi.mocked(previewStack).mockResolvedValue({
      spec: {},
      compose: "services:\n  app: {}\n",
      warnings: [{ code: "plain_text_secret", message: "app: DB_PASSWORD looks like a secret" }],
    });
    const user = userEvent.setup();
    renderPage();
    await user.type(screen.getByLabelText("Name"), "s");
    await user.click(screen.getByRole("button", { name: "Check" }));
    expect(await screen.findByText(/The stack checks out/)).toBeInTheDocument();
    expect(screen.getByLabelText("Stack warnings")).toHaveTextContent(
      "DB_PASSWORD looks like a secret",
    );
  });

  it("edits a saved stack as its next version", async () => {
    vi.mocked(getArtifact).mockResolvedValue({
      id: "a1",
      name: "camera-stack",
      device_type_ids: ["dt-1"],
      spec: {
        project_name: "camera-stack",
        services: [{ name: "web", image: "nginx:1.27", image_digest: `sha256:${"b".repeat(64)}` }],
      },
    } as never);
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { kind: "docker_compose", name: "camera-stack", version: "2" },
      compose: "",
      warnings: [],
    } as never);
    const user = userEvent.setup();
    renderPage("/organizations/org-1/artifacts/stacks/new?from=a1");
    expect(await screen.findByText("New version of camera-stack")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toBeDisabled();
    expect(screen.getByLabelText("Image")).toHaveValue("nginx:1.27");
    await user.click(screen.getByRole("button", { name: "Save stack" }));
    await waitFor(() => expect(saveStack).toHaveBeenCalled());
    // The digest is pinned again on save, so a changed tag is not stuck on the old digest.
    expect(vi.mocked(saveStack).mock.calls[0][2]).toMatchObject({
      name: "camera-stack",
      device_type_ids: ["dt-1"],
      services: [{ name: "web", image: "nginx:1.27" }],
    });
    expect(vi.mocked(saveStack).mock.calls[0][2].services[0]).not.toHaveProperty("image_digest");
  });

  it("opens a Compose file uploaded before stacks as its next version", async () => {
    vi.mocked(getArtifact).mockResolvedValue({
      id: "old",
      name: "shop",
      kind: "docker_compose",
      device_type_ids: [],
      spec: { project_name: "shop-project" },
    } as never);
    vi.mocked(downloadArtifactText).mockResolvedValue(PASTED);
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { kind: "docker_compose", name: "shop", version: "2" },
      compose: "",
      warnings: [],
    } as never);
    const user = userEvent.setup();
    renderPage("/organizations/org-1/artifacts/stacks/new?import=old");
    expect(await screen.findByText("New version of shop")).toBeInTheDocument();
    await waitFor(() =>
      expect(
        (screen.getAllByLabelText("Service name") as HTMLInputElement[]).map((i) => i.value),
      ).toEqual(["camera-app", "mqtt-bridge"]),
    );
    expect(screen.getByLabelText("Stack warnings")).toHaveTextContent("build is not supported");
    await user.click(screen.getByRole("button", { name: "Save stack" }));
    await waitFor(() => expect(saveStack).toHaveBeenCalled());
    // Same Compose project: devices update the running app instead of starting a second one.
    expect(vi.mocked(saveStack).mock.calls[0][2]).toMatchObject({
      name: "shop",
      project_name: "shop-project",
    });
  });

  it("explains a zip bundle that cannot be opened", async () => {
    vi.mocked(getArtifact).mockResolvedValue({ id: "zip", name: "bundle", spec: {} } as never);
    vi.mocked(downloadArtifactText).mockResolvedValue("PK\u0003\u0004binary");
    renderPage("/organizations/org-1/artifacts/stacks/new?import=zip");
    expect(await screen.findByRole("alert")).toHaveTextContent("not a plain Compose file");
  });
});
