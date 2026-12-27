import { makeZip } from "@/lib/zip";

/** A small app with everything an app can have: two containers, a file, a setting, a password. */
const FILES: Record<string, string> = {
  "compose.yaml": `# Two containers that run together on a device.
services:
  web:
    image: nginx:1.29
    ports:
      - "8080:80"                 # port on the device : port in the container
    volumes:
      - ./index.html:/usr/share/nginx/html/index.html:ro   # a file of this folder
    depends_on:
      - db
  db:
    image: postgres:17
    environment:
      POSTGRES_PASSWORD: \${DB_PASSWORD}   # asked for with every Deploy
      TZ: \${TZ}
    volumes:
      - data:/var/lib/postgresql/data     # kept when the app is updated
volumes:
  data:

# What a Deploy asks for, in words people understand.
x-meteorcloud:
  web: { service: web, port: 80 }
  settings:
    DB_PASSWORD: { label: Database password, type: password, required: true }
    TZ: { label: Time zone, default: Europe/Berlin }
`,
  "README.md": `# Example app

A web page and a database, to show how an app is put together.

1. Change compose.yaml to your own containers.
2. Drop the folder on New app.
`,
  "icon.svg": `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="4" fill="#0070f3"/><path d="M8 12h8M12 8v8" stroke="#fff" stroke-width="2" stroke-linecap="round"/></svg>
`,
  "index.html": "<!doctype html>\n<title>It works</title>\n<h1>It works</h1>\n",
};

export function exampleApp(): File {
  const encoder = new TextEncoder();
  return makeZip(
    Object.entries(FILES).map(([path, text]) => ({
      path: `example-app/${path}`,
      data: encoder.encode(text),
    })),
    "example-app.zip",
  );
}
