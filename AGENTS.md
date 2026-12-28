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
                                          REST + live WebSocket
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
- Expose REST APIs for commands and queries and WebSocket updates for live
  state. Deduplicate observations using their event identifiers.

### Angular frontend

- Display the current game, player, turn, scores, recent darts, and history.
- Provide camera status, calibration/setup, and review/correction workflows.
- Communicate with the backend, not directly with the database. Use REST for
  commands/queries and WebSocket for live updates.

## Current implementation

`contracts\autoscorer-backend-v1.yaml` defines the local Java REST API
for vision observations, review/correction, and X01 game commands. The Java
backend implementation is in `AutoScorerBackend\`; WebSocket transport and
the Angular application are not implemented.

The Java backend uses Spring Boot, SQLite, and Java 21. It owns scoring and
game state, including review/correction, X01 turn rules, and undo. Run its
tests and service from `AutoScorerBackend` with `.\mvnw.cmd test` and
`.\mvnw.cmd spring-boot:run`.

The initial Python component lives in `AutoScorerVision\`:

- `src\autoscorervision\camera.py`: per-camera capture workers, status, and
  reconnect attempts.
- `src\autoscorervision\detector.py`: in-memory reference-frame comparison
  producing changed regions and heuristic narrow-end dart candidates.
- `src\autoscorervision\calibration.py`: persisted per-camera homographies from
  image pixels to board-plane millimeters.
- `src\autoscorervision\app.py`: FastAPI camera, calibration, projection,
  changed-region, and trained-model endpoints.
- `src\autoscorervision\backend_client.py`: maps a reviewed model prediction to
  the v1 observation contract, persists it in a SQLite outbox, and delivers or
  retries it over HTTP to the Java backend.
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
- `tests\test_calibration.py`, `tests\test_config.py`, `tests\test_detector.py`,
  `tests\test_app.py`, `tests\test_fixtures.py`,
  `tests\test_fixture_dataset.py`, `tests\test_export_training_data.py`,
  `tests\test_review_fixture_visibility.py`, `tests\test_tip_model.py`,
  `tests\test_backend_client.py`, and `tests\test_detector_fixtures.py`:
  focused tests.
- `tests\fixtures\dart_in_20\`: real three-camera snapshots and an approximate
  board-point label for offline shaft-localization regression tests. The
  fixture uses changed-region boxes, not stored before-throw images.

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
- `GET /cameras/{camera_id}/dart-candidates`: find changed contours with a
  line supported by changed pixels crossing the calibrated board boundary;
  use the in-board endpoint as a tip estimate, with tapered-contour detection
  as a fallback. `shapeScore` is a ranking heuristic, not confidence.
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

Run the vision unit tests from `AutoScorerVision`:

```powershell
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

The unit tests and calibration API smoke check have passed. A live service
reported three connected cameras at indexes 1–3 and 1280×720 during
development. One recorded throw near the approximate board point (-3.5, 51.8)
passes the offline candidate-recall test on all three views; this does not
validate ranking, baseline differencing, broad tip-localization accuracy, or
automatic scoring. The calibration workflow has not yet been exercised by
marking real board landmarks.

## Implementation guidance

- Prefer Java for application/game logic and Angular for the user interface;
  use Python where OpenCV and vision tooling make it the practical choice.
- Keep scoring rules in the backend, not duplicated in the detector or UI.
- Design the camera-to-board calibration process before relying on image
  coordinates. A pixel position is not a score.
- Prefer confidence-aware behavior and a manual review path until the vision
  system has been validated against real throws and difficult occlusions.
- Keep interfaces and persisted formats versionable. Make API errors visible;
  avoid fallback behavior that looks like a successful detection.
- Preserve existing user changes and follow the conventions of the component
  being edited.
- After Python changes, run the focused tests above. For the camera service,
  also check `/health`, `/cameras`, and `/docs`; validate camera behavior with
  the actual USB hardware when available.

## Suggested next milestones

1. Exercise camera capture with the actual three USB cameras; verify device
   indexes, stable frame rates, exposure, focus, and lighting.
2. Validate the planar calibration tool with real camera images; add lens
   distortion correction if measurements show it is needed.
3. Validate the narrow-end candidates against manually clicked tips across all
   three calibrated views; collect real single-dart and grouped-dart examples
   and improve localization using that ground truth.
4. Validate multi-camera fusion against real throws, difficult occlusions, and
   manually verified entry points; keep scores review-only until evidence is
   broad enough to support stronger conclusions.
5. Build the Angular game, setup, and observation-review screens on the Java
   REST API. Define a separate live-update contract if WebSocket delivery is
   needed.
