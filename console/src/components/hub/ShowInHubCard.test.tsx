import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Artifact } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { getHubListing, hideFromHub, showInHub, type HubListing } from "@/api/hub";
import { ShowInHubCard } from "@/components/hub/ShowInHubCard";
import { useKeepInHub } from "@/components/hub/useKeepInHub";

vi.mock("@/api/hub", () => ({ getHubListing: vi.fn(), showInHub: vi.fn(), hideFromHub: vi.fn() }));

const NEW: HubListing = {
  category: "",
  license: "",
  license_text: "",
  homepage: "",
  web_login: false,
  shown: false,
  offered_version: null,
  offered_artifact_id: null,
  helper: false,
  built_in: false,
  problems: [],
  special_parts: [],
  copies: false,
  has_web: true,
  categories: ["home", "tools"],
};
const SHOWN: HubListing = {
  ...NEW,
  category: "tools",
  license: "MIT",
  shown: true,
  offered_version: "1.0-1",
  offered_artifact_id: "art-1",
};
const artifact = { id: "art-1", name: "Door counter", version: "1.0" } as Artifact;
const tokenFor = (platform_admin: boolean) => `x.${btoa(JSON.stringify({ platform_admin }))}.x`;

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}
const card = () => render(<ShowInHubCard token="t" artifact={artifact} />, { wrapper });
const box = () => screen.findByRole("checkbox", { name: "Show in MeteorHub" });

beforeEach(() => vi.clearAllMocks());

describe("ShowInHubCard", () => {
  it("lists what is missing before the box can be ticked", async () => {
    vi.mocked(getHubListing).mockResolvedValue({ ...NEW, problems: ["Add a README."] });
    card();
    expect(await box()).toBeDisabled();
    expect(screen.getByText("Add a README.")).toBeInTheDocument();
  });

  it("asks for a category and a license, then shows the app", async () => {
    vi.mocked(getHubListing).mockResolvedValue({ ...NEW, copies: true });
    vi.mocked(showInHub).mockRejectedValueOnce(
      new ApiError(422, "x", "nginx:1 cannot be downloaded."),
    );
    card();
    fireEvent.click(await box());
    // Not saved yet, so not ticked.
    expect(await box()).not.toBeChecked();
    expect(screen.getByText(/copied with its images/)).toBeInTheDocument();
    const show = screen.getByRole("button", { name: "Show in MeteorHub" });
    expect(show).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Category"), { target: { value: "tools" } });
    fireEvent.change(screen.getByLabelText("License"), { target: { value: "MIT" } });
    fireEvent.click(show);
    expect(await screen.findByRole("alert")).toHaveTextContent("cannot be downloaded");
    expect(vi.mocked(showInHub).mock.calls[0][2]).toMatchObject({
      category: "tools",
      license: "MIT",
    });

    vi.mocked(getHubListing).mockResolvedValue(SHOWN);
    vi.mocked(showInHub).mockResolvedValue(SHOWN);
    fireEvent.click(show);
    expect(await screen.findByRole("status")).toHaveTextContent("shows Door counter 1.0");
    expect(await box()).toBeChecked();
    expect(screen.getByRole("button", { name: "Save" })).toBeInTheDocument();
  });

  it("takes an app back, and keeps the helpers", async () => {
    const hidden = { ...SHOWN, shown: false, offered_version: null, offered_artifact_id: null };
    vi.mocked(getHubListing).mockResolvedValueOnce(SHOWN).mockResolvedValue(hidden);
    vi.mocked(hideFromHub).mockResolvedValue(hidden);
    const { unmount } = card();
    fireEvent.click(await box());
    expect(await screen.findByRole("status")).toHaveTextContent("Devices that have it keep it");
    expect(hideFromHub).toHaveBeenCalledWith("t", "art-1");
    expect(await box()).not.toBeChecked();
    // Ticked again: everything is known, so it is saved at once.
    vi.mocked(showInHub).mockResolvedValue(SHOWN);
    fireEvent.click(await box());
    await waitFor(() => expect(showInHub).toHaveBeenCalled());
    unmount();
    vi.mocked(getHubListing).mockResolvedValue({ ...SHOWN, helper: true });
    card();
    expect(await screen.findByText(/Other apps need it/)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("takes another version of the app out of MeteorHub", async () => {
    vi.mocked(getHubListing).mockResolvedValue({ ...SHOWN, shown: false });
    vi.mocked(hideFromHub).mockResolvedValue({ ...SHOWN, shown: false, offered_version: null });
    card();
    fireEvent.click(await screen.findByRole("button", { name: "Remove 1.0-1 from MeteorHub" }));
    await waitFor(() => expect(hideFromHub).toHaveBeenCalledWith("t", "art-1"));
  });

  it("shows a version that comes with MeteorCloud again without asking", async () => {
    const back = { ...NEW, category: "home", license: "MIT", built_in: true };
    vi.mocked(getHubListing).mockResolvedValue(back);
    vi.mocked(showInHub).mockResolvedValue({ ...back, shown: true });
    card();
    fireEvent.click(await box());
    await waitFor(() => expect(showInHub).toHaveBeenCalled());
    expect(screen.queryByLabelText("Category")).not.toBeInTheDocument();
  });

  it("says that it loads, and holds the form while it saves", async () => {
    vi.mocked(getHubListing).mockResolvedValue(SHOWN);
    vi.mocked(showInHub).mockReturnValue(new Promise(() => {}));
    card();
    expect(screen.getByText(/Loading what MeteorHub shows/)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByLabelText("License")).toBeDisabled());
    expect(screen.getByLabelText("Category")).toBeDisabled();
  });

  it("lists the parts the form cannot change", async () => {
    vi.mocked(getHubListing).mockResolvedValue({ ...SHOWN, special_parts: ["A USB stick."] });
    card();
    expect(await screen.findByText("A USB stick.")).toBeInTheDocument();
  });
});

describe("useKeepInHub", () => {
  it("offers a new version of a shown app, already ticked, to platform admins", async () => {
    vi.mocked(getHubListing).mockResolvedValue(SHOWN);
    const token = tokenFor(true);
    const { result } = renderHook(() => useKeepInHub(token, "art-1"), { wrapper });
    await waitFor(() => expect(result.current.field).toBeTruthy());
    vi.mocked(showInHub).mockResolvedValue(SHOWN);
    expect(await result.current.keep("art-2")).toBeNull();
    expect(showInHub).toHaveBeenCalledWith(
      token,
      "art-2",
      expect.objectContaining({ license: "MIT" }),
    );
    vi.mocked(showInHub).mockRejectedValue(new ApiError(422, "x", "Add a README."));
    expect(await result.current.keep("art-2")).toMatch(/still shows 1.0-1: Add a README/);
  });

  it("shows nothing nobody decided on when the save is faster, and says so", async () => {
    let answer: (listing: HubListing) => void = () => {};
    vi.mocked(getHubListing).mockReturnValue(new Promise((resolve) => (answer = resolve)));
    const { result } = renderHook(() => useKeepInHub(tokenFor(true), "art-1"), { wrapper });
    const kept = result.current.keep("art-2");
    answer(SHOWN);
    expect(await kept).toMatch(/MeteorHub still shows 1.0-1/);
    expect(showInHub).not.toHaveBeenCalled();

    vi.mocked(getHubListing).mockRejectedValue(new ApiError(500, "x", "Broken."));
    const failed = renderHook(() => useKeepInHub(tokenFor(true), "art-1"), { wrapper });
    expect(await failed.result.current.keep("art-2")).toMatch(/is not known.*Broken/);

    vi.mocked(getHubListing).mockRejectedValue(new ApiError(403, "hub_not_a_member", "No."));
    const stranger = renderHook(() => useKeepInHub(tokenFor(true), "art-1"), { wrapper });
    expect(await stranger.result.current.keep("art-2")).toBeNull();
  });

  it("shows no box to others, nor for an app MeteorHub does not show", async () => {
    renderHook(() => useKeepInHub(tokenFor(false), "art-1"), { wrapper });
    expect(getHubListing).not.toHaveBeenCalled();
    vi.mocked(getHubListing).mockResolvedValue(NEW);
    const { result } = renderHook(() => useKeepInHub(tokenFor(true), "art-1"), { wrapper });
    await waitFor(() => expect(getHubListing).toHaveBeenCalled());
    expect(result.current.field).toBeNull();
    expect(await result.current.keep("art-2")).toBeNull();
    expect(showInHub).not.toHaveBeenCalled();
  });
});
