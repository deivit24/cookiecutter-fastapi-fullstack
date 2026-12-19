# cookiecutter-fastapi-fullstack

A [cookiecutter](https://github.com/cookiecutter/cookiecutter) template for production-ready
FastAPI projects, in the spirit of
[cookiecutter-django](https://github.com/cookiecutter/cookiecutter-django).

```bash
cookiecutter https://github.com/deivit24/cookiecutter-fastapi-fullstack
cd my_fastapi_project
make dev
make create-superuser username=admin password=change-me-please
```

## What you get

| Area | Choice |
|---|---|
| API | FastAPI, fully async |
| Database | PostgreSQL with pgvector, SQLModel (async, asyncpg), Alembic migrations |
| Auth | Built-in JWT auth (PyJWT + pwdlib/argon2): registration, email verification, login by username or email, rotating refresh tokens with reuse detection, logout, password reset, change password, Redis rate limiting |
| Background jobs | Celery worker + beat on Redis, optional Flower dashboard |
| Files | S3 via boto3: MinIO locally, AWS S3 (or any S3-compatible store) in production; presigned URLs |
| Email | Sent through Celery; Mailpit catches every email locally |
| AI chat | Provider-agnostic through LiteLLM (your proxy, or providers directly): streamed replies (SSE) with stop, edit and regenerate branches, rolling summaries of long chats, titles, export (Markdown/JSON), feedback, per-reply tokens and cost |
| Knowledge base | Workspaces with members and invites; documents uploaded straight to S3, ingested by a Celery worker into pgvector; vector or hybrid search, optional reranker and question rewriting, cited answers |
| Frontend (optional) | React + Vite + TypeScript: chat with branches, citations and code highlighting; conversation search, pin, rename, archive; workspaces and documents; login, sign-up, email verification, password reset |
| Starter resources | users, workspaces, documents, conversations |
| Local dev | `make dev`: one command, hot reload everywhere, auto-migrate and seed |
| Production | Docker Compose + Traefik with automatic Let's Encrypt HTTPS |
| Quality | pytest suite that runs against all three code structures, ruff, mypy, uv |
| CI (optional) | GitHub Actions or GitLab CI: lint + type-check, tests, frontend build |

## Options

| Option | Values | |
|---|---|---|
| `project_name` | free text | |
| `project_slug` | derived | Python-safe name used for the database, images... |
| `project_structure` | `layered` · `flat` · `domain_driven` | How the backend code is organized (see below). |
| `use_react_frontend` | `y` · `n` | `n` gives an API-only project. |
| `use_flower` | `y` · `n` | Celery monitoring UI. |
| `ci_tool` | `github` · `gitlab` · `none` | Pipeline that lints and runs the tests. |
| `python_version` | `3.14` · `3.13` | |
| `postgres_version` | `17` · `16` | |
| `litellm_base_url` | URL or blank | Your LiteLLM proxy; blank calls providers directly. The API key is asked for after generation and never stored in the replay file. |
| `default_chat_model`, `title_model` | model names | Chat model, and the cheap one for titles, summaries and question rewriting. |
| `embedding_model`, `embedding_dimensions` | model name, integer | Must match; `detect_embedding_dimensions=y` checks it against the endpoint. |
| `use_hybrid_search` | `y` · `n` | Fuse vector search with Postgres full-text search. |
| `use_reranker`, `rerank_model` | `n` · `y`, model name | Rerank retrieved passages (`RERANK_MODEL`). |
| `max_upload_mb` | integer | Document upload limit. |
| `domain_name`, `author_*` | | Used for Traefik routes, Let's Encrypt and email defaults. |

### Code structures

All three share `app/core/` (config, db, security, email, storage, Celery, rate limiting), `main.py`,
`cli.py`, `worker.py`, Alembic and the test-suite. They differ only in how the business code is arranged:

```
layered                     flat                  domain_driven
app/api/routes/*.py         app/routes.py         app/domains/auth/{models,schemas,repository,service,router,tasks}.py
app/api/deps.py             app/deps.py           app/domains/users/...
app/services/*.py           app/services.py
app/repositories/*.py       app/repositories.py
app/models/*.py             app/models.py
app/schemas/*.py            app/schemas.py
app/tasks/*.py              app/tasks.py
```

Each structure provides `app/wiring.py`, a small contract (`api_router`, `create_superuser`,
`seed_database`) that the shared code imports. That contract is why the shared code works with all three.

## Working on this template

```
cookiecutter.json
hooks/                      pre-gen validation; post-gen installs the chosen structure, fills secrets, runs uv lock
scripts/sync_structures.py  generates flat + domain_driven from layered
{{cookiecutter.project_slug}}/
├── backend/
│   ├── app/                shared code (core/, main.py, cli.py, worker.py)
│   └── _structures/        layered (source of truth), flat, domain_driven
└── ...
```

**Only edit business code in `_structures/layered/`**, then regenerate the other two:

```bash
uv run --with ruff python scripts/sync_structures.py
```

The script maps each layered file to its flat / domain-driven location, rewrites the imports
(with `ast`), merges files for the flat layout, and runs ruff to sort and check the result. When you
add a new layered file, add it to `MAPPING` in the script.

### Testing the template

Generate a project and run its checks (stop other stacks that use the same ports first, or edit
the generated `.env`):

```bash
cookiecutter --no-input . project_structure=domain_driven -o /tmp/gen
cd /tmp/gen/my_fastapi_project
make dev && make test && make lint && make typecheck
docker compose -f compose.prod.yml config -q && docker compose -f compose.prod.yml build
make clean
```

## Notes

- **MinIO image:** MinIO stopped publishing community images to Docker Hub in 2025. The local
  stack uses Chainguard's free `cgr.dev/chainguard/minio` build. Override it with
  `MINIO_IMAGE=...` in `.env`.
- **Tokens in the React app** are kept in `localStorage` for simplicity. For stricter XSS protection,
  move the refresh token to an HttpOnly cookie.
