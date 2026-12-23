import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "@/api/exports";
import type { DataExport, Destination } from "@/api/exports";
import { DataExportPage } from "@/pages/organizations/DataExportPage";
import { parseColumns } from "@/pages/organizations/exportColumns";

let role = "owner";
vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "test-token" }) }));
vi.mock("@/context/OrganizationContext", () => ({
  useOrganizationContext: () => ({ organizations: [{ id: "org-1", current_user_role: role }] }),
}));
vi.mock("@/api/fleet/applications", () => ({
  listApplications: vi.fn(async () => [
    { id: "app-1", name: "Thermostat", slug: "thermostat", permissions: {} },
  ]),
}));
vi.mock("@/api/exports", () => ({
  getExportCapabilities: vi.fn(),
  listDestinations: vi.fn(),
  listExports: vi.fn(),
  createDestination: vi.fn(),
  testConnection: vi.fn(),
  retestDestination: vi.fn(),
  deleteDestination: vi.fn(),
  createExport: vi.fn(),
  exportAction: vi.fn(),
  reexport: vi.fn(),
  deleteExport: vi.fn(),
}));

const lake: Destination = {
  id: "dest-1",
  organization_id: "org-1",
  name: "lake",
  kind: "s3",
  endpoint_url: "https://s3.example.com",
  region: "eu-central-1",
  bucket: "acme-iot",
  prefix: "meteorcloud",
  path_style: false,
  access_key_id: "AKIA",
  last_tested_at: "2026-12-21T09:00:00Z",
  last_test_ok: true,
  last_test_error: null,
  created_at: "2026-12-21T09:00:00Z",
  updated_at: "2026-12-21T09:00:00Z",
};

const hourly: DataExport = {
  id: "exp-1",
  organization_id: "org-1",
  destination_id: "dest-1",
  name: "hourly-all",
  application_ids: [],
  streams: [],
  schedule: "hourly",
  format: "parquet",
  columns: [],
  include_data: true,
  state: "failing",
  start_at: "2026-12-20T00:00:00Z",
  exported_until: "2026-12-21T08:00:00Z",
  last_success_at: null,
  last_error: "Writing to the bucket failed: put: AccessDenied (HTTP 403)",
  last_error_at: "2026-12-21T09:20:00Z",
  rows_total: 1200,
  bytes_total: 2048,
  files_total: 4,
  generation: 0,
  created_at: "2026-12-20T00:00:00Z",
  updated_at: "2026-12-21T09:20:00Z",
};

function renderPage(available = true) {
  vi.mocked(api.getExportCapabilities).mockResolvedValue({ available });
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={["/organizations/org-1/data-export"]}>
        <Routes>
          <Route path="/organizations/:organizationId/data-export" element={<DataExportPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("DataExportPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    role = "owner";
    vi.mocked(api.listDestinations).mockResolvedValue([lake]);
    vi.mocked(api.listExports).mockResolvedValue([hourly]);
  });

  it("shows an export's progress and why it is failing", async () => {
    renderPage();
    expect(await screen.findByText("hourly-all")).toBeInTheDocument();
    expect(screen.getByText(/AccessDenied/)).toBeInTheDocument();
    expect(screen.getByText(/1,200\s+rows/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    await waitFor(() =>
      expect(api.exportAction).toHaveBeenCalledWith("test-token", "org-1", "exp-1", "pause"),
    );
  });

  it("tests a bucket before saving it", async () => {
    vi.mocked(api.testConnection).mockResolvedValue({
      ok: false,
      error: "put: NoSuchBucket (HTTP 404)",
    });
    renderPage();
    await screen.findByLabelText("Send to"); // both forms are rendered
    fireEvent.change(screen.getByLabelText("Storage"), { target: { value: "other" } });
    fireEvent.change(screen.getByLabelText("Endpoint URL"), {
      target: { value: " https://minio.example.com " },
    });
    fireEvent.change(screen.getByLabelText("Bucket"), { target: { value: "lake" } });
    fireEvent.change(screen.getByLabelText("Access key ID"), { target: { value: "key" } });
    fireEvent.change(screen.getByLabelText("Secret access key"), { target: { value: "secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText(/Connection failed: put: NoSuchBucket/)).toBeInTheDocument();
    expect(api.testConnection).toHaveBeenCalledWith("test-token", "org-1", {
      endpoint_url: "https://minio.example.com",
      region: "us-east-1",
      bucket: "lake",
      prefix: "meteorcloud",
      path_style: true,
      access_key_id: "key",
      secret_access_key: "secret",
    });
  });

  it("starts an hourly export when a bucket is saved", async () => {
    vi.mocked(api.listDestinations).mockResolvedValue([]);
    vi.mocked(api.listExports).mockResolvedValue([]);
    vi.mocked(api.createDestination).mockResolvedValue({ ...lake, name: "acme-iot" });
    vi.mocked(api.createExport).mockResolvedValue(hourly);
    renderPage();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Save bucket" })).toBeEnabled(),
    );
    fireEvent.change(screen.getByLabelText("Bucket"), { target: { value: "acme-iot" } });
    fireEvent.change(screen.getByLabelText("Region"), { target: { value: "eu-central-1" } });
    fireEvent.change(screen.getByLabelText("Access key ID"), { target: { value: "AKIA" } });
    fireEvent.change(screen.getByLabelText("Secret access key"), { target: { value: "secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Save bucket" }));
    await waitFor(() =>
      expect(api.createDestination).toHaveBeenCalledWith("test-token", "org-1", {
        name: "acme-iot",
        endpoint_url: "https://s3.eu-central-1.amazonaws.com",
        region: "eu-central-1",
        bucket: "acme-iot",
        prefix: "meteorcloud",
        path_style: false,
        access_key_id: "AKIA",
        secret_access_key: "secret",
      }),
    );
    expect(api.createExport).toHaveBeenCalledWith("test-token", "org-1", {
      name: "acme-iot-hourly",
      destination_id: "dest-1",
      application_ids: [],
      streams: [],
      schedule: "hourly",
      format: "parquet",
      columns: [],
      include_data: true,
      activate: true,
    });
  });

  it("creates an export for chosen applications and streams", async () => {
    vi.mocked(api.createExport).mockResolvedValue(hourly);
    renderPage();
    fireEvent.change(await screen.findByLabelText("Export name"), {
      target: { value: "temps" },
    });
    fireEvent.change(screen.getByLabelText("How often"), { target: { value: "daily" } });
    fireEvent.change(screen.getByLabelText("File format"), { target: { value: "csv" } });
    fireEvent.change(screen.getByLabelText("Streams (optional)"), {
      target: { value: "sensors.**, jobs.done" },
    });
    fireEvent.change(screen.getByLabelText("Typed columns (optional)"), {
      target: { value: "temp temp float64\nemail user.email hash" },
    });
    expect(
      screen.getByText(/Hashed columns need the whole payload turned off/),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create export" })).toBeDisabled();
    fireEvent.click(screen.getByLabelText(/Include the whole payload/));
    fireEvent.click(await screen.findByLabelText("Thermostat"));
    fireEvent.click(screen.getByRole("button", { name: "Create export" }));
    await waitFor(() =>
      expect(api.createExport).toHaveBeenCalledWith("test-token", "org-1", {
        name: "temps",
        destination_id: "dest-1",
        application_ids: ["app-1"],
        streams: ["sensors.**", "jobs.done"],
        schedule: "daily",
        format: "csv",
        columns: [
          { name: "temp", path: "temp", type: "float64", hash: false },
          { name: "email", path: "user.email", type: "string", hash: true },
        ],
        include_data: false,
        activate: true,
      }),
    );
  });

  it("re-exports from a chosen time", async () => {
    vi.mocked(api.reexport).mockResolvedValue(hourly);
    renderPage();
    fireEvent.change(await screen.findByLabelText("Export again from"), {
      target: { value: "2026-12-21T02:00" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Re-export" }));
    await waitFor(() => expect(api.reexport).toHaveBeenCalled());
    expect(vi.mocked(api.reexport).mock.calls[0][3]).toBe(
      new Date("2026-12-21T02:00").toISOString(),
    );
  });

  it("says when the installation has no export worker", async () => {
    vi.mocked(api.listExports).mockResolvedValue([{ ...hourly, state: "paused" }]);
    renderPage(false);
    expect(await screen.findByText(/does not run the export worker/)).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Switch on" })).toBeDisabled();
  });

  it("shows exports read-only to members who cannot manage them", async () => {
    role = "viewer";
    renderPage();
    expect(await screen.findByText("hourly-all")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    expect(screen.queryByText("Add a bucket")).not.toBeInTheDocument();
  });
  it("falls back to a remaining bucket when the chosen one is deleted", async () => {
    role = "owner";
    const other = { ...lake, id: "dest-2", name: "other" };
    vi.mocked(api.listDestinations).mockResolvedValue([lake, other]);
    vi.mocked(api.listExports).mockResolvedValue([]);
    vi.mocked(api.createExport).mockResolvedValue(hourly);
    vi.mocked(api.deleteDestination).mockResolvedValue(undefined);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderPage();
    await screen.findByLabelText("Send to");
    vi.mocked(api.listDestinations).mockResolvedValue([other]);
    fireEvent.click(screen.getAllByRole("button", { name: "Delete" })[0]);
    await waitFor(() => expect(screen.queryByText(lake.name)).not.toBeInTheDocument());
    fireEvent.change(screen.getByLabelText("Export name"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: "Create export" }));
    await waitFor(() =>
      expect(vi.mocked(api.createExport).mock.calls.at(-1)?.[2].destination_id).toBe("dest-2"),
    );
  });
});

describe("parseColumns", () => {
  it("reads name, path, type and hash", () => {
    expect(parseColumns("a x.y\n\n b n int64 hash ")).toEqual({
      columns: [
        { name: "a", path: "x.y", type: "string", hash: false },
        { name: "b", path: "n", type: "int64", hash: true },
      ],
      error: null,
    });
    expect(parseColumns("a").error).toMatch(/Line 1/);
    expect(parseColumns("a b decimal").error).toMatch(/type one of/);
  });
});
