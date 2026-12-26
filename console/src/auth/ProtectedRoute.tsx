import { Navigate, useLocation } from "react-router-dom";

import { useAuth } from "@/auth/AuthContext";
import { Loading } from "@/components/ui/loading";

export function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const { isAuthenticated, isLoading, token } = useAuth();
  const location = useLocation();

  if (token && isLoading) {
    return <Loading label="Loading session…" className="min-h-[60vh]" />;
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  }

  return children;
}
