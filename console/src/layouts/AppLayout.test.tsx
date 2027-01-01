import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { expect, it, vi } from "vitest";

import { AppLayout } from "@/layouts/AppLayout";

const customer = { id: "o1", name: "Customer", access: "platform_admin" };
vi.mock("@/context/OrganizationContext", () => ({
  useOrganizationContext: () => ({ organizations: [customer], selectedOrganization: customer }),
}));
vi.mock("@/components/assistant/useAssistantStatus", () => ({ useAssistantStatus: () => null }));
vi.mock("@/components/Header", () => ({ Header: () => null }));
vi.mock("@/components/Sidebar", () => ({ Sidebar: () => null }));

const open = (path: string) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route element={<AppLayout />}>
          <Route path="*" element={<p>Page</p>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );

it("says that a platform admin is in an organization they are no member of", () => {
  open("/organizations/o1/devices");
  expect(screen.getByRole("status")).toHaveTextContent("You are opening Customer as a platform");
});

it("does not say so on pages of no organization", () => {
  open("/organizations/new");
  expect(screen.getByText("Page")).toBeInTheDocument();
  expect(screen.queryByRole("status")).toBeNull();
});
