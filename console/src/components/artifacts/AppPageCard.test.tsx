import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { getAppPage, getStackFiles, saveAppPage, type AppPage, type Artifact } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { AppPageCard } from "@/components/artifacts/AppPageCard";

vi.mock("@/api/fleet", () => ({
  getAppPage: vi.fn(),
  getStackFiles: vi.fn(),
  saveAppPage: vi.fn(),
}));

const EMPTY: AppPage = { summary: "", readme: "", icon: null, web: null, settings: [] };
const PAGE: AppPage = {
  summary: "Keeps the readings",
  readme: "## Setup\n\nPick a **password**.",
  icon: "<svg xmlns='http://www.w3.org/2000/svg'/>",
  web: { port: 80, service: "web" },
  settings: [
    {
      name: "TZ",
      label: "Time zone",
      type: "text",
      help: "Used in the logs",
      required: true,
      default: "UTC",
      options: [],
    },
  ],
};
const STACK = {
  id: "a-1",
  name: "database",
  version: "3",
  kind: "docker_compose",
  spec: {
    secret_env: ["DB_PASSWORD"],
    env: { UNUSED: "x" },
    files: [{ path: "nginx.conf" }],
    services: [
      { name: "web", environment: { TZ: "${TZ:-UTC}", COST: "$${NOT_A_VARIABLE}" } },
      { name: "db", environment: { PASSWORD: "${DB_PASSWORD}" } },
    ],
  },
} as unknown as Artifact;

function renderCard(canManage = true, artifact = STACK) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <AppPageCard token="t" organizationId="org-1" artifact={artifact} canManage={canManage} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(getAppPage).mockResolvedValue(PAGE);
  vi.mocked(getStackFiles).mockResolvedValue([
    { path: "nginx.conf", size_bytes: 9, sha256: "x", text: "listen 80;" },
  ]);
  vi.mocked(saveAppPage).mockReset();
  vi.mocked(saveAppPage).mockImplementation(async (_token, _org, _id, page) => page);
});

describe("AppPageCard", () => {
  it("shows the README, the web page, the settings and the uploaded files", async () => {
    renderCard(false);
    expect(await screen.findByText("Keeps the readings")).toBeInTheDocument();
    expect(screen.getByText("password")).toBeInTheDocument();
    expect(screen.getByText("Port 80 of web")).toBeInTheDocument();
    expect(screen.getByText("Settings (1)")).toBeInTheDocument();
    expect(await screen.findByText("Files (1)")).toBeInTheDocument();
    expect(screen.getByText("listen 80;")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
  });

  it("offers the variables without a label and saves without a new version", async () => {
    const user = userEvent.setup();
    renderCard();
    await user.click(await screen.findByRole("button", { name: "Edit" }));
    // Only what a service reads: not UNUSED, not the escaped one, not the labelled TZ.
    expect(
      screen.getAllByRole("button", { name: /^Add setting for/ }).map((item) => item.textContent),
    ).toEqual(["+ DB_PASSWORD"]);
    await user.click(screen.getByRole("button", { name: "Add setting for DB_PASSWORD" }));
    await user.type(screen.getAllByLabelText("Question")[1], "Database password");
    expect(screen.getAllByLabelText("Answer")[1]).toHaveValue("password");
    await user.selectOptions(screen.getAllByLabelText("Answer")[0], "Choice");
    await user.type(screen.getByLabelText("Options"), "UTC\nEurope/Berlin = Berlin");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saveAppPage).toHaveBeenCalled());
    const saved = vi.mocked(saveAppPage).mock.calls[0][3];
    expect(saved.web).toEqual({ port: 80, service: "web" });
    expect(saved.settings).toEqual([
      {
        ...PAGE.settings[0],
        type: "choice",
        default: null,
        options: [
          { value: "UTC", label: "" },
          { value: "Europe/Berlin", label: "Berlin" },
        ],
      },
      {
        name: "DB_PASSWORD",
        label: "Database password",
        type: "password",
        help: "",
        required: true,
        default: null,
        options: [],
      },
    ]);
    // The card shows what was saved.
    expect(await screen.findByText("Settings (2)")).toBeInTheDocument();
  });

  it("keeps the texts when the server refuses them", async () => {
    vi.mocked(getAppPage).mockResolvedValue(EMPTY);
    vi.mocked(saveAppPage).mockRejectedValue(
      new ApiError(422, "invalid_app_page", "TZ: no service uses ${TZ}."),
    );
    const user = userEvent.setup();
    renderCard();
    await user.click(await screen.findByRole("button", { name: "Add README and settings" }));
    await user.type(screen.getByLabelText("README"), "Hello");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("TZ: no service uses");
    expect(screen.getByLabelText("README")).toHaveValue("Hello");
  });

  it("says that it loads, and keeps the page when the files cannot be read", async () => {
    vi.mocked(getStackFiles).mockRejectedValueOnce(new Error("offline"));
    const user = userEvent.setup();
    renderCard();
    expect(screen.getByText(/Loading the README/)).toBeInTheDocument();
    expect(await screen.findByText("Keeps the readings")).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the files");
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Files (1)")).toBeInTheDocument();
  });

  it("keeps an option whose value has an equals sign when another one is added", async () => {
    const options = [{ value: "a = b", label: "" }];
    vi.mocked(getAppPage).mockResolvedValue({
      ...PAGE,
      settings: [{ ...PAGE.settings[0], type: "choice", default: null, options }],
    });
    const user = userEvent.setup();
    renderCard();
    await user.click(await screen.findByRole("button", { name: "Edit" }));
    await user.type(screen.getByLabelText("Options"), "\nc");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saveAppPage).toHaveBeenCalled());
    expect(vi.mocked(saveAppPage).mock.calls[0][3].settings[0].options).toEqual([
      ...options,
      { value: "c", label: "" },
    ]);
  });

  it("keeps two options that read the same", async () => {
    const options = [
      { value: "a = b", label: "" },
      { value: "a", label: "b" },
      { value: "", label: "" },
    ];
    vi.mocked(getAppPage).mockResolvedValue({
      ...PAGE,
      settings: [{ ...PAGE.settings[0], type: "choice", default: null, options }],
    });
    const user = userEvent.setup();
    renderCard();
    await user.click(await screen.findByRole("button", { name: "Edit" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saveAppPage).toHaveBeenCalled());
    expect(vi.mocked(saveAppPage).mock.calls[0][3].settings[0].options).toEqual(options);
  });

  it("does not split option values that have an equals sign", async () => {
    const options = [{ value: "--log=debug", label: "" }];
    vi.mocked(getAppPage).mockResolvedValue({
      ...PAGE,
      settings: [{ ...PAGE.settings[0], type: "choice", default: null, options }],
    });
    const user = userEvent.setup();
    renderCard();
    await user.click(await screen.findByRole("button", { name: "Edit" }));
    await user.type(screen.getByLabelText("Options"), "\n--log=info = Less");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saveAppPage).toHaveBeenCalled());
    expect(vi.mocked(saveAppPage).mock.calls[0][3].settings[0].options).toEqual([
      ...options,
      { value: "--log=info", label: "Less" },
    ]);
  });

  it("asks a systemd service for no settings", async () => {
    vi.mocked(getAppPage).mockResolvedValue(EMPTY);
    const user = userEvent.setup();
    renderCard(true, { ...STACK, kind: "systemd", spec: {} } as unknown as Artifact);
    await user.click(await screen.findByRole("button", { name: "Add README and settings" }));
    expect(screen.queryByText("Settings")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Web page port")).not.toBeInTheDocument();
  });
});
