import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { expect, it, vi } from "vitest";

import { getOrganization } from "@/api/organizations";
import { OrganizationMembersPage } from "@/pages/organizations/OrganizationMembersPage";
import { OrganizationSettingsPage } from "@/pages/organizations/OrganizationSettingsPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "t", user: { id: "u1" } }) }));
vi.mock("@/context/OrganizationContext", () => ({
  useOrganizationContext: () => ({ selectedOrganization: null, selectOrganization: vi.fn() }),
}));
vi.mock("@/api/organizations", async (load) => ({
  ...(await load<object>()),
  getOrganization: vi.fn(),
  listMembers: vi
    .fn()
    .mockResolvedValue([
      {
        id: "m1",
        full_name: "Vera",
        email: "v@example.com",
        role: "viewer",
        status: "active",
        teams: [],
        created_at: "2026-12-01T00:00:00Z",
      },
    ]),
}));
vi.mock("@/api/fleet/deviceGroups", () => ({ listDeviceGroups: vi.fn().mockResolvedValue([]) }));

function open(page: React.ReactNode, access: "member" | "platform_admin") {
  vi.mocked(getOrganization).mockResolvedValue({
    id: "o1",
    name: "Customer",
    slug: "customer",
    current_user_role: "admin",
    access,
  } as never);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={["/organizations/o1"]}>
        <Routes>
          <Route path="/organizations/:organizationId" element={page} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("offers changes of members to admins, not to platform admins who are no member", async () => {
  open(<OrganizationMembersPage />, "platform_admin");
  expect(await screen.findByText("Vera")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /add member|remove|change role/i })).toBeNull();
});

it("offers them to an admin of the organization", async () => {
  open(<OrganizationMembersPage />, "member");
  expect(await screen.findByRole("button", { name: /add member/i })).toBeInTheDocument();
});

it("offers leaving only to members", async () => {
  open(<OrganizationSettingsPage />, "platform_admin");
  expect(await screen.findByDisplayValue("Customer")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /leave/i })).toBeNull();
});
