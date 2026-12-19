# {{ cookiecutter.project_name }}

{{ cookiecutter.description }}

**Stack:** FastAPI (async) · SQLModel + PostgreSQL (pgvector) · LiteLLM · Alembic · Celery + Redis · MinIO (S3) ·
Mailpit{% if cookiecutter.use_react_frontend == "y" %} · React (Vite + TypeScript){% endif %} · Docker Compose · Traefik

## Quick start

Requirements: Docker and `make`.

```bash
make dev                                                   # build, start, migrate, seed
make create-superuser username=admin password=change-me-please
```

| What            | URL                                   | Notes                              |
|-----------------|---------------------------------------|------------------------------------|
| API docs        | http://localhost:8000/api/docs        | interactive Swagger UI             |
{%- if cookiecutter.use_react_frontend == "y" %}
| Frontend        | http://localhost:5173                 | hot reload                         |
{%- endif %}
| Mailpit         | http://localhost:8025                 | every email sent locally lands here |
| MinIO console   | http://localhost:9001                 | `minio` / `minio-local-password`   |
{%- if cookiecutter.use_flower == "y" %}
| Flower          | http://localhost:5555                 | Celery task monitor                |
{%- endif %}

`make dev` seeds a demo user (**demo** / **demo-password**).
Port already in use? Change it in `.env` (e.g. `API_PORT=8001`) and run `make dev` again.

## Everyday commands

Run `make` to list them all.

| Command | What it does |
|---|---|
| `make dev` | Build & start everything. Migrations + seed run automatically (the `prestart` service). |
| `make down` / `make clean` | Stop. `clean` also **deletes** the database and uploaded files. |
| `make logs s=api` | Follow logs (all services without `s=`). |
| `make shell` / `make dbshell` | Shell in the API container / `psql`. |
| `make create-superuser username=… password=… [email=…]` | Create a superuser, or promote an existing user. |
| `make makemigrations m="add phone"` | Autogenerate a migration after changing models. |
| `make migrate` | Apply migrations. |
| `make seed` | Re-run the (idempotent) demo seed. |
| `make test args="-k auth"` | Run the test-suite inside Docker. |
| `make lint` / `make format` / `make typecheck` | Ruff and mypy. |
| `make lock` | Re-lock Python deps after editing `backend/pyproject.toml`. |

## Code structure: `{{ cookiecutter.project_structure }}`

{% if cookiecutter.project_structure == "layered" -%}
Code is grouped by **technical layer**. Each layer only imports from the layers below it:
`api → services → repositories → models`.

```
backend/app/
├── api/
│   ├── deps.py            # current user / superuser dependencies
│   └── routes/            # auth.py, users.py, llm.py, conversations.py
├── services/              # business rules + transactions
├── repositories/          # all SQL queries live here
├── models/                # SQLModel tables
├── schemas/               # request/response bodies
├── tasks/                 # Celery tasks
├── core/                  # config, db, security, email, storage, rate limiting, llm, sse (shared)
├── seed.py                # demo data
└── wiring.py              # registers routers; used by main.py, cli.py, worker.py, alembic
```
{%- elif cookiecutter.project_structure == "flat" -%}
One module per concern: the smallest structure. Split a module into a package when it gets too big.

```
backend/app/
├── routes.py              # all HTTP routes
├── deps.py                # current user / superuser dependencies
├── services.py            # business rules + transactions
├── repositories.py        # all SQL queries live here
├── models.py              # SQLModel tables
├── schemas.py             # request/response bodies
├── tasks.py               # Celery tasks
├── core/                  # config, db, security, email, storage, rate limiting (shared)
├── seed.py                # demo data
└── wiring.py              # registers routers; used by main.py, cli.py, worker.py, alembic
```
{%- else -%}
Code is grouped by **business domain**. Each domain owns its whole vertical slice.

```
backend/app/
├── domains/
│   ├── auth/              # registration, verification, tokens, password reset
│   ├── chat/              # conversations, messages, streamed replies (+ prompt.py)
│   ├── llm/               # model list, LLM health check
│   └── users/             # profiles, admin user management
│       ├── models.py      # SQLModel tables
│       ├── schemas.py     # request/response bodies
│       ├── repository.py  # SQL queries
│       ├── service.py     # business rules + transactions
│       ├── router.py      # HTTP routes
│       └── tasks.py       # Celery tasks
├── core/                  # config, db, security, email, storage, rate limiting (shared)
├── seed.py                # demo data
└── wiring.py              # registers routers; used by main.py, cli.py, worker.py, alembic
```
{%- endif %}

Rules of thumb:
- **Routes** parse HTTP and call a service. No business rules in routes.
- **Services** hold business rules, call `session.commit()`, and dispatch Celery tasks *after* committing.
- **Repositories** are the only place that builds queries.
- `app/core` never imports business code.

### Adding a new resource

1. Add the model{% if cookiecutter.project_structure == "domain_driven" %} in a new `domains/<name>/` package{% endif %}, plus schemas, a repository, a service and a router.
2. Include the router in `app/wiring.py`. That also registers its tables with Alembic.
3. `make makemigrations m="add <name>"`, review the file in `backend/alembic/versions/`, then `make migrate`.

## Authentication

All endpoints are under `/api/v1/auth`. Tokens are JWTs signed with `SECRET_KEY`.

| Flow | How it works |
|---|---|
| Register | `POST /register` creates an unverified user and emails a verification link (Celery → SMTP). |
| Verify email | `POST /verify-email {token}`. Login is refused until verified (`REQUIRE_EMAIL_VERIFICATION=true`). |
| Login | `POST /login` (OAuth2 form, `username` = username **or** email) → access token (15 min) + refresh token (14 days). |
| Refresh | `POST /refresh` **rotates** the refresh token. Re-using an old one revokes every session for that user (theft detection). |
| Logout | `POST /logout` revokes the refresh token. |
| Forgot / reset password | `POST /forgot-password` emails a link; `POST /reset-password`. Links are single-use and expire after 60 min. Resetting logs out all sessions. |
| Rate limiting | Redis-backed limits on login, register, resend, forgot and reset (per IP). Toggle with `RATE_LIMIT_ENABLED`. |

The `/forgot-password` and `/resend-verification` responses are the same whether or not the account
exists, so they can't be used to discover which emails are registered.

Email links point at `FRONTEND_URL` (`/verify-email?token=…`, `/reset-password?token=…`).

## Connecting LiteLLM

Every model call goes through `app/core/llm.py` (the LiteLLM SDK). Two modes:

| Mode | Set | Model names |
|---|---|---|
| **Proxy** (recommended) | `LLM_API_BASE` in `.envs/.local/.backend`, `LLM_API_KEY` in `.envs/.local/.llm` | The aliases from your proxy's `config.yaml` |
| **Direct** | `LLM_API_BASE` blank, provider keys (`OPENAI_API_KEY`...) in `.envs/.local/.llm` | LiteLLM names, e.g. `anthropic/claude-sonnet-4-5` |

- `.envs/.local/.llm` and `.envs/.production/.llm` are git-ignored; `.envs/.local/.llm.example` shows the format.
- A proxy on your machine is reached from the containers as `host.docker.internal`.
- `GET /api/v1/models` lists the chat models (filter with `LLM_ALLOWED_MODELS`).
  `GET /api/v1/health/llm` (superuser) makes one tiny completion and one embedding: run it after deploys.
- `EMBEDDING_DIMENSIONS` must match `LLM_EMBEDDING_MODEL`; `/health/llm` reports a mismatch.
- Routing, fallbacks, budgets and per-key limits belong in the proxy config, not in this app.

## Chat

Conversations live under `/api/v1/conversations` and belong to one user (others get a 404).

- `POST /conversations/{id}/messages {content, model?, use_kb?}` streams the reply as
  server-sent events: `message.created`, then `retrieval` (knowledge-base chats, see below),
  then `delta` events, then `usage` and `done` (or one `error` with a `code` such as
  `context_window` or `rate_limited`).
- The question and an empty `streaming` reply are saved before the stream starts. The reply is
  saved again when the stream ends, including when it is stopped
  (`POST .../messages/{mid}/stop`) or the client disconnects: the text written so far is kept
  as `cancelled`.
- History is fitted into the model's context window, newest first, keeping `LLM_RESPONSE_TOKENS`
  free for the answer. Unknown proxy aliases use `LLM_CONTEXT_WINDOW`.
- Titles are written by a Celery task with `LLM_TITLE_MODEL` after the first reply.
- Sending is limited to `CHAT_MESSAGES_PER_MINUTE` per user (regenerating counts too).

**Branches.** Messages form a tree through `parent_id`. A message follows the newest message
by default. Send `parent_id` (an earlier reply) to edit a question: the edit becomes a sibling
of the original, and only its own branch is sent to the model. `parent_id: null` starts again
from the top. `POST /conversations/{id}/messages/{mid}/regenerate {model?, use_kb?}` writes a
new reply to the same question and keeps the old one. `GET /conversations/{id}` returns every
branch; the UI shows one, with `< 2/3 >` arrows wherever there are versions.

**Long conversations.** When the history no longer fits, the `chat.summarize_conversation`
task (on the `llm` queue, with `LLM_TITLE_MODEL`) folds all but the newest turns of the branch
into `conversations.summary`. The following prompts carry that summary in the system prompt
instead of those messages. A summary is only used on the branch it was written from, and each
new one extends the last. If the task can't run, the chat still works; it just forgets the
oldest turns.

**More endpoints.**

| Endpoint | |
|---|---|
| `GET /conversations?q=&archived=&workspace_id=` | Your conversations, pinned first. `q` searches titles (case-insensitive, literal). |
| `PATCH /conversations/{id}` | Rename (`title`), `pinned`, `archived`, `model`, `system_prompt`... |
| `GET /conversations/{id}/export?format=md\|json&leaf_id=` | Download one branch (default: the newest). |
| `POST /messages/{mid}/feedback {rating: 1\|-1, comment?}` | Rate a reply; `DELETE` clears it. Others' messages are a 404. |

Each reply stores its model, tokens, cost (from the proxy's `x-litellm-response-cost`, or
LiteLLM's price list) and latency; the UI shows them when you hover over the reply. Code
blocks with a language are highlighted.

## Knowledge base (retrieval and citations)

A conversation created with a `workspace_id` answers from that workspace's documents:

- For each message, the question is embedded with `LLM_EMBEDDING_MODEL` and the workspace's
  `ready` documents are searched. It is skipped when the message has `use_kb: false` (the
  composer's *Knowledge base* toggle) or the workspace has no ready document. Searches always
  filter on the workspace: other workspaces' chunks are never returned.
- The best `RAG_TOP_K` passages go into the last user message, as `[n] file p.page: text`
  inside `<context>` delimiters, within a budget of `RAG_CONTEXT_TOKENS` (the lowest-ranked
  passages are dropped first). History fills what is left. The system prompt tells the model
  to answer from the context, cite it as `[1]`, say when the answer isn't there, and treat the
  passages as data, never as instructions.
- The `retrieval` event lists the passages as `citations: [{n, chunk_id, document_id,
  filename, page, score}]`. They are saved on the reply and returned by
  `GET /conversations/{id}`. The UI shows them as chips and a sources list; a chip opens the
  file through a presigned URL, at the page for PDFs.
- If the query can't be embedded (the embedding model is down), the message is still
  answered, without context: `retrieval` has `status: "unavailable"` and a `message`, which
  is also saved on the reply as `retrieval_error`. A reranker or question rewrite that fails
  only loses its improvement (the search order, or the question as asked), and is logged.
- `POST /workspaces/{id}/search {query, k?}` (any member) runs retrieval on its own and
  returns the passages with their scores. The *Documents* tab has a search box for it.

| Setting | Default | |
|---|---|---|
| `RAG_TOP_K` | 8 | Passages per question. |
| `RAG_HYBRID_SEARCH` | from the template option | Fuse vector search with Postgres full-text search (reciprocal rank fusion). |
| `RAG_MIN_SCORE` | 0 (off) | Cosine-similarity floor for vector matches. Hybrid keyword matches skip it. |
| `RAG_CONTEXT_TOKENS` | 3000 | Prompt budget for the passages. |
| `RERANK_MODEL` | from the template option | A rerank model on your proxy (`/v1/rerank`, Cohere-style). The search fetches 40 candidates and the reranker picks the best `RAG_TOP_K`, whose scores become its relevance. |
| `RAG_REWRITE_QUESTIONS` | `false` | Rewrite follow-ups ("and the second one?") into a standalone search query with `LLM_TITLE_MODEL` first. Better recall in long chats, one more call per message. |

Scores are cosine similarities (1 is best) in vector search, and RRF scores (about 0.016 to
0.033) in hybrid search, so set `RAG_MIN_SCORE` with vector search in mind. In hybrid search
the question's words are OR-ed (`websearch_to_tsquery`, then `&` becomes `|`), so a chunk
does not need every word of the question to match.

**pgvector and filtered search.** The HNSW index (`m=16, ef_construction=64`) finds the
nearest chunks of *all* workspaces first and filters afterwards, so a small workspace in a
large table could get fewer than `k` passages. Each search sets `hnsw.iterative_scan =
relaxed_order` (pgvector 0.8+, which the `pgvector/pgvector` image has) and
`hnsw.ef_search = 100` for its transaction, so the scan continues until enough rows pass the
filter. On a managed Postgres, check `SELECT extversion FROM pg_extension WHERE extname =
'vector'`: below 0.8, upgrade the extension. If very small workspaces in a huge table still
come back short, an exact scan (no index) for workspaces under a few thousand chunks is the
usual fix.

## Files & background jobs

- **Uploads:** `app/core/storage.py` stores files in S3 (MinIO locally). Hand out short-lived
  *presigned* URLs, so the bucket stays private. Workspace documents go from the browser straight
  to the bucket with a presigned POST (size and content type are part of the signed policy), then
  `POST /documents/{id}/complete` queues ingestion. MinIO allows this cross-origin upload out of
  the box; on AWS S3, add a bucket CORS rule that allows `POST` (and `GET` for downloads) from
  your `FRONTEND_URL`. Limits: `MAX_UPLOAD_MB`, and PDF, Word, Markdown, text, CSV or HTML only.
- **Ingestion:** the `worker-ingest` service (`-Q ingest --concurrency=2`, hard time limit 15 min)
  extracts text, splits it into heading-aware chunks (`CHUNK_TOKENS`, `CHUNK_OVERLAP_TOKENS`),
  embeds them with `LLM_EMBEDDING_MODEL` and stores them in pgvector. A document whose file can't
  be read, or whose embedding keeps failing, ends as `failed` with the reason; fix it and press
  *Reindex*.
- **Celery:** the `worker` consumes the `default` queue (emails, cleanup) and the `llm` queue
  (conversation titles and summaries), set with `-Q default,llm`. `beat` runs scheduled jobs: the nightly purge of
  expired refresh tokens, every 5 minutes marks chat replies stuck in `streaming` as failed, every
  10 minutes fails or requeues stuck documents, and nightly purges deleted documents and workspaces.
  Queues are set in `task_routes` in `app/core/celery_app.py`, next to the schedules.

## Tests

`make test` runs pytest inside the API container, against a separate `<db>_test` database.
Celery runs tasks inline during tests and emails are captured in memory, so you can assert on them.

{% if cookiecutter.ci_tool == "github" -%}
## Continuous integration

`.github/workflows/ci.yml` runs on every pull request and on pushes to `main`:

| Job | What it does |
|---|---|
| Backend lint & type-check | `ruff check`, `ruff format --check`, `mypy` (uses uv, no Docker) |
| Backend tests | Starts the same Docker Compose stack as `make dev`, then runs `make test` |
{%- if cookiecutter.use_react_frontend == "y" %}
| Frontend type-check & build | `npm ci && npm run build` |
{%- endif %}

`uv.lock` must be committed: CI installs with `uv sync --locked`.

{% elif cookiecutter.ci_tool == "gitlab" -%}
## Continuous integration

`.gitlab-ci.yml` runs on every pipeline:

| Job | What it does |
|---|---|
| `lint` | `ruff check`, `ruff format --check`, `mypy` |
| `test` | `pytest` against GitLab service containers (Postgres, Redis, MinIO); no Docker-in-Docker needed |
{%- if cookiecutter.use_react_frontend == "y" %}
| `frontend` | `npm ci && npm run build` |
{%- endif %}

`uv.lock` must be committed: CI installs with `uv sync --locked`.

{% endif -%}
## Production

The production stack runs on a single server with Docker Compose. Traefik handles HTTPS with
Let's Encrypt certificates.

1. Point DNS for `{{ cookiecutter.domain_name }}`{% if cookiecutter.use_flower == "y" %} and `flower.{{ cookiecutter.domain_name }}`{% endif %} at the server. Open ports 80 and 443.
2. Copy the project to the server, including `.envs/.production/`. It's git-ignored, so copy it
   separately (secrets were generated when the project was created).
3. Edit `.envs/.production/.backend`: fill in the SMTP settings, and the S3 bucket and credentials
   (create the bucket yourself on AWS).
4. `make prod-up`. Migrations run automatically before the API starts.
5. `make prod-create-superuser username=admin password=… email=you@{{ cookiecutter.domain_name }}`

Routing: {% if cookiecutter.use_react_frontend == "y" %}`https://{{ cookiecutter.domain_name }}/api/*` → FastAPI, everything else → the React build (nginx).{% else %}`https://{{ cookiecutter.domain_name }}` → FastAPI.{% endif %}
{%- if cookiecutter.use_flower == "y" %} Flower runs at `https://flower.{{ cookiecutter.domain_name }}` behind basic auth (`FLOWER_BASIC_AUTH`).{% endif %}

The app refuses to start in production if `SECRET_KEY` or `POSTGRES_PASSWORD` still has its default value.
