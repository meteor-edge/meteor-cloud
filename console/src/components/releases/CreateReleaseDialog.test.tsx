import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { createRelease, listArtifacts, type Artifact, type Release } from "@/api/fleet";
import { CreateReleaseDialog } from "@/components/releases/CreateReleaseDialog";

vi.mock("@/api/fleet", () => ({ createRelease: vi.fn(), listArtifacts: vi.fn() }));

const mender = {
  id: "art-os",
  name: "meteor-os",
  version: "2.0",
  file_name: "meteor-os-2.mender",
} as Artifact;

beforeEach(() => {
  vi.mocked(createRelease).mockReset();
  vi.mocked(listArtifacts).mockReset();
  vi.mocked(listArtifacts).mockResolvedValue({
    items: [mender],
    total: 1,
    page: 1,
    page_size: 100,
  } as never);
  vi.mocked(createRelease).mockResolvedValue({ id: "rel" } as Release);
});

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <CreateReleaseDialog token="t" organizationId="org" onClose={vi.fn()} onCreated={vi.fn()} />
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

async function fillOs(user: ReturnType<typeof userEvent.setup>) {
  await user.selectOptions(screen.getByLabelText("Deployment type"), "os_image");
  await user.type(screen.getByLabelText("Name"), "meteor-os");
  await user.type(screen.getByLabelText("Version"), "2.0");
  await user.type(screen.getByLabelText("Artifact name"), "meteor-os-2.0");
}

describe("CreateReleaseDialog: OS updates", () => {
  it("creates a Mender OS release from a .mender artifact", async () => {
    const user = setup();
    await fillOs(user);
    await waitFor(() =>
      expect(listArtifacts).toHaveBeenCalledWith("t", "org", { type: "os_update", page_size: 100 }),
    );
    await user.selectOptions(await screen.findByLabelText("Artifact"), "art-os");
    await user.type(screen.getByLabelText("Boards (optional)"), "raspberrypi4_64");
    expect(screen.queryByText(/Roll back automatically/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Create release" }));
    await waitFor(() => expect(createRelease).toHaveBeenCalled());
    expect(vi.mocked(createRelease).mock.calls[0][2]).toEqual({
      name: "meteor-os",
      version: "2.0",
      kind: "os_image",
      artifact_id: "art-os",
      description: null,
      spec: {
        engine: "mender",
        artifact_name: "meteor-os-2.0",
        commit_timeout_seconds: 600,
        compatible_device_types: ["raspberrypi4_64"],
      },
    });
  });

  it("creates a Kairos OS release from a registry image, without an artifact", async () => {
    const user = setup();
    await fillOs(user);
    await user.selectOptions(screen.getByLabelText("OS engine"), "kairos");
    expect(screen.queryByLabelText("Artifact")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create release" })).toBeDisabled();
    await user.type(screen.getByLabelText("Registry image"), "meteor-os:2.0");
    await user.click(screen.getByRole("button", { name: "Create release" }));
    await waitFor(() => expect(createRelease).toHaveBeenCalled());
    expect(vi.mocked(createRelease).mock.calls[0][2]).toMatchObject({
      artifact_id: null,
      spec: {
        engine: "kairos",
        registry: "meteorcloud",
        image: "meteor-os:2.0",
        artifact_name: "meteor-os-2.0",
      },
    });
  });

  it("refuses a commit timeout outside 60 to 3600 seconds", async () => {
    const user = setup();
    await fillOs(user);
    await user.selectOptions(await screen.findByLabelText("Artifact"), "art-os");
    await user.clear(screen.getByLabelText("Commit timeout (seconds)"));
    await user.type(screen.getByLabelText("Commit timeout (seconds)"), "30");
    expect(screen.getByRole("button", { name: "Create release" })).toBeDisabled();
  });
});
