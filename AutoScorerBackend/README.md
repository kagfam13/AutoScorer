# AutoScorer Java Backend

The backend is authoritative for X01 game state and scoring. It accepts
vision observations as unconfirmed evidence, stores them in SQLite, and changes
a score only after an explicit confirm or correction command.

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

## API

The service implements the REST operations in
[`../contracts/autoscorer-backend-v1.yaml`](../contracts/autoscorer-backend-v1.yaml):

- `POST /api/v1/vision/observations` accepts and deduplicates vision events.
- `GET /api/v1/observations/pending` and `GET /api/v1/observations/{id}` expose
  the review queue and individual observations.
- `POST /api/v1/observations/{id}/confirm`, `/correct`, and `/reject` handle
  human review with optimistic revision checks.
- `POST /api/v1/games`, `GET /api/v1/games/active`,
  `GET /api/v1/games/{id}`, and `POST /api/v1/games/{id}/undo` manage games.

The v1 board geometry uses +Y as the center of 20, clockwise sector numbering,
and radii from the contract. X01 supports the configured starting scores,
multiple players, double-in, double-out, busts, checkout, and undo. The API
returns RFC 9457-style `application/problem+json` errors for invalid,
conflicting, or missing resources.

Only the local Angular development origins `http://localhost:4200` and
`http://127.0.0.1:4200` are allowed by CORS. REST is implemented; WebSocket
updates remain deferred to a separate transport contract.

Tests use a temporary SQLite database and cover ingestion, review, persistence
rules, scoring, busts, checkout, and undo:

```powershell
.\mvnw.cmd test
```
