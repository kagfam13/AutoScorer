# AutoScorer

AutoScorer is a local steel-tip darts scoring prototype. Three USB cameras
observe the board; a Python/OpenCV service estimates dart entry points; the
planned Java backend owns scoring and game state; and the planned Angular
frontend presents the game and review workflows.

## Architecture and status

```text
 Three USB cameras
       │
       ▼
 Python vision service ── REST observation ──► Java backend
                                                  │
                                      scoring, game state,
                                      review, persistence
                                                  │
                                      REST + WebSocket
                                                  ▼
                                         Angular frontend
```

Currently, `AutoScorerVision` implements camera capture, calibration,
experimental dart-tip localization, conservative multi-camera fusion, and a
local calibration/review page. It can submit a user-selected estimate to the
versioned backend contract in `contracts/autoscorer-backend-v1.yaml`. Failed
deliveries are kept in a local SQLite outbox for retry.

The Java receiver and Angular application are not yet present. Vision results
are observations, not confirmed scores: the model is experimental, its ranking
margin is not a probability, calibration does not correct lens distortion, and
all estimates require review. Do not use this prototype to record scores
automatically.

## Run the vision service on Windows

From `AutoScorerVision`:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
py -m pip install -e . --no-deps
$env:AUTOSCORER_CAMERA_INDICES = "1,2,3"
py -m autoscorervision
```

The service binds to `127.0.0.1:8765` by default. Open
<http://127.0.0.1:8765/calibration> for camera setup and estimates; API
documentation is at <http://127.0.0.1:8765/docs>.

Before trying the model, calibrate each camera, capture a baseline with the
board clear, then throw one dart. Review the estimates before using **Queue
reviewed estimate for Java**. Set a fresh baseline before each later throw and
leave earlier darts in place.

## Backend observation delivery

The Python service sends observations to
`POST http://127.0.0.1:8080/api/v1/vision/observations` by default. Configure:

| Setting | Default | Purpose |
| --- | --- | --- |
| `AUTOSCORER_BACKEND_URL` | `http://127.0.0.1:8080` | Java backend base URL |
| `AUTOSCORER_BACKEND_TIMEOUT_SECONDS` | `3.0` | HTTP request timeout |
| `AUTOSCORER_OUTBOX_PATH` | `%LOCALAPPDATA%\AutoScorer\Vision\observation-outbox.sqlite3` | Persistent delivery queue |

Use **Retry queued observations** on the calibration page to retry pending
deliveries. The same event ID and payload are reused across retries, allowing
the backend to deduplicate. The contract, including review/correction and X01
game endpoints, is documented in
[`contracts/autoscorer-backend-v1.yaml`](contracts/autoscorer-backend-v1.yaml).

## Tests

Run the vision tests from `AutoScorerVision`:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Delivery tests use a local mock HTTP server. End-to-end delivery cannot be
tested until the Java receiver is available.

## License

This project is distributed under the MIT License. See [`LICENSE`](LICENSE).
