import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import { Dialog } from "./dialog";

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
