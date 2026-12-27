import { describe, expect, it } from "vitest";

import {
  composeDocument,
  composeToStack,
  moveToSecret,
  parseDuration,
  parseMemory,
  secretCandidates,
  quoteCommandWord,
  splitCommand,
  stackToCompose,
  unknownServiceReferences,
  type StackService,
} from "@/lib/stackCompose";

const CAMERA: StackService[] = [
  {
    name: "camera-app",
    image: "registry.example.com/acme/camera-app:1.4",
    environment: { MQTT_HOST: "mqtt-bridge", LOG_LEVEL: "info" },
    ports: ["8080:80"],
    volumes: ["frames:/var/lib/frames"],
    binds: ["/opt/models:/models:ro"],
    devices: ["/dev/video0"],
    depends_on: { "mqtt-bridge": "service_healthy" },
    resources: { memory_mb: 256, cpu_millis: 500 },
    restart: "unless-stopped",
  },
  {
    name: "mqtt-bridge",
    image: "eclipse-mosquitto:2.0",
    expose: ["1883"],
    command: ["mosquitto", "-c", "/mosquitto-no-auth.conf"],
    healthcheck: {
      test: ["CMD-SHELL", "mosquitto_sub -t '$$SYS/#' -C 1"],
      interval_seconds: 10,
      retries: 3,
    },
    restart: "always",
    networks: ["backend"],
  },
];

describe("stackToCompose", () => {
  it("writes the Compose file the server writes", () => {
    const document = composeDocument(CAMERA) as {
      services: Record<string, Record<string, unknown>>;
      volumes: Record<string, unknown>;
      networks: Record<string, unknown>;
    };
    const camera = document.services["camera-app"];
    expect(camera.environment).toEqual({ LOG_LEVEL: "info", MQTT_HOST: "mqtt-bridge" });
    expect(camera.volumes).toEqual(["frames:/var/lib/frames", "/opt/models:/models:ro"]);
    expect(camera.depends_on).toEqual({ "mqtt-bridge": { condition: "service_healthy" } });
    expect(camera.deploy).toEqual({ resources: { limits: { cpus: "0.5", memory: "256M" } } });
    expect(document.services["mqtt-bridge"].healthcheck).toEqual({
      test: ["CMD-SHELL", "mosquitto_sub -t '$$SYS/#' -C 1"],
      interval: "10s",
      retries: 3,
    });
    expect(document.volumes).toEqual({ frames: {} });
    expect(document.networks).toEqual({ backend: {} });
  });

  it("reads back what it wrote", () => {
    const parsed = composeToStack(stackToCompose(CAMERA));
    expect(parsed.warnings).toEqual([]);
    expect(parsed.services).toEqual(CAMERA);
  });

  it("keeps an entrypoint and the shared memory size", () => {
    const video = [
      { name: "nvr", image: "nvr:1", entrypoint: ["sh"], command: ["/start.sh"], shm_size_mb: 256 },
    ];
    const compose = stackToCompose(video);
    expect(compose).toContain("shm_size: 256m");
    const parsed = composeToStack(compose);
    expect(parsed.warnings).toEqual([]);
    expect(parsed.services).toEqual([{ ...video[0], restart: "unless-stopped" }]);
    expect(
      composeToStack("services:\n  a:\n    image: a\n    shm_size: 1g\n").services[0].shm_size_mb,
    ).toBe(1024);
  });

  it("keeps an empty entrypoint and command, which turn the image's own off", () => {
    const parsed = composeToStack(
      stackToCompose([{ name: "a", image: "a:1", entrypoint: [], command: [] }]),
    );
    expect(parsed.services[0]).toMatchObject({ entrypoint: [], command: [] });
  });

  it("writes an empty stack as an empty services map", () => {
    expect(stackToCompose([])).toBe("services: {}\n");
  });
});

describe("composeToStack", () => {
  it("reads the many ways Compose files say things", () => {
    const { services, warnings } = composeToStack(`
version: "3.9"
services:
  web:
    image: nginx:1.27
    command: nginx -g "daemon off;"
    environment:
      - API_URL=http://api:8000
      - EMPTY
    ports:
      - 80
      - target: 443
        published: 8443
        protocol: udp
        host_ip: 127.0.0.1
    volumes:
      - type: volume
        source: html
        target: /usr/share/nginx/html
        read_only: true
      - /etc/ssl/certs:/certs:ro
    depends_on: [api]
    restart: on-failure:3
    healthcheck:
      test: curl -f http://localhost
      interval: 1m30s
      timeout: 500ms
      start_period: 5s
    deploy:
      resources:
        limits:
          cpus: "1.5"
          memory: 1g
    networks:
      frontend: {}
  api:
    image: api:2
    environment:
      PORT: 8000
      DEBUG: true
    healthcheck:
      disable: true
    network_mode: host
    privileged: true
volumes:
  html:
`);
    expect(warnings).toEqual([]);
    expect(services[0]).toEqual({
      name: "web",
      image: "nginx:1.27",
      command: ["nginx", "-g", "daemon off;"],
      environment: { API_URL: "http://api:8000", EMPTY: "" },
      ports: ["80", "127.0.0.1:8443:443/udp"],
      volumes: ["html:/usr/share/nginx/html:ro"],
      binds: ["/etc/ssl/certs:/certs:ro"],
      depends_on: { api: "service_started" },
      restart: "on-failure",
      healthcheck: {
        test: ["CMD-SHELL", "curl -f http://localhost"],
        interval_seconds: 90,
        timeout_seconds: 1,
        start_period_seconds: 5,
      },
      resources: { cpu_millis: 1500, memory_mb: 1024 },
      networks: ["frontend"],
    });
    expect(services[1]).toEqual({
      name: "api",
      image: "api:2",
      environment: { PORT: "8000", DEBUG: "true" },
      healthcheck: { test: ["NONE"] },
      network_mode: "host",
      privileged: true,
    });
  });

  it("lists what a stack cannot hold", () => {
    const { services, warnings } = composeToStack(`
services:
  app:
    build: .
    container_name: app
    env_file: .env
    volumes:
      - ../config:/config
      - /data
    network_mode: bridge
    deploy:
      replicas: 2
secrets:
  key:
    file: key.txt
volumes:
  data:
    external: true
`);
    expect(services).toEqual([{ name: "app", image: "" }]);
    expect(warnings.join("\n")).toMatch(/build is not supported: devices only pull images/);
    expect(warnings.join("\n")).toMatch(/container_name was left out/);
    expect(warnings.join("\n")).toMatch(/env_file is not supported/);
    expect(warnings.join("\n")).toMatch(/\.\.\/config is outside the stack's folder/);
    expect(warnings.join("\n")).toMatch(/anonymous volume \/data/);
    expect(warnings.join("\n")).toMatch(/network_mode bridge is not supported/);
    expect(warnings.join("\n")).toMatch(/deploy settings other than resource limits/);
    expect(warnings.join("\n")).toMatch(/secrets is not supported/);
    expect(warnings.join("\n")).toMatch(/Settings of volume data/);
  });

  it("reads ./ mounts as stack files, in the order the server writes them", () => {
    const { services, warnings } = composeToStack(`
services:
  web:
    image: nginx:1.27
    volumes:
      - cache:/var/cache/nginx
      - ./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro
      - type: bind
        source: ./html/
        target: /usr/share/nginx/html
      - /opt/logs:/var/log/nginx
`);
    expect(warnings).toEqual([
      "web: ./html is mounted read-only on devices; keep data a service writes in a named volume.",
    ]);
    expect(services[0].files).toEqual([
      "./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro",
      "./html:/usr/share/nginx/html:ro",
    ]);
    expect(stackToCompose(services)).toContain(
      "      - cache:/var/cache/nginx\n      - ./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro\n      - ./html:/usr/share/nginx/html:ro\n      - /opt/logs:/var/log/nginx",
    );
  });

  it("refuses text that is not a Compose file", () => {
    expect(() => composeToStack("just: text")).toThrow(/services/);
    expect(() => composeToStack("services: [")).toThrow();
  });
});

describe("helpers", () => {
  it("parses durations, memory and commands", () => {
    expect(parseDuration("10s")).toBe(10);
    expect(parseDuration("2h")).toBe(7200);
    expect(parseDuration("1m")).toBe(60);
    expect(parseDuration("soon")).toBeUndefined();
    expect(parseMemory("256M")).toBe(256);
    expect(parseMemory("512mb")).toBe(512);
    expect(parseMemory(268435456)).toBe(256);
    expect(splitCommand(`sh -c 'echo "hi there"'`)).toEqual(["sh", "-c", 'echo "hi there"']);
    expect(splitCommand(`run ""`)).toEqual(["run", ""]);
    // Written back by the form: every word comes back as it was.
    for (const word of ["plain", "", "two words", `say "hi"`, "it's", `it's "both"`, `'"`]) {
      expect(splitCommand(`run ${quoteCommandWord(word)}`)).toEqual(["run", word]);
    }
  });

  it("flags host variables that name no service", () => {
    const services: StackService[] = [
      {
        name: "app",
        image: "a",
        environment: { MQTT_HOST: "mqtt", DB_HOST: "db.example.com", X_HOST: "api" },
      },
      { name: "api", image: "b" },
    ];
    expect(unknownServiceReferences(services)).toEqual([
      "app: MQTT_HOST=mqtt names no service of this stack.",
    ]);
  });
});

describe("stack secrets", () => {
  const services: StackService[] = [
    {
      name: "db",
      image: "postgres:16",
      environment: { POSTGRES_PASSWORD: "hunter2", POSTGRES_DB: "app", API_KEY: "${API_KEY}" },
    },
    { name: "web", image: "nginx", environment: { DB_PASSWORD: "hunter2" } },
  ];

  it("finds secret-looking values written in plain text, not references", () => {
    expect(secretCandidates(services)).toEqual([
      { service: "db", name: "POSTGRES_PASSWORD" },
      { service: "web", name: "DB_PASSWORD" },
    ]);
    // A fallback is a value written into the stack; ${NAME:?message} is not.
    expect(
      secretCandidates([
        {
          name: "x",
          image: "x",
          environment: { DB_PASSWORD: "${DB_PASSWORD:-hunter2}", DB_TOKEN: "${DB_TOKEN:?set it}" },
        },
      ]),
    ).toEqual([{ service: "x", name: "DB_PASSWORD" }]);
  });

  it("replaces the value with a reference in that service only", () => {
    const moved = moveToSecret(services, { service: "db", name: "POSTGRES_PASSWORD" });
    expect(moved.secret).toBe("POSTGRES_PASSWORD");
    expect(moved.services[0].environment?.POSTGRES_PASSWORD).toBe("${POSTGRES_PASSWORD}");
    expect(moved.services[1]).toBe(services[1]);
    expect(secretCandidates(moved.services)).toEqual([{ service: "web", name: "DB_PASSWORD" }]);
    const dotted = moveToSecret([{ name: "a", image: "x", environment: { "app.token": "t" } }], {
      service: "a",
      name: "app.token",
    });
    expect(dotted.secret).toBe("app_token");
    expect(dotted.services[0].environment?.["app.token"]).toBe("${app_token}");
  });
});

describe("x-meteorcloud", () => {
  const FILE = `
services:
  web:
    image: nginx:1.27
    environment:
      TZ: \${TZ}
      MODE: \${MODE}
x-meteorcloud:
  web: {service: web, port: 80}
  settings:
    TZ: Time zone
    MODE:
      label: Mode
      type: choice
      required: true
      default: fast
      options: {fast: Fast, slow: Slow}
`;

  it("reads labelled settings and writes them back", () => {
    const parsed = composeToStack(FILE);
    expect(parsed.warnings).toEqual([]);
    expect(parsed.page?.web).toEqual({ port: 80, service: "web" });
    expect(parsed.page?.settings).toMatchObject([
      { name: "TZ", label: "Time zone", type: "text", required: false, default: null },
      {
        name: "MODE",
        type: "choice",
        required: true,
        default: "fast",
        options: [
          { value: "fast", label: "Fast" },
          { value: "slow", label: "Slow" },
        ],
      },
    ]);
    const again = composeToStack(stackToCompose(parsed.services, parsed.page));
    expect(again.page).toEqual(parsed.page);
  });

  it("tells a file without it from one that clears it, and names what it cannot read", () => {
    const services = "services: {web: {image: nginx}}\n";
    expect(composeToStack(services).page).toBeUndefined();
    expect(composeToStack(`${services}x-meteorcloud: {}\n`).page).toEqual({
      settings: [],
      web: null,
    });
    const bad = composeToStack(
      `${services}x-meteorcloud: {web: 0, settings: {A: {type: colour}}}\n`,
    );
    expect(bad.page).toEqual({ settings: [], web: null });
    expect(bad.warnings).toHaveLength(2);
    const list = composeToStack(`${services}x-meteorcloud: {settings: [{name: TZ}]}\n`);
    expect(list.warnings).toEqual([expect.stringContaining("not as a list")]);
  });
});
