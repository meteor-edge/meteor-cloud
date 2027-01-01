import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import { fetchCurrentUser, loginUser } from "@/api/auth";
import { AuthProvider } from "@/auth/AuthContext";

import { LoginPage } from "./LoginPage";

vi.mock("@/api/auth", () => ({
  fetchCurrentUser: vi.fn(),
  loginUser: vi.fn(),
  registerUser: vi.fn(),
}));

const KEY = "edge_platform_access_token";

afterEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
});

function signIn(remember: boolean) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AuthProvider>
        <MemoryRouter>
          <LoginPage />
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "a@example.com" } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret-123" } });
  if (remember) fireEvent.click(screen.getByLabelText("Remember me"));
  fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
}

it("asks the server for a long sign-in when Remember me is ticked", async () => {
  vi.mocked(loginUser).mockResolvedValue({ access_token: "long" } as never);
  vi.mocked(fetchCurrentUser).mockResolvedValue({ id: "u1" } as never);
  signIn(true);
  await waitFor(() => expect(localStorage.getItem(KEY)).toBe("long"));
  expect(loginUser).toHaveBeenCalledWith({ email: "a@example.com", password: "secret-123", remember_me: true });
});

it("asks for a normal sign-in by default, shared by every tab", async () => {
  vi.mocked(loginUser).mockResolvedValue({ access_token: "short" } as never);
  vi.mocked(fetchCurrentUser).mockResolvedValue({ id: "u1" } as never);
  signIn(false);
  await waitFor(() => expect(localStorage.getItem(KEY)).toBe("short"));
  expect(loginUser).toHaveBeenCalledWith({ email: "a@example.com", password: "secret-123", remember_me: false });
});
