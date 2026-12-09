import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import type { Artifact } from "@/api/fleet";
import { ArtifactTable } from "@/components/artifacts/ArtifactTable";

function artifact(overrides: Partial<Artifact>): Artifact {
  return {
    id: "art-1",
    organization_id: "org-1",
    device_type_id: null,
    name: "camera-unit",
    version: "1.0",
    kind: "systemd",
    description: null,
    file_name: "camera-agent.service",
    content_type: "text/plain",
    size_bytes: 100,
    checksum_sha256: "a".repeat(64),
    metadata: {},
    created_by_user_id: null,
    created_at: "2026-10-16T12:00:00Z",
    updated_at: "2026-10-16T12:00:00Z",
    deployment_count: 0,
    ...overrides,
  };
}

function renderTable(artifacts: Artifact[]) {
  return render(
    <MemoryRouter>
      <ArtifactTable
        artifacts={artifacts}
        canManage
        onDownload={vi.fn()}
        onDelete={vi.fn()}
        organizationId="org-1"
      />
    </MemoryRouter>,
  );
}

describe("ArtifactTable deploy links", () => {
  it("links to a version's Deploys and keeps a deployed version", () => {
    renderTable([artifact({ deployment_count: 2 })]);
    expect(screen.getByRole("link", { name: "2 deploys" })).toHaveAttribute(
      "href",
      "/organizations/org-1/deployments?artifact_id=art-1",
    );
    expect(screen.getByRole("button", { name: /^Delete/ })).toBeDisabled();
  });

  it("offers Deploy for workload kinds only", () => {
    renderTable([artifact({}), artifact({ id: "art-2", kind: "os_image", name: "rpi-os" })]);
    const links = screen.getAllByRole("link", { name: /^Deploy / });
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute(
      "href",
      "/organizations/org-1/deployments?deploy=1&artifact_id=art-1",
    );
    expect(screen.getAllByRole("button", { name: /^Delete/ })[0]).toBeEnabled();
  });

  it("offers Deploy OS update for OS updates, none for OS images", () => {
    renderTable([
      artifact({ id: "art-3", kind: "os_update", name: "meteor-os", file_name: "os.mender" }),
      artifact({ id: "art-4", kind: "os_image", name: "rpi-os" }),
    ]);
    const deploy = screen.getByRole("link", { name: "Deploy OS update meteor-os 1.0" });
    // The same narrow icon button as other kinds: the name is its tooltip.
    expect(deploy).toHaveAttribute("title", "Deploy OS update");
    expect(deploy).toHaveAttribute(
      "href",
      "/organizations/org-1/deployments?deploy=1&artifact_id=art-3",
    );
    expect(screen.queryByRole("link", { name: /rpi-os/ })).not.toBeInTheDocument();
  });
});

describe("ArtifactTable Meteor Imager column", () => {
  it("shows a switch for OS images only and reports toggles", () => {
    const onTogglePublished = vi.fn();
    const image = artifact({ id: "art-2", kind: "os_image", name: "rpi-os", published: true });
    render(
      <MemoryRouter>
        <ArtifactTable
          artifacts={[artifact({}), image]}
          canManage
          onDownload={vi.fn()}
          onDelete={vi.fn()}
          onTogglePublished={onTogglePublished}
          canPublish
        />
      </MemoryRouter>,
    );
    const toggle = screen.getByRole("checkbox", { name: "Show rpi-os 1.0 in Meteor Imager" });
    expect(toggle).toBeChecked();
    expect(screen.getAllByRole("checkbox")).toHaveLength(1);
    fireEvent.click(toggle);
    expect(onTogglePublished).toHaveBeenCalledWith(image);
  });

  it("is read-only for members who manage artifacts but cannot publish", () => {
    render(
      <MemoryRouter>
        <ArtifactTable
          artifacts={[artifact({ kind: "os_image", name: "rpi-os" })]}
          canManage
          onDownload={vi.fn()}
          onDelete={vi.fn()}
          onTogglePublished={vi.fn()}
        />
      </MemoryRouter>,
    );
    expect(
      screen.getByRole("checkbox", { name: "Show rpi-os 1.0 in Meteor Imager" }),
    ).toBeDisabled();
  });

  it("hides the column when no handler is given", () => {
    renderTable([artifact({ kind: "os_image" })]);
    expect(screen.queryByText("Meteor Imager")).not.toBeInTheDocument();
  });
});

describe("ArtifactTable registry images", () => {
  it("marks a moved tag and offers no download for an image", () => {
    renderTable([
      artifact({
        kind: "docker",
        name: "web",
        version: "1.4",
        source: "registry_image",
        file_name: null,
        checksum_sha256: null,
        image_ref: "registry.example.com/acme/web:1.4",
        image_digest: "sha256:" + "a".repeat(64),
        tag_moved_at: "2026-12-01T10:00:00Z",
      }),
    ]);
    expect(screen.getByText("tag moved")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Download/ })).not.toBeInTheDocument();
  });

  it("keeps the download for files", () => {
    renderTable([artifact({})]);
    expect(screen.queryByText("tag moved")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Download/ })).toBeInTheDocument();
  });
});
