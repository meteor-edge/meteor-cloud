import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "@/api/assistant";
import { ApiError } from "@/api/http";
import { AskAiPanel } from "@/components/assistant/AskAiPanel";
import { Markdown } from "@/components/assistant/Markdown";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "test-token" }) }));
vi.mock("@/api/assistant", () => ({
  askAssistant: vi.fn(),
  createConversation: vi.fn(),
  decideAction: vi.fn(),
  deleteConversation: vi.fn(),
  getConversation: vi.fn(),
  listConversations: vi.fn(),
}));

const at = "2026-12-22T12:00:00Z";
const summary = { id: "c1", title: "", created_at: at, updated_at: at };
const question = (id: string, content: string): api.AssistantMessage => ({
  id,
  role: "user",
  content,
  tools: [],
  actions: [],
  created_at: at,
});
const answer = (id: string, content: string, tools: string[] = []): api.AssistantMessage => ({
  ...question(id, content),
  role: "assistant",
  tools,
});

function renderPanel(
  props: Partial<React.ComponentProps<typeof AskAiPanel>> = {},
  path = "/organizations/org-1/devices/d-1",
) {
  const onClose = vi.fn();
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={[path]}>
        <AskAiPanel
          organizationId="org-1"
          available
          connected={null}
          open
          onClose={onClose}
          {...props}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { onClose, user: userEvent.setup() };
}

const card: api.AssistantAction = {
  id: "a1",
  title: "Create rule “Hot CPU”",
  fields: [{ label: "Alert when", value: "CPU above 85, for 5 minutes" }],
  danger: false,
  status: "pending",
  error: null,
  path: null,
  note: null,
  secret: null,
  expires_at: at,
};

async function openWithCard(user: ReturnType<typeof userEvent.setup>, action = card) {
  vi.mocked(api.getConversation).mockResolvedValue({
    ...summary,
    busy: false,
    messages: [question("1", "Warn me"), { ...answer("2", "Please confirm."), actions: [action] }],
  });
  await user.click(screen.getByRole("button", { name: "Earlier chats" }));
  await user.click(await screen.findByRole("button", { name: /^Old question/ }));
  return within(await screen.findByRole("region", { name: action.title }));
}

describe("proposed changes", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.listConversations).mockResolvedValue([{ ...summary, title: "Old question" }]);
  });

  it("runs a change only after Confirm, then links to it", async () => {
    vi.mocked(api.decideAction).mockResolvedValue({ ...card, status: "done", path: "/rules/r1" });
    const { user } = renderPanel();
    const view = await openWithCard(user);
    expect(view.getByText("CPU above 85, for 5 minutes")).toBeInTheDocument();
    expect(api.decideAction).not.toHaveBeenCalled();

    await user.click(view.getByRole("button", { name: "Confirm" }));
    expect(await view.findByRole("status")).toHaveTextContent("Done");
    expect(api.decideAction).toHaveBeenCalledWith("test-token", "org-1", "a1", "confirm");
    expect(view.getByRole("link", { name: "Open" })).toHaveAttribute(
      "href",
      "/organizations/org-1/rules/r1",
    );
    expect(view.queryByRole("button")).not.toBeInTheDocument();
  });

  it("cancels", async () => {
    vi.mocked(api.decideAction).mockResolvedValue({ ...card, status: "cancelled" });
    const { user } = renderPanel();
    const view = await openWithCard(user);
    await user.click(view.getByRole("button", { name: "Cancel" }));
    expect(await view.findByRole("status")).toHaveTextContent("Cancelled");
    expect(api.decideAction).toHaveBeenCalledWith("test-token", "org-1", "a1", "cancel");
  });

  it("shows a new token once, also when the card is gone by then", async () => {
    let finish: (value: api.AssistantAction) => void = () => {};
    vi.mocked(api.decideAction).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    const { user } = renderPanel();
    const view = await openWithCard(user);
    await user.click(view.getByRole("button", { name: "Confirm" }));
    await user.click(screen.getByRole("button", { name: "New chat" }));
    finish({ ...card, status: "done", secret: "rt_once" });
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText("rt_once")).toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: "Done" }));
    expect(screen.queryByText("rt_once")).not.toBeInTheDocument();
  });

  it("says which part was not done", async () => {
    const { user } = renderPanel();
    const view = await openWithCard(user, { ...card, status: "done", note: "1 not moved: gone" });
    expect(view.getByRole("status")).toHaveTextContent("Done. 1 not moved: gone");
  });

  it("says why a change was refused", async () => {
    vi.mocked(api.decideAction).mockResolvedValue({
      ...card,
      status: "failed",
      error: "The rule was changed in the meantime.",
    });
    const { user } = renderPanel();
    const view = await openWithCard(user);
    await user.click(view.getByRole("button", { name: "Confirm" }));
    expect(await view.findByRole("status")).toHaveTextContent(
      "Not done: The rule was changed in the meantime.",
    );
  });

  it("shows what the server knows when a card was already decided or is too old", async () => {
    vi.mocked(api.decideAction).mockRejectedValue(
      new ApiError(409, "action_expired", "This proposal is too old."),
    );
    const { user } = renderPanel();
    const view = await openWithCard(user);
    vi.mocked(api.getConversation).mockResolvedValue({
      ...summary,
      busy: false,
      messages: [{ ...answer("2", "x"), actions: [{ ...card, status: "expired" }] }],
    });
    await user.click(view.getByRole("button", { name: "Confirm" }));
    expect(await view.findByRole("status")).toHaveTextContent("Too old to confirm");
    expect(view.getByRole("alert")).toHaveTextContent("This proposal is too old.");
    expect(view.queryByRole("button", { name: "Confirm" })).not.toBeInTheDocument();
  });
});

describe("AskAiPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.createConversation).mockResolvedValue(summary);
    vi.mocked(api.getConversation).mockResolvedValue({ ...summary, busy: false, messages: [] });
    vi.mocked(api.listConversations).mockResolvedValue([{ ...summary, title: "Old question" }]);
    vi.mocked(api.deleteConversation).mockResolvedValue(undefined);
  });

  it("asks, shows the answer and continues the same conversation", async () => {
    let finish: (value: { messages: api.AssistantMessage[] }) => void = () => {};
    vi.mocked(api.askAssistant).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    const { user } = renderPanel();
    await user.type(screen.getByLabelText("Your question"), "How many devices?{Enter}");

    expect(await screen.findByRole("status")).toHaveTextContent("Thinking");
    expect(screen.getByText("How many devices?")).toBeInTheDocument();
    expect(screen.getByLabelText("Your question")).toHaveValue("");
    await waitFor(() =>
      expect(api.askAssistant).toHaveBeenCalledWith(
        "test-token",
        "org-1",
        "c1",
        {
          content: "How many devices?",
          page: "/organizations/org-1/devices/d-1",
        },
        expect.any(Function),
      ),
    );

    finish({
      messages: [
        question("1", "How many devices?"),
        answer("2", "You have **12** devices.", ["fleet_summary", "list_devices"]),
      ],
    });
    expect((await screen.findByText("12")).tagName).toBe("STRONG");
    expect(screen.getByText("Looked at: fleet summary, devices")).toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.getAllByText("How many devices?")).toHaveLength(1);

    vi.mocked(api.askAssistant).mockResolvedValueOnce({
      messages: [question("3", "And online?"), answer("4", "Ten.")],
    });
    await user.type(screen.getByLabelText("Your question"), "And online?{Enter}");
    expect(await screen.findByText("Ten.")).toBeInTheDocument();
    expect(api.createConversation).toHaveBeenCalledTimes(1);
  });

  it("shows the answer while it is written", async () => {
    let finish: (value: { messages: api.AssistantMessage[] }) => void = () => {};
    vi.mocked(api.askAssistant).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    const { user } = renderPanel();
    await user.type(screen.getByLabelText("Your question"), "How many devices?{Enter}");
    await waitFor(() => expect(api.askAssistant).toHaveBeenCalled());
    const report = vi.mocked(api.askAssistant).mock.calls[0]![4];

    act(() => report({ type: "text", text: "Let me look." }));
    expect(screen.getByText("Let me look.")).toBeInTheDocument();
    act(() => report({ type: "tool", name: "list_device_groups", change: false }));
    expect(screen.getByRole("status")).toHaveTextContent("Looking at device groups…");
    expect(screen.queryByText("Let me look.")).not.toBeInTheDocument();
    act(() => report({ type: "tool", name: "create_rule", change: true }));
    expect(screen.getByRole("status")).toHaveTextContent("Preparing a change…");
    act(() => report({ type: "text", text: "You have " }));
    act(() => report({ type: "text", text: "**12**." }));
    expect(screen.getByText("12").tagName).toBe("STRONG");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();

    // Scrolled up to read: the rest, and the end of the answer, must not move it.
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    const box = screen.getByRole("log");
    act(() => report({ type: "text", text: " More" }));
    expect(scroll).toHaveBeenCalledTimes(1);
    Object.defineProperty(box, "scrollHeight", { value: 1000, configurable: true });
    fireEvent.scroll(box);
    act(() => report({ type: "text", text: " text." }));

    finish({ messages: [question("1", "How many devices?"), answer("2", "You have **12**.")] });
    await waitFor(() => expect(screen.getAllByText("How many devices?")).toHaveLength(1));
    expect(screen.getAllByText("12")).toHaveLength(1);
    expect(scroll).toHaveBeenCalledTimes(1);
    Reflect.deleteProperty(Element.prototype, "scrollIntoView");
  });

  it("keeps a failed question to try again, and what was typed since", async () => {
    vi.mocked(api.askAssistant).mockRejectedValueOnce(
      new ApiError(429, "assistant_budget_exhausted", "No tokens left today."),
    );
    const { user } = renderPanel();
    await user.click(screen.getByRole("button", { name: "Which alerts are firing now?" }));
    await user.type(screen.getByLabelText("Your question"), "and the");
    expect(await screen.findByRole("alert")).toHaveTextContent("No tokens left today.");
    expect(screen.getByText("Which alerts are firing now?")).toBeInTheDocument();

    vi.mocked(api.askAssistant).mockResolvedValueOnce({
      messages: [question("1", "Which alerts are firing now?"), answer("2", "None.")],
    });
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("None.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("finds the answer when only the connection was lost", async () => {
    vi.mocked(api.askAssistant).mockRejectedValueOnce(new TypeError("Failed to fetch"));
    vi.mocked(api.getConversation).mockResolvedValue({
      ...summary,
      busy: false,
      messages: [question("1", "How many?"), answer("2", "Twelve.")],
    });
    const { user } = renderPanel();
    await user.type(screen.getByLabelText("Your question"), "How many?{Enter}");
    expect(await screen.findByText("Twelve.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows an answer even if the conversation could not be loaded", async () => {
    vi.mocked(api.getConversation).mockRejectedValueOnce(new ApiError(502, "x", "Bad gateway"));
    const { user } = renderPanel();
    await user.click(screen.getByRole("button", { name: "Earlier chats" }));
    await user.click(await screen.findByText("Old question"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Bad gateway");
    const messages = [question("1", "Hi"), answer("2", "Hello.")];
    vi.mocked(api.getConversation).mockResolvedValue({ ...summary, busy: false, messages });
    vi.mocked(api.askAssistant).mockResolvedValueOnce({ messages });
    await user.type(screen.getByLabelText("Your question"), "Hi{Enter}");
    expect(await screen.findByText("Hello.")).toBeInTheDocument();
  });

  it("leaves out a page the API would refuse", async () => {
    vi.mocked(api.askAssistant).mockResolvedValueOnce({ messages: [] });
    const { user } = renderPanel({}, "/organizations/org-1/artifacts/container/acme%2Fapp");
    await user.type(screen.getByLabelText("Your question"), "Hi{Enter}");
    await waitFor(() =>
      expect(api.askAssistant).toHaveBeenCalledWith(
        "test-token",
        "org-1",
        "c1",
        {
          content: "Hi",
          page: undefined,
        },
        expect.any(Function),
      ),
    );
  });

  it("starts a new line with Shift+Enter and sends nothing empty", async () => {
    const { user } = renderPanel();
    const input = screen.getByLabelText("Your question");
    await user.type(input, "{Enter}");
    await user.type(input, "a{Shift>}{Enter}{/Shift}b");
    expect(input).toHaveValue("a\nb");
    expect(api.askAssistant).not.toHaveBeenCalled();
  });

  it("opens and deletes earlier chats", async () => {
    vi.mocked(api.getConversation).mockResolvedValue({
      ...summary,
      title: "Old question",
      busy: false,
      messages: [question("1", "Old question"), answer("2", "Old answer")],
    });
    const { user } = renderPanel();
    await user.click(screen.getByRole("button", { name: "Earlier chats" }));
    await user.click(await screen.findByText("Old question"));
    expect(await screen.findByText("Old answer")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Earlier chats" }));
    await user.click(await screen.findByRole("button", { name: "Delete Old question" }));
    await waitFor(() =>
      expect(api.deleteConversation).toHaveBeenCalledWith("test-token", "org-1", "c1"),
    );
    // The open conversation is gone, so the panel starts again.
    await user.click(screen.getByRole("button", { name: "Earlier chats" }));
    expect(screen.queryByText("Old answer")).not.toBeInTheDocument();
    expect(screen.getByText("How do I add a device?")).toBeInTheDocument();
  });

  it.each([
    [true, "Connected"],
    [false, "Not connected"],
  ])("says whether the provider answers: %s", (connected, shown) => {
    renderPanel({ connected });
    expect(screen.getByText(shown)).toBeInTheDocument();
  });

  it("points an admin to the settings when there is no key", async () => {
    renderPanel({ available: false });
    expect(screen.getByRole("link", { name: "Set up Meteora" })).toHaveAttribute(
      "href",
      "/organizations/org-1/assistant",
    );
    expect(screen.queryByLabelText("Your question")).not.toBeInTheDocument();
  });

  it("closes with Escape", async () => {
    const { user, onClose } = renderPanel();
    await user.type(screen.getByLabelText("Your question"), "{Escape}");
    expect(onClose).toHaveBeenCalled();
  });
});

describe("Markdown", () => {
  const show = (text: string) =>
    render(
      <MemoryRouter>
        <Markdown text={text} />
      </MemoryRouter>,
    ).container;

  it("renders what models write", () => {
    const box = show(
      "## Steps\n\n1. Open `Devices`\n2. **Add**\n\n| Name | CPU |\n|---|---|\n| a &amp; b | 5 |\n\n```\nsudo x < y\n```",
    );
    expect(box.querySelectorAll("ol > li")).toHaveLength(2);
    expect(within(box).getByText("Devices").tagName).toBe("CODE");
    expect(within(box).getByRole("cell", { name: "a & b" })).toBeInTheDocument();
    expect(box.querySelector("pre")).toHaveTextContent("sudo x < y");
  });

  it("never runs HTML, loads images or links elsewhere", () => {
    const box = show(
      '<img src=x onerror="alert(1)"> <script>alert(1)</script>\n\n![pic](https://evil.example/?d=1) [here](https://evil.example/?d=2) [js](javascript:alert(1)) [slashes](//evil.example)',
    );
    expect(box.querySelector("img, script, a")).toBeNull();
    expect(box).toHaveTextContent("<script>");
  });

  it("is not fooled by .. in a link", () => {
    const box = show(
      "[a](https://github.com/meteor-edge/meteor-cloud/../../evil/repo) [b](/docs/../api/v1/x) [c](https://github.com@evil.example/meteor-edge/meteor-cloud/)",
    );
    expect(box.querySelector("a")).toBeNull();
  });

  it("shows text it cannot parse", () => {
    const stuck = ">".repeat(8000);
    expect(show(stuck)).toHaveTextContent(stuck.slice(0, 100));
  });

  it("links to console pages and docs", () => {
    show(
      "[pump](/organizations/o/devices/d) [guide](/docs/fleet/devices.md#add) [c](https://github.com/meteor-edge/meteor-cloud/blob/master/contracts/a.md)",
    );
    expect(screen.getByRole("link", { name: "pump" })).not.toHaveAttribute("target");
    expect(screen.getByRole("link", { name: "guide" })).toHaveAttribute("target", "_blank");
    expect(screen.getByRole("link", { name: "c" })).toBeInTheDocument();
  });
});
