# AutoScorer

AutoScorer is a local steel-tip darts scoring prototype. Three USB cameras
observe the board; a Python/OpenCV service watches them, detects each new dart
on its own and estimates where it entered; the Java backend owns scoring and
game state; and the Angular frontend presents the game and the review workflow.

## Architecture and status

```text
 Three USB cameras
       │
       ▼
 Python vision service ── autonomous detection ──► review-required
   (autopilot)                 observations         Java backend
                                                       │
                                           scoring, game state,
                                           review, persistence
                                                       │
                                               REST (polled)
                                                       ▼
                                              Angular frontend
```

`AutoScorerVision` implements camera capture, calibration, camera identity
(it recognizes the physical cameras even when USB re-enumeration changes their
device numbers), an **autopilot** that detects each landed dart and the board
being cleared without any button presses, experimental dart-tip localization,
conservative multi-camera fusion, and a local calibration page.
`AutoScorerBackend` implements the Java REST receiver, SQLite persistence
(WAL, versioned migrations), review/correction, **manual dart entry**, X01
scoring, undo and a persisted dart history, according to the contract in
`contracts/autoscorer-backend-v1.yaml` (v1.1). The Angular frontend in
`AutoScorerFrontend` provides X01 game setup, score display, the observation
review queue (auto-selects the oldest pending dart, shows the proposed segment
and how close it is to a wire, click-to-correct on a dartboard), manual dart
entry, server-side recent darts, the autopilot status with pause/re-arm, camera
status, and undo.
Changes reach the dashboard as Server-Sent Events (`GET /api/v1/events` on the
Java backend, `GET /auto/stream` on the vision service); it re-fetches over REST
when notified and falls back to polling every four seconds while a stream is down.

**Autonomous means autonomous detection, not autonomous scoring.** Vision
results are observations, not confirmed scores: the localizer is experimental
(on the 23 recorded sessions the fused estimate has a median error of about
8 mm, comparable to the 8 mm width of the treble and double rings), its ranking
margin is not a probability, calibration does not correct lens distortion, and
every dart needs a human confirm or correction before it changes the game. Do
not use this prototype to record scores automatically. Details and measured
numbers are in [`AutoScorerVision/README.md`](AutoScorerVision/README.md).

## Start everything with one command

After the one-time vision setup in the next section (the dashboard's `npm ci` runs
by itself on first start), run from the repository root:

```powershell
.\scripts\start-autoscorer.ps1 -CameraIndices 1,2,3 -LockCameraControls
```

The script checks the prerequisites, starts the Java backend, the vision service
and the Angular dev server as hidden processes (logs in
`%LOCALAPPDATA%\AutoScorer\Launcher\logs`), waits until each one answers, prints
the dashboard address (<http://127.0.0.1:4200>) and the autopilot state, and stops
all three process trees on Ctrl+C. `-Stop` from another terminal stops a stack
that is still running. `-NoBrowser` and `-NoFrontend` skip the browser and the
dashboard, and `-VisionPython` selects a different interpreter. If PowerShell
blocks the script, run it with
`powershell -ExecutionPolicy Bypass -File .\scripts\start-autoscorer.ps1`. These
are the same three processes described in the sections below, so every
per-service setting there still applies.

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

## Run the Java backend

Requires a Java 21 JDK. In a separate PowerShell terminal:

```powershell
Set-Location AutoScorerBackend
.\mvnw.cmd test
.\mvnw.cmd spring-boot:run
```

The backend listens on `127.0.0.1:8080` by default and stores data in
`%LOCALAPPDATA%\AutoScorer\Backend\autoscorer.sqlite3`. Set
`AUTOSCORER_BACKEND_PORT` or `AUTOSCORER_DATABASE_PATH` to override these
defaults. Full Java API details are in
[`AutoScorerBackend/README.md`](AutoScorerBackend/README.md).

## Run the Angular frontend

Requires Node.js 22.22.3 or newer and npm. Start the Java backend and Python vision service as
described above, then in another PowerShell terminal:

```powershell
Set-Location AutoScorerFrontend
npm install
npm start
```

Open <http://localhost:4200>. The development server proxies `/api` to the
Java backend at `127.0.0.1:8080` and the Python vision routes (including
`/auto`) at `127.0.0.1:8765`. The camera setup link opens the existing
calibration page; its root-relative API calls also pass through the proxy. The
UI only changes game state after an explicit confirm, correction or manual entry.

Record offline vision fixtures at <http://localhost:4200/test-fixtures>.
After capturing a throw, the trained tip model pre-fills a proposed position
when it can find one; confirm it or click the diagram to override it. Treat
ranking margins as heuristics, not confidence. The shaded band just outside
the double wire marks a miss; labels are accepted up to 20 mm outside the
scoring surface. The manifest and training-data export retain the `isMiss`
annotation while still treating the camera view as a dart-tip localization
example.
For each view where the tip is visible, the fixture workflow also asks you to
draw a box around the dart's full flight in the camera image (or record that it
is not visible). Changed pixels within that region become multiple hard-negative
training patches so the tip model learns not to rank the flight above the
board-entry point.

## Typical session

1. Start the three services (`scripts\start-autoscorer.ps1`, or each one as
   described above). Calibrate each camera once on the
   calibration page; saving a calibration also records a fingerprint of the
   camera's view. If you calibrated before fingerprints existed, press
   **Confirm camera views** on the dashboard once.
2. Set up a game in the dashboard. With the board clear, the autopilot arms
   itself after a couple of still seconds (the dashboard shows `ready`).
3. Throw. About a second and a half after the dart lands the vision service
   queues it, and the dashboard shows it a moment later (pushed by the backend's
   event stream) under
   **Incoming darts** with its proposed segment; the oldest pending one is
   already selected. Press **Confirm estimate** (or Enter), correct the point by
   clicking the board, or reject it. A dart the cameras missed or that bounced
   out is entered with **Add dart manually**.
4. Pull the darts out; the autopilot notices the cleared board and carries on.
   If the cameras were bumped or the lighting changed, press **Re-arm**.

Lock the cameras' autofocus and exposure for reliable detection (see the vision
README); the recorded sessions show them hunting. The manual experiment
workflow (baselines, **Queue reviewed estimate for Java**) still exists on the
calibration page; pause the autopilot while using it.

## Backend observation delivery

The Python service sends observations to
`POST http://127.0.0.1:8080/api/v1/vision/observations` by default. Start the
Java backend to receive them. Configure:

| Setting | Default | Purpose |
| --- | --- | --- |
| `AUTOSCORER_BACKEND_URL` | `http://127.0.0.1:8080` | Java backend base URL |
| `AUTOSCORER_BACKEND_TIMEOUT_SECONDS` | `3.0` | HTTP request timeout |
| `AUTOSCORER_OUTBOX_PATH` | `%LOCALAPPDATA%\AutoScorer\Vision\observation-outbox.sqlite3` | Persistent delivery queue |

Observations wait in the persistent outbox until the backend accepts them; a
background dispatcher retries with backoff (up to 30 s), so a stopped backend
only delays them. The same event ID and payload are reused across retries,
allowing the backend to deduplicate. The contract, including review/correction,
manual entry, dart history and the X01 game endpoints, is documented in
[`contracts/autoscorer-backend-v1.yaml`](contracts/autoscorer-backend-v1.yaml).

## Tests

Continuous integration (`.github/workflows/ci.yml`) runs all three suites. Run
them locally:

```powershell
Set-Location AutoScorerBackend; .\mvnw.cmd test            # about 40 tests
Set-Location ..\AutoScorerFrontend; npm test                # about 95 tests (Chrome)
Set-Location ..\AutoScorerVision
py -m pip install -r requirements-dev.txt
py -m unittest discover -s tests -v                          # about 185 tests, replays recorded sessions
```

The vision tests replay 23 recorded three-camera sessions (about 140 MB of
images), including whole sessions through the autopilot and a real camera swap,
and validate every observation shape against the OpenAPI schemas. The Java
integration tests use a temporary SQLite database; a contract test keeps the
YAML, the Java enums and the controller in step.

## License

This project is distributed under the MIT License. See [`LICENSE`](LICENSE).
