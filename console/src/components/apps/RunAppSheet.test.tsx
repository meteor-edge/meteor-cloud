import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  getDeployment,
  getDevice,
  getDeviceType,
  listDevices,
  listEndpoints,
  redeployApp,
  runApp,
  suggestHostname,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { getRegistry, listImages, listImageTags } from "@/api/registry";
import { RunAppSheet, runState } from "@/components/apps/RunAppSheet";

vi.mock("@/api/fleet", () => ({
  runApp: vi.fn(),
  redeployApp: vi.fn(),
  getDeployment: vi.fn(),
  getDevice: vi.fn(),
  getDeviceType: vi.fn(),
  listDevices: vi.fn(),
  listEndpoints: vi.fn(),
  suggestHostname: vi.fn(),
  checkHostname: vi.fn(),
}));
vi.mock("@/api/registry", () => ({
  getRegistry: vi.fn(),
  listImages: vi.fn(),
  listImageTags: vi.fn(),
}));

function deployment(
  status: string,
  health: string | null = null,
  last_error: string | null = null,
) {
  return { id: "dep-1", devices: [{ status, health, last_error }] } as never;
}

function renderSheet(props: Partial<Parameters<typeof RunAppSheet>[0]> = {}) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <RunAppSheet
          token="t"
          organizationId="org-1"
          deviceId="dev-1"
          canPublish
          onClose={vi.fn()}
          {...props}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("RunAppSheet", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getRegistry).mockResolvedValue({ enabled: true, host: "r", namespace: "acme" });
    vi.mocked(listImages).mockResolvedValue({
      items: [{ repository: "team/web", tag_count: 2, pushed_at: "" }],
      total: 1,
      page: 1,
      page_size: 100,
    });
    vi.mocked(listImageTags).mockResolvedValue({
      items: [{ tag: "2.0" }, { tag: "1.0" }] as never,
      total: 2,
      page: 1,
      page_size: 100,
    });
    vi.mocked(listDevices).mockResolvedValue({
      items: [{ id: "dev-2", name: "pi", status: "online", is_enabled: true }],
      total: 1,
      page: 1,
      page_size: 50,
    } as never);
    vi.mocked(suggestHostname).mockResolvedValue({
      apps_domain: "example.com",
      name: "web",
      hostname: "web-k7m2x.example.com",
      available: true,
      device_public_id: "k7m2x",
    } as never);
    vi.mocked(listEndpoints).mockReset().mockResolvedValue([]);
  });

  it("keeps the address of an app that ran on this device before", async () => {
    vi.mocked(runApp).mockRejectedValue(new ApiError(409, "app_exists", "Already runs web."));
    vi.mocked(listEndpoints).mockResolvedValue([
      { workload_key: "web", hostname: "web-k7m2x.example.com", enabled: true },
    ] as never);
    // Its own address counts as taken, so the suggestion is another one.
    vi.mocked(suggestHostname).mockResolvedValue({
      apps_domain: "example.com",
      name: "web-2",
      hostname: "web-2-k7m2x.example.com",
      available: true,
      device_public_id: "k7m2x",
    } as never);
    renderSheet({ image: "web:1.0" });
    fireEvent.click(await screen.findByLabelText("Public URL"));
    expect(await screen.findByText("web-k7m2x.example.com")).toBeInTheDocument();
    expect(screen.queryByLabelText("Name in the address")).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Run" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    await waitFor(() => expect(runApp).toHaveBeenCalled());
    expect(vi.mocked(runApp).mock.calls[0][3].endpoint).toEqual({
      hostname: "web-k7m2x.example.com",
      port: 8080,
    });
  });

  it("runs the newest tag with default ports, follows the Deploy and opens the URL", async () => {
    vi.mocked(runApp).mockResolvedValue({
      workload_key: "web",
      artifact_id: "art-1",
      deployment: deployment("pending"),
    });
    vi.mocked(getDeployment).mockResolvedValue(deployment("succeeded", "healthy"));
    vi.mocked(listEndpoints)
      .mockResolvedValueOnce([]) // Before the first run.
      .mockResolvedValue([
        { workload_key: "web", availability: "ready", public_url: "https://web-k7m2x.example.com" },
      ] as never);
    renderSheet();
    await screen.findByRole("option", { name: "team/web" });
    fireEvent.change(screen.getByLabelText("Image"), { target: { value: "team/web" } });
    await waitFor(() => expect(screen.getByLabelText("Tag")).toHaveValue("2.0"));
    fireEvent.click(screen.getByLabelText("Public URL"));
    expect(await screen.findByText("-k7m2x.example.com")).toBeInTheDocument();
    expect(screen.getByLabelText("Name in the address")).toHaveValue("web");
    await waitFor(() => expect(screen.getByRole("button", { name: "Run" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    expect(await screen.findByText("Healthy")).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Open URL" })).toHaveAttribute(
      "href",
      "https://web-k7m2x.example.com",
    );
    expect(runApp).toHaveBeenCalledWith("t", "org-1", "dev-1", {
      image: "team/web:2.0",
      registry: "meteorcloud",
      name: "web",
      ports: ["8080:8080"],
      env: {},
      secret_env: {},
      volumes: [],
      resources: null,
      devices: [],
      binds: [],
      privileged: false,
      endpoint: { hostname: "web-k7m2x.example.com", port: 8080 },
    });
  });

  it("offers the URL only once HTTPS is set up", async () => {
    vi.mocked(runApp).mockResolvedValue({
      workload_key: "web",
      artifact_id: "art-1",
      deployment: deployment("succeeded", "healthy"),
    });
    vi.mocked(getDeployment).mockResolvedValue(deployment("succeeded", "healthy"));
    const endpoint = {
      workload_key: "web",
      availability: "ready",
      public_url: "https://web-k7m2x.example.com",
    };
    // A second address of the same app that is ready must not stop the wait for the one shown.
    const other = { ...endpoint, certificate_status: "ready" };
    vi.mocked(listEndpoints)
      .mockResolvedValueOnce([]) // Before the first run.
      .mockResolvedValueOnce([{ ...endpoint, certificate_status: "pending" }, other] as never)
      .mockResolvedValue([{ ...endpoint, certificate_status: "ready" }, other] as never);
    renderSheet({ image: "web:1.0" });
    fireEvent.click(await screen.findByLabelText("Public URL"));
    expect(await screen.findByText("-k7m2x.example.com")).toBeInTheDocument();
    expect(screen.getByLabelText("Name in the address")).toHaveValue("web");
    await waitFor(() => expect(screen.getByRole("button", { name: "Run" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    expect(await screen.findByText(/Setting up HTTPS/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Open URL" })).not.toBeInTheDocument();
    expect(
      await screen.findByRole("link", { name: "Open URL" }, { timeout: 8_000 }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Setting up HTTPS/)).not.toBeInTheDocument();
  }, 15_000);

  it("runs a given image on a chosen device", async () => {
    vi.mocked(runApp).mockRejectedValue(new ApiError(409, "app_exists", "Already runs web."));
    renderSheet({ deviceId: undefined, image: "web:1.0", canPublish: false });
    fireEvent.click(await screen.findByRole("option", { name: "pi" }));
    fireEvent.click(screen.getByRole("button", { name: "Add variable" }));
    fireEvent.change(screen.getByLabelText("Variable 1 name"), { target: { value: "KEY" } });
    fireEvent.change(screen.getByLabelText("Variable 1 value"), { target: { value: "v" } });
    expect(screen.getByLabelText("Variable 1 value")).toHaveAttribute("type", "password");
    await waitFor(() => expect(screen.getByRole("button", { name: "Run" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    expect(await screen.findByText("Already runs web.")).toBeInTheDocument();
    expect(vi.mocked(runApp).mock.calls[0][2]).toBe("dev-2");
    expect(vi.mocked(runApp).mock.calls[0][3].env).toEqual({});
    expect(vi.mocked(runApp).mock.calls[0][3].secret_env).toEqual({ KEY: "v" });
  });

  it("refuses bad ports and takes public images when the registry is off", async () => {
    vi.mocked(getRegistry).mockResolvedValue({ enabled: false, host: null, namespace: null });
    renderSheet();
    fireEvent.change(await screen.findByLabelText("Image"), { target: { value: "nginx:1" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Run" })).toBeEnabled());
    fireEvent.change(screen.getByLabelText("Device port 1"), { target: { value: "99999" } });
    expect(screen.getByRole("button", { name: "Run" })).toBeDisabled();
  });

  it("edits an app: keeps stored secrets, removes deleted ones, sets limits", async () => {
    vi.mocked(redeployApp).mockResolvedValue({
      workload_key: "web",
      artifact_id: "art-2",
      deployment: deployment("pending"),
    });
    vi.mocked(getDeployment).mockResolvedValue(deployment("failed", null, "pull failed"));
    renderSheet({
      app: {
        workload_key: "web",
        spec: {
          image: "r/acme/web:1.0",
          registry: "meteorcloud",
          ports: ["127.0.0.1:80:80"],
          env: { A: "1" },
          secret_env: ["GONE", "KEEP"],
          volumes: ["data:/data"],
        },
      } as never,
    });
    expect(screen.getByLabelText("Name")).toBeDisabled();
    fireEvent.click(screen.getByLabelText("Remove variable 2"));
    fireEvent.change(screen.getByLabelText("Memory limit (MB)"), { target: { value: "256" } });
    fireEvent.change(screen.getByLabelText("CPU limit"), { target: { value: "0.5" } });
    fireEvent.change(screen.getByLabelText("Volumes"), { target: { value: "/etc:/host" } });
    expect(screen.getByRole("button", { name: "Redeploy" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Volumes"), { target: { value: "data:/data" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Redeploy" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Redeploy" }));
    expect(await screen.findByText("pull failed")).toBeInTheDocument();
    expect(redeployApp).toHaveBeenCalledWith("t", "org-1", "dev-1", "web", {
      image: "r/acme/web:1.0",
      ports: ["127.0.0.1:80:80"],
      env: { A: "1" },
      secret_env: { GONE: null },
      volumes: ["data:/data"],
      resources: { memory_mb: 256, cpu_millis: 500 },
      devices: [],
      binds: [],
      privileged: false,
    });
  });

  describe("device access", () => {
    function piCamera(stack: Record<string, unknown> | null, name = "Pi 5") {
      vi.mocked(getRegistry).mockResolvedValue({ enabled: false, host: null, namespace: null });
      vi.mocked(getDevice).mockResolvedValue({
        id: "dev-1",
        device_type_id: stack === null ? null : "type-1",
      } as never);
      vi.mocked(getDeviceType).mockResolvedValue({
        id: "type-1",
        name,
        capabilities: stack === null ? {} : { stack },
      } as never);
    }

    async function fillMeterReader() {
      fireEvent.change(await screen.findByLabelText("Image"), {
        target: { value: "meter-reader:arm64" },
      });
      fireEvent.change(screen.getByLabelText("Device port 1"), { target: { value: "8090" } });
      for (const [index, [key, value]] of [
        ["CAMERA_SOURCE", "/dev/video0"],
        ["CAMERA_BACKEND", "picamera2"],
      ].entries()) {
        fireEvent.click(screen.getByRole("button", { name: "Add variable" }));
        fireEvent.change(screen.getByLabelText(`Variable ${index + 1} name`), {
          target: { value: key },
        });
        fireEvent.change(screen.getByLabelText(`Variable ${index + 1} value`), {
          target: { value },
        });
        fireEvent.click(screen.getByLabelText(`Variable ${index + 1} is secret`));
      }
      fireEvent.change(screen.getByLabelText("Volumes"), {
        target: { value: "data:/var/lib/app" },
      });
      fireEvent.change(screen.getByLabelText("Devices"), {
        target: { value: "/dev/video0\n/dev/video1" },
      });
      fireEvent.change(screen.getByLabelText("Host paths"), {
        target: { value: "/run/udev:/run/udev:ro" },
      });
      fireEvent.click(screen.getByLabelText("Privileged (full access to the device)"));
    }

    it("runs the meter reader with the camera on a Pi that allows it", async () => {
      piCamera({ devices: ["/dev/video*"], host_paths: ["/run/udev"], privileged: true });
      vi.mocked(runApp).mockResolvedValue({
        workload_key: "meter-reader",
        artifact_id: "art-1",
        deployment: deployment("pending"),
      });
      vi.mocked(getDeployment).mockResolvedValue(deployment("pending"));
      renderSheet({ canPublish: false });
      await fillMeterReader();
      await waitFor(() => expect(getDeviceType).toHaveBeenCalled());
      await waitFor(() => expect(screen.getByRole("button", { name: "Run" })).toBeEnabled());
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Run" }));
      await waitFor(() => expect(runApp).toHaveBeenCalled());
      expect(runApp).toHaveBeenCalledWith("t", "org-1", "dev-1", {
        image: "meter-reader:arm64",
        registry: null,
        name: "meter-reader",
        ports: ["8090:8080"],
        env: { CAMERA_SOURCE: "/dev/video0", CAMERA_BACKEND: "picamera2" },
        secret_env: {},
        volumes: ["data:/var/lib/app"],
        resources: null,
        devices: ["/dev/video0", "/dev/video1"],
        binds: ["/run/udev:/run/udev:ro"],
        privileged: true,
        endpoint: null,
      });
    });

    it("names the device type setting that is missing instead of running", async () => {
      piCamera({ devices: ["/dev/ttyUSB*"], host_paths: ["/run/udev"], privileged: true });
      renderSheet({ canPublish: false });
      await fillMeterReader();
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "/dev/video0 is not allowed. Add it (or a family such as /dev/video*) to Devices in the Host access settings of device type Pi 5.",
      );
      expect(screen.getByRole("button", { name: "Run" })).toBeDisabled();
    });

    it("says when the device has no device type", async () => {
      piCamera(null);
      renderSheet({ canPublish: false });
      await fillMeterReader();
      expect(await screen.findByRole("alert")).toHaveTextContent("This device has no device type");
      expect(getDeviceType).not.toHaveBeenCalled();
      expect(screen.getByRole("button", { name: "Run" })).toBeDisabled();
    });

    it("refuses a bind of / and the camera as a volume", async () => {
      piCamera({ devices: ["/dev/video*"], host_paths: ["/"], privileged: true });
      renderSheet({ canPublish: false });
      await fillMeterReader();
      await waitFor(() => expect(screen.getByRole("button", { name: "Run" })).toBeEnabled());

      fireEvent.change(screen.getByLabelText("Host paths"), { target: { value: "/:/host" } });
      expect(
        screen.getByText("The device's whole file system cannot be mounted."),
      ).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Run" })).toBeDisabled();
      fireEvent.change(screen.getByLabelText("Host paths"), { target: { value: "" } });

      fireEvent.change(screen.getByLabelText("Volumes"), {
        target: { value: "video0:/dev/video0" },
      });
      expect(
        screen.getByText(/Put host devices such as \/dev\/video0 in Devices/),
      ).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Run" })).toBeDisabled();
    });

    it("keeps device access and limits under a collapsed Advanced section", async () => {
      vi.mocked(getRegistry).mockResolvedValue({ enabled: false, host: null, namespace: null });
      renderSheet({ canPublish: false });
      const advanced = (await screen.findByText("Advanced")).closest("details")!;
      expect(advanced).not.toHaveAttribute("open");
      for (const label of ["Devices", "Host paths", "Memory limit (MB)", "CPU limit"]) {
        expect(advanced).toContainElement(screen.getByLabelText(label));
      }
      expect(advanced).toContainElement(
        screen.getByLabelText("Privileged (full access to the device)"),
      );
      // Volumes stay outside it.
      expect(advanced).not.toContainElement(screen.getByLabelText("Volumes"));
    });

    it("opens Advanced for an app that uses it, and when it blocks Run", async () => {
      piCamera({ devices: ["/dev/ttyUSB*"] });
      renderSheet({
        canPublish: false,
        app: {
          workload_key: "meter-reader",
          spec: { image: "meter-reader:arm64", devices: ["/dev/video0"] },
        } as never,
      });
      const advanced = (await screen.findByText("Advanced")).closest("details")!;
      expect(advanced).toHaveAttribute("open");
      // Closing it does not hide why Run is disabled.
      expect(await within(advanced).findByRole("alert")).toHaveTextContent(
        "/dev/video0 is not allowed",
      );
      // Once nothing blocks Run, it closes like any section, even when that
      // happens right as it opens again (before the browser reports that).
      const reopened = new Promise<void>((resolve) => {
        const observer = new MutationObserver(() => {
          if (!advanced.open) return;
          observer.disconnect();
          fireEvent.change(screen.getByLabelText("Devices"), { target: { value: "" } });
          resolve();
        });
        observer.observe(advanced, { attributes: true });
      });
      fireEvent.click(screen.getByText("Advanced"));
      await reopened;
      await waitFor(() => expect(advanced).toHaveAttribute("open"));
      fireEvent.click(screen.getByText("Advanced"));
      await waitFor(() => expect(advanced).not.toHaveAttribute("open"));
    });

    it("does not look up the device type for an app that uses none of it", async () => {
      vi.mocked(getRegistry).mockResolvedValue({ enabled: false, host: null, namespace: null });
      renderSheet({ canPublish: false });
      fireEvent.change(await screen.findByLabelText("Image"), { target: { value: "nginx:1" } });
      await waitFor(() => expect(screen.getByRole("button", { name: "Run" })).toBeEnabled());
      expect(getDevice).not.toHaveBeenCalled();
    });
  });

  it("names every state", () => {
    expect(runState(undefined).label).toBe("Waiting for the device");
    expect(runState({ status: "updating", health: null }).label).toBe("Pulling and starting");
    expect(runState({ status: "succeeded", health: "unknown" }).done).toBe(false);
    expect(runState({ status: "succeeded", health: "unhealthy" }).failed).toBe(true);
    expect(runState({ status: "failed", health: null }).failed).toBe(true);
  });
});
