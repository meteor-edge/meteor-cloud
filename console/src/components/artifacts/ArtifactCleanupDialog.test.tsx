import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { pruneArtifactVersions, type Artifact } from "@/api/fleet";
import { ArtifactCleanupDialog } from "@/components/artifacts/ArtifactCleanupDialog";

vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return { ...actual, pruneArtifactVersions: vi.fn() };
});

describe("ArtifactCleanupDialog", () => {
  it("shows what goes and what stays before deleting", async () => {
    vi.mocked(pruneArtifactVersions).mockImplementation(async (_t, _o, _id, keep, dryRun) => ({
      dry_run: dryRun ?? true,
      deleted: keep === 5 ? [{ id: "a1", version: "1.0", created_at: "" }] : [],
      kept: [{ id: "a2", version: "1.1", created_at: "", reason: "deployed" }],
    }));
    const onDone = vi.fn();
    const user = userEvent.setup();
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <ArtifactCleanupDialog
          token="t"
          organizationId="org-1"
          artifact={{ id: "a9", name: "web" } as Artifact}
          onClose={vi.fn()}
          onDone={onDone}
        />
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/Deletes 1 version/)).toHaveTextContent("1.0");
    expect(screen.getByText(/stays/)).toHaveTextContent("1.1 stays: deployed");
    expect(pruneArtifactVersions).toHaveBeenLastCalledWith("t", "org-1", "a9", 5, true);
    await user.click(screen.getByRole("button", { name: "Delete 1" }));
    // Only what the dialog showed: the server refuses if that changed.
    expect(pruneArtifactVersions).toHaveBeenLastCalledWith("t", "org-1", "a9", 5, false, ["a1"]);
    expect(onDone).toHaveBeenCalledWith(1);
  });

  it("takes focus and closes on Escape", async () => {
    vi.mocked(pruneArtifactVersions).mockResolvedValue({ dry_run: true, deleted: [], kept: [] });
    const onClose = vi.fn();
    const user = userEvent.setup();
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <ArtifactCleanupDialog
          token="t"
          organizationId="org-1"
          artifact={{ id: "a9", name: "web" } as Artifact}
          onClose={onClose}
          onDone={vi.fn()}
        />
      </QueryClientProvider>,
    );
    expect(screen.getByLabelText("Versions to keep")).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });
});
