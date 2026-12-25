import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { listArtifactApplications, updateApplication } from "@/api/fleet/applications";
import { ApiError } from "@/api/http";
import { ArtifactAccess } from "@/components/artifacts/ArtifactAccess";

vi.mock("@/api/fleet/applications", () => ({
  listArtifactApplications: vi.fn(),
  updateApplication: vi.fn(),
}));

const APP = {
  id: "app-1",
  slug: "meter",
  name: "Meter",
  enabled: true,
  permissions: {},
  other_artifacts: [],
};

function renderAccess(canManage = true) {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <ArtifactAccess token="t" organizationId="org-1" artifactId="a-1" canManage={canManage} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(listArtifactApplications).mockReset();
  vi.mocked(updateApplication).mockReset();
});

describe("ArtifactAccess", () => {
  it("turns the app off, then offers to turn it on", async () => {
    vi.mocked(listArtifactApplications)
      .mockResolvedValueOnce([APP] as never)
      .mockResolvedValue([{ ...APP, enabled: false }] as never);
    vi.mocked(updateApplication).mockResolvedValue({ ...APP, enabled: false } as never);
    renderAccess();
    await userEvent.click(await screen.findByRole("button", { name: "Turn off" }));
    expect(updateApplication).toHaveBeenCalledWith("t", "org-1", "app-1", { enabled: false });
    expect(await screen.findByRole("button", { name: "Turn on" })).toBeInTheDocument();
    expect(screen.getByText(/cannot be deployed until you turn it on/)).toBeInTheDocument();
  });

  it("shows nothing for an app that was never deployed", async () => {
    vi.mocked(listArtifactApplications).mockResolvedValue([]);
    const { container } = renderAccess();
    await waitFor(() => expect(listArtifactApplications).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it("shows the state without a button to people who may not change it", async () => {
    vi.mocked(listArtifactApplications).mockResolvedValue([APP] as never);
    renderAccess(false);
    expect(await screen.findByText("Connection to MeteorCloud: on")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("says why a change was refused", async () => {
    vi.mocked(listArtifactApplications).mockResolvedValue([APP] as never);
    vi.mocked(updateApplication).mockRejectedValue(new ApiError(403, "forbidden", "Not allowed."));
    renderAccess();
    await userEvent.click(await screen.findByRole("button", { name: "Turn off" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not allowed.");
  });

  it("names the other apps a switch affects, and each identity when there are several", async () => {
    vi.mocked(listArtifactApplications).mockResolvedValue([
      { ...APP, other_artifacts: ["team-b/meter"] },
      { ...APP, id: "app-2", slug: "shared", enabled: false },
    ] as never);
    vi.mocked(updateApplication).mockResolvedValue(APP as never);
    renderAccess();
    expect(await screen.findByText(/also affects: team-b\/meter/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Turn on shared" }));
    expect(updateApplication).toHaveBeenCalledWith("t", "org-1", "app-2", { enabled: true });
  });
});
