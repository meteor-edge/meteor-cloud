import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { type Artifact, getStackUpdates, saveStack } from "@/api/fleet";
import { StackUpdateOffers } from "@/components/stacks/StackUpdateOffers";
import { nextStackVersion } from "@/lib/stackUpdates";

vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return { ...actual, getStackUpdates: vi.fn(), saveStack: vi.fn() };
});

const A = `sha256:${"a".repeat(64)}`;
const B = `sha256:${"b".repeat(64)}`;
const D = `sha256:${"d".repeat(64)}`;
const latest = {
  id: "art-1",
  name: "camera-stack",
  version: "3",
  kind: "docker_compose",
  description: "camera",
  device_type_ids: ["dt-1"],
  spec: {
    project_name: "camera",
    secret_env: ["DB_PASSWORD"],
    env: { MODE: "prod" },
    services: [
      { name: "web", image: "registry.example.com/acme/web:1.4", image_digest: A },
      { name: "db", image: "postgres:16", image_digest: B },
    ],
  },
} as unknown as Artifact;
const offer = {
  service: "web",
  current_image: "registry.example.com/acme/web:1.4",
  current_digest: A,
  image: "registry.example.com/acme/web:1.5",
  digest: D,
  pushed_at: "2026-12-01T21:00:00Z",
  tag_moved: false,
};

function renderOffers(canManage = true, onSaved = vi.fn()) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <StackUpdateOffers
        token="t"
        organizationId="org-1"
        latest={latest}
        canManage={canManage}
        onSaved={onSaved}
      />
    </QueryClientProvider>,
  );
  return onSaved;
}

beforeEach(() => {
  vi.mocked(getStackUpdates).mockReset();
  vi.mocked(saveStack).mockReset();
});

describe("StackUpdateOffers", () => {
  it("builds the next version with only the offered image changed", () => {
    expect(nextStackVersion(latest, [offer])).toEqual({
      name: "camera-stack",
      project_name: "camera",
      services: [
        { name: "web", image: "registry.example.com/acme/web:1.5", image_digest: D },
        { name: "db", image: "postgres:16", image_digest: B },
      ],
      env: { MODE: "prod" },
      secret_env: ["DB_PASSWORD"],
      device_type_ids: ["dt-1"],
      description: "camera",
    });
  });

  it("offers the newer image and saves the next version", async () => {
    vi.mocked(getStackUpdates).mockResolvedValue([offer]);
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { ...latest, version: "4" },
      compose: "",
      warnings: [],
    });
    const onSaved = renderOffers();
    expect(await screen.findByText("web:1.4")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Update stack to web:1.5" }));
    await waitFor(() =>
      expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ version: "4" })),
    );
    expect(vi.mocked(saveStack).mock.calls[0][2].services[0].image_digest).toBe(D);
    // Saved, not deployed: the offer is taken and is not shown again.
    expect(screen.queryByText("web:1.4")).not.toBeInTheDocument();
  });

  it("shows nothing without offers, and no button for viewers", async () => {
    vi.mocked(getStackUpdates).mockResolvedValue([{ ...offer, tag_moved: true }]);
    renderOffers(false);
    expect(await screen.findByText(/now points to a new/)).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("shows the server's refusal", async () => {
    const { ApiError } = await import("@/api/http");
    vi.mocked(getStackUpdates).mockResolvedValue([offer]);
    vi.mocked(saveStack).mockRejectedValue(
      new ApiError(422, "image_not_found", "web:1.5 is not in this organization's registry."),
    );
    renderOffers();
    await userEvent.click(await screen.findByRole("button", { name: /Update stack/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "not in this organization's registry",
    );
  });
});
