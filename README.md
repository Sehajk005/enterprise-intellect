<!-- auto:header -->

# Enterprise Intellect

A multi-user assistant that answers questions over your company documents, with every answer grounded in and cited to the source material.

Organisations upload documents, members ask questions in chat, and answers come back only when the retrieved passages support them. Each organisation and user is isolated from the others by design. The project is under active development: authentication, admin sessions, the web app shell, admin document ingestion, chat history management, streamed cited answers, personal documents and the knowledge and document chat screens are in place.

[![CI](https://github.com/Sehajk005/enterprise-intellect/actions/workflows/ci.yml/badge.svg)](https://github.com/Sehajk005/enterprise-intellect/actions/workflows/ci.yml)
<!-- /auto:header -->

<!-- auto:features -->

## Features

Available today:

- FastAPI backend with versioned routes under `/api/v1`, a liveness endpoint (`/api/v1/ping`) and a dependency health endpoint (`/api/v1/health`, reports Postgres and Pinecone status and returns 503 when either is unreachable).
- Typed, validated configuration from environment variables, with clear start-up errors for missing or invalid values.
- Structured logging with per-request IDs, and a uniform JSON error format.
- Postgres schema for organisations, users, invites, refresh tokens, documents, chats, messages, usage and audit logs, managed with Alembic migrations that run automatically when the backend container starts.
- Tenant-scoped repository base class: every query is constrained by the caller's organisation and user.
- Argon2 password hashing.
- Email and password sign-in with short-lived JWT access tokens and a rotating refresh token kept in an HttpOnly cookie; reuse of a rotated refresh token revokes the whole session chain.
- Auth endpoints under `/api/v1/auth`: `login`, `refresh`, `me` (current user, organisation and role) and `logout`.
- Admin passkey: admins set a separate passkey (`POST /api/v1/admin/passkey`) and unlock an admin session with it (`POST /api/v1/admin/unlock`), which returns a short-lived admin token. Repeated wrong attempts lock the account for a configurable period, and unlock requests are rate limited. Admin console routes require an unlocked session.
- Invites: an unlocked admin creates a single-use invite code with a configurable expiry (`POST /api/v1/admin/invites`).
- Invite-based signup (`POST /api/v1/auth/signup`): a new user joins the inviting organisation with an invite code, email and a confirmed password. The role and organisation always come from the invite, never from the request.
- Server-side role resolution: the caller's role is read from the database on each request, never trusted from the token.
- Seed script that creates an organisation and its first admin, ingests a set of sample company documents (including a policy that is replaced by a newer version and a scanned PDF that is rejected as expected), and can add demo users across two organisations for isolation testing. Re-running skips documents already in the knowledge base.
- Seed reset that clears the seed organisations' vector namespaces and database rows.
- A frozen evaluation question set (answerable and not-found questions over the sample documents) with a test that validates its schema and source citations.
- React web app with sign-in, session restore through the refresh cookie, and route guards for signed-in and admin-only pages.
- App shell with a sidebar, account menu, light/dark/system theme switch, and a mode switch between the knowledge and documents views.
- Admin mode in the web app: a passkey dialog sets or unlocks an admin session, shows a session banner, and gives access to the admin console pages.
- Sign-up and invite screens in the web app, backed by the invite and signup endpoints.
- Embedding provider for Gemini (`gemini-embedding-2`) with batching, timeouts and retries, a Pinecone vector index with tenant namespaces, local file storage, and a background job runner, each behind an interface and selected by configuration.
- Usage logging of embedding calls per organisation and user.
- Document ingestion building blocks: upload validation that checks the real file type from magic bytes (PDF, DOCX, TXT) and a size limit, text parsers for each type with page numbers and heading detection, a clear rejection of scanned PDFs without a text layer, and storage of the extracted text. A structure-aware chunker splits extracted text along headings and paragraphs into token-sized, overlapping chunks that keep page and heading metadata.
- Knowledge-base document management for unlocked admins under `/api/v1/admin/documents`: upload (`POST`, accepted immediately and processed in the background), retry of a failed document (`POST /{id}/retry`) and delete (`DELETE /{id}`). Uploads are checked for type and size, rejected when identical to an existing document, and can replace an earlier version or be renamed when a name already exists.
- Admin documents page: a searchable, filterable (category and status), paginated table of knowledge-base documents (`GET /api/v1/admin/documents`) with status badges that refresh while documents are processing, an upload dialog with duplicate and rename handling, and per-row retry and delete with confirmation.
- Background ingestion: each uploaded document is parsed, chunked, embedded and written to the vector index, then marked ready. A failure removes any partial vectors and marks the document failed with a friendly message, so it can be retried.
- Start-up recovery: documents left mid-processing by a restart are detected when the backend starts and marked failed so they can be retried.
- Request bodies above the upload size limit are rejected early.
- Deleting a document removes its vectors, stored files and database row, and can be repeated safely if a step fails part-way.
- Audit log entries for document upload, replace, retry and delete.
- Chat history API under `/api/v1/chats` for signed-in users: list chats by mode (`GET /chats?mode=`), create a knowledge-base chat (`POST`), open a chat with its messages (`GET /{id}`), rename (`PATCH /{id}`) and delete (`DELETE /{id}`). Chats and messages are tenant-scoped, so users only ever see their own.
- Grounded answer engine: follow-up questions are rewritten using a token-budgeted history window, relevant chunks are retrieved from the organisation's vector namespace, a similarity gate returns a fixed "not found" reply when nothing is relevant, and answers are generated from versioned prompts with citations resolved to source documents and pages.
- Streamed chat answers: `POST /api/v1/chats/{id}/messages` takes a question and replies as a server-sent event stream (answer started, text tokens, then a final event with citations, or an error event). Ownership and conflict problems return plain JSON errors before any stream starts, and a client disconnect ends the turn cleanly.
- Knowledge chat screen: a chat history sidebar grouped by date with new, rename and delete, a composer, live streamed answers rendered as sanitised Markdown, citation lists linking answers to source documents and pages, retry for failed answers, and automatic chat titles from the first question.
- Personal documents for signed-in members: upload (`POST /api/v1/documents`, processed in the background with the same validation, duplicate and rename handling as the knowledge base) retry of a failed document (`POST /api/v1/documents/{id}/retry`) and delete (`DELETE /api/v1/documents/{id}`). Personal documents are private to their owner and kept in a separate vector namespace.
- Single-document answers: the answer engine can be scoped to one personal document, answering only from that document with its own "not found" reply, and returns a clear conflict error while the document is still being prepared.
- Document summaries and key points: `POST /api/v1/documents/{id}/summary` and `POST /api/v1/documents/{id}/key-points` generate a summary or a list of key points for a document in one model call over its full text. Results are cached with the prompt version and reused until regenerated (send `regenerate` to force a fresh one).
- Documents screen: members upload personal documents by button or drag and drop with duplicate and rename handling, see live processing status, retry or delete documents, open one to chat with it, and generate its summary and key points (`GET /api/v1/documents/{id}` returns a document with its cached results). Document chats have their own history sidebar.
- LLM provider for Gemini with streaming, timeouts and retries, behind an interface and selected by configuration.
- A `PROVIDERS=fake` mode with in-process fakes for tests and offline work (refused in production).
- Docker Compose stack for local development, and CI running lint, type checks and tests.

<!-- /auto:features -->

<!-- auto:stack -->

## Tech stack

| Layer           | Technology                                                                                  |
| --------------- | ------------------------------------------------------------------------------------------- |
| Backend         | Python 3.12, FastAPI, Pydantic v2                                                           |
| Database        | PostgreSQL 16, SQLAlchemy 2 (async), asyncpg, Alembic                                       |
| Auth primitives | argon2-cffi, PyJWT                                                                          |
| Frontend        | React 19, TypeScript (strict), Vite, React Router, TanStack Query, Tailwind CSS, shadcn/ui  |
| Tooling         | uv, Ruff, mypy, pytest, ESLint, Prettier, Vitest, pre-commit, Docker Compose                |
| Vectors and AI  | Pinecone serverless (vector index), Google Gemini (embeddings and answers via google-genai) |
| Parsing         | pypdf, python-docx                                                                          |

<!-- /auto:stack -->

<!-- auto:architecture -->

## Architecture

The browser talks to a FastAPI service under `/api/v1`. Routers validate input and call a single service; services use repositories for all data access, and every repository call is scoped to the caller's organisation and user. Postgres holds relational data today. Uploads return immediately and a background job parses, chunks and embeds each document into Pinecone. Pinecone (vectors) and Gemini (embeddings and answer generation) sit behind provider interfaces chosen by configuration. A retrieval and answer service rewrites the question, searches the vector index, applies a similarity gate and generates a cited answer; the chat endpoint streams its answer to the client as server-sent events, which the chat screen renders as they arrive.

```mermaid
flowchart LR
    Browser["React app (Vite)"] --> API["FastAPI /api/v1"]
    API --> PG[("PostgreSQL")]
    API --> Pinecone[("Pinecone")]
    API --> Gemini["Gemini embeddings and answers"]
```

<!-- /auto:architecture -->

<!-- auto:quickstart -->

## Getting started

### Prerequisites

- Docker with Compose v2
- Git
- For running tools outside Docker: Python 3.12 with [uv](https://docs.astral.sh/uv/), and Node.js 22 (see `.nvmrc`)

### Run the stack

```bash
git clone https://github.com/Sehajk005/enterprise-intellect.git
cd enterprise-intellect
cp .env.example .env
```

Edit `.env` and set the required values (see [Configuration](#configuration)): `GEMINI_API_KEY`, `PINECONE_API_KEY`, a `JWT_SECRET` of at least 32 characters, and a `SEED_ADMIN_PASSWORD`.

```bash
docker compose up -d
```

The backend applies database migrations on start. Then create the first organisation and admin:

```bash
docker compose exec backend python scripts/seed.py
```

The seed also creates the Pinecone index if it is missing and ingests the sample documents, so it needs valid `GEMINI_API_KEY` and `PINECONE_API_KEY` values. Add `--demo-users` for extra demo accounts in two organisations, and `--reset` to delete the seed organisations' vectors and database rows first (refused when `APP_ENV=production`).

| Service      | URL                                 |
| ------------ | ----------------------------------- |
| Frontend     | http://localhost:5173               |
| Backend API  | http://localhost:8000/api/v1/ping   |
| Health check | http://localhost:8000/api/v1/health |
| Postgres     | localhost:5434                      |

<!-- /auto:quickstart -->

<!-- auto:config -->

## Configuration

Configuration comes from environment variables; copy `.env.example` to `.env`. Variables without a default are required.

| Variable                                                                                                  | Required | Description                                                                                                |
| --------------------------------------------------------------------------------------------------------- | -------- | ---------------------------------------------------------------------------------------------------------- |
| `GEMINI_API_KEY`                                                                                          | yes      | Google AI Studio API key                                                                                   |
| `PINECONE_API_KEY`                                                                                        | yes      | Pinecone API key                                                                                           |
| `JWT_SECRET`                                                                                              | yes      | Token signing secret, at least 32 characters                                                               |
| `SEED_ADMIN_PASSWORD`                                                                                     | yes      | Password for the seeded admin and demo users (at least 10 characters)                                      |
| `DATABASE_URL`                                                                                            | yes      | Async Postgres URL (`postgresql+asyncpg://...`); Compose overrides the host for the backend container      |
| `APP_ENV`, `LOG_LEVEL`                                                                                    | no       | Environment (`development`, `test`, `production`) and log verbosity                                        |
| `PROVIDERS`                                                                                               | no       | `live` (default) uses Gemini, Pinecone and local storage; `fake` uses in-process fakes (not in production) |
| `FRONTEND_ORIGIN`, `COOKIE_SECURE`                                                                        | no       | Allowed frontend origin and secure-cookie flag                                                             |
| `ACCESS_TOKEN_TTL_MIN`, `REFRESH_TOKEN_TTL_DAYS`, `ADMIN_TOKEN_TTL_MIN`, `INVITE_TTL_DAYS`                | no       | Token and invite lifetimes                                                                                 |
| `PASSKEY_MAX_ATTEMPTS`, `PASSKEY_LOCK_MIN`                                                                | no       | Passkey attempt limit and lockout duration                                                                 |
| `SEED_ORG_NAME`, `SEED_ADMIN_EMAIL`                                                                       | no       | Organisation name and admin email created by the seed script                                               |
| `LLM_MODEL`, `EMBEDDING_MODEL`, `EMBEDDING_DIM`, `LLM_TEMPERATURE`, `MAX_OUTPUT_TOKENS`, `LLM_TIMEOUT_S`  | no       | Gemini model settings and LLM call timeout                                                                 |
| `EMBEDDING_DOC_INSTRUCTION`, `EMBEDDING_QUERY_INSTRUCTION`, `EMBEDDING_BATCH_SIZE`, `EMBEDDING_TIMEOUT_S` | no       | Embedding task instructions (must contain `{text}` once), batch size (max 100) and request timeout         |
| `PINECONE_INDEX`, `PINECONE_CLOUD`, `PINECONE_REGION`                                                     | no       | Pinecone index settings                                                                                    |
| `TOP_K`, `SIMILARITY_THRESHOLD`, `HISTORY_MESSAGES`, `HISTORY_MAX_TOKENS`                                 | no       | Retrieval and grounding settings                                                                           |
| `CHUNKER`, `CHUNK_MIN_TOKENS`, `CHUNK_MAX_TOKENS`, `CHUNK_OVERLAP_TOKENS`                                 | no       | Chunker version (`sa-1`, structure-aware) and chunk size and overlap in estimated tokens                   |
| `STORAGE_DIR`, `MAX_UPLOAD_MB`, `SUMMARY_MAX_TOKENS`                                                      | no       | File storage, upload size limit (default 10 MB) and summary and key-point input size limit                 |

<!-- /auto:config -->

<!-- auto:development -->

## Development

Start only the database for backend tests (Postgres on `localhost:5434`):

```bash
docker compose up -d db
```

Backend, from `backend/`:

```bash
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy app tests
uv run pytest
```

Tests that call real Gemini or Pinecone are marked `live` and skipped by default; run them with `uv run pytest -m live`.

Frontend, from `frontend/`:

```bash
npm ci
npm run lint
npm run typecheck
npm test
npm run build
```

Pre-commit hooks (Ruff, mypy, ESLint, Prettier, detect-secrets) are configured in `.pre-commit-config.yaml`:

```bash
pip install pre-commit detect-secrets
pre-commit install
```

Backend tests live in `backend/tests/unit` and `backend/tests/integration`; frontend tests sit next to the code in `frontend/src`. CI runs the same checks on every push and pull request.
<!-- /auto:development -->

<!-- auto:structure -->

## Project structure

```text
backend/
  app/
    api/v1/        HTTP routes
    core/          config, logging, errors, database, security, auth dependencies, scope
    models/        SQLAlchemy models
    repositories/  tenant-scoped data access
    services/      business logic
    ingestion/     file validation, PDF/DOCX/TXT parsers, text store, chunker, parsing entry point
    prompts/       versioned answer, query-rewrite, summary and key-point prompts
    providers/     embeddings, LLM, vector index, file storage, job runner (live and fake)
    schemas/       Pydantic schemas
  alembic/         database migrations
  scripts/         operational scripts (seed, sample document ingestion)
  seed_docs/       sample company documents
  eval/            evaluation question sets
  tests/           unit and integration tests
frontend/
  src/
    api/           typed API client and endpoint calls
    auth/          session, token refresh, route guards, admin mode
    components/    layout, sidebar, chat, auth forms, admin, documents, UI primitives
    pages/         login, sign-up, knowledge, documents, admin pages
    lib/           theme and shared helpers
.github/workflows/ CI
docker-compose.yml local stack
.env.example       configuration template
```

<!-- /auto:structure -->

<!-- auto:roadmap -->

## Roadmap

- [x] Backend foundation: configuration, logging, errors, health endpoints
- [x] Database schema and migrations
- [x] Tenant-scoped data access
- [x] Seed script for organisation, admin and demo users
- [x] Sign-in, sessions and current-user endpoint
- [x] Admin passkey, unlock sessions and lockout
- [x] Web app shell: sign-in, navigation, theme and admin mode
- [x] Invite creation and invite-based signup
- [ ] Admin user management
- [x] Document parsing (PDF, DOCX, text) and upload validation
- [x] Knowledge-base document upload, retry and delete (admin)
- [x] Admin document list with search, filters and live status
- [x] Personal document upload, retry and delete for members
- [x] Personal documents screen and document chat screens
- [x] Embedding, vector index, storage and job-runner providers
- [x] Structure-aware document chunking
- [x] Document ingestion into the vector index
- [x] Chat history: create, list, open, rename and delete chats
- [x] Vector search for retrieval and grounded answer engine with citations
- [x] Chat endpoint with streamed answers
- [x] Chat screens
- [x] Document summaries and key points
- [ ] Admin tools and usage reporting
- [x] Evaluation question set over the sample documents
- [ ] Evaluation runner for answer quality and tenant isolation

<!-- /auto:roadmap -->
