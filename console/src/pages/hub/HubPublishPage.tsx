import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "react-router-dom";

import {
  downloadHubApp,
  draftHubApp,
  getHubAppFiles,
  publishHubAppFiles,
  type HubAppFile,
  type HubAppSource,
} from "@/api/hub";
import { useAuth } from "@/auth/AuthContext";
import { HubAppEditor } from "@/components/hub/HubAppEditor";
import { NewHubAppForm } from "@/components/hub/NewHubAppForm";
import {
  fileText,
  manifestValue,
  nextVersion,
  setManifestValue,
  withFile,
} from "@/components/hub/appFiles";
import { Button } from "@/components/ui/button";

/** For platform admins: a new app from a form, or a new version of an app from its files. */
export function HubPublishPage() {
  const { organizationId = "", slug } = useParams();
  const { token } = useAuth();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [edited, setEdited] = useState<HubAppFile[] | null>(null);
  const hub = `/organizations/${organizationId}/hub`;

  const source = useQuery({
    queryKey: ["hub-app-files", slug, token],
    queryFn: () => getHubAppFiles(token!, slug!),
    enabled: Boolean(token && slug),
    staleTime: Infinity, // never replaces what is being edited
    gcTime: 0,
  });
  // The editor opens with the next version already filled in.
  const next = ({ files, version, builtin }: HubAppSource) =>
    withFile(
      files,
      "app.toml",
      setManifestValue(fileText(files, "app.toml"), "version", nextVersion(version, builtin)),
    );
  const files = edited ?? (source.data ? next(source.data) : null);

  const draft = useMutation({
    mutationFn: (form: Parameters<typeof draftHubApp>[1]) => draftHubApp(token!, form),
    onSuccess: (result) => setEdited(result.files),
  });
  const publish = useMutation({
    mutationFn: () => publishHubAppFiles(token!, files!),
    onSuccess: (app) => {
      for (const key of ["hub-published", "hub-apps", "hub-app", "hub-installed"]) {
        void queryClient.invalidateQueries({ queryKey: [key] });
      }
      navigate(`${hub}/${app.slug}`);
    },
  });
  const download = useMutation({ mutationFn: () => downloadHubApp(token!, slug!) });
  const error = source.error ?? draft.error ?? publish.error ?? download.error;
  const title = files ? manifestValue(fileText(files, "app.toml"), "title") : "";

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <Link to={hub} className="text-sm text-muted-foreground underline">
        MeteorHub
      </Link>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight">
            {slug ? `New version of ${title || slug}` : "New app"}
          </h1>
          <p className="mt-2 max-w-2xl text-muted-foreground">
            {slug && source.data?.builtin
              ? "This app comes with MeteorCloud. Your version replaces it here, until MeteorCloud brings the same or a newer version. Devices keep what they run until someone presses Update."
              : slug
                ? "Devices keep what they run until someone presses Update."
                : "Fill in the form, look at the result, then publish it for every organization here."}
          </p>
        </div>
        {files && (
          <div className="flex gap-2">
            {slug && (
              <Button
                type="button"
                variant="secondary"
                disabled={download.isPending}
                onClick={() => download.mutate()}
              >
                Download current zip
              </Button>
            )}
            <Button type="button" disabled={publish.isPending} onClick={() => publish.mutate()}>
              {publish.isPending ? "Checking and publishing..." : "Publish"}
            </Button>
          </div>
        )}
      </div>
      {error && (
        <p
          role="alert"
          className="whitespace-pre-wrap rounded-md bg-ember px-2 py-1 text-sm text-midnight"
        >
          {error.message.replaceAll("; ", "\n")}
        </p>
      )}
      {files ? (
        <HubAppEditor files={files} onChange={setEdited} />
      ) : (
        !slug && <NewHubAppForm busy={draft.isPending} onSubmit={(form) => draft.mutate(form)} />
      )}
    </section>
  );
}
