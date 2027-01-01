import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { ArtifactVersionsPage } from "@/pages/artifacts/ArtifactVersionsPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: null }) }));

it.each(["unknown", "__proto__", "toString"])("says that the kind %s does not exist", (kind) => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[`/o/org-1/${kind}/camera`]}>
        <Routes>
          <Route path="/o/:organizationId/:kind/:name" element={<ArtifactVersionsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(screen.getByText(`Unknown artifact kind “${kind}”.`)).toBeInTheDocument();
});
