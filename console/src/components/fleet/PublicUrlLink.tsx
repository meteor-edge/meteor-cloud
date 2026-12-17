import type { ReactNode } from "react";

import type { ApplicationEndpoint } from "@/api/fleet";
import { httpsMessage, httpsPending } from "@/components/fleet/httpsStatus";

/** Public address of an app: a link once it opens without a browser warning, until then plain text that says why. */
export function PublicUrlLink({
  endpoint,
  className,
  children,
}: {
  endpoint: Pick<ApplicationEndpoint, "hostname" | "public_url" | "certificate_status">;
  className?: string;
  children?: ReactNode;
}) {
  if (httpsPending(endpoint)) {
    return (
      <span className="block break-all">
        {endpoint.hostname}
        <span className="block text-xs text-muted-foreground">{httpsMessage(endpoint)}</span>
      </span>
    );
  }
  return (
    <a
      className={className}
      href={endpoint.public_url}
      target="_blank"
      rel="noreferrer"
      title={endpoint.public_url}
    >
      {children ?? endpoint.hostname}
    </a>
  );
}
