# AutoScorer Java Backend

The backend is authoritative for X01 game state and scoring. It accepts
vision observations as unconfirmed evidence, stores them in SQLite, and changes
a score only after an explicit human action: a confirmation, a correction, or a
manual dart entry. Nothing scores a dart automatically.

## Requirements and run

Requires a Java 21 JDK. From this directory on Windows:

```powershell
.\mvnw.cmd test
.\mvnw.cmd spring-boot:run
```

The HTTP API binds to `127.0.0.1:8080`. Use `AUTOSCORER_BACKEND_PORT` to change
the port and `AUTOSCORER_DATABASE_PATH` to choose another SQLite file. The
default database is
`%LOCALAPPDATA%\AutoScorer\Backend\autoscorer.sqlite3` (or
`<user home>\AutoScorer\Backend\autoscorer.sqlite3` when `LOCALAPPDATA` is not
set).

## Database

All state lives in one SQLite file. Every connection is opened with foreign
keys on, a 5 second busy timeout, `journal_mode=WAL`, and `synchronous=NORMAL`;
the settings are part of the connection configuration, so they apply to each
connection and not just the first one. Write transactions start with
`BEGIN IMMEDIATE`, so competing commands are serialized: a duplicate or
double-submitted command waits briefly and then fails with a 409 for its stale
revision instead of a database error.

**WAL files.** While the database is open, SQLite keeps
`autoscorer.sqlite3-wal` and `autoscorer.sqlite3-shm` next to it. They are part
of the database: keep all three files together when moving or backing up the
database, and do not delete a `-wal` file next to a database that was not shut
down cleanly. After a clean shutdown the last closing connection folds the log
back into the main file and removes both extra files.

**Migrations.** `DatabaseInitializer` applies ordered migrations at startup and
records the schema version in `PRAGMA user_version`:

- Version 1 is the original schema (`CREATE ... IF NOT EXISTS`), so databases
  created before migrations existed (`user_version` 0) upgrade in place.
- Version 2 adds `observations.source` (default `vision`) and
  `observations.review_reason`.

Each migration and its version bump run in one transaction. A failing migration
is rolled back and application startup fails with an exception that names the
schema version. A database with a newer version than this backend supports is
refused. To change the schema, append a migration to
`DatabaseInitializer.MIGRATIONS`; never edit one that has shipped.

## API

The service implements the REST operations in
[`../contracts/autoscorer-backend-v1.yaml`](../contracts/autoscorer-backend-v1.yaml)
(contract version 1.2.0):

- `POST /api/v1/vision/observations` accepts and deduplicates vision events.
- `GET /api/v1/observations/pending` and `GET /api/v1/observations/{id}` expose
  the review queue and individual observations.
- `POST /api/v1/observations/{id}/confirm`, `/correct`, and `/reject` handle
  human review with optimistic revision checks. A correction stores its
  `reason` as the observation's `reviewReason`.
- `POST /api/v1/games`, `GET /api/v1/games/active`,
  `GET /api/v1/games/{id}`, and `POST /api/v1/games/{id}/undo` manage games.
- `POST /api/v1/games/{id}/darts` scores a manually entered dart.
- `GET /api/v1/games/{id}/darts` lists the darts scored in a game.
- `GET /api/v1/events` streams change notifications as Server-Sent Events
  (see [Live updates](#live-updates-sse)).

The v1 board geometry uses +Y as the center of 20, clockwise sector numbering,
and radii from the contract. X01 supports the configured starting scores,
multiple players, double-in, double-out, busts, checkout, and undo.

Only the local Angular development origins `http://localhost:4200` and
`http://127.0.0.1:4200` are allowed by CORS (the `Last-Event-ID` request header
is allowed too, because `EventSource` sends it when it reconnects). REST and the
event stream are implemented; there is no WebSocket transport.

### Manual dart entry

`POST /api/v1/games/{id}/darts` lets a person score a dart the cameras missed,
a bounce-out, or a dart during a camera outage. The body is
`{expectedGameRevision, boardPointMm: {x, y}, reason}`; `reason` is required
(1 to 500 characters). The backend scores the coordinate immediately with the
same rules as a confirmed observation and answers `201` with the usual
`ScoredObservation`.

The entry is stored as an already reviewed observation: `source` is `manual`,
`state` is `manual_entry`, `visionObservation` is `null`, and `reason` becomes
`reviewReason`. It never appears in the pending queue and cannot be reviewed
again. Undo treats it like any other dart (its state becomes `undone`). Errors:
404 for an unknown game, 409 for a stale game revision or a game that is not in
progress, and 422 for an invalid coordinate or reason.

### Dart history

`GET /api/v1/games/{id}/darts?limit=30` returns `{items: [...]}`, newest first
(`limit` 1 to 100, default 30; 422 outside that range, 404 for an unknown
game). Each item has `sequence`, `observationId`, `playerId`, `playerName`,
`source` (`vision` or `manual`), `active`, `boardPointMm`, `scoringResult`, and
`recordedAt`. Undone darts stay in the list with `active: false`. The thrower is
taken from the game state stored when the dart was scored. `sequence` orders
darts across the whole database; it is not a per-game dart counter.

### Proposed segment

Observation records carry `proposedSegment`: the segment, multiplier, nominal
points, and `boundaryDistanceMm` of the vision estimate's board coordinate.
`boundaryDistanceMm` is the distance in millimeters, rounded to 0.1, to the
nearest ring radius or (between 15.9 and 170 mm from the bull) sector wire, so
a reviewer can see when a neighboring segment is plausible. It is computed
from the stored estimate each time a record is read, uses geometry only (no game
rules), is never stored, and is `null` when the estimate has no coordinate and
for manual entries. It is not a score; scoring still requires a confirmation or
correction.

### Live updates (SSE)

`GET /api/v1/events` is a Server-Sent Events stream (`text/event-stream`, no
authentication) that lets the dashboard learn about changes immediately instead
of polling. It carries only **change notifications**. REST stays the source of
truth: when a notification arrives, the client re-fetches what it needs (for
example `GET /api/v1/games/active` or `GET /api/v1/observations/pending`). The
backend does **not replay** anything. It ignores `Last-Event-ID`, events sent
while a client was disconnected are lost, and `sequence` restarts at 1 whenever
the backend restarts. A client therefore re-fetches its state each time the
stream (re)connects; the `ready` event marks that moment.

```powershell
curl.exe -N http://127.0.0.1:8080/api/v1/events
```

The output below comes from that command while a game was started and an
observation was ingested (twice) and confirmed. Spring writes `event:ready`
without a space after the colon; the space is optional in Server-Sent Events and
clients treat both forms alike.

```text
retry:3000
event:ready
data:{"type":"ready","serverTime":"2026-12-31T15:57:50.074Z","heartbeatSeconds":15}

:keep-alive

event:game.created
id:1
data:{"type":"game.created","sequence":1,"occurredAt":"2026-12-31T15:57:59.95Z","gameId":"144bc1cc-1597-4942-8013-9ce3b7a9be8b","observationId":null,"revision":1,"state":"in_progress"}

event:observation.created
id:2
data:{"type":"observation.created","sequence":2,"occurredAt":"2026-12-31T15:58:00.11Z","gameId":"144bc1cc-1597-4942-8013-9ce3b7a9be8b","observationId":"f067e0f5-d4d6-4c33-943c-88b834b9e9a4","revision":1,"state":"pending_review"}

event:game.updated
id:3
data:{"type":"game.updated","sequence":3,"occurredAt":"2026-12-31T15:58:00.193Z","gameId":"144bc1cc-1597-4942-8013-9ce3b7a9be8b","observationId":"f067e0f5-d4d6-4c33-943c-88b834b9e9a4","revision":2,"state":"in_progress"}

event:observation.updated
id:4
data:{"type":"observation.updated","sequence":4,"occurredAt":"2026-12-31T15:58:00.193Z","gameId":"144bc1cc-1597-4942-8013-9ce3b7a9be8b","observationId":"f067e0f5-d4d6-4c33-943c-88b834b9e9a4","revision":2,"state":"confirmed"}
```

The duplicate submission between events 2 and 3 produced no event.

**Frames**, in this order:

1. `ready`, sent as soon as the stream is registered: `retry: 3000` (the
   reconnect delay in milliseconds), `event: ready`, and the data
   `{"type":"ready","serverTime":"<ISO-8601>","heartbeatSeconds":15}`, where
   `heartbeatSeconds` is the configured value. Changes committed before the
   stream was registered are not sent, so fetch the current state now.
2. One frame per change: `event: <type>`, `id: <sequence>`, and one line of
   JSON data,
   `{"type":"game.updated","sequence":42,"occurredAt":"<ISO-8601>","gameId":"<uuid>","observationId":"<uuid>","revision":7,"state":"in_progress"}`.
   All seven properties are always present; `null` means "not applicable".
   `sequence` is a number that increases with every notification of a server
   run.
3. A comment line, `: keep-alive`, every `autoscorer.events.heartbeat-seconds`.
   Clients ignore it. Writing it is also how the backend notices, and drops,
   connections that were closed without notice.

**Events.** A command that changes both a game and an observation sends both
events, one after the other; clients must not rely on their relative order.

| Operation | Events |
| --- | --- |
| `POST /api/v1/games` | `game.created` |
| `POST /api/v1/vision/observations` | `observation.created`, only for a newly stored observation; an exact duplicate (200) and a reused event ID (409) send nothing |
| `POST /api/v1/observations/{id}/confirm`, `/correct` | `game.updated`, `observation.updated` |
| `POST /api/v1/observations/{id}/reject` | `observation.updated` |
| `POST /api/v1/games/{id}/darts` | `game.updated`, `observation.created` (state `manual_entry`) |
| `POST /api/v1/games/{id}/undo` | `game.updated`, `observation.updated` (state `undone`) |

| Property | `game.*` events | `observation.*` events |
| --- | --- | --- |
| `gameId` | the game | the game the observation is assigned to; `null` while it has none (for example a rejected observation that arrived without an active game) |
| `observationId` | the observation of the dart that changed the game; `null` for `game.created` | the observation |
| `revision` | the new revision of the game | the new revision of the observation |
| `state` | the game status: `in_progress` or `completed` | the observation state: `pending_review`, `pending_without_active_game`, `confirmed`, `corrected`, `rejected`, `undone`, or `manual_entry` |

**Configuration** (`application.properties`):

| Property | Default | Meaning |
| --- | --- | --- |
| `autoscorer.events.heartbeat-seconds` | `15` | Seconds between `: keep-alive` comments; at least 1 |
| `autoscorer.events.max-subscribers` | `32` | Concurrent streams; one more is refused with a 503 problem (`too_many_subscribers`); at least 1 |

**Delivery.** The services publish a Spring application event inside their
transaction, and `LiveEventBroadcaster` handles it with
`@TransactionalEventListener(phase = AFTER_COMMIT)`. A notification is therefore
sent only after the change is committed, so a client that re-fetches when it
arrives reads the new state, and a command that fails or rolls back sends
nothing. One dedicated thread assigns the sequence numbers and writes to the
clients: request threads never wait for a slow client, notifications leave in
order, and the same thread sends the keep-alive. A failed write removes the
subscriber. The responses carry `Cache-Control: no-cache, no-transform` and
`X-Accel-Buffering: no` so that proxies do not buffer the stream, and a `HEAD`
request returns the headers without subscribing.

**Shutdown.** Spring Boot shuts the web server down gracefully: it waits for
active requests, and a stream never ends by itself. The broadcaster therefore
completes every stream as soon as the application context starts closing, before
the web server begins to wait, and stops its thread in `@PreDestroy`. Clients see
the stream end and reconnect after the `retry` delay.

### Errors

Every error is `application/problem+json` with `type`, `title`, `status`,
`detail`, `instance`, and a stable `errorCode`:

| Status | `errorCode` | Cause |
| --- | --- | --- |
| 400 | `malformed_request` | Unreadable body or unknown property |
| 400 | `invalid_parameter` | Path or query value in the wrong format |
| 400 | `bad_request` | Other malformed requests, such as a missing query parameter |
| 404 | `not_found` | Unknown path |
| 404 | `game_not_found`, `observation_not_found` | Unknown resource |
| 405 | `method_not_allowed` | Wrong HTTP method; the `Allow` header lists the supported ones |
| 406 | `not_acceptable` | `Accept` excludes JSON (`text/event-stream` for the event stream) |
| 409 | `game_conflict`, `observation_conflict`, `event_id_reused` | Stale revision, wrong state, or reused event ID |
| 415 | `unsupported_media_type` | Body is not `application/json` |
| 422 | `validation_error`, `invalid_game`, `invalid_observation`, `invalid_coordinate` | Well-formed request that violates a rule |
| 500 | `internal_error` | Unexpected failure |
| 503 | `too_many_subscribers` | The event stream already has `max-subscribers` clients |

Only unexpected failures (500) are logged with a stack trace; client errors are
not, a deliberate 503 is logged as a one-line warning, and a client that closes
an event stream does not cause an error log. Clients should tolerate error codes
they do not know.

## Tests

Tests use temporary SQLite databases and cover ingestion, review, manual
entry, dart history, persistence rules, scoring, busts, checkout, undo, error
mapping, SQLite connection settings, and schema migrations (including an upgrade
of a database created by the pre-migration schema). A contract test parses
`../contracts/autoscorer-backend-v1.yaml` and checks that its examples are
accepted by the controllers, its enums match the Java constants (including the
event types), its schemas match the Java records, and its operations match the
registered handlers. The live-update tests start the real server on a random port
and read `GET /api/v1/events` with `java.net.http.HttpClient`: they cover the
frames and every event in the table above, the strictly increasing sequence,
duplicates, conflicts and rolled-back transactions sending nothing, publication
only after the commit, keep-alive comments, several subscribers, the subscriber
limit, client disconnects (the subscriber is removed and nothing is logged as an
error), CORS, and a prompt shutdown with a stream open:

```powershell
.\mvnw.cmd test
```
