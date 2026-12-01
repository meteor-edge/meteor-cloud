import type { ReactNode } from "react";
import { Link, useLocation, useParams } from "react-router-dom";

import { cn } from "@/lib/utils";

export type SoftwareTab = "artifacts" | "deployments" | "images" | "os-images";

/** Which Software tab a location belongs to (OS images are artifacts of kind os_image). */
export function softwareTabOf(pathname: string, search: string, orgId: string): SoftwareTab | null {
  const base = `/organizations/${orgId}/`;
  if (!pathname.startsWith(base)) return null;
  const rest = pathname.slice(base.length);
  if (rest.startsWith("deployments")) return "deployments";
  if (rest.startsWith("images")) return "images";
  if (rest.startsWith("artifacts")) {
    const kind = new URLSearchParams(search).get("kind");
    return kind === "os_image" || rest.startsWith("artifacts/os_image/")
      ? "os-images"
      : "artifacts";
  }
  return null;
}

/** The Software area: artifacts, deployments, registry images and OS images, as tabs. */
export function SoftwareLayout({ children }: { children: ReactNode }) {
  const { organizationId = "" } = useParams();
  const { pathname, search } = useLocation();
  const active = softwareTabOf(pathname, search, organizationId);
  const base = `/organizations/${organizationId}`;
  const tabs: { id: SoftwareTab; label: string; to: string }[] = [
    { id: "artifacts", label: "Artifacts", to: `${base}/artifacts` },
    { id: "deployments", label: "Deployments", to: `${base}/deployments` },
    { id: "images", label: "Images", to: `${base}/images` },
    { id: "os-images", label: "OS Images", to: `${base}/artifacts?kind=os_image` },
  ];
  return (
    <>
      <nav aria-label="Software" className="mx-auto mb-6 max-w-6xl">
        <div className="tab-list flex overflow-x-auto">
          {tabs.map((tab) => (
            <Link
              key={tab.id}
              to={tab.to}
              aria-current={tab.id === active ? "page" : undefined}
              className={cn(
                "tab-trigger whitespace-nowrap",
                tab.id === active && "tab-trigger-active",
              )}
            >
              {tab.label}
            </Link>
          ))}
        </div>
      </nav>
      {children}
    </>
  );
}
