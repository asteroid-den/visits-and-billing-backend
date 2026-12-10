# Decisions

**Modular monolith, one process.** One FastAPI app runs the routes, the outbox relay (a background task) and Billing's
consumer. The modules are packages with their own Postgres schema; the only shared code is infrastructure and
`app/contracts`, the events Visits publishes. import-linter checks that `app.visits` and `app.billing` never import
each other.

**A DAO per module, a transaction per entry point.** `app/database` holds what both modules share (the
`DatabaseManager`, `Base` with `UtcDateTime` that refuses naive datetimes, and `BaseDAO`); each module's DAO adds queries
over its own tables only, so Billing has no method that could read a visit. A route takes its module's `CurrentDAO`,
which commits after the route returns and before the response goes out; the relay and the consumer open their own and
commit at the point their guarantee needs (after the confirm, before the ack). With two models per module, `models.py`
is one file and the DAO one class, enums included, rather than a package with a file and a query mixin per model: the
split is mechanical (a package re-exporting the same names) the day a module outgrows one file.

**The status changes with the event, not after it.** "After event processing, the visit is completed and has a
BillingRecord" reads here as the state once the event is processed, not as the moment the status changes: `complete`
sets `completed` in the transaction that stores the event, and answers 200 with it. Changing the status only after
Billing has processed the event would need a second event back from Billing or Visits consuming its own, and leave a
visit "completing" in between, for no guarantee the outbox does not already give: the event of a completed visit is
never lost, so its billing record always follows.

**Transactional outbox for "always billed, even with the broker down".** `complete` locks the visit, checks it is
`in_progress`, sets `completed` and inserts the outbox row in one transaction: the visit is completed if and only if its
event is stored. A relay publishes due rows (`FOR UPDATE SKIP LOCKED`, id order, so several replicas never send one row
at once) with publisher confirms and marks them only after the confirm; a failure bumps `attempts`, keeps `last_error`
and pushes `next_attempt_at` out exponentially (1 s doubling, capped at 60 s). No manual step: when RabbitMQ is back, the
next due attempt goes through.

**Three layers against a second billing record**, each enough for its own case:
- two concurrent completes: the row lock makes the second wait and then see `completed` (409), so one event exists;
- a duplicate delivery (the relay dying between the confirm and its update publishes the row again): Billing inserts
  the event id into its inbox `ON CONFLICT DO NOTHING` in the transaction that creates the record, and does nothing if
  the id was there;
- the database's last word: a partial unique index, one `created` record per visit. The insert uses it as its
  `ON CONFLICT` target, so even a second event for one visit is a no-op, logged as a warning.

**RabbitMQ through FastStream.** A topic exchange `visits` with the event type as routing key, so Visits does not know
who listens. Billing's queue is a quorum queue (durable, replicated, counts deliveries); persistent messages, publisher
confirms, and `on_return_raises` so a message no queue takes is a failure the relay retries, not a silent loss. The
consumer commits before FastStream acks; an exception nacks for redelivery, and after 5 deliveries RabbitMQ moves the
message to `billing.visit_completed.dead` instead of looping. FastStream gives typed Pydantic handlers and an in-memory
test broker.

**The app does not wait for the broker.** The broker starts in a background task that retries while RabbitMQ is down;
routes answer meanwhile, and the outbox keeps the events. Once connected, aio-pika's robust connection reconnects and
restores the consumer by itself.

**Billing computes the amount.** The event carries facts (visit id, start, end, hourly rate); the rule is Billing's:
`rate × duration in hours`, `Decimal` throughout (the duration counted in whole microseconds), quantized to the cent
with `ROUND_HALF_UP`. Money is `NUMERIC(12, 2)` and travels as a string in JSON. Times are aware UTC (`timestamptz`);
naive datetimes are refused, and `end > start` is a CHECK as well as a validation.

**Errors.** One hierarchy: a base class per HTTP status, a concrete error subclasses its status and adds `TYPE` and
fields; one handler answers `{"error_type": …, …fields}` with the class's status. Validation, unknown routes and
methods, and unexpected errors (500 with the request id) use the same format.

**Migrations** run as their own step (compose `migrate`), never from the app; one Alembic environment covers both
schemas, and the tests run on the migrated schema, not on `create_all`.

## In production I would…

- add a delayed retry queue in front of the dead-letter queue, and alerts on the outbox's oldest unpublished row and
  the dead-letter queue's depth;
- clean up published outbox rows and old inbox ids on a schedule;
- run the relay and the consumer as their own processes (the code already allows several relays at once), so a slow
  consumer never competes with the API for the event loop;
- split the database users per schema, so "neither reads the other's tables" holds in grants, not only in code.
