import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DeviceMqttTester } from "@/components/fleet/DeviceMqttTester";

const listen = vi.fn();
const publish = vi.fn();
vi.mock("@/api/fleet", () => ({
  listenMqttEvents: (...args: unknown[]) => listen(...args),
  publishMqttTest: (...args: unknown[]) => publish(...args),
}));

const DEVICE = "10f0e853-69bd-4633-ae65-f04bec028bdd";
const COMMANDS = `devices/${DEVICE}/commands`;
const SENT = '{"message": "hello from console"}';

function renderTester(canPublish = true, start = true) {
  const view = render(
    <QueryClientProvider client={new QueryClient()}>
      <DeviceMqttTester token="t" organizationId="org" deviceId={DEVICE} canPublish={canPublish} />
    </QueryClientProvider>,
  );
  if (start) fireEvent.click(screen.getByRole("button", { name: "Start listening" }));
  return view;
}

function lastOnEvent() {
  return listen.mock.calls[listen.mock.calls.length - 1][3] as (event: object) => void;
}

function emit(topic: string, payload: string, received_at = "2026-12-23T10:00:00Z") {
  act(() => lastOnEvent()({ topic, payload, received_at }));
}

describe("DeviceMqttTester", () => {
  beforeEach(() => {
    listen.mockReset().mockReturnValue(() => undefined);
    publish.mockReset().mockResolvedValue({ topic: COMMANDS, payload: SENT });
  });

  it("starts paused, so a busy device does not flood the list", () => {
    renderTester(true, false);
    expect(listen).not.toHaveBeenCalled();
    expect(screen.getByText("Paused")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Start listening" }));
    expect(listen).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Listening")).toBeInTheDocument();
  });

  it("listens on the device's events once started and shows what arrives once", async () => {
    renderTester();
    expect(listen).toHaveBeenCalledWith(
      "t",
      "org",
      `devices/${DEVICE}/events`,
      expect.any(Function),
      expect.any(Function),
    );
    emit(`devices/${DEVICE}/events`, '{"hello":"from device"}');
    emit(`devices/${DEVICE}/events`, '{"hello":"from device"}');
    expect(await screen.findAllByText("↓ From device")).toHaveLength(1);
    expect(screen.getByText(/"hello": "from device"/, { selector: "pre" })).toBeInTheDocument();
  });

  it("shows a send itself when the stream does not carry commands", async () => {
    renderTester();
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(screen.getByText("↑ To device")).toBeInTheDocument());
    expect(publish).toHaveBeenCalledWith("t", "org", { topic: COMMANDS, payload: SENT });
  });

  it("on everything, labels commands as to the device and shows a send once", async () => {
    renderTester();
    fireEvent.change(screen.getByLabelText("Topic"), { target: { value: "#" } });
    expect(listen).toHaveBeenLastCalledWith(
      "t",
      "org",
      `devices/${DEVICE}/#`,
      expect.any(Function),
      expect.any(Function),
    );
    // The echo can come back before the publish call returns.
    emit(COMMANDS, SENT);
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(publish).toHaveBeenCalled());
    emit(COMMANDS, '{"type":"ping","command_id":"c1"}', "2026-12-23T10:00:01Z");
    await waitFor(() => expect(screen.getAllByText("↑ To device")).toHaveLength(2));
    expect(screen.queryByText("↓ From device")).toBeNull();
  });

  it("starts a fresh list when it listens again, since the server replays recent messages", () => {
    const stop = vi.fn();
    listen.mockReturnValue(stop);
    renderTester();
    emit(`devices/${DEVICE}/events`, "one");
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(stop).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Paused")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Start listening" }));
    emit(`devices/${DEVICE}/events`, "one");
    expect(screen.getAllByText("↓ From device")).toHaveLength(1);
  });

  it("hides sending for read-only members", () => {
    renderTester(false);
    expect(screen.queryByText("Send to device")).toBeNull();
    expect(screen.getByText("Receive from device")).toBeInTheDocument();
  });
});
