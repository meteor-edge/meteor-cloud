import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import type { Organization } from "@/api/organizations";
import { OrganizationListPage } from "@/pages/organizations/OrganizationListPage";

const base = {
  description: null,
  created_by_user_id: "u",
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  member_count: 1,
};
const organizations: Organization[] = [
  { ...base, id: "a", name: "Mine", slug: "mine", current_user_role: "owner", access: "member" },
  {
    ...base,
    id: "b",
    name: "Customer",
    slug: "customer",
    current_user_role: "admin",
    access: "platform_admin",
  },
];

vi.mock("@/context/OrganizationContext", () => ({
  useOrganizationContext: () => ({ organizations, isLoading: false, selectOrganization: vi.fn() }),
}));

describe("OrganizationListPage", () => {
  it("marks organizations a platform admin is not a member of", () => {
    render(
      <MemoryRouter>
        <OrganizationListPage />
      </MemoryRouter>,
    );
    expect(screen.getByText(/role: owner/)).toBeInTheDocument();
    expect(screen.getByText(/platform admin \(not a member\)/)).toBeInTheDocument();
  });
});
