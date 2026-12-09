import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { createArtifactVersion, listArtifacts, type Artifact } from "@/api/fleet";
import { KairosOsUpdateDialog } from "@/components/artifacts/KairosOsUpdateDialog";

vi.mock("@/api/fleet", () => ({ createArtifactVersion: vi.fn(), listArtifacts: vi.fn() }));

const image = {
  id: "img-1",
  name: "meteor-os",
  version: "2.0",
  kind: "docker",
  source: "registry_image",
  image_digest: `sha256:${"a".repeat(64)}`,
} as Artifact;

beforeEach(() => {
  vi.mocked(createArtifactVersion).mockReset();
  vi.mocked(listArtifacts).mockResolvedValue({ items: [image], total: 1, page: 1, page_size: 100 });
});

function setup() {
  const onCreated = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <KairosOsUpdateDialog
        token="token"
        organizationId="org-1"
        onClose={vi.fn()}
        onCreated={onCreated}
      />
    </QueryClientProvider>,
  );
  return { onCreated, user: userEvent.setup() };
}

describe("KairosOsUpdateDialog", () => {
  it("makes an os_update version of a pushed image", async () => {
    vi.mocked(createArtifactVersion).mockResolvedValue({ id: "os-1" } as Artifact);
    const { onCreated, user } = setup();
    expect(listArtifacts).toHaveBeenCalledWith("token", "org-1", {
      kind: "docker",
      source: "registry_image",
      page_size: 100,
    });
    await user.selectOptions(
      await screen.findByLabelText("Pushed image"),
      await screen.findByRole("option", { name: "meteor-os:2.0" }),
    );
    expect(screen.getByLabelText("Version")).toHaveValue("2.0");
    expect(screen.getByLabelText("OS name (artifact_name)")).toHaveValue("meteor-os-2.0");
    await user.click(screen.getByRole("button", { name: "Make OS update" }));
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect(createArtifactVersion).toHaveBeenCalledWith("token", "org-1", "img-1", {
      version: "2.0",
      kind: "os_update",
      spec: { engine: "kairos", artifact_name: "meteor-os-2.0" },
    });
  });

  it("refuses an OS name the device could not report", async () => {
    const { user } = setup();
    await user.selectOptions(
      await screen.findByLabelText("Pushed image"),
      await screen.findByRole("option", { name: "meteor-os:2.0" }),
    );
    await user.clear(screen.getByLabelText("OS name (artifact_name)"));
    await user.type(screen.getByLabelText("OS name (artifact_name)"), "-bad name");
    await user.click(screen.getByRole("button", { name: "Make OS update" }));
    expect(await screen.findByText(/starts with a letter or digit/)).toBeInTheDocument();
    expect(createArtifactVersion).not.toHaveBeenCalled();
  });
});
