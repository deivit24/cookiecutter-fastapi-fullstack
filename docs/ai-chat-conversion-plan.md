# Ideas for later

Possible next steps for the AI chat app this template generates. The conversion plan (phases
0–6) is finished; it and its notes are in the git history of this file.

- **Chat file attachments** (separate from the knowledge base): files attached to one conversation
  and passed to vision or file-capable models through LiteLLM's content parts.
- **Tools and agents:** LiteLLM's tool calling is the same across providers. A first tool could be
  `search_workspace(query)`, letting the model decide when to retrieve instead of always retrieving.
- **MCP client support:** connect workspaces to MCP servers.
- **Sharing:** read-only share links for conversations, and team-visible conversations inside a
  workspace.
- **Observability:**
  - With the proxy, Langfuse or OpenTelemetry callbacks are configured in the proxy.
  - Without the proxy, set `litellm.success_callback = ["langfuse"]`.
  - Also add structured logs with `conversation_id` and `message_id`.
- **Quotas:** a per-user monthly token or cost cap, enforced in the app from the `messages.cost_usd`
  sums, or delegated to LiteLLM virtual keys (one key per user or workspace).
- **Admin page** (superusers): usage by user and model, failed documents, stuck tasks.
- **Connectors:** sync a workspace from Google Drive, Notion, S3 prefixes or URLs, as Celery beat
  jobs that reuse the ingest pipeline.
- **Evals:** a small retrieval eval set per workspace (question, expected document) to catch
  regressions when chunking or embedding settings change.
- **Message content search:** `?q=` searches titles only. Content search needs a GIN index on
  `to_tsvector(messages.content)` and a choice of text search config, since chats aren't
  always English.
- **Smaller gaps in the chat:** remember the chosen branch across reloads (today the newest
  shows), show or clear a conversation's summary, a conversation's total cost, and rerank cost
  (LiteLLM reports 0 for proxy reranks).
- **Feedback review:** an admin view of the 👍/👎 ratings and comments.
- **`make prod-reembed`:** a shortcut for the production half of switching the embedding model
  (today the README gives the `compose.prod.yml` command).
