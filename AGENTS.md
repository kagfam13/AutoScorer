# AutoScorer Project Instructions

## Project goal

AutoScorer automatically detects steel-tip darts on a physical dartboard. The
intended setup has three USB cameras mounted around the surround and one Windows
PC. The system should detect dart positions, convert them into scores, manage a
game, and display the result. Do not treat a camera observation as a confirmed
score unless the detection and calibration pipeline supports that conclusion.

## Target architecture

```text
 Three USB cameras
       │
       ▼
 Python vision process ── detection observations ──► Java backend
                                                      │
                                           scoring, game state,
                                           validation, persistence
                                                      │
                                          REST + live Server-Sent Events
                                                      ▼
                                               Angular frontend
```

All processes initially run on the same PC and communicate over localhost.
Keep these as clear component boundaries, but do not add remote infrastructure,
microservices, or a message broker without a concrete need.

### Python vision process

- Own all camera devices; do not let the backend or frontend open USB cameras.
- Capture and monitor the three camera feeds.
- Calibrate cameras to a shared dartboard coordinate system, accounting for
  lens distortion and camera placement.
- Detect newly thrown darts, estimate their entry points, and combine evidence
  across camera views to handle occlusion.
- Send observations to the Java backend. An observation should carry a stable
  event identifier, board coordinates, confidence, contributing camera IDs,
  and capture time. It is not a final score.
- Use Python and OpenCV for the computer-vision work. Keep the process
  independently runnable and its backend contract explicit.

### Java backend

- Be the authoritative owner of game state and scoring.
- Map calibrated board coordinates to dartboard segments and apply game rules
  (including busts, checkout rules, turn progression, correction, and undo).
- Reject, flag, or request review of low-confidence observations rather than
  silently recording a likely incorrect score.
- Persist settings, calibration references as appropriate, games, turns, and
  dart results in SQLite for the initial single-PC release.
- Expose REST APIs for commands and queries and a Server-Sent Events stream of
  change notifications for live state (the traffic is one-way; commands stay
  REST). Deduplicate observations using their event identifiers.

### Angular frontend

- Display the current game, player, turn, scores, recent darts, and history.
- Provide camera status, calibration/setup, and review/correction workflows.
- Communicate with the backend, not directly with the database. Use REST for
  commands/queries and Server-Sent Events for live updates.

## Current implementation

`contracts\autoscorer-backend-v1.yaml` (version 1.1.0) defines the local Java
REST API for vision observations, review/correction, manual dart entry, dart
history, and X01 game commands. The Java backend implementation is in
`AutoScorerBackend\`. The Angular dashboard in `AutoScorerFrontend\` (Angular 22,
`@angular/build` builders, Node 22.22.3 or newer, Karma/Jasmine tests) is
implemented (game setup and scores, the review queue with proposed segments and
a click-to-correct dartboard, manual dart entry, recent darts from the backend,
autopilot status and controls, camera status). The dashboard is updated by
Server-Sent Events from the Java backend (`GET /api/v1/events`, change
notifications) and from the vision service (`GET /auto/stream`, status
snapshots), with a polling fallback while a stream is down.

The Java backend uses Spring Boot 3.5, SQLite, and Java 21. It owns scoring and
game state, including review/correction, X01 turn rules, undo, manual dart entry
(a dart a person enters directly, stored as an already reviewed observation with
`source: manual`), and a persisted dart history. SQLite runs in WAL mode with the
settings applied to every connection, write transactions are `BEGIN IMMEDIATE`,
and the schema is versioned with `PRAGMA user_version` migrations. Errors are
`application/problem+json` with correct 404/405/406/415 statuses. Each
observation record carries a computed `proposedSegment` (board geometry only,
with the distance to the nearest wire) as a review hint. Run its tests and
service from `AutoScorerBackend` with `.\mvnw.cmd test` and
`.\mvnw.cmd spring-boot:run`; a contract test keeps the YAML, the Java enums and
the controller in step.

Continuous integration (`.github\workflows\ci.yml`) runs the backend, frontend
and vision test suites. `scripts\start-autoscorer.ps1` starts the backend, the
vision service and the dashboard together (hidden processes, logs under
`%LOCALAPPDATA%\AutoScorer\Launcher\logs`, `-Stop` to stop a running stack); it
was tested with fake camera indexes, not with the real cameras.

The Python component lives in `AutoScorerVision\`:

- `src\autoscorervision\camera.py`: per-camera capture workers, status,
  reconnect attempts, a non-copying `read_latest()` with receive time, and
  opt-in locking of autofocus/auto exposure/auto white balance.
- `src\autoscorervision\scene.py`: exposure-robust change analysis on small
  grayscale frames (histogram matching, blob counting) with the thresholds
  chosen from the recorded fixtures.
- `src\autoscorervision\camera_identity.py`: view fingerprints that recognize a
  physical camera after OpenCV re-enumerates device indexes, and an identity
  tracker that remaps device indexes to calibrations.
- `src\autoscorervision\prediction.py`: per-camera tip locators (trained HOG/SVM
  or the untrained shaft-line fallback) and the shared prediction + fusion
  builder used by the HTTP endpoint and the autopilot. It considers each
  camera's three best candidates and picks the set the cameras agree on
  (`fusion.select_consistent_candidates`) before the conservative fusion.
- `src\autoscorervision\autopilot.py`: the autonomous throw detector (arm,
  motion/settle, new dart, darts removed, board cleared, ignored cameras). It
  only queues review-required observations; it never scores.
- `src\autoscorervision\routes\autopilot.py`: `/auto/*` control endpoints (and
  `routes\calibration.py` hosts `/calibrations/confirm-views`).
- `src\autoscorervision\fusion.py`: conservative multi-camera agreement of
  board-plane estimates.
- `src\autoscorervision\detector.py`: in-memory reference-frame comparison
  producing changed regions and heuristic narrow-end dart candidates.
- `src\autoscorervision\calibration.py`: persisted per-camera homographies from
  image pixels to board-plane millimeters (file format v2 adds the view
  fingerprint and fit residual; v1 files still load).
- `src\autoscorervision\app.py`: the FastAPI application factory (`create_app`);
  it only wires the pieces below together.
- `src\autoscorervision\runtime.py`: builds the long-lived services on
  `app.state` (outbox and dispatcher, cameras, calibrations, identity tracker,
  fixture recorder, tip model, autopilot, live hub and status sampler) and stops
  them on shutdown. Route handlers read everything from `request.app.state`.
- `src\autoscorervision\routes\`: the HTTP endpoints, one module per area
  (`cameras`, `calibration`, `fixtures`, `tip_model`, `autopilot`, `stream`,
  `pages`), registered directly on the app so `app.routes` stays flat;
  `schemas.py` holds the request models.
- `src\autoscorervision\live.py` and `server.py`: the Server-Sent Events hub
  (`GET /auto/stream` pushes `autopilot.status` and `cameras.status` snapshots
  when they change; latest value per topic, keep-alives) and the uvicorn server
  that ends open streams when asked to stop.
- `src\autoscorervision\backend_client.py`: maps a reviewed model prediction to
  the v1 observation contract, persists it in a SQLite outbox, and delivers or
  retries it over HTTP to the Java backend (a background dispatcher retries with
  backoff).
- `src\autoscorervision\fixtures.py`: guided capture sessions that save
  per-camera before/after image pairs, manually labeled impacts, and no-dart
  transitions.
- `src\autoscorervision\fixture_dataset.py`: validates and summarizes recorded
  fixture sets for data collection.
- `src\autoscorervision\export_training_data.py`: exports reviewed fixture
  image pairs into session-separated JSONL splits.
- `src\autoscorervision\review_fixture_visibility.py`: interactively labels
  visibility in previously recorded camera views.
- `src\autoscorervision\train_tip_model.py` and `tip_model.py`: train and load an
  offline HOG/SVM tip-localization prototype.
- `src\autoscorervision\static\calibration.html`: guided four-landmark
  calibration wizard and board-coordinate preview tool.
- `src\autoscorervision\static\fixture_capture.html`: guided empty-board and
  up-to-three-dart fixture recording page.
- `src\autoscorervision\config.py`: environment-based camera and server
  settings.
- `tests\`: one focused test module per source module (calibration, camera,
  camera identity, config, detector, scene, autopilot, fusion, fixtures, dataset,
  export, training, tip model, backend client, app, auto routes) plus
  `test_detector_fixtures.py` (replays every recorded session) and
  `test_contract_conformance.py` (validates producer payloads against the
  OpenAPI schemas).
- `tests\fixtures\throw-*\`: 23 recorded three-camera sessions (65 darts, 23
  no-dart transitions, about 140 MB of JPEGs) with board-coordinate labels,
  tip-visibility annotations and per-camera homographies. They drive the
  detector, identity, scene and autopilot tests. The camera device indexes
  differ between the first 11 and the later 12 sessions (`1,2,3` versus
  `1,0,3`, physical cameras swapped).

Run it on Windows from `AutoScorerVision`:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
py -m pip install -e . --no-deps
$env:AUTOSCORER_CAMERA_INDICES = "1,2,3"
py -m autoscorervision
```

The API docs are at `http://127.0.0.1:8765/docs`. The service binds to
localhost by default. Supported environment settings are:

- `AUTOSCORER_CAMERA_INDICES`: comma-separated OpenCV device indexes (default
  `1,2,3`, excluding the laptop's built-in webcam at index `0` in the current
  setup). Index assignment varies by computer; override it if needed.
- `AUTOSCORER_HOST`: listen address (default `127.0.0.1`).
- `AUTOSCORER_PORT`: listen port (default `8765`).
- `AUTOSCORER_CALIBRATION_PATH`: calibration JSON path (default
  `%LOCALAPPDATA%\AutoScorer\Vision\calibrations.json` on Windows).
- `AUTOSCORER_TEST_FIXTURE_PATH`: output directory for recorded fixtures
  (default `AutoScorerVision\tests\fixtures`).
- `AUTOSCORER_TIP_MODEL_PATH`: trained tip model directory (default
  `%LOCALAPPDATA%\AutoScorer\Vision\Models\dart-tip-prototype`).
- `AUTOSCORER_BACKEND_URL`: Java backend base URL (default
  `http://127.0.0.1:8080`).
- `AUTOSCORER_BACKEND_TIMEOUT_SECONDS`: HTTP request timeout (default `3.0`).
- `AUTOSCORER_OUTBOX_PATH`: persistent observation queue database (default
  `%LOCALAPPDATA%\AutoScorer\Vision\observation-outbox.sqlite3`).
- `AUTOSCORER_AUTO_DETECT`: run the autopilot (default `1`; `0` disables it).
- `AUTOSCORER_AUTO_SETTLE_SECONDS` (default `1`), `AUTOSCORER_AUTO_ARM_SECONDS`
  (default `2`), `AUTOSCORER_AUTO_MIN_CAMERAS` (default `2`): autopilot timing and
  how many usable cameras it needs.
- `AUTOSCORER_CAMERA_LOCK` (default off), `AUTOSCORER_CAMERA_EXPOSURE`,
  `AUTOSCORER_CAMERA_FOURCC`, `AUTOSCORER_CAMERA_FPS`: opt-in camera controls;
  locking turns off autofocus, auto exposure and auto white balance where the
  driver accepts it. The recorded fixtures show autofocus/exposure hunting
  changing about 40% of the pixels between no-dart frames.

Current endpoints:

- `GET /health`: service and connected-camera counts.
- `GET /cameras`: configured camera connection status.
- `GET /cameras/{camera_id}/snapshot`: latest JPEG frame.
- `POST /cameras/{camera_id}/baseline`: store the current frame as an in-memory
  reference.
- `POST /cameras/baseline`: store current frames for all configured cameras
  as in-memory references; if any camera has no frame, none are updated.
- `POST /test-fixtures/{name}`: start a fixture session with empty-board
  snapshots from all calibrated cameras.
- `POST /test-fixtures/{name}/capture`: save the next throw's all-camera
  after-images, retaining prior darts in subsequent before-images.
- `POST /test-fixtures/{name}/negative`: save a no-new-dart before/after pair
  and use its after-images as the next baseline.
- `POST /test-fixtures/{name}/label`: save a manually selected impact point
  projected through the selected camera's calibration (legacy label route).
- `POST /test-fixtures/{name}/label-board`: save a manually selected physical
  board-plane coordinate directly, with per-camera tip-visibility annotations.
- `POST /test-fixtures/{name}/finish`: write the final manifest.
- `GET /test-fixtures/{name}/snapshots/{empty|latest}/{camera_id}`: view the
  empty-board or most recent all-camera capture.
- `GET /cameras/{camera_id}/changes`: compare the current frame with its
  reference and return changed-region boxes; if calibrated, also return
  `boardCenterMm`, the projected box center (not a dart entry point).
- `GET /cameras/{camera_id}/dart-candidates`: find changed contours with a
  line supported by changed pixels crossing the calibrated board boundary;
  use the in-board endpoint as a tip estimate, with tapered-contour detection
  as a fallback. `shapeScore` is a ranking heuristic, not confidence.
- `GET /tip-model/status` and `GET /tip-model/predictions`: report model
  availability and return calibrated per-camera tip estimates plus a
  conservative board-coordinate fusion when multiple views agree. Results
  always require manual review and must not be recorded as scores automatically.
- `POST /tip-model/observations`: accept the displayed model prediction after
  explicit user action, map it to the OpenAPI v1 event, persist it, and attempt
  delivery to `POST /api/v1/vision/observations` on the Java backend.
- `GET /backend/outbox` and
  `POST /backend/outbox/{event_id}/retry`: inspect and retry local pending or
  failed deliveries. Retries reuse the persisted payload and event ID.
- `GET /auto/status`, `GET /auto/events`, `POST /auto/pause`,
  `POST /auto/resume`, `POST /auto/rearm`: observe and control the autopilot
  (`rearm` recaptures the board baseline).
- `POST /calibrations/confirm-views`: explicit user action that records the
  current camera views as the fingerprints of calibrations saved before
  fingerprints existed (they are `unverified` until then).
- `GET /calibration`: browser-based landmark calibration and projection view.
- `GET /test-fixtures`: guided recording UI for creating offline detector
  fixtures. Labels are selected on a 2D board diagram; empty-board status is
  user-confirmed from the camera previews.
- `GET /calibrations` and `GET /calibrations/{camera_id}`: list calibration
  status.
- `POST /calibrations/{camera_id}`: fit and persist a pixel-to-board homography
  from at least four matching landmark pairs.
- `POST /calibrations/{camera_id}/project`: project one image point into board
  coordinates.
- `DELETE /calibrations/{camera_id}`: remove a saved camera calibration.

Board coordinates use millimeters with the bull center at (0, 0), +X to the
right, and +Y up when facing the board. Calibration is a planar homography and
does not correct lens distortion. Dart candidates are estimated from
changed-supported shaft lines or, as a fallback, tapered changed contours;
`shapeScore` is not a probability, and candidate points need manual
verification. The trained HOG/SVM tip model is an offline prototype; its scores
are ranking margins, not probabilities, and predictions require manual review.
Lighting changes, shadows, and movement may produce false candidates. Do not
automatically record scores.
The Python producer sends only vision observations; scoring and game state
remain the Java backend's responsibility. Python delivery has been tested
against a local HTTP receiver; Java API and scoring flows have integration
tests. The current camera and calibration API remains a local development
interface.

Run the vision unit tests from `AutoScorerVision` (the first line installs the
test-only dependencies):

```powershell
py -m pip install -r requirements-dev.txt
py -m unittest discover -s tests -v
```

Fixtures recorded in this workflow contain before/after images for every dart
and camera, with previous darts retained; optional no-dart transitions are
stored separately. The offline regression tests replay positive pairs through
detector differencing. `py -m autoscorervision.fixture_dataset` audits sample
counts, camera coverage, visibility review, and missing files.
`py -m autoscorervision.export_training_data --output <directory>` produces
session-separated JSONL training, validation, and test indexes. Train the
offline prototype with
`py -m autoscorervision.train_tip_model --output <directory>`. Its scores are
not probabilities; do not use it to automatically record scores. Run
`py -m autoscorervision.review_fixture_visibility` to label visibility in
older recorded camera views.

Validation status. The vision suite (about 185 tests) passes on Python 3.15 with
OpenCV 4.10 and 4.14; it replays all 23 recorded sessions. Against those sessions
the classical shaft-line heuristic finds 62 of 63 on-board darts within 25 mm
(best candidate of any camera, so this is recall only, not ranking accuracy),
the scene thresholds see 63 of 63 darts with 0 false alarms on the 23 no-dart
transitions (3 of which are autofocus/exposure events that are correctly flagged
as scene changes), and camera identity matching recovers the real index swap.
Replayed end to end through the autopilot, 64 of 65 darts are queued with 0 false
alarms, and 48 of the 63 on-board darts get a fused estimate with a median error
of 8.1 mm (37 within 10 mm, 47 within 25 mm); the cameras disagree or only one sees
a candidate for most of the rest. That supports proposing a position for review,
not automatic scoring. The live USB cameras were exercised only in earlier
development; the autopilot has been tested on recorded frames and a fake camera
source, not on live hardware. The dataset is small and narrow (65 darts from one
rig over four days, 3 doubles, 97% of camera views with a visible tip). The
calibration workflow has not yet been exercised by marking real board landmarks.

## Implementation guidance

- Prefer Java for application/game logic and Angular for the user interface;
  use Python where OpenCV and vision tooling make it the practical choice.
- Keep scoring rules in the backend, not duplicated in the detector or UI.
- Design the camera-to-board calibration process before relying on image
  coordinates. A pixel position is not a score.
- Prefer confidence-aware behavior and a manual review path until the vision
  system has been validated against real throws and difficult occlusions.
  The autopilot automates detection and delivery only; every observation stays
  `reviewRequired` and a person confirms, corrects or rejects it. Do not add
  automatic confirmation or scoring without validation evidence.
- Keep interfaces and persisted formats versionable. Make API errors visible;
  avoid fallback behavior that looks like a successful detection.
- Preserve existing user changes and follow the conventions of the component
  being edited.
- After Python changes, run the focused tests above. For the camera service,
  also check `/health`, `/cameras`, and `/docs`; validate camera behavior with
  the actual USB hardware when available.

## Suggested next milestones

1. Run the autopilot on the actual three USB cameras: lock autofocus/exposure
   (`AUTOSCORER_CAMERA_LOCK=1`), check device indexes and frame rates, confirm the
   camera views once, and tune the settle/arming times and the scene thresholds in
   `scene.py` against live footage. Record any sessions where it misbehaves as
   fixtures.
2. Validate the planar calibration tool with real camera images; use 8 or more
   landmarks so the fit residual is meaningful; add lens distortion correction if
   measurements show it is needed.
3. Improve localization with ground truth: collect doubles, trebles, ring edges,
   grouped darts, occlusion and varied lighting; label by segment as well as
   millimetres; train the HOG/SVM model (or a small learned keypoint model) and
   compare per-ring/segment results against the shaft-line baseline.
4. Validate multi-camera fusion against real throws and difficult occlusions; keep
   scores review-only until evidence is broad enough to support stronger
   conclusions (the dashboard already shows how close each proposal is to a wire).
5. Packaging: serve the built Angular bundle from the Java backend (one origin, no
   dev server or proxy). `scripts\start-autoscorer.ps1` already starts the three
   processes together; a `jpackage`/PyInstaller bundle is the next step if
   non-developers will use it.
