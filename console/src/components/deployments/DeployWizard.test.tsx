import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  createArtifactVersion,
  createDeployment,
  listDeviceGroups,
  listDevices,
  getAppPage,
  getArtifact,
  getDeployment,
  listArtifacts,
  listEndpoints,
  listRunningDevices,
  previewDeployment,
  suggestHostname,
} from "@/api/fleet";
import { DeployWizard } from "@/components/deployments/DeployWizard";

vi.mock("@/api/fleet", () => ({
  createArtifactVersion: vi.fn(),
  createDeployment: vi.fn(),
  listDeviceGroups: vi.fn(),
  listEndpoints: vi.fn(),
  suggestHostname: vi.fn(),
  checkHostname: vi.fn(),
  listDevices: vi.fn(),
  getDevice: vi.fn(),
  listArtifacts: vi.fn(),
  previewDeployment: vi.fn(),
  getDeployment: vi.fn(),
  getAppPage: vi.fn(),
  getArtifact: vi.fn(),
  listRunningDevices: vi.fn(),
}));

/** The wizard lists each deployable kind; answer with the artifacts of that kind. */
function setArtifacts(items: Record<string, unknown>[]) {
  vi.mocked(listArtifacts).mockImplementation(async (_token, _org, params) => {
    const matching = items.filter((item) => item.kind === params?.kind);
    return { items: matching, total: matching.length, page: 1, page_size: 100 } as never;
  });
}

beforeEach(() => {
  setArtifacts([
    {
      id: "rel-1",
      name: "camera-agent",
      version: "1.2.0",
      kind: "docker",
      spec: { container_name: "camera-agent" },
    },
  ]);
  vi.mocked(listDevices).mockResolvedValue({
    items: [{ id: "dev-1", name: "edge-01", metadata: {} }],
    total: 1,
    page: 1,
    page_size: 100,
  } as never);
  vi.mocked(listDeviceGroups).mockResolvedValue([]);
  vi.mocked(getAppPage).mockResolvedValue({
    summary: "",
    readme: "",
    icon: null,
    web: null,
    settings: [],
  });
  vi.mocked(listEndpoints).mockResolvedValue([]);
  vi.mocked(suggestHostname).mockImplementation(async (_token, _org, _device, app) => ({
    apps_domain: "apps.example.com",
    name: app,
    hostname: `${app}-k7m2x.apps.example.com`,
    available: true,
    device_public_id: "k7m2x",
  }));
  vi.mocked(previewDeployment).mockReset();
  vi.mocked(previewDeployment).mockResolvedValue({
    artifact: { id: "rel-1", name: "camera-agent", version: "1.2.0", kind: "docker" },
    kind: "docker",
    workload_key: "camera-agent",
    spec: { container_name: "camera-agent" },
    overrides: {},
    devices: [
      {
        device_id: "dev-1",
        device_name: "edge-01",
        action: "install",
        reason: null,
        current: { deployment_id: "d0", artifact_id: "a0", name: "camera-agent", version: "1.1.0" },
      },
    ],
    counts: { install: 1, skip: 0, total: 1 },
  } as never);
  vi.mocked(createDeployment).mockReset();
  vi.mocked(createDeployment).mockResolvedValue({ id: "dep-1" } as never);
});

function useDockerArtifact(ports: string[]) {
  setArtifacts([
    {
      id: "rel-1",
      name: "camera-agent",
      version: "1.2.0",
      kind: "docker",
      spec: { container_name: "web", ports },
    },
  ]);
}

async function openReview() {
  const user = userEvent.setup();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
    </QueryClientProvider>,
  );
  await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
  await user.selectOptions(screen.getByLabelText("Artifact version"), "rel-1");
  await user.click(screen.getByRole("button", { name: "Next" }));
  // Settings: keep the artifact's defaults.
  await user.click(await screen.findByRole("button", { name: "Next" }));
  await user.click(await screen.findByRole("option", { name: "edge-01" }));
  await user.click(screen.getByRole("button", { name: "Next" }));
  return user;
}

describe("DeployWizard with labelled settings", () => {
  const setting = { help: "", required: false, default: null, options: [] };

  it("asks the app's questions and publishes its web page", async () => {
    setArtifacts([
      {
        id: "rel-1",
        name: "camera-agent",
        version: "1.2.0",
        kind: "docker_compose",
        spec: {
          project_name: "camera",
          env: { INTERNAL: "1" },
          secret_env: ["DB_PASSWORD"],
          services: [
            { name: "db", ports: ["5432:5432"] },
            { name: "web", ports: ["8080:80"] },
          ],
        },
      },
    ]);
    vi.mocked(getAppPage).mockResolvedValue({
      summary: "",
      readme: "",
      icon: null,
      web: { port: 80, service: "web" },
      settings: [
        { ...setting, name: "TZ", label: "Time zone", type: "text", default: "Europe/Berlin" },
        { ...setting, name: "DB_PASSWORD", label: "Password", type: "password", required: true },
        { ...setting, name: "DEBUG", label: "Log everything", type: "switch" },
        { ...setting, name: "NOTE", label: "Note", type: "text" },
        {
          ...setting,
          name: "MODE",
          label: "Mode",
          type: "choice",
          options: [
            { value: "a", label: "Fast" },
            { value: "b", label: "" },
          ],
        },
      ],
    });
    const user = userEvent.setup();
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    await user.selectOptions(screen.getByLabelText("Artifact version"), "rel-1");
    await waitFor(() => expect(screen.getByRole("button", { name: "Next" })).toBeEnabled());
    await user.click(screen.getByRole("button", { name: "Next" }));

    expect(screen.getByLabelText("Time zone")).toHaveValue("Europe/Berlin");
    // The other variables stay reachable, without asking twice.
    expect(screen.getByLabelText("Variable 1 name")).toHaveValue("INTERNAL");
    expect(screen.queryByDisplayValue("TZ")).not.toBeInTheDocument();
    expect(screen.getByText("Password: enter a value.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    await user.type(screen.getByLabelText(/^Password/), "s3cret");
    await user.click(screen.getByLabelText("Log everything"));
    await user.selectOptions(screen.getByLabelText("Mode"), "Fast");
    await user.click(screen.getByRole("button", { name: "Next" }));

    await user.click(await screen.findByRole("option", { name: "edge-01" }));
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("checkbox", { name: "Publish on the internet" }));
    expect(screen.getByLabelText("Port the app listens on")).toHaveValue(8080);
    await user.click(screen.getByRole("checkbox", { name: "Publish on the internet" }));
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    await waitFor(() => expect(createDeployment).toHaveBeenCalled());
    const payload = vi.mocked(createDeployment).mock.calls[0][2];
    expect(payload.overrides).toEqual({
      env: { INTERNAL: "1", TZ: "Europe/Berlin", DEBUG: "true", MODE: "a" },
    });
    expect(payload.secrets).toEqual({ DB_PASSWORD: "s3cret" });
  });
});

describe("DeployWizard when the app page is loaded again", () => {
  it("keeps what was typed, and sends a value that is not the page's default", async () => {
    const question = {
      name: "TZ",
      label: "Time zone",
      type: "text" as const,
      help: "",
      required: false,
      default: "Europe/Berlin",
      options: [],
    };
    const page = { summary: "", readme: "", icon: null, web: null, settings: [question] };
    setArtifacts([
      {
        id: "rel-1",
        name: "camera-agent",
        version: "1.2.0",
        kind: "docker",
        spec: { env: { TZ: "UTC" } },
      },
    ]);
    vi.mocked(getAppPage).mockResolvedValue(page);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    await user.selectOptions(screen.getByLabelText("Artifact version"), "rel-1");
    await waitFor(() => expect(screen.getByRole("button", { name: "Next" })).toBeEnabled());
    await user.click(screen.getByRole("button", { name: "Next" }));
    const input = screen.getByLabelText("Time zone");
    await user.clear(input);
    await user.type(input, "UTC");
    vi.mocked(getAppPage).mockResolvedValue({
      ...page,
      settings: [
        { ...question, help: "For the logs" },
        { ...question, name: "LOG_LEVEL", label: "Log level", default: "info" },
      ],
    });
    await act(() => client.invalidateQueries());
    expect(await screen.findByText("For the logs")).toBeInTheDocument();
    expect(screen.getByLabelText("Time zone")).toHaveValue("UTC");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("option", { name: "edge-01" }));
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Deploy" }));
    await waitFor(() => expect(createDeployment).toHaveBeenCalled());
    // The artifact's own value, but without it the server would take the page's.
    expect(vi.mocked(createDeployment).mock.calls[0][2].overrides).toEqual({
      env: { TZ: "UTC", LOG_LEVEL: "info" },
    });
  });
});

describe("DeployWizard without the app's settings", () => {
  it("does not go on until they are loaded", async () => {
    useDockerArtifact([]);
    vi.mocked(getAppPage).mockRejectedValueOnce(new Error("offline"));
    const user = userEvent.setup();
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    await user.selectOptions(screen.getByLabelText("Artifact version"), "rel-1");
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the settings");
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Next" })).toBeEnabled());
  });
});

describe("DeployWizard version number", () => {
  function useTaggedImages() {
    setArtifacts([
      { id: "img-latest", name: "kidapp", version: "latest", kind: "docker", spec: { ports: [] } },
      { id: "img-3", name: "kidapp", version: "1.0.3", kind: "docker", spec: { ports: [] } },
      { id: "img-2", name: "kidapp", version: "1.0.2", kind: "docker", spec: { ports: [] } },
    ]);
  }

  async function openWizard() {
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /kidapp latest/ });
    return user;
  }

  it("asks a number for an image tag, suggests the next one and refuses a duplicate", async () => {
    useTaggedImages();
    const user = await openWizard();
    await user.selectOptions(screen.getByLabelText("Artifact version"), "img-latest");
    const field = screen.getByLabelText("Version number");
    expect(field).toHaveValue("1.0.4");

    await user.clear(field);
    await user.type(field, "1.0.3");
    expect(screen.getByRole("alert")).toHaveTextContent("kidapp 1.0.3 already exists");
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();

    await user.clear(field);
    expect(screen.getByRole("alert")).toHaveTextContent("Enter a version number");
    await user.click(screen.getByRole("button", { name: "Use 1.0.4" }));
    expect(screen.getByLabelText("Version number")).toHaveValue("1.0.4");
    expect(screen.getByRole("button", { name: "Next" })).toBeEnabled();
  });

  it("saves the image as the numbered version and deploys that", async () => {
    useTaggedImages();
    vi.mocked(createArtifactVersion).mockResolvedValue({ id: "img-4" } as never);
    const user = await openWizard();
    await user.selectOptions(screen.getByLabelText("Artifact version"), "img-latest");
    await user.clear(screen.getByLabelText("Version number"));
    await user.type(screen.getByLabelText("Version number"), "2.0.0");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("option", { name: "edge-01" }));
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("kidapp 2.0.0")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Deploy" }));

    await waitFor(() =>
      expect(createArtifactVersion).toHaveBeenCalledWith("t", "org-1", "img-latest", {
        version: "2.0.0",
      }),
    );
    expect(vi.mocked(createDeployment).mock.calls[0][2].artifact_id).toBe("img-4");
  });

  it("deploys a numbered version as it is", async () => {
    useTaggedImages();
    const user = await openWizard();
    await user.selectOptions(screen.getByLabelText("Artifact version"), "img-3");
    expect(screen.queryByLabelText("Version number")).not.toBeInTheDocument();
  });
});

describe("DeployWizard", () => {
  it("sends the 1 / 10% / 100% phased preset", async () => {
    const user = await openReview();
    await user.click(screen.getByRole("button", { name: "Phased" }));
    await user.selectOptions(screen.getByLabelText("Phases"), "1 / 10% / 100%");
    await user.click(screen.getByRole("button", { name: "Deploy" }));

    expect(createDeployment).toHaveBeenCalledTimes(1);
    expect(vi.mocked(createDeployment).mock.calls[0][2].force).toBe(false);
    expect(vi.mocked(createDeployment).mock.calls[0][2].rollout).toEqual({
      strategy: "phased",
      phases: [
        { count: 1 },
        { percent: 10, delay_seconds: 3600 },
        { percent: 100, delay_seconds: 86400 },
      ],
      failure_threshold_percent: 10,
      max_concurrent: 50,
      pending_timeout_seconds: 86400,
    });
  });

  it("sends the canary preset with advanced settings", async () => {
    const user = await openReview();
    await user.click(screen.getByRole("button", { name: "Phased" }));
    await user.click(screen.getByText("Advanced"));
    await user.clear(screen.getByLabelText("Max concurrent"));
    await user.type(screen.getByLabelText("Max concurrent"), "25");
    await user.click(screen.getByRole("button", { name: "Deploy" }));

    expect(vi.mocked(createDeployment).mock.calls[0][2].rollout).toEqual({
      strategy: "phased",
      phases: [{ count: 1 }, { percent: 100, delay_seconds: 3600 }],
      failure_threshold_percent: 10,
      max_concurrent: 25,
      pending_timeout_seconds: 86400,
    });
  });

  it("keeps the YAML editor in sync with the wizard", async () => {
    const user = await openReview();
    await user.click(screen.getByRole("button", { name: "Phased" }));
    await user.click(screen.getByRole("button", { name: "Advanced YAML" }));
    const yaml = (screen.getByLabelText("Deploy body (YAML)") as HTMLTextAreaElement).value;
    expect(yaml).toContain("artifact_id: rel-1");
    expect(yaml).toContain("strategy: phased");
    expect(yaml).toContain("delay_seconds: 3600");

    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2].rollout).toMatchObject({
      strategy: "phased",
      phases: [{ count: 1 }, { percent: 100, delay_seconds: 3600 }],
      failure_threshold_percent: 10,
    });
  });

  it("keeps edited YAML when switching to the wizard and back", async () => {
    const user = await openReview();
    await user.click(screen.getByRole("button", { name: "Advanced YAML" }));
    const editor = screen.getByLabelText("Deploy body (YAML)");
    const custom = [
      "artifact_id: rel-1",
      "target:",
      "  device_ids: [dev-1]",
      "rollout:",
      "  strategy: Phased",
      "  phases:",
      "    - count: 2",
      "    - percent: 100",
      "      delay_seconds: 600",
      "  failure_threshold_percent: 5",
    ].join("\n");
    await user.clear(editor);
    await user.click(editor);
    await user.paste(custom);

    await user.click(screen.getByRole("button", { name: "Wizard" }));
    await user.click(screen.getByRole("button", { name: "Advanced YAML" }));
    expect((screen.getByLabelText("Deploy body (YAML)") as HTMLTextAreaElement).value).toBe(custom);

    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2].rollout).toMatchObject({
      strategy: "phased",
      phases: [{ count: 2 }, { percent: 100, delay_seconds: 600 }],
      failure_threshold_percent: 5,
    });
  });

  it("rejects a non-numeric rollout value in YAML", async () => {
    const user = await openReview();
    await user.click(screen.getByRole("button", { name: "Phased" }));
    await user.click(screen.getByRole("button", { name: "Advanced YAML" }));
    const editor = screen.getByLabelText("Deploy body (YAML)") as HTMLTextAreaElement;
    const broken = editor.value.replace(
      "failure_threshold_percent: 10",
      "failure_threshold_percent: bad",
    );
    expect(broken).not.toBe(editor.value);
    await user.clear(editor);
    await user.click(editor);
    await user.paste(broken);

    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(await screen.findByText('Expected a number, got "bad".')).toBeInTheDocument();
    expect(createDeployment).not.toHaveBeenCalled();
  });

  it("fills the YAML from the wizard again on request", async () => {
    const user = await openReview();
    await user.click(screen.getByRole("button", { name: "Advanced YAML" }));
    const editor = screen.getByLabelText("Deploy body (YAML)") as HTMLTextAreaElement;
    await user.type(editor, "\n# note");
    await user.click(screen.getByRole("button", { name: "Wizard" }));
    await user.click(screen.getByRole("button", { name: "Phased" }));
    await user.click(screen.getByRole("button", { name: "Advanced YAML" }));
    const yaml = () => (screen.getByLabelText("Deploy body (YAML)") as HTMLTextAreaElement).value;
    expect(yaml()).toContain("# note");

    await user.click(screen.getByRole("button", { name: "Fill from wizard" }));
    expect(yaml()).toContain("strategy: phased");
    expect(yaml()).not.toContain("# note");
  });

  it("explains the selected phased preset", async () => {
    const user = await openReview();
    await user.click(screen.getByRole("button", { name: "Phased" }));
    expect(screen.getByText(/one device installs first/i)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Phases"), "1 / 10% / 100%");
    expect(screen.getByText(/then 10% of the targets/i)).toBeInTheDocument();
    expect(screen.queryByText(/one device installs first/i)).not.toBeInTheDocument();
  });

  it("starts batched with a default batch size", async () => {
    const user = await openReview();
    await user.click(screen.getByRole("button", { name: "Batched" }));
    expect(screen.getByLabelText("Batch size")).toHaveValue(5);
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2].rollout).toEqual({
      strategy: "batched",
      batch_size: 5,
    });
  });

  it("prefills the docker host port and blocks a container port", async () => {
    useDockerArtifact(["8080:80"]);
    const user = await openReview();
    await user.click(screen.getByRole("checkbox", { name: "Publish on the internet" }));
    const port = screen.getByLabelText("Port the app listens on");
    expect(port).toHaveValue(8080);

    await user.clear(port);
    await user.type(port, "80");
    expect(
      screen.getByText(/80 is the port inside the container; on the device it is 8080/),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(createDeployment).not.toHaveBeenCalled();
  });

  it("publishes a host port added in Settings when the artifact has none", async () => {
    useDockerArtifact([]);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    await user.selectOptions(screen.getByLabelText("Artifact version"), "rel-1");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Add port" }));
    await user.type(screen.getByLabelText("Device port 1"), "80");
    await user.type(screen.getByLabelText("Container port 1"), "80");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("option", { name: "edge-01" }));
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("checkbox", { name: "Publish on the internet" }));
    expect(screen.getByLabelText("Port the app listens on")).toHaveValue(80);
    expect(screen.queryByText(/publishes no fixed TCP host port/i)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2]).toMatchObject({
      overrides: { ports: ["80:80"] },
      endpoint: { port: 80, protocol: "http" },
    });
  });

  it("blocks a port another app on the device already publishes", async () => {
    useDockerArtifact(["9000:80"]);
    vi.mocked(listEndpoints).mockResolvedValue([
      { workload_key: "seed-compose", hostname: "shop.example.com", port: 9000, enabled: true },
    ] as never);
    const user = await openReview();
    await user.click(screen.getByRole("checkbox", { name: "Publish on the internet" }));
    expect(
      await screen.findByText(/already published on this device for seed-compose/),
    ).toBeInTheDocument();
  });

  it("keeps the existing address when the app is already published", async () => {
    useDockerArtifact(["8080:80"]);
    vi.mocked(listEndpoints).mockResolvedValue([
      { workload_key: "web", hostname: "web.example.com", port: 8080, enabled: true },
    ] as never);
    const user = await openReview();
    // An update of a published app starts published, on the port it has.
    expect(await screen.findByText("web.example.com")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Publish on the internet" })).toBeChecked();
    expect(screen.getByLabelText("Port the app listens on")).toHaveValue(8080);
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2].endpoint).toEqual({
      hostname: "web.example.com",
      port: 8080,
      protocol: "http",
    });
  });

  it("says an unticked published app stays published", async () => {
    useDockerArtifact(["8080:80"]);
    vi.mocked(listEndpoints).mockResolvedValue([
      { workload_key: "web", hostname: "web.example.com", port: 8080, enabled: true },
    ] as never);
    const user = await openReview();
    const publish = await screen.findByRole("checkbox", { name: "Publish on the internet" });
    await waitFor(() => expect(publish).toBeChecked());
    await user.click(publish);
    expect(publish).not.toBeChecked();
    expect(screen.getByText(/a Deploy does not unpublish an app/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2].endpoint).toBeNull();
  });

  async function publishOnTwoDevices() {
    vi.mocked(listDevices).mockResolvedValue({
      items: [
        { id: "dev-1", name: "edge-01", metadata: {} },
        { id: "dev-2", name: "edge-02", metadata: {} },
      ],
      total: 2,
      page: 1,
      page_size: 100,
    } as never);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    await user.selectOptions(screen.getByLabelText("Artifact version"), "rel-1");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("option", { name: "edge-01" }));
    await user.click(screen.getByRole("option", { name: "edge-02" }));
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("checkbox", { name: "Publish on the internet" }));
    // The port the container maps on the device is offered, with the port inside it.
    expect(screen.getByRole("button", { name: "8080 → 80" })).toBeInTheDocument();
    expect(await screen.findByText("-<public ID>.apps.example.com")).toBeInTheDocument();
    return user;
  }

  it("publishes on several devices under a name of your own plus each public ID", async () => {
    useDockerArtifact(["8080:80"]);
    const user = await publishOnTwoDevices();
    const name = screen.getByLabelText("Name in the address");
    await user.clear(name);
    expect(screen.getByText(/Use lowercase letters/)).toBeInTheDocument();
    await user.type(name, "shop");
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2].endpoint).toEqual({
      hostname: "shop-{public_id}.apps.example.com",
      port: 8080,
      protocol: "http",
    });
  });

  it("fills in the app name and lets devices keep the address they have", async () => {
    useDockerArtifact(["8080:80"]);
    const user = await publishOnTwoDevices();
    expect(screen.getByLabelText("Name in the address")).toHaveValue("camera-agent");
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2].endpoint).toEqual({
      hostname: null,
      port: 8080,
      protocol: "http",
    });
  });

  it("maps a container port on the device when the container maps none", async () => {
    useDockerArtifact([]);
    const user = await openReview();
    await user.click(screen.getByRole("checkbox", { name: "Publish on the internet" }));
    expect(screen.getByText(/maps no port on the device yet/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Map it to device port 8080" }));
    expect(screen.getByLabelText("Port the app listens on")).toHaveValue(8080);
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2]).toMatchObject({
      overrides: { ports: ["8080:80"] },
      endpoint: { port: 8080 },
    });
  });

  it("sends force when reinstalling is ticked", async () => {
    const user = await openReview();
    await user.click(screen.getByRole("checkbox", { name: "Reinstall where already installed" }));
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2].force).toBe(true);
  });

  it("sends changed settings as overrides and secrets, and shows the preview", async () => {
    useDockerArtifact(["8080:80"]);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    await user.selectOptions(screen.getByLabelText("Artifact version"), "rel-1");
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByLabelText("Device port 1")).toHaveValue("8080");
    expect(screen.getByLabelText("Container port 1")).toHaveValue("80");
    await user.clear(screen.getByLabelText("Device port 1"));
    await user.type(screen.getByLabelText("Device port 1"), "9090");
    await user.click(screen.getByRole("button", { name: "Add variable" }));
    await user.type(screen.getByLabelText("Variable 1 name"), "MODE");
    await user.click(screen.getByLabelText("Variable 1 is secret"));
    await user.type(screen.getByLabelText("Variable 1 value"), "fast");
    await user.click(screen.getByRole("button", { name: "Add variable" }));
    await user.type(screen.getByLabelText("Variable 2 name"), "TOKEN");
    await user.type(screen.getByLabelText("Variable 2 value"), "abc");
    // The same options as New app: device access and limits under Advanced.
    await user.click(screen.getByText("Advanced"));
    await user.type(screen.getByLabelText("Devices"), "/dev/video0");
    await user.type(screen.getByLabelText("Memory limit (MB)"), "256");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("option", { name: "edge-01" }));
    await user.click(screen.getByRole("button", { name: "Next" }));

    expect(await screen.findByText(/1 of 1 device install/)).toBeInTheDocument();
    expect(screen.getByText("camera-agent 1.1.0")).toBeInTheDocument();
    expect(vi.mocked(previewDeployment).mock.calls.at(-1)?.[2]).toMatchObject({
      artifact_id: "rel-1",
      overrides: {
        ports: ["9090:80"],
        env: { MODE: "fast" },
        devices: ["/dev/video0"],
        resources: { memory_mb: 256, cpu_millis: null },
      },
      secrets: { TOKEN: "abc" },
    });
    await user.click(screen.getByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2]).toMatchObject({
      overrides: {
        ports: ["9090:80"],
        env: { MODE: "fast" },
        devices: ["/dev/video0"],
        resources: { memory_mb: 256, cpu_millis: null },
      },
      secrets: { TOKEN: "abc" },
    });
  });

  it("does not show Other settings JSON on the Settings step", async () => {
    useDockerArtifact(["8080:80"]);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    await user.selectOptions(screen.getByLabelText("Artifact version"), "rel-1");
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.queryByLabelText("Application")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Other settings (JSON)")).not.toBeInTheDocument();
    expect(screen.queryByText("Other settings (JSON)")).not.toBeInTheDocument();
  });

  it("starts from an earlier Deploy: version, settings, secrets and targets", async () => {
    useDockerArtifact(["8080:80"]);
    vi.mocked(getDeployment).mockResolvedValue({
      id: "dep-0",
      name: "Shop v1",
      artifact_id: "rel-1",
      artifact: null,
      overrides: { ports: ["9090:80"], command: "serve" },
      secret_names: ["TOKEN"],
      target: { device_ids: ["dev-1"], group_ids: [] },
      rollout: { strategy: "batched", batch_size: 1 },
    } as never);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard
          token="t"
          organizationId="org-1"
          fromDeploymentId="dep-0"
          onClose={vi.fn()}
          onCreated={vi.fn()}
        />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    expect(screen.getByLabelText("Artifact version")).toHaveValue("rel-1");
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByLabelText("Device port 1")).toHaveValue("9090");
    expect(screen.getByText(/Secrets TOKEN are reused from Shop v1/)).toBeInTheDocument();
    // The reused secret is a row that keeps its value; removing the row leaves it out.
    expect(screen.getByLabelText("Variable 1 name")).toHaveValue("TOKEN");
    expect(screen.getByLabelText("Variable 1 value")).toHaveAttribute("placeholder", "unchanged");
    expect(screen.getByLabelText("Variable 1 is secret")).toBeDisabled();
    await user.click(screen.getByLabelText("Remove variable 1"));
    // Also when a plain value takes its place.
    await user.click(screen.getByRole("button", { name: "Add variable" }));
    await user.type(screen.getByLabelText("Variable 1 name"), "TOKEN");
    await user.type(screen.getByLabelText("Variable 1 value"), "plain");
    await user.click(screen.getByLabelText("Variable 1 is secret"));
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByRole("option", { name: "edge-01" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2]).toMatchObject({
      artifact_id: "rel-1",
      overrides: { ports: ["9090:80"], command: "serve", env: { TOKEN: "plain" } },
      secrets_from_deployment_id: "dep-0",
      drop_secrets: ["TOKEN"],
      target: { device_ids: ["dev-1"] },
      // The source's batch size, not the default.
      rollout: { strategy: "batched", batch_size: 1 },
    });
  });

  it("starts from an older version, its phases and its device-type targets", async () => {
    useDockerArtifact(["8080:80"]);
    // Not among the versions the wizard lists: loaded by id.
    vi.mocked(getArtifact).mockResolvedValue({
      id: "rel-old",
      name: "camera-agent",
      version: "0.9.0",
      kind: "docker",
      spec: { container_name: "web" },
    } as never);
    const phases = [{ count: 2 }, { percent: 100, delay_seconds: 60 }];
    vi.mocked(getDeployment).mockResolvedValue({
      id: "dep-1",
      name: "Fleet 0.9",
      artifact_id: "rel-old",
      artifact: null,
      overrides: {},
      secret_names: [],
      target: { device_type_ids: ["type-1"] },
      rollout: {
        strategy: "phased",
        phases,
        failure_threshold_percent: 5,
        max_concurrent: 3,
        pending_timeout_seconds: 600,
      },
    } as never);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard
          token="t"
          organizationId="org-1"
          fromDeploymentId="dep-1"
          onClose={vi.fn()}
          onCreated={vi.fn()}
        />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 0.9.0/ });
    expect(getArtifact).toHaveBeenCalledWith("t", "org-1", "rel-old");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Next" }));
    expect(await screen.findByText(/Also targets 1 device type/)).toBeInTheDocument();
    // Device types alone are a target.
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2]).toMatchObject({
      artifact_id: "rel-old",
      target: { device_type_ids: ["type-1"] },
      rollout: {
        strategy: "phased",
        phases,
        failure_threshold_percent: 5,
        max_concurrent: 3,
        pending_timeout_seconds: 600,
      },
    });
  });

  it("takes only the devices on the newest Deploy when settings differ", async () => {
    useDockerArtifact(["8080:80"]);
    const row = {
      artifact_id: "rel-1",
      version: "1.2.0",
      workload_key: "web",
      deployment_name: null,
      deployed_at: "2026-11-30T10:00:00Z",
    };
    vi.mocked(listRunningDevices).mockResolvedValue([
      { ...row, device_id: "dev-1", device_name: "edge-01", deployment_id: "dep-5" },
      { ...row, device_id: "dev-2", device_name: "edge-02", deployment_id: "dep-4" },
    ]);
    vi.mocked(getDeployment).mockResolvedValue({
      id: "dep-5",
      name: "Shop new",
      artifact_id: "rel-1",
      artifact: null,
      overrides: {},
      secret_names: [],
      target: {},
      rollout: { strategy: "immediate" },
    } as never);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    await user.selectOptions(screen.getByLabelText("Artifact version"), "rel-1");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Devices running camera-agent" }));
    expect(await screen.findByText(/Selected 1 device/)).toHaveTextContent(
      "1 other device(s) (edge-02) run other settings",
    );
    expect(getDeployment).toHaveBeenLastCalledWith("t", "org-1", "dep-5");
    expect(getDeployment).not.toHaveBeenCalledWith("t", "org-1", "dep-4");
  });

  it("keeps the targets when the settings of the running devices cannot be read", async () => {
    useDockerArtifact(["8080:80"]);
    vi.mocked(listRunningDevices).mockResolvedValue([
      {
        device_id: "dev-1",
        device_name: "edge-01",
        artifact_id: "rel-1",
        version: "1.2.0",
        workload_key: "web",
        deployment_id: "dep-5",
        deployment_name: null,
        deployed_at: "2026-11-30T10:00:00Z",
      },
    ]);
    vi.mocked(getDeployment).mockRejectedValue(new Error("offline"));
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    await user.selectOptions(screen.getByLabelText("Artifact version"), "rel-1");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Devices running camera-agent" }));
    expect(await screen.findByText("Could not list the devices.")).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "edge-01" })).toHaveAttribute(
      "aria-selected",
      "false",
    );
  });

  it("selects the devices running the artifact and keeps their settings", async () => {
    useDockerArtifact(["8080:80"]);
    vi.mocked(listRunningDevices).mockResolvedValue([
      {
        device_id: "dev-1",
        device_name: "edge-01",
        artifact_id: "rel-2",
        version: "1.3.0",
        workload_key: "web",
        deployment_id: "dep-5",
        deployment_name: null,
        deployed_at: "2026-11-30T10:00:00Z",
      },
    ]);
    vi.mocked(getDeployment).mockResolvedValue({
      id: "dep-5",
      name: "Shop 1.3",
      artifact_id: "rel-2",
      artifact: null,
      overrides: { env: { MODE: "prod" } },
      secret_names: [],
      target: {},
      rollout: { strategy: "immediate" },
    } as never);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    await user.selectOptions(screen.getByLabelText("Artifact version"), "rel-1");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Devices running camera-agent" }));
    expect(await screen.findByText(/settings copied from Shop 1.3/)).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "edge-01" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2]).toMatchObject({
      artifact_id: "rel-1",
      overrides: { env: { MODE: "prod" } },
      target: { device_ids: ["dev-1"] },
    });
    expect(vi.mocked(createDeployment).mock.calls[0][2].secrets_from_deployment_id).toBeUndefined();
  });

  it("copies the settings and devices of the artifact's last Deploy, so Next is enough", async () => {
    useDockerArtifact(["8080:80"]);
    vi.mocked(listRunningDevices).mockResolvedValue([
      {
        device_id: "dev-1",
        device_name: "edge-01",
        artifact_id: "rel-0",
        version: "1.1.0",
        workload_key: "web",
        deployment_id: "dep-7",
        deployment_name: "Shop 1.1",
        deployed_at: "2026-11-30T10:00:00Z",
      },
    ]);
    vi.mocked(getDeployment).mockResolvedValue({
      id: "dep-7",
      name: "Shop 1.1",
      artifact_id: "rel-0",
      artifact: null,
      overrides: { ports: ["9090:80"] },
      secret_names: [],
      target: { device_ids: ["dev-1"] },
      rollout: { strategy: "immediate" },
    } as never);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard
          token="t"
          organizationId="org-1"
          initialArtifactId="rel-1"
          onClose={vi.fn()}
          onCreated={vi.fn()}
        />
      </QueryClientProvider>,
    );
    expect(
      await screen.findByText(/Settings and 1 device\(s\) copied from Shop 1.1/),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByLabelText("Device port 1")).toHaveValue("9090");
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByRole("option", { name: "edge-01" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2]).toMatchObject({
      artifact_id: "rel-1",
      overrides: { ports: ["9090:80"] },
      target: { device_ids: ["dev-1"] },
    });
  });

  it("adds the app to the group's apps, unless that is unticked", async () => {
    useDockerArtifact(["8080:80"]);
    vi.mocked(listDeviceGroups).mockResolvedValue([
      { id: "grp-1", name: "Plant A", device_count: 2 } as never,
    ]);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard
          token="t"
          organizationId="org-1"
          initialArtifactId="rel-1"
          onClose={vi.fn()}
          onCreated={vi.fn()}
        />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Next" }));
    expect(screen.queryByLabelText(/Add to the group's apps/)).not.toBeInTheDocument();
    await user.click(await screen.findByLabelText(/Plant A/));
    const save = screen.getByLabelText(/Add to the group's apps/);
    expect(save).toBeChecked();
    await user.click(save);
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2]).toMatchObject({
      target: { group_ids: ["grp-1"] },
      save_to_groups: false,
    });
  });

  it("updates one device from its current Deploy: the new version on that device only", async () => {
    useDockerArtifact(["8080:80"]);
    vi.mocked(listDevices).mockResolvedValue({
      items: [
        { id: "dev-1", name: "edge-01", metadata: {} },
        { id: "dev-2", name: "edge-02", metadata: {} },
      ],
      total: 2,
      page: 1,
      page_size: 100,
    } as never);
    vi.mocked(getDeployment).mockResolvedValue({
      id: "dep-0",
      name: "Shop fleet",
      artifact_id: "rel-0",
      artifact: null,
      overrides: { command: "serve" },
      secret_names: [],
      target: { device_ids: ["dev-1", "dev-2"], group_ids: ["grp-1"] },
      rollout: { strategy: "immediate" },
    } as never);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard
          token="t"
          organizationId="org-1"
          initialArtifactId="rel-1"
          initialDeviceId="dev-2"
          fromDeploymentId="dep-0"
          onClose={vi.fn()}
          onCreated={vi.fn()}
        />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    expect(screen.getByLabelText("Artifact version")).toHaveValue("rel-1");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Next" }));
    expect(await screen.findByRole("option", { name: "edge-02" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByRole("option", { name: "edge-01" })).toHaveAttribute(
      "aria-selected",
      "false",
    );
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2]).toMatchObject({
      artifact_id: "rel-1",
      overrides: { command: "serve" },
      target: { device_ids: ["dev-2"], group_ids: [] },
    });
  });
});

describe("DeployWizard SDK defaults", () => {
  it("does not ask which application a container Deploy uses", async () => {
    useDockerArtifact(["8080:80"]);
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeployWizard token="t" organizationId="org-1" onClose={vi.fn()} onCreated={vi.fn()} />
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /camera-agent 1.2.0/ });
    await user.selectOptions(screen.getByLabelText("Artifact version"), "rel-1");
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.queryByLabelText("Application")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("option", { name: "edge-01" }));
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(await screen.findByRole("button", { name: "Deploy" }));
    expect(vi.mocked(createDeployment).mock.calls[0][2].overrides ?? {}).not.toHaveProperty(
      "meteorcloud",
    );
  });
});
