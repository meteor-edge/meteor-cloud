const TOKEN_KEY = "edge_platform_access_token";

// One copy for every tab. "Remember me" changes only how long the server lets the token live.
export function getStoredToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function storeToken(token: string): void {
  localStorage.setItem(TOKEN_KEY, token);
}

export function clearStoredToken(): void {
  localStorage.removeItem(TOKEN_KEY);
}
