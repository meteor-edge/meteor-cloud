import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  inspectSystemdFile,
  uploadArtifact,
  type Artifact,
  type DeviceType,
  type SystemdInspection,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { ArtifactUploadDialog } from "@/components/artifacts/ArtifactUploadDialog";

vi.mock("@/api/fleet", () => ({ uploadArtifact: vi.fn(), inspectSystemdFile: vi.fn() }));

// Braces matter: a function returned from beforeEach (the mock) is run as its cleanup.
beforeEach(() => {
  vi.mocked(uploadArtifact).mockReset();
  vi.mocked(inspectSystemdFile).mockReset();
});

const APP = "/opt/meteor/apps/camera/current";
const inspection: SystemdInspection = {
  kind: "bundle",
  file_name: "camera.zip",
  unit_path: "systemd/camera.service",
  unit_name: "camera.service",
  app_dir: APP,
  data_dir: "/var/lib/camera",
  unit: "[Service]\nExecStart=bin/run.sh\n",
  lines: [
    { text: "[Service]", change: null, was: null },
    { text: `WorkingDirectory=${APP}`, change: "added", was: null },
    { text: `ExecStart=${APP}/bin/run.sh`, change: "rewritten", was: "ExecStart=bin/run.sh" },
  ],
  files: [
    { path: "bin/run.sh", size_bytes: 20, executable: true },
    { path: "app/main.py", size_bytes: 10, executable: false },
  ],
  problems: [],
  warnings: [],
};
afterEach(() => {
  vi.restoreAllMocks();
});

const deviceTypes = ["Raspberry Pi 3", "Raspberry Pi 4", "Raspberry Pi 5"].map(
  (name, index) => ({ id: `type-${index + 3}`, name }) as DeviceType,
);

function setup({ canPublish = false } = {}) {
  const onClose = vi.fn();
  const onUploaded = vi.fn();
  const view = render(
    <ArtifactUploadDialog
      token="token"
      organizationId="org-1"
      deviceTypes={deviceTypes}
      canPublish={canPublish}
      onClose={onClose}
      onUploaded={onUploaded}
    />,
  );
  return { ...view, onClose, onUploaded, user: userEvent.setup() };
}

async function beginUpload(user: ReturnType<typeof userEvent.setup>) {
  await user.upload(screen.getByLabelText("File"), new File(["image"], "disk.img"));
  await user.type(screen.getByLabelText("Version"), "1.0");
  await user.click(screen.getByRole("button", { name: "Upload" }));
}

describe("ArtifactUploadDialog", () => {
  it("sends published for an OS image only when the Meteor Imager box is ticked", async () => {
    vi.mocked(uploadArtifact).mockResolvedValue({ id: "a" } as Artifact);
    const { user } = setup({ canPublish: true });
    await user.click(screen.getByRole("checkbox", { name: /Show in Meteor Imager/ }));
    await beginUpload(user);
    await waitFor(() => expect(uploadArtifact).toHaveBeenCalled());
    expect(vi.mocked(uploadArtifact).mock.calls[0][2]).toMatchObject({
      kind: "os_image",
      published: true,
    });
  });

  it("uploads one image for several device types, or for any device when none is ticked", async () => {
    vi.mocked(uploadArtifact).mockResolvedValue({ id: "a" } as Artifact);
    const { user } = setup();
    expect(screen.getByText(/None selected: any device/)).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Raspberry Pi 3" }));
    await user.click(screen.getByRole("checkbox", { name: "Raspberry Pi 5" }));
    await user.click(screen.getByRole("checkbox", { name: "Raspberry Pi 4" }));
    await user.click(screen.getByRole("checkbox", { name: "Raspberry Pi 3" }));
    expect(screen.getByText(/For 2 device types/)).toBeInTheDocument();
    await beginUpload(user);
    await waitFor(() => expect(uploadArtifact).toHaveBeenCalled());
    expect(vi.mocked(uploadArtifact).mock.calls[0][2]).toMatchObject({
      device_type_ids: ["type-5", "type-4"],
    });
  });

  it("sends install defaults for kinds that take them, and refuses text that is not a JSON object", async () => {
    vi.mocked(uploadArtifact).mockResolvedValue({ id: "a" } as Artifact);
    const { user } = setup();
    expect(screen.queryByLabelText(/Install defaults/)).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Kind"), "systemd");
    // A unit file or a bundle: the guide shows how to lay out the zip.
    const guide = screen.getByLabelText("How to lay out a systemd zip");
    expect(guide).toHaveTextContent("ExecStart=bin/run.sh");
    // Example zips to start from, made in the browser.
    const createObjectURL = vi.fn(() => "blob:example");
    const revokeObjectURL = vi.fn();
    Object.assign(URL, { createObjectURL, revokeObjectURL });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    await user.click(within(guide).getByRole("button", { name: "Bash example" }));
    expect(createObjectURL).toHaveBeenCalledWith(expect.any(Blob));
    expect(click).toHaveBeenCalledOnce();
    const spec = screen.getByLabelText(/Install defaults/);

    fireEvent.change(spec, { target: { value: "[1]" } });
    await user.upload(screen.getByLabelText("File"), new File(["zip"], "camera.zip"));
    await user.type(screen.getByLabelText("Version"), "1.0");
    await user.click(screen.getByRole("button", { name: "Next: review" }));
    expect(await screen.findByText("Install defaults must be a JSON object.")).toBeInTheDocument();
    expect(inspectSystemdFile).not.toHaveBeenCalled();
    expect(uploadArtifact).not.toHaveBeenCalled();

    fireEvent.change(spec, { target: { value: '{"unit_name": "camera.service"}' } });
    vi.mocked(inspectSystemdFile).mockResolvedValue(inspection);
    await user.click(screen.getByRole("button", { name: "Next: review" }));
    expect(vi.mocked(inspectSystemdFile).mock.calls[0][3]).toBe("camera.service");
    await user.click(await screen.findByRole("button", { name: "Upload" }));
    await waitFor(() => expect(uploadArtifact).toHaveBeenCalled());
    expect(vi.mocked(uploadArtifact).mock.calls[0][2]).toMatchObject({
      kind: "systemd",
      spec: { unit_name: "camera.service" },
    });
  });

  it("starts the install defaults over when the kind changes", async () => {
    const { user } = setup();
    await user.selectOptions(screen.getByLabelText("Kind"), "systemd");
    fireEvent.change(screen.getByLabelText(/Install defaults/), {
      target: { value: '{"unit_name": "camera.service"}' },
    });
    await user.selectOptions(screen.getByLabelText("Kind"), "os_image");
    await user.selectOptions(screen.getByLabelText("Kind"), "systemd");
    expect(screen.getByLabelText(/Install defaults/)).toHaveValue("");
    // Docker images come from registry pushes, stacks from the stack builder: neither is uploaded.
    expect(screen.queryByRole("option", { name: "Docker image" })).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Stack" })).not.toBeInTheDocument();
  });

  it("does not offer Meteor Imager to members who cannot publish", () => {
    setup();
    expect(
      screen.queryByRole("checkbox", { name: /Show in Meteor Imager/ }),
    ).not.toBeInTheDocument();
  });

  it("requires a file before calling the upload API", async () => {
    const { user } = setup();
    await user.type(screen.getByLabelText("Name"), "OS");
    await user.type(screen.getByLabelText("Version"), "1.0");
    await user.click(screen.getByRole("button", { name: "Upload" }));
    expect(screen.getByText("Choose a file to upload.")).toBeInTheDocument();
    expect(uploadArtifact).not.toHaveBeenCalled();
  });

  it("preserves an edited name when another file is selected", async () => {
    const { user } = setup();
    await user.upload(screen.getByLabelText("File"), new File(["image"], "disk.release.img"));
    expect(screen.getByLabelText("Name")).toHaveValue("disk.release");
    await user.clear(screen.getByLabelText("Name"));
    await user.type(screen.getByLabelText("Name"), "Custom OS");
    await user.upload(screen.getByLabelText("File"), new File(["other"], "other.img"));
    expect(screen.getByLabelText("Name")).toHaveValue("Custom OS");
  });

  it.each([
    [new ApiError(503, "storage_unavailable", "Storage is unavailable"), "Storage is unavailable"],
    [new Error("unexpected failure"), "Upload failed."],
  ])("restores the form after a failure and permits retry", async (error, message) => {
    vi.mocked(uploadArtifact).mockRejectedValueOnce(error);
    const { user, onUploaded } = setup();
    await beginUpload(user);
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toBeEnabled();
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
    expect(onUploaded).not.toHaveBeenCalled();
    const artifact = { id: "artifact-1" } as Artifact;
    vi.mocked(uploadArtifact).mockResolvedValueOnce(artifact);
    await user.click(screen.getByRole("button", { name: "Upload" }));
    await waitFor(() => expect(onUploaded).toHaveBeenCalledWith(artifact));
    expect(uploadArtifact).toHaveBeenCalledTimes(2);
    expect(screen.queryByText(message)).not.toBeInTheDocument();
  });

  it("keeps the upload active when cancellation is declined and aborts on unmount", async () => {
    vi.mocked(uploadArtifact).mockImplementation(() => new Promise(() => {}));
    vi.spyOn(window, "confirm").mockReturnValue(false);
    const { user, onClose, unmount } = setup();
    await beginUpload(user);
    const signal = vi.mocked(uploadArtifact).mock.calls[0][3]?.signal;
    expect(signal?.aborted).toBe(false);
    const during = new Event("beforeunload", { cancelable: true });
    fireEvent(window, during);
    expect(during.defaultPrevented).toBe(true);
    await user.click(screen.getByRole("button", { name: "Cancel upload" }));
    expect(window.confirm).toHaveBeenCalledOnce();
    expect(signal?.aborted).toBe(false);
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByLabelText("File")).toBeDisabled();
    unmount();
    expect(signal?.aborted).toBe(true);
    const after = new Event("beforeunload", { cancelable: true });
    fireEvent(window, after);
    expect(after.defaultPrevented).toBe(false);
  });

  it("silently handles cancellation and removes the unload warning", async () => {
    let rejectUpload!: (reason: ApiError) => void;
    vi.mocked(uploadArtifact).mockImplementation(
      () =>
        new Promise((_, reject) => {
          rejectUpload = reject;
        }),
    );
    const { user, onUploaded } = setup();
    await beginUpload(user);
    await act(async () => rejectUpload(new ApiError(0, "aborted", "The upload was cancelled.")));
    expect(screen.queryByText("The upload was cancelled.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Upload" })).toBeEnabled();
    expect(onUploaded).not.toHaveBeenCalled();
    const event = new Event("beforeunload", { cancelable: true });
    fireEvent(window, event);
    expect(event.defaultPrevented).toBe(false);
  });

  it("reviews a systemd zip before uploading it: its tree and the unit the device installs", async () => {
    vi.mocked(inspectSystemdFile).mockResolvedValue(inspection);
    vi.mocked(uploadArtifact).mockResolvedValue({ id: "a" } as Artifact);
    const { user, onUploaded } = setup();
    await user.selectOptions(screen.getByLabelText("Kind"), "systemd");
    await user.upload(screen.getByLabelText("File"), new File(["zip"], "camera.zip"));
    await user.type(screen.getByLabelText("Version"), "1.0");
    await user.click(screen.getByRole("button", { name: "Next: review" }));
    expect(await screen.findByText(/Ready: 2 files and camera.service/)).toBeInTheDocument();
    const tree = screen.getByRole("tree", { name: "Files in the archive" });
    for (const text of ["systemd/", "camera.service", "bin/", "run.sh", "app/", "main.py"]) {
      expect(tree).toHaveTextContent(text);
    }
    expect(screen.getByText("executable")).toBeInTheDocument();
    // The uploaded line and the one the device gets.
    const unit = within(screen.getByRole("region", { name: "Unit on the device" }));
    expect(unit.getByText("ExecStart=bin/run.sh")).toBeInTheDocument();
    expect(unit.getByText(`ExecStart=${APP}/bin/run.sh`)).toBeInTheDocument();
    expect(screen.getByText(/1 path written for the device, 1 line added/)).toBeInTheDocument();
    expect(uploadArtifact).not.toHaveBeenCalled();
    // Back keeps the form; reviewing again reads the file again.
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByLabelText("Version")).toHaveValue("1.0");
    await user.click(screen.getByRole("button", { name: "Next: review" }));
    await user.click(await screen.findByRole("button", { name: "Upload" }));
    await waitFor(() => expect(onUploaded).toHaveBeenCalled());
    expect(inspectSystemdFile).toHaveBeenCalledTimes(2);
    expect(vi.mocked(uploadArtifact).mock.calls[0][2]).toMatchObject({ kind: "systemd" });
  });

  it("does not upload a systemd file with problems", async () => {
    vi.mocked(inspectSystemdFile).mockResolvedValue({
      ...inspection,
      problems: ["ExecStart runs /home/me/run.sh, which is not in the archive."],
      warnings: ["Something to know."],
    });
    const { user } = setup();
    await user.selectOptions(screen.getByLabelText("Kind"), "systemd");
    await user.upload(screen.getByLabelText("File"), new File(["zip"], "camera.zip"));
    await user.type(screen.getByLabelText("Version"), "1.0");
    await user.click(screen.getByRole("button", { name: "Next: review" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "ExecStart runs /home/me/run.sh, which is not in the archive.",
    );
    expect(screen.getByText("Something to know.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Upload" })).toBeDisabled();
  });

  it("reports a file the server could not check and stays on the form", async () => {
    vi.mocked(inspectSystemdFile).mockRejectedValue(
      new ApiError(413, "artifact_too_large", "The file exceeds the maximum artifact size."),
    );
    const { user } = setup();
    await user.selectOptions(screen.getByLabelText("Kind"), "systemd");
    await user.upload(screen.getByLabelText("File"), new File(["zip"], "camera.zip"));
    await user.type(screen.getByLabelText("Version"), "1.0");
    await user.click(screen.getByRole("button", { name: "Next: review" }));
    expect(
      await screen.findByText("The file exceeds the maximum artifact size."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next: review" })).toBeEnabled();
  });

  it("keeps what a systemd program prints as logs unless unticked", async () => {
    vi.mocked(inspectSystemdFile).mockResolvedValue(inspection);
    vi.mocked(uploadArtifact).mockResolvedValue({ id: "a" } as Artifact);
    const { user } = setup();
    await user.selectOptions(screen.getByLabelText("Kind"), "systemd");
    const logs = screen.getByRole("checkbox", { name: /Keep what it prints as logs/ });
    expect(logs).toBeChecked();
    await user.click(logs);
    await user.upload(screen.getByLabelText("File"), new File(["zip"], "camera.zip"));
    await user.type(screen.getByLabelText("Version"), "1.0");
    await user.click(screen.getByRole("button", { name: "Next: review" }));
    expect(vi.mocked(inspectSystemdFile).mock.calls[0][4]).toBe(false);
    await user.click(await screen.findByRole("button", { name: "Upload" }));
    await waitFor(() => expect(uploadArtifact).toHaveBeenCalled());
    expect(vi.mocked(uploadArtifact).mock.calls[0][2]).toMatchObject({ keep_logs: false });
  });

  it("drops a review of a file that was changed while it was checked", async () => {
    let answer: (found: SystemdInspection) => void = () => {};
    vi.mocked(inspectSystemdFile).mockImplementationOnce(
      () => new Promise((resolve) => (answer = resolve)),
    );
    const { user } = setup();
    await user.selectOptions(screen.getByLabelText("Kind"), "systemd");
    await user.upload(screen.getByLabelText("File"), new File(["zip"], "camera.zip"));
    await user.type(screen.getByLabelText("Version"), "1.0");
    await user.click(screen.getByRole("button", { name: "Next: review" }));
    await user.upload(screen.getByLabelText("File"), new File(["other"], "other.zip"));
    await act(async () => answer(inspection));
    expect(screen.queryByText(/Ready:/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next: review" })).toBeEnabled();
  });
});
