import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { redeployApp, type DeployedApp } from "@/api/fleet";
import { AppActions } from "@/components/apps/AppActions";

vi.mock("@/api/fleet", () => ({ listDeployedApps: vi.fn(), redeployApp: vi.fn() }));
vi.mock("@/components/apps/RunAppSheet", () => ({ RunAppSheet: () => <p>sheet</p> }));

const app = {
  workload_key: "web",
  spec: { image: "r/acme/web:1.0" },
  repository: "web",
  tag: "1.0",
  tag_moved: true,
  newer_tag: "2.0",
} as unknown as DeployedApp;

function renderActions(offerImageUpdates?: boolean) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AppActions
        token="t"
        organizationId="o"
        deviceId="d"
        app={app}
        offerImageUpdates={offerImageUpdates}
      />
    </QueryClientProvider>,
  );
}

it("updates to a moved or a newer tag and opens the editor", async () => {
  vi.mocked(redeployApp).mockResolvedValue({} as never);
  renderActions();
  fireEvent.click(screen.getByRole("button", { name: "Update 1.0" }));
  await waitFor(() => expect(redeployApp).toHaveBeenLastCalledWith("t", "o", "d", "web", {}));
  await waitFor(() => expect(screen.getByRole("button", { name: "Update to 2.0" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Update to 2.0" }));
  await waitFor(() =>
    expect(redeployApp).toHaveBeenLastCalledWith("t", "o", "d", "web", { image: "web:2.0" }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Edit web" }));
  expect(screen.getByText("sheet")).toBeInTheDocument();
});

it("leaves image updates to the row's own Update button", () => {
  renderActions(false);
  expect(screen.queryByRole("button", { name: /^Update/ })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Edit web" })).toBeInTheDocument();
});
