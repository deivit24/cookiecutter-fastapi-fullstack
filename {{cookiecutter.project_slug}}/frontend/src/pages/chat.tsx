import { useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import {
  api,
  ApiError,
  openDocument,
  stream,
  type ChatEvent,
  type Citation,
  type ChatMessage,
  type Conversation,
  type ConversationDetail,
  type ModelList,
  type Page,
  type Workspace,
} from "../api";
import { Link, useNavigate } from "react-router";
import { citationLabel, Markdown } from "../markdown";
import { useWorkspaces } from "../queries";

const TITLE_RETRY_MS = 3000; // titles are written by a background task after the first reply

type Streaming = { conversationId: string; assistantId: string | null; abort: AbortController };

export function Chat({ conversationId }: { conversationId: string | null }) {
  const navigate = useNavigate();
  const workspaces = useWorkspaces().data ?? [];
  // New chats: the workspace picked in the composer ("" = none). Existing ones: theirs.
  const [workspaceId, setWorkspaceId] = useState("");
  // Search the workspace's documents for each message (sent as `use_kb`).
  const [useKb, setUseKb] = useState(true);
  const [conversationWorkspace, setConversationWorkspace] = useState<string | null>(null);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [models, setModels] = useState<ModelList | null>(null);
  const [model, setModel] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [streaming, setStreamingState] = useState<Streaming | null>(null);
  const streamingRef = useRef<Streaming | null>(null); // the same, for effects and callbacks
  // A conversation created by the first send: its messages are already on screen.
  const justCreated = useRef<string | null>(null);

  const setStreaming = (next: Streaming | null) => {
    streamingRef.current = next;
    setStreamingState(next);
  };

  const loadConversations = useCallback(
    () =>
      api<Page<Conversation>>("/conversations?limit=100").then(
        (page) => {
          setConversations(page.items);
          return page.items;
        },
        (e: Error) => {
          setError(e.message);
          return [];
        },
      ),
    [],
  );

  // Closing the stream (leaving the page, opening another conversation) cancels the reply on
  // the server, which keeps the text written so far.
  useEffect(() => () => streamingRef.current?.abort.abort(), []);

  useEffect(() => {
    loadConversations();
    api<ModelList>("/models").then(
      (list) => {
        setModels(list);
        setModel((current) => current || list.default);
      },
      (e: Error) => setError(`Could not load models: ${e.message}`),
    );
  }, [loadConversations]);

  useEffect(() => {
    setError(null);
    const current = streamingRef.current;
    if (current && current.conversationId !== conversationId) current.abort.abort();
    if (conversationId === null) {
      setMessages([]);
      setConversationWorkspace(null);
      return;
    }
    if (justCreated.current === conversationId) return;
    let stale = false;
    api<ConversationDetail>(`/conversations/${conversationId}`).then(
      (detail) => {
        if (stale) return;
        setMessages(detail.messages);
        setModel(detail.model);
        setConversationWorkspace(detail.workspace_id);
      },
      (e: Error) => {
        if (stale) return;
        setError(e instanceof ApiError && e.status === 404 ? "Conversation not found" : e.message);
      },
    );
    return () => {
      stale = true;
    };
  }, [conversationId]);

  const patchMessage = (id: string, change: (m: ChatMessage) => Partial<ChatMessage>) =>
    setMessages((list) => list.map((m) => (m.id === id ? { ...m, ...change(m) } : m)));

  async function send(content: string) {
    setError(null);
    let id = conversationId;
    if (id === null) {
      const created = await api<Conversation>("/conversations", {
        method: "POST",
        json: { model, workspace_id: workspaceId || null },
      });
      id = created.id;
      setConversationWorkspace(created.workspace_id);
      justCreated.current = id;
      setConversations((list) => [created, ...list]);
      navigate(`/c/${id}`);
    }
    // Placeholders until the server sends the real ids in `message.created`.
    let userId = `local-user-${Date.now()}`;
    let assistantId = `local-assistant-${Date.now()}`;
    const now = new Date().toISOString();
    setMessages((list) => [
      ...list,
      draft(userId, "user", content, "complete", now),
      draft(assistantId, "assistant", "", "streaming", now),
    ]);
    const abort = new AbortController();
    setStreaming({ conversationId: id, assistantId: null, abort });
    let finished = false;
    try {
      const events = stream<ChatEvent>(`/conversations/${id}/messages`, {
        json: { content, model, use_kb: useKb },
        signal: abort.signal,
      });
      for await (const { event, data } of events) {
        if (event === "message.created") {
          const [oldUser, oldAssistant] = [userId, assistantId];
          [userId, assistantId] = [data.user_message_id, data.assistant_message_id];
          patchMessage(oldUser, () => ({ id: userId }));
          patchMessage(oldAssistant, () => ({ id: assistantId }));
          setStreaming({ conversationId: id, assistantId, abort });
        } else if (event === "retrieval") {
          patchMessage(assistantId, () =>
            data.status === "ok"
              ? { citations: data.citations }
              : { notice: data.message ?? "The knowledge base could not be searched" },
          );
        } else if (event === "delta") {
          patchMessage(assistantId, (m) => ({ content: m.content + data.text }));
        } else if (event === "usage") {
          patchMessage(assistantId, () => data);
        } else if (event === "done") {
          finished = true;
          patchMessage(assistantId, () => ({ status: data.status }));
        } else if (event === "error") {
          finished = true;
          patchMessage(assistantId, () => ({ status: "error", error: data.message }));
        }
      }
      if (!finished) patchMessage(assistantId, () => ({ status: "cancelled" }));
    } catch (e) {
      if (abort.signal.aborted) {
        patchMessage(assistantId, () => ({ status: "cancelled" }));
      } else {
        // Refused before streaming (404, 413, 429...): nothing was saved, so drop the drafts.
        setMessages((list) => list.filter((m) => m.id !== userId && m.id !== assistantId));
        setError((e as Error).message);
      }
    } finally {
      setStreaming(null);
      justCreated.current = null;
      const fresh = await loadConversations();
      if (!fresh.find((c) => c.id === id)?.title) setTimeout(loadConversations, TITLE_RETRY_MS);
    }
  }

  // A workspace's default model becomes the pick for a new chat in it.
  function pickWorkspace(id: string) {
    setWorkspaceId(id);
    const chosen = workspaces.find((w) => w.id === id);
    if (chosen?.default_model) setModel(chosen.default_model);
    else if (models) setModel(models.default);
  }

  async function stop() {
    const current = streamingRef.current;
    if (!current) return;
    if (!current.assistantId) {
      current.abort.abort(); // not started yet: hanging up is enough
      return;
    }
    // Ask the server (works with several API replicas); the stream then ends with `done`.
    const { conversationId: cid, assistantId } = current;
    await api(`/conversations/${cid}/messages/${assistantId}/stop`, { method: "POST" }).catch(
      () => current.abort.abort(),
    );
  }

  const cite = (citation: Citation) =>
    openDocument(citation.document_id, citation.page).catch((e: Error) => setError(e.message));

  async function remove(conversation: Conversation) {
    if (!window.confirm(`Delete "${conversation.title ?? "New conversation"}"?`)) return;
    await api(`/conversations/${conversation.id}`, { method: "DELETE" }).catch((e: Error) =>
      setError(e.message),
    );
    setConversations((list) => list.filter((c) => c.id !== conversation.id));
    if (conversation.id === conversationId) navigate("/");
  }

  return (
    <div className="chat">
      <aside className="sidebar">
        <button onClick={() => navigate("/")} disabled={streaming !== null}>
          New chat
        </button>
        <nav>
          {conversations.map((c) => (
            <div
              key={c.id}
              className={c.id === conversationId ? "conversation active" : "conversation"}
            >
              <Link to={`/c/${c.id}`}>{c.title ?? "New conversation"}</Link>
              <button className="link" title="Delete" onClick={() => remove(c)}>
                ×
              </button>
            </div>
          ))}
        </nav>
      </aside>
      <section className="thread">
        <Messages messages={messages} onCite={cite} />
        {error && <p className="error">{error}</p>}
        <Composer
          models={models?.models ?? []}
          model={model}
          onModel={setModel}
          workspaces={workspaces}
          workspaceId={conversationId === null ? workspaceId : (conversationWorkspace ?? "")}
          onWorkspace={conversationId === null ? (id) => pickWorkspace(id) : null}
          useKb={useKb}
          onUseKb={setUseKb}
          streaming={streaming !== null}
          onSend={send}
          onStop={stop}
        />
      </section>
    </div>
  );
}

function draft(
  id: string,
  role: "user" | "assistant",
  content: string,
  status: ChatMessage["status"],
  created_at: string,
): ChatMessage {
  return {
    id,
    role,
    content,
    status,
    created_at,
    model: null,
    prompt_tokens: null,
    completion_tokens: null,
    cost_usd: null,
    latency_ms: null,
    error: null,
    citations: null,
  };
}

function Messages(props: { messages: ChatMessage[]; onCite: (citation: Citation) => void }) {
  const { messages, onCite } = props;
  const end = useRef<HTMLDivElement>(null);
  const last = messages.at(-1);
  // Braces matter: an effect may only return a cleanup function, and Chrome's scrollIntoView
  // returns a Promise, which React would later try to call (a blank page).
  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [messages.length, last?.content]);

  if (messages.length === 0) {
    return <div className="messages empty muted">Ask anything to start a conversation.</div>;
  }
  return (
    <div className="messages">
      {messages.map((m) => (
        <article key={m.id} className={`message ${m.role}`} title={usage(m)}>
          {m.notice && <div className="note muted">{m.notice}. Answered without your documents.</div>}
          <div className="content">
            {m.role === "assistant" && m.content ? (
              <Markdown text={m.content} citations={m.citations} onCite={onCite} />
            ) : (
              m.content || (m.status === "streaming" ? <span className="muted">…</span> : null)
            )}
          </div>
          {m.role === "assistant" && <Sources citations={m.citations} onCite={onCite} />}
          {m.status === "cancelled" && <div className="note muted">Stopped</div>}
          {m.status === "error" && <div className="note error">{m.error ?? "The reply failed"}</div>}
        </article>
      ))}
      <div ref={end} />
    </div>
  );
}

// The passages the reply was given, numbered as it cites them.
function Sources(props: { citations: Citation[] | null; onCite: (citation: Citation) => void }) {
  const { citations, onCite } = props;
  if (!citations || citations.length === 0) return null;
  return (
    <ol className="sources">
      {citations.map((c) => (
        <li key={c.n}>
          <button type="button" className="link" onClick={() => onCite(c)}>
            <span className="cite">{c.n}</span> {citationLabel(c)}
          </button>
        </li>
      ))}
    </ol>
  );
}

function usage(m: ChatMessage): string | undefined {
  if (m.role !== "assistant" || m.completion_tokens === null) return undefined;
  const cost = m.cost_usd === null ? "" : ` · $${m.cost_usd.toFixed(4)}`;
  return `${m.model ?? ""} · ${m.prompt_tokens} in / ${m.completion_tokens} out${cost}`;
}

type ComposerProps = {
  models: string[];
  model: string;
  onModel: (model: string) => void;
  workspaces: Workspace[];
  workspaceId: string;
  // Only a new chat picks its workspace; an existing one just shows it.
  onWorkspace: ((id: string) => void) | null;
  useKb: boolean;
  onUseKb: (on: boolean) => void;
  streaming: boolean;
  onSend: (content: string) => Promise<void>;
  onStop: () => void;
};

function Composer(props: ComposerProps) {
  const { models, model, onModel, workspaces, workspaceId, onWorkspace, useKb, onUseKb } = props;
  const { streaming, onSend, onStop } = props;
  const [text, setText] = useState("");

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    const content = text.trim();
    if (!content || streaming) return;
    setText("");
    onSend(content).catch(() => setText(content));
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) submit(event); // Shift+Enter: new line
  };

  // The conversation's model may not be listed (e.g. removed from the proxy): keep it selectable.
  const options = model && !models.includes(model) ? [model, ...models] : models;
  return (
    <form className="composer" onSubmit={submit}>
      <textarea
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={onKeyDown}
        placeholder="Message"
        rows={3}
        autoFocus
      />
      <div className="row">
        <div className="pickers">
          <select value={model} onChange={(e) => onModel(e.target.value)} disabled={streaming}>
            {options.map((m) => (
              <option key={m}>{m}</option>
            ))}
          </select>
          <WorkspacePicker
            workspaces={workspaces}
            value={workspaceId}
            onChange={onWorkspace}
            disabled={streaming}
          />
          {workspaceId && (
            <label className="toggle" title="Search this workspace's documents for each message">
              <input
                type="checkbox"
                checked={useKb}
                onChange={(e) => onUseKb(e.target.checked)}
                disabled={streaming}
              />
              Knowledge base
            </label>
          )}
        </div>
        {streaming ? (
          <button type="button" className="secondary" onClick={onStop}>
            Stop
          </button>
        ) : (
          <button type="submit" disabled={!text.trim()}>
            Send
          </button>
        )}
      </div>
    </form>
  );
}

// Which workspace a chat belongs to: its system prompt and default model apply, and its
// documents are searched for each message while the knowledge-base toggle is on.
function WorkspacePicker(props: {
  workspaces: Workspace[];
  value: string;
  onChange: ((id: string) => void) | null;
  disabled: boolean;
}) {
  const { workspaces, value, onChange, disabled } = props;
  if (onChange === null) {
    const name = workspaces.find((w) => w.id === value)?.name;
    return name ? <span className="muted">Workspace: {name}</span> : null;
  }
  return (
    <select
      value={value}
      onChange={(e) => onChange(e.target.value)}
      disabled={disabled}
      title="Workspace"
    >
      <option value="">No workspace</option>
      {workspaces.map((w) => (
        <option key={w.id} value={w.id}>
          {w.name}
        </option>
      ))}
    </select>
  );
}
