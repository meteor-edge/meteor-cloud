import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { checkImages, type ImageCheck } from "@/api/fleet";
import { Button } from "@/components/ui/button";
import { shortImage } from "@/lib/shortImage";

/** An image of the app being made, with what is already mounted and opened. */
export type CheckedImage = {
  /** The container's name, in an app with several. */
  label?: string;
  image: string;
  /** Paths inside the container that have a volume, file or host path. */
  mounted: string[];
};

/** A volume name from the folder it keeps: /var/lib/postgresql/data is "data". */
export function volumeNameFor(path: string, taken: string[] = []): string {
  const last = path.split("/").filter(Boolean).pop() ?? "data";
  const base = last.replace(/[^A-Za-z0-9_.-]+/g, "-").replace(/^[^A-Za-z0-9]+/, "") || "data";
  let name = base;
  for (let number = 2; taken.includes(name); number += 1) name = `${base}-${number}`;
  return name;
}

function covered(path: string, mounted: string[]): boolean {
  return mounted.some((target) => {
    const clean = target.replace(/\/+$/, "");
    return path === clean || path.startsWith(`${clean}/`);
  });
}

/** The value once it has stayed the same for a moment: not a request per typed letter. */
function useSettled<T>(value: T, delay = 700): T {
  const text = JSON.stringify(value);
  const [settled, setSettled] = useState(text);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(text), delay);
    return () => clearTimeout(timer);
  }, [text, delay]);
  return JSON.parse(settled) as T;
}

/** What the registries say about these images, asked again when they change. */
export function useImageChecks(
  token: string | null,
  organizationId: string,
  images: string[],
  deviceTypeIds: string[],
) {
  const wanted = useSettled({
    images: [...new Set(images.map((image) => image.trim()).filter(Boolean))].slice(0, 30),
    deviceTypeIds,
  });
  return useQuery({
    queryKey: ["image-checks", organizationId, wanted, token],
    queryFn: () => checkImages(token!, organizationId, wanted.images, wanted.deviceTypeIds),
    enabled: Boolean(token && wanted.images.length),
    staleTime: 60_000,
    // The answers for the images before the edit stay in view meanwhile.
    placeholderData: (previous) => previous,
  });
}

/** One line per finding: a missing image, a CPU without a build, a data folder that gets lost. */
export function ImageChecks({
  checks,
  images,
  onKeepFolder,
}: {
  checks: ImageCheck[] | undefined;
  images: CheckedImage[];
  /** Adds a volume for a data folder of the image at this position. */
  onKeepFolder: (index: number, path: string) => void;
}) {
  if (!checks) return null;
  const rows = images.flatMap(({ label, image, mounted }, index) => {
    const check = checks.find((item) => item.image === image.trim());
    if (!check) return [];
    const who = label ? `${label}: ` : "";
    const key = `${index}-${image}`;
    const line = (id: string, className: string, start: string, rest: string) => (
      <li
        key={`${key}-${id}`}
        className={`truncate ${className}`}
        title={`${start}${image}${rest}`}
      >
        {start}
        {shortImage(image)}
        {rest}
      </li>
    );
    if (check.status !== "ok") {
      return [
        <li
          key={key}
          className={check.status === "missing" ? "truncate text-destructive" : "truncate"}
          title={`${who}${check.message ?? ""}`}
        >
          {who}
          {check.message ?? "The image could not be checked."}
        </li>,
      ];
    }
    const lost = check.volumes.filter((path) => !covered(path, mounted));
    return [
      check.missing_architectures.length > 0
        ? line(
            "cpu",
            "text-destructive",
            who,
            ` has no build for ${check.missing_architectures.join(", ")}, which your devices have. It runs on ${check.architectures.join(", ")} only.`,
          )
        : line(
            "ok",
            "text-muted-foreground",
            `✓ ${who}`,
            ` found${check.architectures.length ? `, runs on ${check.architectures.join(", ")}` : ""}`,
          ),
      ...lost.map((path) => (
        <li key={`${key}-${path}`} className="flex items-center gap-2">
          <span
            className="min-w-0 truncate"
            title={`${label ? `${label}: the` : "The"} image keeps data in ${path}. Without a volume it is lost with every update.`}
          >
            {label ? `${label}: the` : "The"} image keeps data in <code>{path}</code>. Without a
            volume it is lost with every update.
          </span>
          <Button
            type="button"
            size="sm"
            variant="secondary"
            aria-label={`Keep ${path}${label ? ` of ${label}` : ""}`}
            onClick={() => onKeepFolder(index, path)}
          >
            Keep it
          </Button>
        </li>
      )),
    ];
  });
  if (rows.length === 0) return null;
  return (
    <ul aria-label="Image checks" className="space-y-1.5 text-sm">
      {rows}
    </ul>
  );
}
