import { describe, expect, it } from "vitest";

import type { AppPage, Artifact } from "@/api/fleet";
import { containerToStack, shellWords } from "@/lib/containerToStack";
import { exampleApp } from "@/lib/exampleApp";
import { droppedFiles, folderArchive, folderProblem, pickedFiles } from "@/lib/folderUpload";
import { composeToStack, stackToCompose } from "@/lib/stackCompose";
import { makeZip } from "@/lib/zip";

/** The files of a stored zip, found the way readers do: from the directory at its end. */
async function unzipped(archive: File): Promise<Record<string, string>> {
  const data = await bytes(archive);
  const view = new DataView(data);
  const text = (at: number, length: number) =>
    new TextDecoder().decode(data.slice(at, at + length));
  const end = data.byteLength - 22;
  expect(view.getUint32(end, true)).toBe(0x06054b50);
  const found: Record<string, string> = {};
  let at = view.getUint32(end + 16, true);
  for (let left = view.getUint16(end + 10, true); left > 0; left -= 1) {
    expect(view.getUint32(at, true)).toBe(0x02014b50);
    const size = view.getUint32(at + 24, true);
    const name = view.getUint16(at + 28, true);
    const local = view.getUint32(at + 42, true);
    expect(view.getUint32(local, true)).toBe(0x04034b50);
    found[text(at + 46, name)] = text(local + 30 + name, size);
    at += 46 + name;
  }
  expect(at).toBe(end);
  return found;
}

/** jsdom's File has no arrayBuffer in every version. */
function bytes(file: Blob): Promise<ArrayBuffer> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(file);
  });
}

const file = (path: string, text = "x") => {
  const made = new File([text], path.split("/").pop()!);
  Object.defineProperty(made, "webkitRelativePath", { value: path.includes("/") ? path : "" });
  if (!made.arrayBuffer) made.arrayBuffer = () => bytes(made);
  return made;
};

const PAGE: AppPage = { summary: "", readme: "", icon: null, web: null, settings: [] };

describe("a folder as an app", () => {
  it("is packed as a zip the server can read", async () => {
    const encoder = new TextEncoder();
    const archive = makeZip(
      [
        { path: "app/compose.yaml", data: encoder.encode("services: {}\n") },
        { path: "app/seite-ü.html", data: encoder.encode("Grüße") },
        { path: "app/empty", data: new Uint8Array() },
      ],
      "app.zip",
    );
    expect(await unzipped(archive)).toEqual({
      "app/compose.yaml": "services: {}\n",
      "app/seite-ü.html": "Grüße",
      "app/empty": "",
    });
  });

  it("leaves out what never belongs to an app and keeps a zip as it is", async () => {
    const list = [
      file("web/compose.yaml", "services: {}"),
      file("web/html/index.html"),
      file("web/.git/config"),
      file("web/node_modules/a/index.js"),
      file("web/.DS_Store"),
    ] as unknown as FileList;
    const chosen = pickedFiles(list);
    const archive = await folderArchive(chosen);
    expect(archive.name).toBe("web.zip");
    expect(Object.keys(await unzipped(archive))).toEqual([
      "web/compose.yaml",
      "web/html/index.html",
    ]);
    const zip = file("app.zip");
    expect(await folderArchive([{ path: "app.zip", file: zip }])).toBe(zip);
  });

  it("reads a dropped folder with everything in it", async () => {
    const entry = (path: string, children?: unknown[]) => ({
      fullPath: `/${path}`,
      isFile: !children,
      file: (done: (value: File) => void) => done(file(path)),
      createReader: () => {
        // Browsers answer in batches, and an empty one at the end.
        const batches = [children!.slice(0, 1), children!.slice(1), []];
        return { readEntries: (done: (value: unknown[]) => void) => done(batches.shift()!) };
      },
    });
    const root = entry("web", [
      entry("web/compose.yaml"),
      entry("web/.git", [entry("web/.git/config")]),
      entry("web/html", [entry("web/html/index.html"), entry("web/html/a.css")]),
    ]);
    const transfer = { items: [{ webkitGetAsEntry: () => root }], files: [] };
    const found = await droppedFiles(transfer as unknown as DataTransfer);
    expect(found.map((item) => item.path)).toEqual([
      "web/compose.yaml",
      "web/html/index.html",
      "web/html/a.css",
    ]);
  });

  it("says in words why a folder is not an app", () => {
    const problem = (...paths: string[]) =>
      folderProblem(paths.map((path) => ({ path, file: file(path) })));
    expect(problem("web/docker-compose.yml")).toBeNull();
    expect(problem("web/Dockerfile", "web/main.py")).toMatch(/builds an image/);
    expect(problem("web/index.html")).toMatch(/no compose.yaml/);
    expect(problem()).toMatch(/empty/);
  });

  it("the example is a complete app", async () => {
    const files = await unzipped(exampleApp());
    const parsed = composeToStack(files["example-app/compose.yaml"]);
    expect(parsed.warnings).toEqual([]);
    expect(parsed.services.map((service) => service.name)).toEqual(["web", "db"]);
    expect(parsed.page?.settings.map((setting) => setting.name)).toEqual(["DB_PASSWORD", "TZ"]);
    expect(parsed.page?.web).toEqual({ service: "web", port: 80 });
  });
});

describe("one container as the first of several", () => {
  it("keeps its settings, and asks for the same answers", () => {
    const artifact = {
      name: "team/My App",
      image_ref: "nginx:1.29",
      spec: {
        container_name: "web",
        command: "nginx -g 'daemon off;'",
        env: { MODE: "a$b", TZ: "UTC" },
        ports: ["8080:80"],
        volumes: ["data:/data"],
        devices: [],
        resources: { memory_mb: 128 },
        restart: "on-failure:3",
        secret_env: ["db.key"],
      },
    } as unknown as Artifact;
    const setting = { name: "TZ", label: "Time zone", type: "text", help: "", required: false };
    const page = {
      ...PAGE,
      web: { port: 80, service: null },
      settings: [{ ...setting, default: null, options: [] }],
    } as AppPage;
    const made = containerToStack(artifact, page);
    expect(made.service).toEqual({
      name: "my-app",
      image: "nginx:1.29",
      environment: { MODE: "a$$b", TZ: "${TZ}", "db.key": "${db_key}" },
      command: ["nginx", "-g", "daemon off;"],
      ports: ["8080:80"],
      volumes: ["data:/data"],
      resources: { memory_mb: 128 },
      restart: "on-failure",
    });
    expect(made.page.web).toEqual({ port: 80, service: "my-app" });
    expect(made.secretEnv).toEqual(["db_key"]);
    // The value the container had, for a setting without a default of its own.
    expect(made.env).toEqual({ TZ: "UTC" });
    // The editor's YAML holds the same app.
    expect(composeToStack(stackToCompose([made.service])).services).toEqual([made.service]);
  });

  it("keeps secrets apart whose names differ only in a sign", () => {
    const artifact = {
      name: "app",
      image_ref: "nginx:1.29",
      spec: { secret_env: ["db.key", "db-key", "db_key_2"] },
    } as unknown as Artifact;
    const made = containerToStack(artifact, { ...PAGE, web: null, settings: [] } as AppPage);
    expect(made.service.environment).toEqual({
      "db.key": "${db_key}",
      "db-key": "${db_key_3}",
      db_key_2: "${db_key_2}",
    });
    expect(made.secretEnv).toEqual(["db_key", "db_key_3", "db_key_2"]);
  });

  it("reads its command as the device does", () => {
    expect(shellWords(String.raw`sh -c "echo \"hello world\" \n"`)).toEqual([
      "sh",
      "-c",
      String.raw`echo "hello world" \n`,
    ]);
    expect(shellWords(String.raw`a\ b '' 'c\d' "e"f`)).toEqual(["a b", "", String.raw`c\d`, "ef"]);
  });
});
