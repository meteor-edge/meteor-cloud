import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import type { StackService } from "@/lib/stackCompose";

import { StackServiceForm } from "./StackServiceForm";

it("keeps an empty entrypoint, and drops a command that is cleared", () => {
  const service: StackService = { name: "a", image: "a:1", entrypoint: [], command: ["run"] };
  const onChange = vi.fn();
  render(
    <StackServiceForm
      service={service}
      index={0}
      otherServices={[]}
      imageOptions={[]}
      onChange={onChange}
      onRemove={() => {}}
    />,
  );
  fireEvent.change(screen.getByLabelText("Command"), { target: { value: "" } });
  expect(onChange).toHaveBeenLastCalledWith({ name: "a", image: "a:1", entrypoint: [] });
});
