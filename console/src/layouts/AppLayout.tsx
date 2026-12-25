import { lazy, Suspense, useState } from "react";
import { NavLink, Outlet, useMatch } from "react-router-dom";

import { PanelBoundary } from "@/components/assistant/PanelBoundary";
import { useAssistantStatus } from "@/components/assistant/useAssistantStatus";
import { Header } from "@/components/Header";
import { Sidebar } from "@/components/Sidebar";
import { useOrganizationContext } from "@/context/OrganizationContext";
import { resolveDocsBaseUrl } from "@/lib/docsUrl";
import { cn } from "@/lib/utils";

const AskAiPanel = lazy(() =>
  import("@/components/assistant/AskAiPanel").then((module) => ({ default: module.AskAiPanel })),
);

export function AppLayout() {
  const { organizations, selectedOrganization } = useOrganizationContext();
  // The organization on screen, which a link can open without selecting it.
  const shown = useMatch("/organizations/:organizationId/*")?.params.organizationId;
  const current = organizations.find((item) => item.id === shown) ?? selectedOrganization;
  const organizationId = current?.id;
  const status = useAssistantStatus(organizationId);
  const [askAiOpen, setAskAiOpen] = useState(false);
  const [askAiUsed, setAskAiUsed] = useState(false); // loaded on first use, then kept
  const canAskAi = Boolean(status && (status.available || status.can_manage));

  function toggleAskAi() {
    setAskAiUsed(true);
    setAskAiOpen((open) => !open);
  }

  return (
    <div className="flex min-h-screen">
      <Sidebar />
      <div
        className={cn(
          "flex min-h-screen min-w-0 flex-1 flex-col",
          // Beside the page where there is room, over it where there is not.
          canAskAi && askAiOpen && "xl:pr-[26rem]",
        )}
      >
        <Header onAskAi={canAskAi ? toggleAskAi : undefined} />
        {current?.access === "platform_admin" && (
          <div
            role="status"
            className="border-b border-amber-500/40 bg-amber-500/10 px-4 py-2 text-sm sm:px-6"
          >
            You are opening {current.name} as a platform admin. You are not a member, and
            everything you change is recorded in its audit log.
          </div>
        )}
        <main className="min-w-0 flex-1 px-4 py-6 sm:px-6 sm:py-8">
          <Outlet />
        </main>
        <footer className="border-t border-border px-4 py-4 text-sm text-muted-foreground sm:px-6">
          <div className="flex flex-col items-start justify-between gap-3 sm:flex-row sm:items-center sm:gap-4">
            <span>MeteorCloud · operator console</span>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
              <a
                href={resolveDocsBaseUrl()}
                target="_blank"
                rel="noreferrer"
                className="text-link hover:underline"
              >
                Documentation
              </a>
              <NavLink
                to="/system-health"
                className={({ isActive }) =>
                  cn("text-link hover:underline", isActive && "text-foreground")
                }
              >
                System health
              </NavLink>
            </div>
          </div>
        </footer>
      </div>
      {organizationId && status && canAskAi && askAiUsed && (
        <PanelBoundary>
          <Suspense>
            <AskAiPanel
              key={organizationId}
              organizationId={organizationId}
              available={status.available}
              connected={status.connected}
              open={askAiOpen}
              onClose={() => setAskAiOpen(false)}
            />
          </Suspense>
        </PanelBoundary>
      )}
    </div>
  );
}
