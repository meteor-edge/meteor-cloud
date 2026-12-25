import { useAuth } from "@/auth/AuthContext";

/** Whether the signed-in user runs this installation. Only hides links and pages: the API decides. */
export function usePlatformAdmin(): boolean {
  return isPlatformAdmin(useAuth().token);
}

/** Read from the token, so it still works while the database is down. */
export function isPlatformAdmin(token: string | null | undefined): boolean {
  try {
    const payload = (token ?? "").split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(atob(payload)).platform_admin === true;
  } catch {
    return false;
  }
}
