# Visits and Billing

A modular monolith (FastAPI + PostgreSQL + RabbitMQ) with two modules, **Visits** and **Billing**, that talk only
through events. One business operation: `POST /api/visits/{id}/complete` checks the visit's status and, in one
transaction, completes it and records a `visit.completed` event; once Billing processes the event, the visit has its
billing record.

| Guarantee | Given by |
|---|---|
| A completed visit always gets a billing record, even with the broker down | transactional outbox in Visits' schema + a relay that retries with backoff until RabbitMQ confirms |
| Never two billing records (duplicate delivery, two concurrent completes) | `SELECT … FOR UPDATE` on the visit; Billing's inbox of processed event ids; a partial unique index `billing_records (visit_id) WHERE status = 'created'` |
| Modules never touch each other's tables | a Postgres schema per module (`visits`, `billing`); import-linter forbids `app.visits` ↔ `app.billing` imports |

Design notes and the reasons behind them: [DECISIONS.md](DECISIONS.md).

## Run

```bash
docker compose up --build
```

PostgreSQL and RabbitMQ start, a one-off `migrate` runs `alembic upgrade head`, then the app listens on
http://localhost:8000 (interactive docs at `/docs`). No `.env` is needed: compose sets every variable. If port 8000 is
taken: `APP_PORT=8001 docker compose up --build`. RabbitMQ's management UI is on http://localhost:15672
(`visits` / `visits`).

## Examples

Create a visit (the API has no "start visit" operation, so a demo creates it `in_progress`; the default is
`scheduled`):

```bash
curl -s -X POST http://localhost:8000/api/visits -H 'Content-Type: application/json' \
  -d '{"start_date_time": "2026-12-10T09:00:00Z", "end_date_time": "2026-12-10T10:45:00Z",
       "description": "Morning visit", "rate": "24.90", "status": "in_progress"}'
```

```bash
curl -s http://localhost:8000/api/visits/1
```

Complete it; a second call answers 409 with the current status:

```bash
curl -s -X POST http://localhost:8000/api/visits/1/complete
```

The billing record (1.75 h × 24.90 = 43.575 → `43.58`), there within a second:

```bash
curl -s 'http://localhost:8000/api/billing/records?visit_id=1'
```

```bash
curl -s http://localhost:8000/health
```

### The broker down

```bash
docker compose stop rabbitmq
```

Create and complete a visit as above: the complete answers 200, the record is not there yet, and the outbox row
waits with its attempts growing:

```bash
docker compose exec postgres psql -U visits -d visits -c \
  'SELECT id, attempts, published_at, next_attempt_at, last_error FROM visits.outbox ORDER BY id'
```

```bash
docker compose start rabbitmq
```

Within the backoff (at most a minute) the relay publishes the row, and the record appears.

### A duplicate delivery

Make the relay publish an already published event again (as it would after dying between the broker's confirm and
its own update):

```bash
docker compose exec postgres psql -U visits -d visits -c 'UPDATE visits.outbox SET published_at = NULL WHERE id = 1'
```

The app logs `event already processed`, and visit 1 still has one record.

### Concurrent completes

```bash
for i in 1 2 3 4 5; do curl -s -o /dev/null -w '%{http_code}\n' -X POST http://localhost:8000/api/visits/2/complete & done; wait
```

One `200` (if visit 2 is `in_progress`), four `409`, one outbox row, one record.

### Errors

An error answers with its status and `{"error_type": "…", …fields}`; success is any 2xx, with no `ok` field.

| Status | `error_type` | When |
|---|---|---|
| 404 | `visit_not_found` (+ `visit_id`) | no such visit |
| 409 | `visit_not_completable` (+ `visit_id`, `status`) | completing a visit that is not `in_progress` |
| 422 | `bad_request` (+ `details`) | the request did not validate (a naive datetime, the end before the start, a rate with fractions of a cent…) |
| 404 | `route_not_found` | no such path |
| 405 | `method_not_allowed` | no such method on the path |
| 500 | `internal_error` (+ `request_id`) | a bug; the id finds it in the logs |

Every response carries `X-Request-ID` (the caller's, if it sent a safe one); the event carries it on to Billing's log
lines.

## Tests

Python 3.14 and [uv](https://docs.astral.sh/uv/). The tests run on a real PostgreSQL (the row locks, the partial
index and `ON CONFLICT` live there), a throwaway one in a container:

```bash
docker compose -f compose.test.yaml up -d --wait
```

```bash
uv sync
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run lint-imports
DATABASE_URL=postgresql+asyncpg://visits:visits@127.0.0.1:55440/visits_test uv run alembic upgrade head
DATABASE_URL=postgresql+asyncpg://visits:visits@127.0.0.1:55440/visits_test uv run alembic check
uv run pytest -q
```

```bash
docker compose -f compose.test.yaml down
```

Without a database the tests skip; with `REQUIRE_POSTGRES=1` they fail instead. CI
([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the same checks on every push, against a PostgreSQL
service container, plus a rollback and re-apply of the migrations and a build of the image. The broker is FastStream's in-memory
`TestRabbitBroker` for the consumer, and a publisher that can be told to fail for the relay. They cover completing from
every status, two (and five) concurrent completes on one visit, the same event delivered twice, the broker down and
back, two relays sharing the outbox, the amount's rounding, the partial unique index, and every error.

## Layout

```
app/
  main.py          create_app(): routes, error handlers, and the lifespan (engine, broker, relay, consumer)
  broker.py        the RabbitMQ broker, started in the background and retried while RabbitMQ is down
  contracts/       the event schemas both modules import: the published interface of Visits
  database/        DatabaseManager (engine, sessions), Base and its column types, BaseDAO
  visits/          models (visits, outbox), dao, dependencies (CurrentDAO), router, outbox.py (the relay), schemas, errors
  billing/         models (billing_records, inbox), dao, dependencies (CurrentDAO), consumer, router, schemas
  migrations/      Alembic, one environment over both schemas
  errors.py, middlewares.py, config.py, logs.py, runtime.py, dependencies.py, health.py
tests/
```

## What is left and how I would do it

- **Consumer retries with a delay.** A failing message is redelivered at once and dead-lettered after 5 deliveries,
  so a database outage of a few seconds sends events to `billing.visit_completed.dead`. I would add a retry queue with
  a per-message TTL that dead-letters back into the main queue (exponential steps), and a small command to move
  messages from the dead-letter queue back once the cause is fixed.
- **Outbox housekeeping.** Published rows stay forever; a periodic job would delete those older than a few days, and
  the same for the inbox, keeping ids longer than the broker can redeliver.
- **Monitoring.** The oldest unpublished outbox row's age and the dead-letter queue's depth are the two numbers that
  say a guarantee is at risk: both as metrics with alerts.
- **The rest of the visit's life and of billing.** Routes to start, cancel or miss a visit, and a reversal of a billing
  record (`reversed`, which the partial index already allows a new record after); pagination on the records list.
