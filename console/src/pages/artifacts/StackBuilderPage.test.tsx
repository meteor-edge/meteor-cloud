import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  checkImages,
  downloadArtifactText,
  getAppPage,
  getArtifact,
  getStackFiles,
  importStackArchive,
  listArtifacts,
  listDeviceTypes,
  previewStack,
  saveStack,
} from "@/api/fleet";
import { StackBuilderPage } from "@/pages/artifacts/StackBuilderPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "t" }) }));
vi.mock("@/api/organizations", () => ({
  getOrganization: vi.fn(async () => ({ current_user_role: "developer" })),
}));
vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return {
    ...actual,
    getArtifact: vi.fn(),
    getStackFiles: vi.fn(),
    importStackArchive: vi.fn(),
    downloadArtifactText: vi.fn(),
    listArtifacts: vi.fn(),
    listDeviceTypes: vi.fn(),
    checkImages: vi.fn(async () => []),
    getAppPage: vi.fn(),
    previewStack: vi.fn(),
    saveStack: vi.fn(),
  };
});

/** The image checks wait for the typing to stop. */
const LONG = { timeout: 4000 };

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
  setStackVersions([]);
  vi.mocked(saveStack).mockReset();
  vi.mocked(getStackFiles).mockResolvedValue([]);
  vi.mocked(getAppPage).mockResolvedValue({
    summary: "",
    readme: "",
    icon: null,
    web: null,
    settings: [],
  });
  vi.mocked(previewStack).mockReset();
});

/** Registry images for the image pickers; ``versions`` are the stack's saved versions so far. */
function setStackVersions(versions: string[]) {
  vi.mocked(listArtifacts).mockImplementation(async (_token, _org, params) => {
    const items =
      params?.kind === "docker_compose"
        ? versions.map((version) => ({ kind: "docker_compose", name: params.name, version }))
        : [{ image_ref: "registry.example.com/acme/camera-app:1.4", version: "1.4" }];
    return { items, total: items.length, page: 1, page_size: 100 } as never;
  });
}

describe("StackBuilderPage", () => {
  it("opens a new stack on Files, the first tab, with compose.yaml in the tree", async () => {
    renderPage();
    const tabs = screen.getAllByRole("tab").map((tab) => tab.textContent);
    expect(tabs).toEqual(["Files", "Form", "Compose YAML"]);
    expect(screen.getByRole("tab", { name: "Files" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByLabelText("Stack files")).toHaveTextContent("compose.yaml");
    expect(screen.getByLabelText("compose.yaml")).toHaveTextContent("image:");
  });

  it("shows form edits in the Compose YAML", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Form" }));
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
    const names = screen.getAllByLabelText("Container name") as HTMLInputElement[];
    expect(names.map((input) => input.value)).toEqual(["camera-app", "mqtt-bridge"]);
    expect(screen.getByLabelText("Wait for mqtt-bridge")).toHaveValue("service_healthy");
    expect(
      screen.getByText(/Other containers reach this as mqtt-bridge on port 1883/),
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
    await user.click(screen.getByRole("tab", { name: "Form" }));
    await user.type(screen.getByLabelText("Name"), "camera-stack");
    await user.type(screen.getByLabelText("Image"), "nginx:1.27");
    await user.click(screen.getByRole("button", { name: "Save app" }));
    await waitFor(() => expect(screen.getByText("Versions page")).toBeInTheDocument());
    expect(saveStack).toHaveBeenCalledWith("t", "org-1", {
      name: "camera-stack",
      version: "1",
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
    fireEvent.click(screen.getByRole("button", { name: "Save app" }));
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
    await user.click(screen.getByRole("tab", { name: "Form" }));
    await user.type(screen.getByLabelText("Name"), "db-stack");
    await user.type(screen.getByLabelText("Image"), "postgres:16");
    fireEvent.change(screen.getByLabelText("Environment"), {
      target: { value: "POSTGRES_PASSWORD=hunter2\nPOSTGRES_DB=app" },
    });
    await user.click(screen.getByRole("button", { name: "Move POSTGRES_PASSWORD to secret" }));
    await user.type(screen.getByLabelText("New secret name"), "API_TOKEN");
    await user.click(screen.getByRole("button", { name: "Add secret" }));
    await user.click(screen.getByRole("button", { name: "Save app" }));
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
    expect(await screen.findByText(/The app checks out/)).toBeInTheDocument();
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
    setStackVersions(["1.0.3", "1.0.2"]);
    const user = userEvent.setup();
    renderPage("/organizations/org-1/artifacts/stacks/new?from=a1");
    expect(await screen.findByText("New version of camera-stack")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toBeDisabled();
    // The previous version, counted up: the user may still type another.
    await waitFor(() => expect(screen.getByLabelText("Version")).toHaveValue("1.0.4"));
    expect(screen.getByLabelText("Image")).toHaveValue("nginx:1.27");
    await user.click(screen.getByRole("button", { name: "Save app" }));
    await waitFor(() => expect(saveStack).toHaveBeenCalled());
    // The digest is pinned again on save, so a changed tag is not stuck on the old digest.
    expect(vi.mocked(saveStack).mock.calls[0][2]).toMatchObject({
      name: "camera-stack",
      version: "1.0.4",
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
        (screen.getAllByLabelText("Container name") as HTMLInputElement[]).map((i) => i.value),
      ).toEqual(["camera-app", "mqtt-bridge"]),
    );
    expect(screen.getByLabelText("Stack warnings")).toHaveTextContent("build is not supported");
    await user.click(screen.getByRole("button", { name: "Save app" }));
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

  it("takes a zip in the Files tab, checks its ./ paths and saves its files", async () => {
    vi.mocked(importStackArchive).mockResolvedValue({
      compose_file: "compose.yaml",
      compose:
        "services:\n  web:\n    image: nginx:1.27\n    volumes:\n      - ./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro\n",
      files: [
        {
          path: "nginx/nginx.conf",
          size_bytes: 3,
          sha256: "c".repeat(64),
          text: "x;\n",
          content_base64: "eDsK",
        },
      ],
      env_files: [],
      warnings: [],
    });
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { kind: "docker_compose", name: "web", version: "1" },
      compose: "",
      warnings: [],
    } as never);
    const user = userEvent.setup();
    renderPage();
    expect(screen.getByText(/relative to it/)).toBeInTheDocument();
    // No per-file path or mount form: the zip says where everything goes.
    expect(screen.queryByLabelText("Path in the stack")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Path in the container")).not.toBeInTheDocument();
    await user.upload(
      screen.getByLabelText("App zip"),
      new File(["zip"], "web.zip", { type: "application/zip" }),
    );
    expect(await screen.findByText(/path in compose.yaml is in the app/)).toBeInTheDocument();
    // A tree: the nginx folder holds nginx.conf; a click shows the file.
    const tree = screen.getByLabelText("Stack files");
    expect(tree).toHaveTextContent("nginx/");
    await user.click(screen.getByRole("button", { name: "Open nginx/nginx.conf" }));
    expect(screen.getByLabelText("Content of nginx/nginx.conf")).toHaveValue("x;\n");
    await user.click(screen.getByRole("button", { name: "Folder nginx" }));
    expect(screen.queryByRole("button", { name: "Open nginx/nginx.conf" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save app" }));
    await waitFor(() => expect(saveStack).toHaveBeenCalled());
    const payload = vi.mocked(saveStack).mock.calls[0][2];
    expect(payload.services[0].files).toEqual([
      "./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro",
    ]);
    expect(payload.files).toEqual([{ path: "nginx/nginx.conf", content_base64: "eDsK" }]);
  });

  it("says which ./ paths a zip is missing", async () => {
    vi.mocked(importStackArchive).mockResolvedValue({
      compose_file: "compose.yaml",
      compose:
        "services:\n  web:\n    image: nginx:1.27\n    volumes:\n      - ./site:/usr/share/nginx/html:ro\n",
      files: [],
      env_files: [],
      warnings: [],
    });
    const user = userEvent.setup();
    renderPage();
    await user.upload(screen.getByLabelText("App zip"), new File(["zip"], "web.zip"));
    expect(await screen.findByLabelText("Stack files problems")).toHaveTextContent(
      "web: ./site is not in the stack's files. Add it to the zip at that path",
    );
  });

  it("refuses to save a ./ mount without its file", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.type(screen.getByLabelText("Name"), "web");
    await user.click(screen.getByRole("tab", { name: "Compose YAML" }));
    fireEvent.change(screen.getByLabelText("Compose file"), {
      target: {
        value:
          "services:\n  web:\n    image: nginx\n    volumes:\n      - ./site:/usr/share/nginx/html\n",
      },
    });
    expect(await screen.findByLabelText("Stack file problems")).toHaveTextContent(
      "web: ./site is not in the stack's files",
    );
    expect(screen.getByRole("button", { name: "Save app" })).toBeDisabled();
  });

  it("keeps a saved version's files and sends only the edited one", async () => {
    vi.mocked(getArtifact).mockResolvedValue({
      id: "v1",
      name: "web",
      device_type_ids: [],
      spec: {
        project_name: "web",
        services: [
          { name: "web", image: "nginx:1.27", files: ["./html:/usr/share/nginx/html:ro"] },
        ],
        files: [{ path: "html/index.html" }, { path: "html/logo.png" }],
      },
    } as never);
    vi.mocked(getStackFiles).mockResolvedValue([
      { path: "html/index.html", size_bytes: 4, sha256: "a".repeat(64), text: "<h1>" },
      { path: "html/logo.png", size_bytes: 2048, sha256: "b".repeat(64), text: null },
    ]);
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { kind: "docker_compose", name: "web", version: "2" },
      compose: "",
      warnings: [],
    } as never);
    const user = userEvent.setup();
    renderPage("/organizations/org-1/artifacts/stacks/new?from=v1");
    await user.click(await screen.findByRole("tab", { name: "Files" }));
    await user.click(await screen.findByRole("button", { name: "Open html/logo.png" }));
    expect(screen.getAllByText("2.0 KB").length).toBeGreaterThan(0);
    expect(screen.getByText("b".repeat(64))).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Open html/index.html" }));
    fireEvent.change(screen.getByLabelText("Content of html/index.html"), {
      target: { value: "<h1>v2" },
    });
    await user.click(screen.getByRole("button", { name: "Save app" }));
    await waitFor(() => expect(saveStack).toHaveBeenCalled());
    expect(vi.mocked(saveStack).mock.calls[0][2]).toMatchObject({
      files_from: "v1",
      files: [
        { path: "html/index.html", content_base64: btoa("<h1>v2") },
        { path: "html/logo.png", keep: true },
      ],
    });
  });

  it("imports a zip: form, files and .env offered as secrets", async () => {
    vi.mocked(importStackArchive).mockResolvedValue({
      compose_file: "compose.yaml",
      compose:
        "services:\n  web:\n    image: nginx:1.27\n    volumes:\n      - ./nginx.conf:/etc/nginx/nginx.conf:ro\n",
      files: [
        {
          path: "nginx.conf",
          size_bytes: 3,
          sha256: "c".repeat(64),
          text: "x;\n",
          content_base64: "eDsK",
        },
      ],
      env_files: [{ path: ".env", values: { DB_PASSWORD: "hunter2" } }],
      warnings: [],
    });
    const user = userEvent.setup();
    renderPage();
    await user.upload(
      screen.getByLabelText("Stack archive"),
      new File(["zip"], "site.zip", { type: "application/zip" }),
    );
    await waitFor(() =>
      expect(screen.getByLabelText("Stack files")).toHaveTextContent("nginx.conf"),
    );
    expect(screen.getByLabelText("Name")).toHaveValue("site");
    await user.click(screen.getByRole("tab", { name: "Form" }));
    expect(screen.getByLabelText("Container name")).toHaveValue("web");
    expect(screen.queryByLabelText("Stack file problems")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Environment files")).toHaveTextContent("DB_PASSWORD");
    await user.click(screen.getByRole("button", { name: "Make them secrets" }));
    expect(screen.getByLabelText("Stack secrets")).toHaveTextContent("DB_PASSWORD");
    expect(screen.queryByLabelText("Environment files")).not.toBeInTheDocument();
  });

  it("shows why an archive was refused", async () => {
    const { ApiError } = await import("@/api/http");
    vi.mocked(importStackArchive).mockRejectedValue(
      new ApiError(
        422,
        "invalid_stack_bundle",
        "../evil: archive paths cannot leave the archive (..).",
      ),
    );
    const user = userEvent.setup();
    renderPage();
    await user.upload(screen.getByLabelText("Stack archive"), new File(["zip"], "bad.zip"));
    expect(await screen.findByRole("alert")).toHaveTextContent("cannot leave the archive");
  });

  it("does not leave YAML that does not parse for the Files tab", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Compose YAML" }));
    fireEvent.change(screen.getByLabelText("Compose file"), { target: { value: "services: [" } });
    await user.click(screen.getByRole("tab", { name: "Files" }));
    expect(screen.getByLabelText("Compose file")).toBeInTheDocument();
  });

  it("waits for a version's files before saving, and an import is not replaced by them", async () => {
    vi.mocked(getArtifact).mockResolvedValue({
      id: "v1",
      name: "web",
      device_type_ids: [],
      spec: { project_name: "web", services: [{ name: "web", image: "nginx:1.27" }] },
    } as never);
    let resolveFiles: (value: never) => void = () => undefined;
    vi.mocked(getStackFiles).mockReturnValue(
      new Promise((resolve) => {
        resolveFiles = resolve as never;
      }),
    );
    vi.mocked(importStackArchive).mockResolvedValue({
      compose_file: "compose.yaml",
      compose: "services:\n  web:\n    image: nginx:1.28\n",
      files: [{ path: "new.conf", size_bytes: 1, sha256: "d".repeat(64), text: "x" }],
      env_files: [],
      warnings: [],
    });
    const user = userEvent.setup();
    renderPage("/organizations/org-1/artifacts/stacks/new?from=v1");
    expect(await screen.findByText("New version of web")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save app" })).toBeDisabled();
    await user.upload(screen.getByLabelText("Stack archive"), new File(["zip"], "web.zip"));
    await user.click(screen.getByRole("tab", { name: "Files" }));
    expect(await screen.findByRole("button", { name: "Open new.conf" })).toBeInTheDocument();
    await act(async () => {
      resolveFiles([
        { path: "old.conf", size_bytes: 1, sha256: "e".repeat(64), text: "y" },
      ] as never);
    });
    expect(screen.getByLabelText("Stack files")).toHaveTextContent("new.conf");
    expect(screen.getByLabelText("Stack files")).not.toHaveTextContent("old.conf");
  });

  it("does not let files be edited before a version's files load", async () => {
    vi.mocked(getArtifact).mockResolvedValue({
      id: "v1",
      name: "web",
      device_type_ids: [],
      spec: { project_name: "web", services: [{ name: "web", image: "nginx:1.27" }] },
    } as never);
    let resolveFiles: (value: never) => void = () => undefined;
    vi.mocked(getStackFiles).mockReturnValue(
      new Promise((resolve) => {
        resolveFiles = resolve as never;
      }),
    );
    const user = userEvent.setup();
    renderPage("/organizations/org-1/artifacts/stacks/new?from=v1");
    expect(await screen.findByText("New version of web")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Files" }));
    expect(screen.getByText("Loading the app's files…")).toBeInTheDocument();
    expect(screen.queryByLabelText("App zip")).not.toBeInTheDocument();
    await act(async () => {
      resolveFiles([
        { path: "old.conf", size_bytes: 1, sha256: "e".repeat(64), text: "y" },
      ] as never);
    });
    expect(await screen.findByLabelText("App zip")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Open old.conf" }));
    fireEvent.change(screen.getByLabelText("Content of old.conf"), { target: { value: "z" } });
    expect(screen.getByLabelText("Content of old.conf")).toHaveValue("z");
  });

  it("refuses a version the stack already has", async () => {
    vi.mocked(getArtifact).mockResolvedValue({
      id: "a1",
      name: "camera-stack",
      device_type_ids: [],
      spec: { project_name: "camera-stack", services: [{ name: "web", image: "nginx:1.27" }] },
    } as never);
    setStackVersions(["2", "1"]);
    const user = userEvent.setup();
    renderPage("/organizations/org-1/artifacts/stacks/new?from=a1");
    await waitFor(() => expect(screen.getByLabelText("Version")).toHaveValue("3"));
    await user.clear(screen.getByLabelText("Version"));
    await user.type(screen.getByLabelText("Version"), "2");
    expect(screen.getByRole("alert")).toHaveTextContent("camera-stack 2 already exists");
    await user.click(screen.getByRole("button", { name: "Save app" }));
    expect(saveStack).not.toHaveBeenCalled();
  });

  it("sends x-meteorcloud with the save, and nothing when the file has none", async () => {
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { kind: "docker_compose", name: "web", version: "1" },
      compose: "",
      warnings: [],
    } as never);
    const user = userEvent.setup();
    renderPage("/organizations/org-1/artifacts/stacks/new");
    await user.type(await screen.findByLabelText("Name"), "web");
    await user.click(screen.getByRole("tab", { name: "Compose YAML" }));
    const services =
      "services:\n  web:\n    image: nginx:1.27\n    environment:\n      TZ: ${TZ}\n";
    const yaml = screen.getByLabelText("Compose file");
    fireEvent.change(yaml, { target: { value: services } });
    await user.click(screen.getByRole("button", { name: "Save app" }));
    await waitFor(() => expect(saveStack).toHaveBeenCalledTimes(1));
    expect(vi.mocked(saveStack).mock.calls[0][2]).not.toHaveProperty("page");
    cleanup();

    renderPage("/organizations/org-1/artifacts/stacks/new");
    await user.type(await screen.findByLabelText("Name"), "web");
    await user.click(screen.getByRole("tab", { name: "Compose YAML" }));
    fireEvent.change(screen.getByLabelText("Compose file"), {
      target: {
        value: `${services}x-meteorcloud:\n  web: {service: web, port: 80}\n  settings:\n    TZ: Time zone\n`,
      },
    });
    // The form rewrites the YAML: the labels stay in it.
    await user.click(screen.getByRole("tab", { name: "Form" }));
    // A renamed service keeps the web page.
    await user.type(screen.getAllByDisplayValue("web")[1], "2");
    await user.click(screen.getByRole("tab", { name: "Compose YAML" }));
    expect(screen.getByLabelText<HTMLTextAreaElement>("Compose file").value).toContain("Time zone");
    await user.click(screen.getByRole("button", { name: "Save app" }));
    await waitFor(() => expect(saveStack).toHaveBeenCalledTimes(2));
    expect(vi.mocked(saveStack).mock.calls[1][2].page?.web).toEqual({ port: 80, service: "web2" });
    expect(vi.mocked(saveStack).mock.calls[1][2].page?.settings).toMatchObject([
      { name: "TZ", label: "Time zone" },
    ]);
  });

  it("opens on the Compose file when New app sent a Compose user here", () => {
    renderPage("/organizations/org-1/artifacts/stacks/new?start=yaml");
    expect(screen.getByLabelText("Compose file")).toBeInTheDocument();
  });

  it("explains a folder that is no app and asks the server nothing", async () => {
    vi.mocked(importStackArchive).mockClear();
    const user = userEvent.setup();
    renderPage();
    await user.upload(screen.getByLabelText("App folder"), new File(["FROM x"], "Dockerfile"));
    expect(await screen.findByRole("alert")).toHaveTextContent("devices only download images");
    expect(importStackArchive).not.toHaveBeenCalled();
  });

  it("offers a volume for a data folder of an image", async () => {
    vi.mocked(checkImages).mockResolvedValue([
      {
        image: "postgres:17",
        status: "ok",
        message: null,
        architectures: ["arm64"],
        missing_architectures: [],
        ports: [],
        volumes: ["/var/lib/postgresql/data"],
      },
    ]);
    const user = userEvent.setup();
    renderPage("/organizations/org-1/artifacts/stacks/new?start=yaml");
    fireEvent.change(screen.getByLabelText("Compose file"), {
      target: { value: "services:\n  db:\n    image: postgres:17\n" },
    });
    await user.click(
      await screen.findByRole("button", { name: "Keep /var/lib/postgresql/data of db" }, LONG),
    );
    expect((screen.getByLabelText("Compose file") as HTMLTextAreaElement).value).toContain(
      "data:/var/lib/postgresql/data",
    );
    vi.mocked(checkImages).mockResolvedValue([]);
  });

  it("moves the web page along when its container gets another name", async () => {
    vi.mocked(getArtifact).mockResolvedValue({
      id: "a1",
      name: "shop",
      device_type_ids: [],
      spec: {
        services: [
          { name: "web", image: "nginx:1.27" },
          { name: "db", image: "postgres:17" },
        ],
      },
    } as never);
    vi.mocked(getAppPage).mockResolvedValue({
      summary: "Our shop",
      readme: "",
      icon: null,
      web: { port: 80, service: "web" },
      settings: [],
    });
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { kind: "docker_compose", name: "shop", version: "2" },
      warnings: [],
    } as never);
    setStackVersions(["1"]);
    const user = userEvent.setup();
    renderPage("/organizations/org-1/artifacts/stacks/new?from=a1");
    await screen.findByDisplayValue("nginx:1.27");
    await waitFor(() => expect(screen.getByLabelText("Version")).toHaveValue("2"));
    const [web, db] = screen.getAllByLabelText("Container name");
    await user.type(web, "site");
    // On its way to its new name, the other one is called the same for a moment.
    await user.clear(db);
    await user.type(db, "website-db");
    await user.click(screen.getByRole("button", { name: "Save app" }));
    await waitFor(() => expect(saveStack).toHaveBeenCalled());
    expect(vi.mocked(saveStack).mock.calls[0][2].page).toEqual({
      web: { port: 80, service: "website" },
    });
  });

  it("turns an app of one container into one with several, page included", async () => {
    vi.mocked(getArtifact).mockResolvedValue({
      id: "c-1",
      kind: "docker",
      name: "shop",
      image_ref: "acme/shop:2",
      image_digest: "sha256:abc",
      spec: { env: { MODE: "live" }, ports: ["8080:80"] },
      device_type_ids: [],
    } as never);
    vi.mocked(getAppPage).mockResolvedValue({
      summary: "Our shop",
      readme: "# Shop",
      icon: null,
      web: { port: 80, service: null },
      settings: [],
    });
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { id: "s-1", kind: "docker_compose", name: "shop", version: "1" },
      warnings: [],
    } as never);
    const user = userEvent.setup();
    renderPage("/organizations/org-1/artifacts/stacks/new?container=c-1");
    expect(await screen.findByDisplayValue("acme/shop:2")).toBeInTheDocument();
    expect(screen.getByText(/Uninstall the single container/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText("Version")).toHaveValue("1"));
    // A file joins the app, and its README.md takes the place of the old README.
    await user.click(screen.getByRole("tab", { name: "Files" }));
    await user.upload(screen.getByLabelText("More files"), [
      new File(["events {}"], "nginx.conf"),
      new File(["# New"], "README.md"),
    ]);
    expect(await screen.findByLabelText("Open nginx.conf")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save app" }));
    await waitFor(() => expect(saveStack).toHaveBeenCalled());
    const sent = vi.mocked(saveStack).mock.calls[0][2];
    expect(sent.page).not.toHaveProperty("readme");
    expect(sent.page).not.toHaveProperty("icon");
    expect(sent.files?.map((file) => file.path)).toEqual(["nginx.conf", "README.md"]);
    expect(sent).toMatchObject({
      name: "shop",
      services: [
        {
          name: "shop",
          image: "acme/shop:2",
          image_digest: "sha256:abc",
          environment: { MODE: "live" },
        },
      ],
      page: { summary: "Our shop", web: { port: 80, service: "shop" } },
    });
  });
});
