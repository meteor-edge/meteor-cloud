import { Box, FileCode2, FolderOpen } from "lucide-react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { useAuth } from "@/auth/AuthContext";
import { ContainerAppForm } from "@/components/artifacts/ContainerAppForm";
import { Button } from "@/components/ui/button";
import { exampleApp } from "@/lib/exampleApp";
import { saveFile } from "@/lib/saveFile";

const CARD =
  "flex flex-col gap-2 rounded-lg border border-border bg-card p-5 text-left shadow-glow hover:border-primary";

/** New app: starts from what the user has, instead of asking for a kind of artifact. */
export function NewAppPage() {
  const { organizationId = "" } = useParams();
  const { token } = useAuth();
  const [searchParams] = useSearchParams();
  const artifacts = `/organizations/${organizationId}/artifacts`;
  const container = searchParams.get("from") === "image";
  // Coming from Deploy app on a device: saving goes on to a Deploy there.
  const deviceId = searchParams.get("device_id");
  const start = (path: string, query: Record<string, string> = {}) => {
    const all = new URLSearchParams({ ...query, ...(deviceId ? { device_id: deviceId } : {}) });
    const text = all.toString();
    return `${artifacts}/${path}${text && `?${text}`}`;
  };

  return (
    <section className="mx-auto max-w-4xl space-y-6">
      <div>
        <p className="text-sm text-muted-foreground">
          <Link to={artifacts} className="text-link">
            Artifacts
          </Link>
          {container && (
            <>
              {" › "}
              <Link to={start("new")} className="text-link">
                New app
              </Link>
            </>
          )}
        </p>
        <h1 className="mt-1 text-3xl font-semibold tracking-tight">
          {container ? "App from one container" : "New app"}
        </h1>
        {!container && <p className="mt-2 text-muted-foreground">What do you have?</p>}
      </div>

      {container ? (
        token && (
          <ContainerAppForm token={token} organizationId={organizationId} deviceId={deviceId} />
        )
      ) : (
        <>
          <div className="grid gap-4 md:grid-cols-3">
            <Link className={CARD} to={start("new", { from: "image" })}>
              <Box className="h-6 w-6 text-primary" aria-hidden />
              <span className="font-medium">One container image</span>
              <span className="text-sm text-muted-foreground">
                Such as <code>nginx:1.29</code>. Type its name; ports and data folders are
                suggested.
              </span>
            </Link>
            <Link className={CARD} to={start("stacks/new", { start: "yaml" })}>
              <FileCode2 className="h-6 w-6 text-primary" aria-hidden />
              <span className="font-medium">A Compose file</span>
              <span className="text-sm text-muted-foreground">
                Several containers that run together. Paste the text of your compose.yaml.
              </span>
            </Link>
            <Link className={CARD} to={start("stacks/new")}>
              <FolderOpen className="h-6 w-6 text-primary" aria-hidden />
              <span className="font-medium">A folder with files</span>
              <span className="text-sm text-muted-foreground">
                A compose.yaml with its configs, pages or README. Drop the folder, no zip needed.
              </span>
            </Link>
          </div>
          <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
            <span>First time? See how an app is put together:</span>
            <Button variant="secondary" size="sm" onClick={() => saveFile(exampleApp())}>
              Download an example
            </Button>
          </div>
          <p className="text-sm text-muted-foreground">
            Not an app but a whole operating system? Upload an{" "}
            <Link to={`${artifacts}?kind=os_update`} className="text-link hover:underline">
              OS update
            </Link>{" "}
            or an{" "}
            <Link to={`${artifacts}?kind=os_image`} className="text-link hover:underline">
              OS image
            </Link>{" "}
            on its own tab.
          </p>
        </>
      )}
    </section>
  );
}
