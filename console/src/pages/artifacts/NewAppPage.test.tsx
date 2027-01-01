import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  checkImages,
  createImageArtifact,
  listArtifacts,
  listDeviceTypes,
  type DeviceType,
  type ImageCheck,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { getOrganization } from "@/api/organizations";
import { splitImage } from "@/components/artifacts/ContainerAppForm";
import { volumeNameFor } from "@/components/artifacts/ImageChecks";
import { NewAppPage } from "@/pages/artifacts/NewAppPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "t" }) }));
vi.mock("@/api/organizations", () => ({ getOrganization: vi.fn() }));
vi.mock("@/api/fleet", async () => ({
  ...(await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet")),
  checkImages: vi.fn(),
  createImageArtifact: vi.fn(),
  listArtifacts: vi.fn(),
  listDeviceTypes: vi.fn(async () => []),
}));

function Where() {
  const { pathname, search } = useLocation();
  return <p data-testid="where">{pathname + search}</p>;
}

function renderPage(query = "?from=image") {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={[`/organizations/org-1/artifacts/new${query}`]}>
        <Routes>
          <Route path="/organizations/:organizationId/artifacts/new" element={<NewAppPage />} />
          <Route path="*" element={<Where />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const FOUND: ImageCheck = {
  image: "postgres:17",
  status: "ok",
  message: null,
  architectures: ["amd64", "arm64"],
  missing_architectures: [],
  ports: ["5432/tcp"],
  volumes: ["/var/lib/postgresql/data"],
};

function setCheck(check: Partial<ImageCheck>) {
  vi.mocked(checkImages).mockImplementation(async (_token, _org, images) =>
    images.map((image) => ({ ...FOUND, ...check, image })),
  );
}

beforeEach(() => {
  setCheck({});
  vi.mocked(getOrganization).mockResolvedValue({ current_user_role: "developer" } as never);
  vi.mocked(listArtifacts).mockResolvedValue({ items: [], total: 0 } as never);
  vi.mocked(createImageArtifact).mockReset();
  vi.mocked(createImageArtifact).mockResolvedValue({
    id: "a-1",
    kind: "docker",
    name: "postgres",
    version: "17",
  } as never);
});

describe("New app", () => {
  it("asks what the user has and leads to the right place", () => {
    renderPage("");
    const base = "/organizations/org-1/artifacts";
    expect(screen.getByRole("link", { name: /One container image/ })).toHaveAttribute(
      "href",
      `${base}/new?from=image`,
    );
    expect(screen.getByRole("link", { name: /A Compose file/ })).toHaveAttribute(
      "href",
      `${base}/stacks/new?start=yaml`,
    );
    expect(screen.getByRole("link", { name: /A folder with files/ })).toHaveAttribute(
      "href",
      `${base}/stacks/new`,
    );
    expect(screen.getByRole("button", { name: "Download an example" })).toBeInTheDocument();
  });

  it("fills in what the image tells, asks for the password and goes on to the Deploy", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.type(screen.getByLabelText("Image"), "postgres:17");
    expect(screen.getByLabelText("Name")).toHaveValue("postgres");
    expect(screen.getByLabelText("Version")).toHaveValue("17");

    expect(await screen.findByText(/runs on amd64, arm64/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Keep /var/lib/postgresql/data" }));
    expect(screen.getByLabelText("Volumes")).toHaveValue("data:/var/lib/postgresql/data");
    expect(screen.queryByRole("button", { name: /^Keep / })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Open port 5432 on the device" }));

    await user.click(screen.getByRole("button", { name: "Add variable" }));
    await user.type(screen.getByLabelText("Variable 1 name"), "POSTGRES_PASSWORD");
    expect(screen.getByLabelText("Variable 1 value")).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Add variable" }));
    await user.type(screen.getByLabelText("Variable 2 name"), "TZ");
    await user.type(screen.getByLabelText("Variable 2 value"), "UTC");

    await user.click(await screen.findByRole("button", { name: "Save and try on a device" }));
    expect(await screen.findByTestId("where")).toHaveTextContent(
      "/organizations/org-1/deployments?deploy=1&artifact_id=a-1",
    );
    const payload = vi.mocked(createImageArtifact).mock.calls[0][2];
    expect(payload).toMatchObject({
      image: "postgres:17",
      name: "postgres",
      version: "17",
      spec: {
        container_name: "postgres",
        ports: ["5432:5432"],
        volumes: ["data:/var/lib/postgresql/data"],
        env: { TZ: "UTC" },
      },
    });
    expect(payload.page?.settings).toEqual([
      expect.objectContaining({ name: "POSTGRES_PASSWORD", type: "password", required: true }),
    ]);
  });

  it("saves the device types the app is for", async () => {
    vi.mocked(listDeviceTypes).mockResolvedValueOnce([
      { id: "pi", name: "Raspberry Pi 5" } as DeviceType,
      { id: "jetson", name: "Jetson" } as DeviceType,
    ]);
    const user = userEvent.setup();
    renderPage();
    await user.type(screen.getByLabelText("Image"), "postgres:17");
    expect(await screen.findByText(/can be deployed to any device/)).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Raspberry Pi 5" }));
    await screen.findByText(/runs on amd64, arm64/);
    await user.click(screen.getByRole("button", { name: "Save app" }));
    await waitFor(() => expect(createImageArtifact).toHaveBeenCalled());
    expect(vi.mocked(createImageArtifact).mock.lastCall![2].device_type_ids).toEqual(["pi"]);
  });

  it("warns of a password in plain text, which may be none", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.type(screen.getByLabelText("Image"), "postgres:17");
    await user.click(screen.getByRole("button", { name: "Add variable" }));
    await user.type(screen.getByLabelText("Variable 1 name"), "MAX_TOKENS");
    await user.click(screen.getByLabelText("Ask with every Deploy"));
    await user.type(screen.getByLabelText("Variable 1 value"), "4096");
    expect(screen.getByText(/MAX_TOKENS looks like a password/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add variable" }));
    await user.type(screen.getByLabelText("Variable 2 name"), "discovery.type");
    await user.type(screen.getByLabelText("Variable 2 value"), "single-node");
    await user.click(screen.getByRole("button", { name: "Save app" }));
    await screen.findByTestId("where");
    const payload = vi.mocked(createImageArtifact).mock.calls[0][2];
    expect(payload.spec.env).toEqual({ MAX_TOKENS: "4096", "discovery.type": "single-node" });
    // Says that nothing is asked for, so no setting of an earlier version wins.
    expect(payload.page).toEqual({ settings: [] });
  });

  it("opens each port on a device port of its own", async () => {
    setCheck({ ports: ["80/tcp", "8080/tcp"] });
    const user = userEvent.setup();
    renderPage();
    await user.type(screen.getByLabelText("Image"), "acme/web:1");
    await user.click(await screen.findByRole("button", { name: "Open port 80 on the device" }));
    await user.click(screen.getByRole("button", { name: "Open port 8080 on the device" }));
    expect(screen.getByLabelText("Device port 1")).toHaveValue("8080");
    expect(screen.getByLabelText("Device port 2")).toHaveValue("8081");
    await user.clear(screen.getByLabelText("Device port 2"));
    await user.type(screen.getByLabelText("Device port 2"), "8080");
    expect(screen.getByRole("alert")).toHaveTextContent("Port 8080 of the device is there twice.");
  });

  it("says when the image is missing or does not fit the devices", async () => {
    setCheck({ missing_architectures: ["arm64"], architectures: ["amd64"] });
    const user = userEvent.setup();
    renderPage();
    await user.type(screen.getByLabelText("Image"), "acme/tool:1");
    expect(await screen.findByText(/has no build for arm64/)).toBeInTheDocument();
    setCheck({ status: "missing", message: "acme/tool:9 was not found on Docker Hub." });
    await user.clear(screen.getByLabelText("Image"));
    await user.type(screen.getByLabelText("Image"), "acme/tool:9");
    expect(await screen.findByText(/was not found/)).toBeInTheDocument();
  });

  it("counts on from the versions there are, and shows why a save failed", async () => {
    vi.mocked(listArtifacts).mockResolvedValue({ items: [{ version: "17" }], total: 1 } as never);
    vi.mocked(createImageArtifact).mockRejectedValue(new ApiError(422, "x", "Not a valid image."));
    const user = userEvent.setup();
    renderPage();
    await user.type(screen.getByLabelText("Image"), "postgres:17");
    await waitFor(() => expect(screen.getByLabelText("Version")).toHaveValue("18"));
    await user.click(screen.getByRole("button", { name: "Save app" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not a valid image.");
  });

  it("reads names from images and folders", () => {
    expect(splitImage("ghcr.io:443/acme/web:1.4@sha256:ab")).toEqual({ name: "web", tag: "1.4" });
    expect(splitImage("nginx")).toEqual({ name: "nginx", tag: "" });
    expect(volumeNameFor("/var/lib/app data/", ["app-data"])).toBe("app-data-2");
  });
});
