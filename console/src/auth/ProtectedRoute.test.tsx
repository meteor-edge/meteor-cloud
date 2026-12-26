import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import { fetchCurrentUser, loginUser } from "@/api/auth";
import { Header } from "@/components/Header";
import { LoginPage } from "@/pages/auth/LoginPage";

import { AuthProvider } from "./AuthContext";
import { ProtectedRoute } from "./ProtectedRoute";

vi.mock("@/api/auth", () => ({
  fetchCurrentUser: vi.fn(),
  loginUser: vi.fn(),
  registerUser: vi.fn(),
}));

vi.mock("@/context/OrganizationContext", () => ({
  useOrganizationContext: () => ({ selectedOrganization: null }),
}));
vi.mock("@/components/MobileNavigation", () => ({ MobileNavigation: () => null }));

function Page() {
  const { pathname, search } = useLocation();
  return <p>{pathname + search}</p>;
}

function signIn() {
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "a@example.com" } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret-123" } });
  const form = screen.getByLabelText("Password").closest("form")!;
  fireEvent.click(within(form).getByRole("button", { name: /sign in/i }));
}

afterEach(() => localStorage.clear());

it("opens the whole shared address after signing in, but not after logging out", async () => {
  vi.mocked(loginUser).mockResolvedValue({ access_token: "t" } as never);
  vi.mocked(fetchCurrentUser).mockResolvedValue({ id: "u1" } as never);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AuthProvider>
        <MemoryRouter initialEntries={["/dashboards/1?device=&range=7d"]}>
          <Header />
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route
              path="*"
              element={
                <ProtectedRoute>
                  <Page />
                </ProtectedRoute>
              }
            />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  signIn();
  expect(await screen.findByText("/dashboards/1?device=&range=7d")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /log ?out/i }));
  signIn();
  expect(await screen.findByText("/organizations")).toBeInTheDocument();
});
