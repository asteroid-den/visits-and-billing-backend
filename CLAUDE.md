# Visits and Billing — notes for Claude

A test task: a modular monolith with two modules, **Visits** and **Billing**, talking only through events. One business
operation: `POST /api/visits/{id}/complete` validates the visit's status and atomically records a `VisitCompleted`
event; once the event is processed the visit is completed and has a `BillingRecord`. Budget: about 4 hours; what is
left goes to the README ("What is left and how I would do it"). Decisions are discussed at the interview, so each one
should have a reason that fits in a sentence.

Code, comments, commits and docs are in English. The repository is public.

## The guarantees, and what gives each of them

- **A completed visit always gets a billing record, even with the broker down.** Transactional outbox: the visit's
  status change and the event row are written in one transaction in Visits' schema. A relay publishes unpublished rows
  and retries them with backoff until the broker takes them; nothing manual.
- **Never two billing records, even on a duplicate delivery or two concurrent requests.** Three layers, each enough
  for its own case:
  - concurrent requests: the visit row is locked (`SELECT … FOR UPDATE`) before its status is checked, so the second
    request sees `completed` and gets 409; only one event is ever written;
  - duplicate delivery (the relay may publish a row twice if it dies between the broker's confirm and its own
    update): Billing's inbox table keeps processed `event_id`s, inserted in the same transaction as the record;
  - the last word is the database: a partial unique index on `billing_records (visit_id) WHERE status = 'created'`
    ("only one active billing record per visit").
- **Modules never touch each other's tables.** Each module has its own Postgres schema (`visits`, `billing`) and its
  own package; the only shared code is infrastructure and the event contracts. import-linter checks it in CI and
  the pre-commit checks: `app.visits` and `app.billing` never import each other.

## Decisions taken at bootstrap

- **Broker: RabbitMQ, through FastStream.** Durable queue, persistent messages, publisher confirms, manual ack after
  the consumer's commit (at-least-once; the inbox makes it effectively once). FastStream gives typed handlers,
  Pydantic payloads, an in-memory test broker and a FastAPI integration. Check its current API in its docs before
  writing the code: names of ack/retry options have changed between versions.
- **One process.** The FastAPI app runs the routes, the outbox relay (a background task) and the Billing consumer.
  It is a monolith; the relay is safe with several replicas anyway (`FOR UPDATE SKIP LOCKED`).
- **Status changes with the event.** `complete` sets `completed` and inserts the outbox row in one transaction;
  "after event processing" the visit is completed and billed. Completing is allowed from `in_progress` only; any
  other status answers 409 with the current one.
- **Billing computes the amount**, not Visits: the event carries the facts (visit id, start, end, hourly rate),
  Billing owns the rule: `rate × (end − start)` in hours, `Decimal`, quantized to 0.01 with `ROUND_HALF_UP`.
- **Money and time.** `Decimal` / `NUMERIC(12, 2)`, never float. Times are aware UTC, `timestamptz`; naive datetimes are
  refused. `end_date_time > start_date_time` is a CHECK.
- **Helper routes beyond the operation**, for the demo and the tests: `POST /api/visits` (create), `GET
  /api/visits/{id}`, Billing's `GET /api/billing/records?visit_id=…`. Each module serves its own.

## Stack

Python 3.14, uv (`[tool.uv] package = false`), FastAPI, SQLAlchemy 2 async + asyncpg, Alembic, pydantic-settings,
FastStream with RabbitMQ, structlog, pytest + pytest-asyncio, ruff, pyright, import-linter. Dependencies at their
current versions; check them when adding (`uv add`), don't trust memory.

## Layout

```
app/                  not a package to build: run from the repository (no src/ layout)
  main.py             create_app() + lifespan: engine, broker, relay task, consumer; run() for uvicorn
  broker.py           the RabbitMQ broker and the background task that starts it, retrying while it is down
  health.py           GET /health and the container's HEALTHCHECK
  runtime.py          Runtime: the frozen dataclass of what the lifespan opened
  dependencies.py     the only reader of Runtime: Annotated aliases (Settings, Database, RequestId)
  config.py           Settings (pydantic-settings), get_settings()
  logs.py             structlog setup
  errors.py           the error hierarchy (see Errors)
  middlewares.py      RequestContextMiddleware: X-Request-ID, the request log line, 500 with request_id
  database/           manager.py (DatabaseManager: engine, sessions), base.py (Base: naming convention, UtcDateTime,
                      StrEnum as text + CHECK), types.py (UtcDateTime), dao.py (BaseDAO: add/flush/refresh/commit)
  contracts/          event schemas both sides import: VisitCompleted and its envelope
  visits/             models.py (visits and the outbox table), dao.py (VisitsDAO), dependencies.py (CurrentDAO),
                      router.py, outbox.py (the relay), schemas.py, errors.py
  billing/            models.py, dao.py (BillingDAO), dependencies.py (CurrentDAO), consumer.py, router.py, schemas.py
  migrations/         Alembic, one environment over both schemas
tests/
Dockerfile  docker-compose.yml  compose.test.yaml (the tests' Postgres, port 55440)  README.md  DECISIONS.md
```

Modules appear when their first code does; the tree says where things go, not what to create up front.

## Layers: only what earns its place

- A layer exists when something depends on it twice. The rule that removed a `core` layer and the `src/` layout
  from earlier projects holds here: no service layer inside a module by default. A route or a consumer holds its
  logic; it moves to `<module>/service.py` the day a second entry point needs it.
- The modules themselves are the one boundary the task demands, and the contracts module is shared on purpose: it is
  the published interface of Visits, the only thing Billing knows about it.
- `Runtime` is built once in the lifespan and read only by `dependencies.py`; routes take narrow `Annotated`
  dependencies and never touch `request.app.state`.

## Transactions

- The entry point owns the transaction: a route commits before its response goes out, the consumer commits before it
  acks, the relay commits after the broker's confirm. Nothing talks to the network inside an open transaction except
  the relay's confirmed publish of rows it holds locked.
- Concurrency is settled by the database, not by Python: row locks, unique and partial unique indexes,
  `ON CONFLICT DO NOTHING` for the inbox. Every guarantee has a constraint behind it.

## Events

- Envelope: `event_id` (UUID, made when the outbox row is written; the de-duplication key and the AMQP
  `message_id`), `event_type` (`visit.completed`), `occurred_at`, `request_id` (the request that caused it, bound to
  the consumer's log lines), `payload`. Pydantic models in `app/contracts/`, versioned by type name if they ever change.
- Outbox row: the envelope plus `published_at` (NULL until confirmed), `attempts`, `next_attempt_at`, `last_error`.
  The relay takes due rows `FOR UPDATE SKIP LOCKED` in id order, publishes with confirms, marks them; a failure
  bumps `attempts` and pushes `next_attempt_at` out exponentially (capped). Poll interval from settings.
- Consumer: insert the inbox row `ON CONFLICT DO NOTHING`; if nothing was inserted the event was handled, ack and
  return; otherwise create the record and commit, then ack. A failure leaves the message unacked for redelivery;
  a message that keeps failing goes to a dead-letter queue instead of looping.

## API contract

- Success is told by the status (2xx) alone; bodies carry no `ok` field.
- Errors answer `{"error_type": "<snake_case>", …fields}` with their status. `RequestValidationError` and Starlette's
  404/405 go through the same format (`bad_request`, `route_not_found`, `method_not_allowed`).
- Each route declares the errors it can answer in `responses=errors.error_responses(...)`.
- `DOCS_ENABLED` (default true) turns `/docs`, `/redoc` and `/openapi.json` on or off.
- `GET /health`: liveness only.

## Errors

- One hierarchy in `app/errors.py`, under every module. Base classes are HTTP statuses (`NotFound`, `Conflict`,
  `UnprocessableContent`, `InternalServerError`…), each with its `CODE` and no default on the root, so an error that
  forgets its status fails a test. A concrete error subclasses its status and adds `TYPE` and fields:
  `VisitNotFound(NotFound)`, `VisitNotCompletable(Conflict)` with `status`.
- One exception handler, registered on the root: Starlette finds it through the class's MRO. No table of statuses,
  no union of every error to keep in sync. A test walks the hierarchy: every concrete error has an int `CODE` and a
  unique `TYPE`.
- Response models for the schema are built from the dataclasses with `functools.cache`.

## Database

- Each module's models live in its schema (`__table_args__ = {"schema": "visits"}`); the outbox belongs to Visits, the
  inbox to Billing. Statuses are `StrEnum`s stored as text with a named CHECK; values lowercase snake case
  (`in_progress`), the same in the database, the API and the code.
- Every constraint has a stable name (a naming convention on `Base.metadata`). Integer PKs use `Identity()`.
- A DAO per module (`VisitsDAO`, `BillingDAO` over `BaseDAO`), never one DAO over both: a module's DAO holds queries
  over its own tables only. Routes take their module's `CurrentDAO` (`Depends(get_dao, scope="function")`): one
  session per request, committed after the route returns and before the response; routes flush, never commit. The
  relay and the consumer open their own session and DAO from the `DatabaseManager`.
- Migrations: autogenerate with `include_schemas=True`, then read and fix by hand; enum values spelled out as
  literals. They run as their own step (compose `migrate`), never from the app.
- Queries: `statement = …`, a blank line, `result = await session.execute(statement)`; never a query written inside
  the `execute(...)` call.

## Logs

structlog everywhere, keyword fields (`logger.info("event published", event_id=…)`), no `print`, no
`logging.basicConfig`. `LOG_FORMAT=console|json`. The request middleware binds `request_id`; the consumer binds the
event's `request_id` and `event_id`. httpx/aio-pika chatter at WARNING. Never log message bodies with personal data.

## Running

- `docker compose up --build`: Postgres, RabbitMQ, a one-off `migrate`, the app. One command, no `.env` needed:
  compose sets every variable. Base images pinned to a release and its digest. The app runs as a non-root user with
  a HEALTHCHECK. Host ports configurable (`APP_PORT`, default 8000), since 8000 is often taken.
- No `.env` in the image; `.dockerignore` is an allowlist.

## Tests

- On a real PostgreSQL (a container on a spare port, never SQLite): the locks, partial indexes and `ON CONFLICT` live
  there. Without a database the tests skip locally; with `REQUIRE_POSTGRES=1` they fail instead.
- The broker: FastStream's in-memory test broker for the consumer; the relay against a publisher that can be told to
  fail. An end-to-end check against real RabbitMQ in compose is done by hand (curl) before the work is called done.
- Must-haves: completing from each status (only `in_progress` succeeds); **two concurrent completes on one visit**
  (separate sessions, `asyncio.gather`: one 200, one 409, one outbox row); the same event delivered twice (one
  record); the broker down (the row stays unpublished with `attempts` growing, then is published once it is back,
  and the record appears); the amount's rounding; modules not importing each other (import-linter).
- Every error has a test that triggers it.

## Code style

- ruff with `ALL` rules, 120 columns; pyright `standard` with `reportDeprecated = "error"`; pytest
  `filterwarnings = ["error"]`.
- Blank lines around `if`/`for`/`while`/`try`/`with`/`match` blocks and before `elif`/`else`/`except`/`finally`; a
  route reads in paragraphs (what the call needs, the work, the return).
- No leading underscores on modules, functions, methods, attributes or constants: this is an app, not a library.
- A call passes at most three arguments positionally, the rest by name; a call too long for one line puts one
  argument per line with a trailing comma.
- Absolute imports, except re-exports in a package's `__init__.py`. Comments say why, briefly.

## Checks before every commit

```bash
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run lint-imports
uv run alembic upgrade head && uv run alembic check
uv run pytest -q
```

The test Postgres runs in a container started for the run and stopped right after it.

## Docs

- README: how to run, how to test, a curl for every route, and "What is left and how I would do it" if time ran out.
- DECISIONS.md: the decisions taken and why, and "In production I would…". No paragraphs about things nobody asked for
  and that were not built.

## Commits

Small and logical, conventional prefixes (`feat(visits):`, `feat(billing):`, `test:`, `build:`, `docs:`). History is
rewritten freely before the first push (fixups into the commit that introduced the code); after a push only new
commits.
