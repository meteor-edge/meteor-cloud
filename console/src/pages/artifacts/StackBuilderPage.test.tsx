import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  downloadArtifactText,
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
  vi.mocked(getStackFiles).mockResolvedValue([]);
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

  it("adds a text file in the Stack files tab, mounts it and saves it with the stack", async () => {
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { kind: "docker_compose", name: "web", version: "1" },
      compose: "",
      warnings: [],
    } as never);
    const user = userEvent.setup();
    renderPage();
    await user.type(screen.getByLabelText("Name"), "web");
    await user.clear(screen.getByLabelText("Image"));
    await user.type(screen.getByLabelText("Image"), "nginx:1.27");
    await user.click(screen.getByRole("tab", { name: "Stack files" }));
    expect(
      screen.getByText(/Services mount them with a path that starts with/),
    ).toBeInTheDocument();
    await user.type(screen.getByLabelText("Path in the stack"), "nginx/nginx.conf");
    await user.click(screen.getByRole("button", { name: "New text file" }));
    fireEvent.change(screen.getByLabelText("nginx/nginx.conf"), {
      target: { value: "server { listen 80; }" },
    });
    // Not mounted yet: a warning, not an error.
    expect(screen.getByLabelText("Stack warnings")).toHaveTextContent(
      "nginx/nginx.conf is not mounted into any service",
    );
    await user.type(
      screen.getByLabelText("Path in the container"),
      "/etc/nginx/conf.d/default.conf",
    );
    await user.click(screen.getByRole("button", { name: "Mount read-only" }));
    await user.click(screen.getByRole("tab", { name: "Compose YAML" }));
    expect((screen.getByLabelText("Compose file") as HTMLTextAreaElement).value).toContain(
      "./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro",
    );
    await user.click(screen.getByRole("button", { name: "Save stack" }));
    await waitFor(() => expect(saveStack).toHaveBeenCalled());
    const payload = vi.mocked(saveStack).mock.calls[0][2];
    expect(payload.services[0].files).toEqual([
      "./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro",
    ]);
    expect(payload.files).toEqual([
      { path: "nginx/nginx.conf", content_base64: btoa("server { listen 80; }") },
    ]);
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
      "web: ./site is not a file or folder of the stack",
    );
    expect(screen.getByRole("button", { name: "Save stack" })).toBeDisabled();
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
    expect(await screen.findByRole("tab", { name: "Stack files (2)" })).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Stack files (2)" }));
    await user.click(screen.getByRole("button", { name: "html/logo.png" }));
    expect(screen.getByText("2.0 KB")).toBeInTheDocument();
    expect(screen.getByText("b".repeat(64))).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "html/index.html" }));
    fireEvent.change(screen.getByLabelText("html/index.html"), { target: { value: "<h1>v2" } });
    await user.click(screen.getByRole("button", { name: "Save stack" }));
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
    await waitFor(() => expect(screen.getByLabelText("Service name")).toHaveValue("web"));
    expect(screen.getByLabelText("Name")).toHaveValue("site");
    expect(screen.getByRole("tab", { name: "Stack files (1)" })).toBeInTheDocument();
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

  it("keeps every file of a multiple-file upload", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Stack files" }));
    await user.type(screen.getByLabelText("Path in the stack"), "html");
    await user.upload(screen.getByLabelText("Upload stack files"), [
      new File(["<h1>a"], "a.html"),
      new File(["<h1>b"], "b.html"),
    ]);
    const list = await screen.findByLabelText("Stack files");
    await waitFor(() => expect(list).toHaveTextContent("html/a.html"));
    expect(list).toHaveTextContent("html/b.html");
  });

  it("does not leave YAML that does not parse for the Stack files tab", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Compose YAML" }));
    fireEvent.change(screen.getByLabelText("Compose file"), { target: { value: "services: [" } });
    await user.click(screen.getByRole("tab", { name: "Stack files" }));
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
    expect(screen.getByRole("button", { name: "Save stack" })).toBeDisabled();
    await user.upload(screen.getByLabelText("Stack archive"), new File(["zip"], "web.zip"));
    expect(await screen.findByRole("tab", { name: "Stack files (1)" })).toBeInTheDocument();
    await act(async () => {
      resolveFiles([
        { path: "old.conf", size_bytes: 1, sha256: "e".repeat(64), text: "y" },
      ] as never);
    });
    await user.click(screen.getByRole("tab", { name: "Stack files (1)" }));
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
    await user.click(screen.getByRole("tab", { name: /^Stack files/ }));
    expect(screen.getByText("Loading the stack's files…")).toBeInTheDocument();
    expect(screen.queryByLabelText("Path in the stack")).not.toBeInTheDocument();
    await act(async () => {
      resolveFiles([
        { path: "old.conf", size_bytes: 1, sha256: "e".repeat(64), text: "y" },
      ] as never);
    });
    await user.type(await screen.findByLabelText("Path in the stack"), "new.conf");
    await user.click(screen.getByRole("button", { name: "New text file" }));
    expect(screen.getByLabelText("Stack files")).toHaveTextContent("old.conf");
    expect(screen.getByLabelText("Stack files")).toHaveTextContent("new.conf");
  });
});
