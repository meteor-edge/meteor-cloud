import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { getAppPage, getStackFiles, type Artifact } from "@/api/fleet";
import { AppPageEditor } from "@/components/artifacts/AppPageEditor";
import { Markdown } from "@/components/assistant/Markdown";
import { HubIcon } from "@/components/hub/HubIcon";
import { Button } from "@/components/ui/button";
import { Loading } from "@/components/ui/loading";
import { iconAddress, isEmptyPage, webText } from "@/components/workloads/appSettings";

/** What an app is: icon, summary, README, the settings a Deploy asks for, and its files. */
export function AppPageCard({
  token,
  organizationId,
  artifact,
  canManage,
}: {
  token: string;
  organizationId: string;
  artifact: Artifact;
  canManage: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const queryClient = useQueryClient();
  const pageKey = ["app-page", organizationId, artifact.id, token];
  const pageQuery = useQuery({
    queryKey: pageKey,
    queryFn: () => getAppPage(token, organizationId, artifact.id),
  });
  const hasFiles = Array.isArray(artifact.spec?.files) && artifact.spec.files.length > 0;
  const filesQuery = useQuery({
    queryKey: ["stack-files", organizationId, artifact.id, token],
    queryFn: () => getStackFiles(token, organizationId, artifact.id),
    enabled: hasFiles && artifact.kind === "docker_compose",
  });
  const page = pageQuery.data;
  const files = filesQuery.data ?? [];

  // Not when only a reload failed: what is shown or typed stays.
  if (pageQuery.isError && !page) {
    return (
      <p role="alert" className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">
        Could not load the README and settings of this version.{" "}
        <button type="button" className="underline" onClick={() => void pageQuery.refetch()}>
          Try again
        </button>
      </p>
    );
  }
  if (!page) return <Loading size="sm" label="Loading the README and settings…" />;
  if (editing) {
    return (
      <AppPageEditor
        token={token}
        organizationId={organizationId}
        artifact={artifact}
        page={page}
        onClose={() => setEditing(false)}
        onSaved={(saved) => {
          queryClient.setQueryData(pageKey, saved);
          // What MeteorHub still misses may be there now.
          void queryClient.invalidateQueries({ queryKey: ["hub-listing"] });
          setEditing(false);
        }}
      />
    );
  }

  const empty = isEmptyPage(page);
  if (empty && files.length === 0 && !filesQuery.isError && !canManage) return null;
  return (
    <section
      aria-label="About this app"
      className="space-y-4 rounded-lg border border-border bg-card p-5 shadow-glow"
    >
      <div className="flex items-start gap-4">
        {page.icon && <HubIcon src={iconAddress(page.icon)} className="h-14 w-14" />}
        <div className="min-w-0 flex-1">
          <h2 className="font-medium">About</h2>
          <p className="text-sm text-muted-foreground">
            {page.summary ||
              (empty
                ? "No README yet. Tell people what this app does, and label the settings a Deploy asks for."
                : "")}
          </p>
        </div>
        {canManage && (
          <Button variant="secondary" size="sm" onClick={() => setEditing(true)}>
            {empty ? "Add README and settings" : "Edit"}
          </Button>
        )}
      </div>
      {page.readme && <Markdown text={page.readme} />}
      {page.web && (
        <p className="text-sm">
          <span className="text-muted-foreground">Web page:</span> {webText(page.web)}
        </p>
      )}
      {page.settings.length > 0 && (
        <details>
          <summary className="cursor-pointer text-sm font-medium">
            Settings ({page.settings.length})
          </summary>
          <ul className="mt-2 space-y-1 text-sm">
            {page.settings.map((setting) => (
              <li key={setting.name} title={setting.help || undefined}>
                {setting.label}
                <span className="text-muted-foreground">
                  {" "}
                  <code>{setting.name}</code>
                  {setting.required ? ", required" : ""}
                  {setting.default !== null ? `, default ${setting.default}` : ""}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
      {filesQuery.isError && !filesQuery.data && (
        <p role="alert" className="text-sm text-destructive">
          Could not load the files of this version.{" "}
          <button type="button" className="underline" onClick={() => void filesQuery.refetch()}>
            Try again
          </button>
        </p>
      )}
      {files.length > 0 && (
        <details>
          <summary className="cursor-pointer text-sm font-medium">Files ({files.length})</summary>
          <ul className="mt-2 space-y-1 text-sm">
            {files.map((file) => (
              <li key={file.path}>
                {file.text === null ? (
                  <code className="block truncate" title={file.path}>
                    {file.path}
                  </code>
                ) : (
                  <details>
                    <summary className="cursor-pointer truncate" title={file.path}>
                      <code>{file.path}</code>
                    </summary>
                    <pre className="mt-1 max-h-72 overflow-auto rounded-md border border-border bg-field p-3 text-xs">
                      {file.text}
                    </pre>
                  </details>
                )}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
