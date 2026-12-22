import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUp, History, Plus, Sparkles, Trash2, X } from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";

import {
  askAssistant,
  createConversation,
  deleteConversation,
  getConversation,
  listConversations,
  type AnswerEvent,
  type AssistantMessage,
  type Conversation,
} from "@/api/assistant";
import { ApiError } from "@/api/http";
import { useAuth } from "@/auth/AuthContext";
import { ActionCard } from "@/components/assistant/ActionCard";
import { ConnectionState } from "@/components/assistant/ConnectionState";
import { Markdown } from "@/components/assistant/Markdown";
import { OneTimeSecretDialog } from "@/components/fleet/OneTimeSecretDialog";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const EXAMPLES = [
  {
    title: "Get started",
    questions: [
      "How do I add a device?",
      "How do I create an artifact?",
      "How do I deploy software to my devices?",
      "What is an artifact?",
    ],
  },
  {
    title: "Your devices",
    questions: [
      "How many devices do we have?",
      "Which devices are offline?",
      "Which alerts are firing now?",
    ],
  },
  {
    title: "Change something",
    questions: ["Alert me when a device's CPU is over 80%"],
  },
];

/** Paths the API accepts as context. Others, such as an artifact's encoded name, are left out. */
const PAGE = /^\/[A-Za-z0-9/_.-]{0,299}$/;

/** The answer so far: its text, or what the assistant does before it writes. */
type Progress = { text: string; doing: string };
const THINKING: Progress = { text: "", doing: "Thinking…" };

function advance(progress: Progress, event: AnswerEvent): Progress {
  if (event.type === "text") return { ...progress, text: progress.text + event.text };
  if (!event.name) return THINKING;
  const doing = event.change ? "Preparing a change…" : `Looking at ${toolLabel(event.name)}…`;
  return { text: "", doing };
}

type Asked = { content: string; before: number };

type Props = {
  organizationId: string;
  /** False: no provider key yet. Only shown to people who can add one. */
  available: boolean;
  /** Whether the AI provider answered last time. Null: not asked yet. */
  connected: boolean | null;
  open: boolean;
  onClose: () => void;
};

/** The side panel of Meteora, the AI assistant. It stays mounted while closed, so an answer is not lost. */
export function AskAiPanel({ organizationId, available, connected, open, onClose }: Props) {
  const { token } = useAuth();
  const { pathname } = useLocation();
  const queryClient = useQueryClient();
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const [draft, setDraft] = useState("");
  const [created, setCreated] = useState<{ title: string; secret: string } | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const end = useRef<HTMLDivElement>(null);
  // False while the person has scrolled up to read.
  const atEnd = useRef(true);
  const [progress, setProgress] = useState(THINKING);

  // With the token: the next person to sign in must not see these from the cache.
  const conversationsKey = ["assistant-conversations", token, organizationId];
  const conversationKey = (id: string | null) => [
    "assistant-conversation",
    token,
    organizationId,
    id,
  ];
  const conversation = useQuery({
    queryKey: conversationKey(conversationId),
    queryFn: () => getConversation(token!, organizationId, conversationId!),
    enabled: Boolean(token && conversationId),
    // Being answered in another tab.
    refetchInterval: (query) =>
      query.state.data?.busy && !isGone(query.state.error) ? 3000 : false,
  });

  const ask = useMutation({
    onMutate: () => setProgress(THINKING),
    mutationFn: async ({ content }: Asked) => {
      let id = conversationId;
      if (!id) {
        const created = await createConversation(token!, organizationId);
        id = created.id;
        queryClient.setQueryData<Conversation>(conversationKey(id), {
          ...created,
          busy: false,
          messages: [],
        });
        setConversationId(id);
      }
      const answer = await askAssistant(
        token!,
        organizationId,
        id,
        { content, page: PAGE.test(pathname) ? pathname : undefined },
        (event) => setProgress((now) => advance(now, event)),
      );
      return { id, messages: answer.messages };
    },
    onSuccess: async ({ id, messages }) => {
      // A refetch that began while the question was open must not overwrite the answer.
      await queryClient.cancelQueries({ queryKey: conversationKey(id) });
      queryClient.setQueryData<Conversation>(conversationKey(id), (old) => {
        if (!old) return old;
        const added = new Set(messages.map((message) => message.id));
        return {
          ...old,
          busy: false,
          messages: [...old.messages.filter((message) => !added.has(message.id)), ...messages],
        };
      });
      if (!queryClient.getQueryData(conversationKey(id))) {
        void queryClient.invalidateQueries({ queryKey: conversationKey(id) });
      }
      void queryClient.invalidateQueries({ queryKey: conversationsKey });
    },
    // A lost connection does not stop the server: it may still be answering, or have answered.
    onError: () =>
      queryClient.invalidateQueries({
        queryKey: ["assistant-conversation", token, organizationId],
      }),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ["assistant-status", organizationId] });
      // The settings page shows the same state.
      void queryClient.invalidateQueries({ queryKey: ["assistant-settings", organizationId] });
    },
  });

  const messages = conversation.data?.messages ?? [];
  const gone = isGone(conversation.error);
  const waiting = ask.isPending || Boolean(conversation.data?.busy && !gone);
  const failed =
    ask.isError &&
    !waiting &&
    !messages
      .slice(ask.variables.before)
      .some((message) => message.role === "user" && message.content === ask.variables.content);

  useEffect(() => {
    if (open && available && !showHistory) input.current?.focus();
  }, [open, available, showHistory]);

  useEffect(() => {
    atEnd.current = true;
  }, [open, showHistory, conversationId]);

  useEffect(() => {
    if (open && !showHistory && atEnd.current) end.current?.scrollIntoView?.({ block: "end" });
  }, [open, showHistory, conversationId, messages.length, waiting, failed, progress.text]);

  function send(content: string) {
    const question = content.trim();
    if (!question || waiting) return;
    setDraft("");
    atEnd.current = true;
    ask.mutate({ content: question, before: messages.length });
  }

  function show(id: string | null) {
    ask.reset();
    setConversationId(id);
    setShowHistory(false);
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // Enter also ends a word in Chinese or Japanese input: that must not send. Safari says so with 229.
    const composing = event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229;
    if (event.key === "Enter" && !event.shiftKey && !composing) {
      event.preventDefault();
      send(draft);
    }
  }

  // Outside the panel: closing that must not lose it.
  const secretDialog = created && (
    <OneTimeSecretDialog
      title={created.title}
      description="Copy it now. For security it will not be shown again."
      secret={created.secret}
      onClose={() => setCreated(null)}
    />
  );
  if (!open) return secretDialog;

  return (
    <>
      {secretDialog}
      <aside
        aria-label="Meteora"
        className="fixed inset-y-0 right-0 z-40 flex w-full flex-col border-l border-border bg-background shadow-xl sm:w-[26rem]"
        onKeyDown={(event) => event.key === "Escape" && onClose()}
        onClick={(event) => {
          // On a phone the panel covers the page that a link opens.
          const link = (event.target as Element).closest('a:not([target="_blank"])');
          if (link && window.innerWidth < 640) onClose();
        }}
      >
        <div className="flex items-center gap-1 border-b border-border px-4 py-3">
          <Sparkles className="size-4 shrink-0 text-link" aria-hidden />
          <h2 className="pl-1 font-semibold">Meteora</h2>
          <div className="mr-auto pl-2">
            {available && <ConnectionState connected={connected} />}
          </div>
          {available && (
            <>
              <IconButton label="New chat" disabled={ask.isPending} onClick={() => show(null)}>
                <Plus className="size-4" aria-hidden />
              </IconButton>
              <IconButton
                label="Earlier chats"
                pressed={showHistory}
                disabled={ask.isPending}
                onClick={() => setShowHistory((shown) => !shown)}
              >
                <History className="size-4" aria-hidden />
              </IconButton>
            </>
          )}
          <IconButton label="Close Meteora" onClick={onClose}>
            <X className="size-4" aria-hidden />
          </IconButton>
        </div>

        {!available ? (
          <div className="space-y-3 p-4 text-sm">
            <p>
              Meteora is the AI assistant of MeteorCloud. It answers questions about your devices,
              alerts and deployments, and prepares changes for you to confirm. It needs an API key
              of an AI provider first.
            </p>
            <Button asChild size="sm">
              <Link to={`/organizations/${organizationId}/assistant`}>Set up Meteora</Link>
            </Button>
          </div>
        ) : showHistory ? (
          <ConversationList
            organizationId={organizationId}
            current={conversationId}
            onOpen={show}
            onDeleted={(id) => id === conversationId && setConversationId(null)}
          />
        ) : (
          <>
            <div
              onScroll={({ currentTarget: box }) => {
                atEnd.current = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
              }}
              className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4"
              role="log"
              aria-label="Conversation"
            >
              {conversation.isError && (!messages.length || gone) && (
                <p role="alert" className="text-sm text-destructive">
                  {messageOf(conversation.error)}
                </p>
              )}
              {conversationId && conversation.isPending && (
                <p className="text-sm text-muted-foreground">Loading…</p>
              )}
              {!messages.length &&
                !waiting &&
                !conversation.isLoading &&
                !conversation.isError &&
                !failed && <Welcome onPick={send} />}
              {messages.map((message) => (
                <Message key={message.id} message={message}>
                  {message.actions.map((action) => (
                    <ActionCard
                      key={action.id}
                      organizationId={organizationId}
                      queryKey={conversationKey(conversationId)}
                      action={action}
                      onSecret={(title, secret) => setCreated({ title, secret })}
                    />
                  ))}
                </Message>
              ))}
              {ask.isPending && <Question text={ask.variables.content} />}
              {ask.isPending && progress.text ? (
                // Busy: a screen reader reads the finished answer, not every piece.
                <div aria-busy="true" aria-live="off">
                  <Markdown text={progress.text} />
                </div>
              ) : (
                waiting && (
                  <p className="animate-pulse text-sm text-muted-foreground" role="status">
                    {ask.isPending ? progress.doing : THINKING.doing}
                  </p>
                )
              )}
              {failed && (
                <>
                  <Question text={ask.variables.content} />
                  <div className="space-y-2">
                    <p role="alert" className="text-sm text-destructive">
                      {messageOf(ask.error)}
                    </p>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => send(ask.variables.content)}
                    >
                      Try again
                    </Button>
                  </div>
                </>
              )}
              <div ref={end} />
            </div>
            <form
              className="border-t border-border p-3"
              onSubmit={(event) => {
                event.preventDefault();
                send(draft);
              }}
            >
              <div className="flex items-end gap-2">
                <textarea
                  ref={input}
                  aria-label="Your question"
                  className="max-h-40 min-h-11 flex-1 resize-none rounded-md border border-input bg-field px-3 py-2 text-sm [field-sizing:content] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  rows={1}
                  maxLength={4000}
                  placeholder="Ask, or describe a change"
                  value={draft}
                  onChange={(event) => setDraft(event.target.value)}
                  onKeyDown={onKeyDown}
                />
                <Button
                  type="submit"
                  aria-label="Send"
                  className="h-11 px-3"
                  disabled={!draft.trim() || waiting}
                >
                  <ArrowUp className="size-4" aria-hidden />
                </Button>
              </div>
              <p className="mt-2 text-xs text-muted-foreground">
                Answers can be wrong. Questions and the data they need go to your
                organization&apos;s AI provider.
              </p>
            </form>
          </>
        )}
      </aside>
    </>
  );
}

/** Deleted elsewhere, or no longer allowed. */
function isGone(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 404 || error.status === 403);
}

function messageOf(error: unknown): string {
  return error instanceof ApiError
    ? error.message
    : "The answer did not arrive. Check your connection and try again.";
}

function IconButton({
  label,
  pressed,
  ...props
}: { label: string; pressed?: boolean } & React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      className="px-2"
      aria-label={label}
      title={label}
      aria-pressed={pressed}
      {...props}
    />
  );
}

function Welcome({ onPick }: { onPick: (question: string) => void }) {
  return (
    <div className="space-y-3">
      <p className="text-sm text-muted-foreground">
        Hi, I&apos;m Meteora. Ask me about your devices, alerts and deployments, or how something
        works. I can also prepare changes, such as an alert rule: nothing happens until you confirm.
      </p>
      {EXAMPLES.map(({ title, questions }) => (
        <section key={title} className="space-y-2">
          <h3 className="text-xs font-medium text-muted-foreground">{title}</h3>
          <ul className="space-y-2">
            {questions.map((question) => (
              <li key={question}>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="w-full justify-start font-normal"
                  onClick={() => onPick(question)}
                >
                  {question}
                </Button>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

function Question({ text }: { text: string }) {
  return (
    <p className="ml-auto w-fit max-w-[85%] whitespace-pre-wrap break-words rounded-lg bg-secondary px-3 py-2 text-sm">
      {text}
    </p>
  );
}

function Message({ message, children }: { message: AssistantMessage; children?: ReactNode }) {
  if (message.role === "user") return <Question text={message.content} />;
  return (
    <div className="space-y-2">
      <Markdown text={message.content} />
      {children}
      {message.tools.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Looked at: {message.tools.map(toolLabel).join(", ")}
        </p>
      )}
    </div>
  );
}

/** "list_device_groups" as "device groups". */
function toolLabel(name: string): string {
  if (name === "who_am_i") return "your role";
  return name.replace(/^(list|get|find|search)_/, "").replace(/_/g, " ");
}

function ConversationList({
  organizationId,
  current,
  onOpen,
  onDeleted,
}: {
  organizationId: string;
  current: string | null;
  onOpen: (id: string) => void;
  onDeleted: (id: string) => void;
}) {
  const { token } = useAuth();
  const queryClient = useQueryClient();
  const queryKey = ["assistant-conversations", token, organizationId];
  const conversations = useQuery({
    queryKey,
    queryFn: () => listConversations(token!, organizationId),
  });
  const remove = useMutation({
    mutationFn: (id: string) => deleteConversation(token!, organizationId, id),
    onSuccess: (_result, id) => {
      onDeleted(id);
      return queryClient.invalidateQueries({ queryKey });
    },
  });

  const error = conversations.error ?? remove.error;
  return (
    <div className="min-h-0 flex-1 overflow-y-auto p-2">
      {error && (
        <p role="alert" className="p-2 text-sm text-destructive">
          {messageOf(error)}
        </p>
      )}
      {conversations.isPending && <p className="p-2 text-sm text-muted-foreground">Loading…</p>}
      {conversations.data?.length === 0 && (
        <p className="p-2 text-sm text-muted-foreground">No earlier chats.</p>
      )}
      <ul>
        {conversations.data?.map((item) => (
          <li key={item.id} className="flex items-center gap-1">
            <button
              type="button"
              className={cn(
                "min-w-0 flex-1 rounded-md px-3 py-2 text-left hover:bg-secondary",
                item.id === current && "bg-secondary",
              )}
              onClick={() => onOpen(item.id)}
            >
              <span className="block truncate text-sm">{item.title}</span>
              <span className="text-xs text-muted-foreground">
                {new Date(item.updated_at).toLocaleString()}
              </span>
            </button>
            <IconButton
              label={`Delete ${item.title}`}
              disabled={remove.isPending}
              onClick={() => remove.mutate(item.id)}
            >
              <Trash2 className="size-4" aria-hidden />
            </IconButton>
          </li>
        ))}
      </ul>
    </div>
  );
}
