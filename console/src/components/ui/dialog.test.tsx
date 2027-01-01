import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { Dialog } from "./dialog";
import { Sheet } from "./sheet";

it("keeps the focus inside, also with Shift+Tab right after opening", () => {
  render(
    <Dialog title="Settings" onClose={() => {}}>
      <button type="button">Last</button>
    </Dialog>,
  );
  expect(screen.getByRole("dialog")).toHaveFocus();
  fireEvent.keyDown(document.activeElement!, { key: "Tab", shiftKey: true });
  expect(screen.getByRole("button", { name: "Last" })).toHaveFocus();
  fireEvent.keyDown(document.activeElement!, { key: "Tab" });
  expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
});

it("keeps a sheet open on Escape while it is busy, or to empty a search field", () => {
  const onClose = vi.fn();
  const sheet = (busy: boolean) => (
    <Sheet title="Install" busy={busy} onClose={onClose}>
      <input type="search" aria-label="Search" defaultValue="pi" />
    </Sheet>
  );
  const { rerender } = render(sheet(true));
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  rerender(sheet(false));
  fireEvent.keyDown(screen.getByLabelText("Search"), { key: "Escape" });
  expect(onClose).not.toHaveBeenCalled();
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  expect(onClose).toHaveBeenCalledTimes(1);
});
