import type { ApplicationEndpoint } from "@/api/fleet";

/** The address would open with a browser warning: its certificate is not there yet. */
export function httpsPending(endpoint: Pick<ApplicationEndpoint, "certificate_status">) {
  return endpoint.certificate_status === "pending" || endpoint.certificate_status === "delayed";
}

export function httpsMessage(endpoint: Pick<ApplicationEndpoint, "certificate_status">) {
  return endpoint.certificate_status === "delayed"
    ? "HTTPS is taking longer than usual. Trying again automatically."
    : "Setting up HTTPS, usually 1–2 minutes";
}
