# AutoScorer Vision

Local Python service for USB camera capture and early dart-detection development.
It owns the cameras and exposes camera status, snapshots, board calibration, and
changed-region candidates over HTTP. It does not calculate dart scores.

## Run

Use Python 3.10 or newer:

```powershell
cd C:\Projects\AutoScorer\AutoScorerVision
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
py -m pip install -e . --no-deps
$env:AUTOSCORER_CAMERA_INDICES = "1,2,3"
py -m autoscorervision
```

Open `http://127.0.0.1:8765/docs` to inspect and try the API. Camera indexes and
the listening address can be changed with `AUTOSCORER_CAMERA_INDICES`,
`AUTOSCORER_HOST`, and `AUTOSCORER_PORT`.
The default indexes exclude the laptop's built-in camera at index `0`; OpenCV
device indexes can vary, so override them if the USB cameras appear at different
indexes on your PC.

## Camera calibration

Open `http://127.0.0.1:8765/calibration`, select a camera, and follow the
highlighted four steps. Click the center of the outer double wire in the 20,
6, 3, and 11 segments, in that order. Use the printed number labels to find
each point; camera views may be rotated, so do not use screen top/right as a
guide. The tool fills in the standard board coordinates automatically:
origin at the bull, +X right, +Y up, and an outer double-wire radius of about
170 mm. Review the numbered marks and save. After saving, click the camera
image to project a point onto the board preview.

Calibration is persisted under `%LOCALAPPDATA%\AutoScorer\Vision\calibrations.json`
by default; set `AUTOSCORER_CALIBRATION_PATH` to override it. Keep each camera
fixed after calibration and recalibrate if its position or image resolution
changes. This initial planar homography does not correct lens distortion.
Recorded image fixtures go under `tests/fixtures` by default; override this
with `AUTOSCORER_TEST_FIXTURE_PATH`. The model directory defaults to
`%LOCALAPPDATA%\AutoScorer\Vision\Models\dart-tip-prototype`; override it with
`AUTOSCORER_TIP_MODEL_PATH`.

## Detection workflow (prototype)

1. Confirm that the cameras are connected with `GET /cameras`.
2. Before a test throw, capture references for all cameras with the
   **Capture initial baseline for all cameras** button or
   `POST /cameras/baseline`.
   The batch operation leaves existing baselines unchanged if any camera has
   no frame available. Individual cameras can still be baselined with
   `POST /cameras/{camera_id}/baseline`.
3. After adding one dart, use
   `GET /cameras/{camera_id}/dart-candidates` or **Find dart-tip candidates**
   on the calibration page. Mark the same dart tip in each camera using the
   same test label; the comparison table shows the projected coordinates and
   disagreement across views.
4. Use **Project changed-region candidates** to inspect all changed boxes.
   Capture a new baseline before each additional test throw so previously
   present darts are not treated as new changes.
5. To test the trained model, calibrate each camera, capture baselines for all
   cameras, throw one dart, then click **Predict with trained model (all
   cameras)**. The page shows each camera's estimated board coordinates and
   marks its image point in teal. It combines only mutually agreeing camera
   coordinates (within 25 mm); single-view and conflicting results remain
   review-only, and outlier cameras are called out. After reviewing the result,
   click **Use current board as baseline for next dart** before throwing again;
   leave earlier darts in place. Nothing is a confirmed score. The model button
   is disabled if its artifact is not loaded; train it with the command in
   **Train the offline prototype**.
6. To send a reviewed estimate to Java, click **Queue reviewed estimate for
   Java**. The vision service maps the prediction to the v1 OpenAPI observation
   contract and POSTs it to
   `http://127.0.0.1:8080/api/v1/vision/observations`. A persistent SQLite
   outbox preserves each event ID and payload if delivery fails; use
   **Retry queued observations** when the backend is available. The Java
   service must still review/confirm the observation before scoring it.

Set `AUTOSCORER_BACKEND_URL` to override the Java base URL,
`AUTOSCORER_BACKEND_TIMEOUT_SECONDS` to change the request timeout, and
`AUTOSCORER_OUTBOX_PATH` to change the SQLite outbox location. The defaults are
`http://127.0.0.1:8080`, 3 seconds, and
`%LOCALAPPDATA%\AutoScorer\Vision\observation-outbox.sqlite3`.

The page's throw/test label groups manual clicks across camera views. Switch
camera, click the same physical impact point, and compare the reported
`Max disagreement`; it is the distance to the farthest matching camera mark.

The dart candidate endpoint first looks for image lines supported by changed
pixels that cross the calibrated 180 mm board boundary; it reports the
in-board line endpoint as a tip estimate. If no such line is found, it falls
back to the tapered-contour heuristic. `shapeScore` is a ranking heuristic,
not a probability. Verify every result against the image; neither method
produces a verified dart entry point. The changed-region preview maps box
centers, not impacts. Lighting changes, shadows, movement, and old baselines
can cause false candidates.
Multi-camera estimates remain conservative and manual-review-only. The Python
service can queue and deliver observations, but the Java receiver is not yet
present in this workspace; with no receiver running, events remain in the
outbox until retried.

## Guided fixture recording

Open `http://127.0.0.1:8765/test-fixtures`, enter a new lowercase fixture name,
and choose **Capture empty board** with no darts on the board. Choose **Yes —
add a dart**, throw one, then press **Capture after throw**. Select the clearest
camera to inspect its captured view, then click the physical impact location
on the 2D board diagram and save it. The diagram records board coordinates
directly (bull at `(0, 0)`, +X right, +Y up), without deriving the label from a
camera calibration. For each camera view, mark the tip **visible** or
**occluded / unclear**; this prevents hidden tips from becoming false training
targets. Repeat for up to three darts, leaving earlier darts on the board, then
finish the session. Each dart stores before/after images from every camera;
this recording does not modify the normal detector baseline. Use **Capture
no-dart change** for a real shadow or lighting change without a new dart; it
becomes the baseline for the next transition. **Record another set** resets
the form for the next empty-board setup without reloading the page.

After collecting samples, check completeness and volume with:

```powershell
py -m autoscorervision.fixture_dataset
```

It reports recorded dart throws, camera-view pairs, no-dart transitions, image
storage, per-camera visibility review, and missing or invalid files. It also
accepts a fixture directory and `--json` for a machine-readable report.

To label older recorded camera views, run:

```powershell
py -m autoscorervision.review_fixture_visibility
```

For each unreviewed view, press `V` if the impact tip is visible, `O` if it is
occluded/unclear, `S` to leave it for later, or `Q` to stop. The displayed
crosshair is only a calibration-based guide. Visibility labels are written to
the fixture manifest and dart label file.

Export the reviewed image pairs and session-grouped labels with:

```powershell
py -m autoscorervision.export_training_data --output .\training-export
```

The export contains `train.jsonl`, `validation.jsonl`, and `test.jsonl`, plus
the fixture-to-split map and summary. Image paths are relative to the fixture
root. Occluded and unreviewed views are excluded from positive training rows;
negative transitions are exported as no-new-dart samples. Older board-clicked
fixtures without visibility review remain unreviewed until recaptured or
annotated.

## Train the offline prototype

Train an OpenCV HOG/linear-SVM tip localizer on the current reviewed fixtures:

```powershell
$modelOutput = Join-Path $env:LOCALAPPDATA "AutoScorer\Vision\Models\dart-tip-prototype"
py -m autoscorervision.train_tip_model --output $modelOutput
```

The command re-exports the dataset, trains only on the train sessions, selects
an SVM-score threshold on validation sessions, and reports localization and
miss metrics on the held-out test sessions. It writes `model.yml`,
`metadata.json`, and the session split to the output directory. Restart the
vision service after training so it loads the updated artifact. Load the
artifact in Python with `HogDartTipModel.load(Path(model_directory))` and call
`predict(before_frame, after_frame)` to get the top image-space candidate.
The raw SVM score is a ranking margin, not a probability or calibrated
confidence. The live test endpoint is `GET /tip-model/predictions`; it compares
each current frame with the captured baseline and projects the top candidate
through that camera's calibration. `GET /tip-model/status` reports whether the
artifact loaded. The model is not used to record scores automatically.

This is a small-data prototype: board-coordinate labels projected into camera
views depend on calibration accuracy, and the current no-dart fixtures do not
include meaningful changed-region negatives. A zero false-positive count on
those unchanged pairs is not evidence that the model handles shadows,
lighting changes, or movement. Validate on new physical throws and hard
negatives before using it beyond offline experiments.

## Building an ML dataset

The audit command reports the current count. A handful of throws is useful for
smoke tests, not training. A practical plan is to collect 50–100 throws to
expose coverage gaps, then aim for 500–1,000 distinct throws for an initial
transfer-learning experiment. Expect to need thousands plus difficult
negatives before considering automatic scoring; these are planning ranges, not
guarantees. Count distinct physical throws, not each camera image as a
separate sample.

Spread throws across the full board, especially the thin doubles/trebles and
bull, as well as both isolated and tightly grouped darts. Include varied
lighting, shadows, partial occlusions, and dart styles. Capture no-dart
transitions too. New labels are selected on the board diagram, so the recorded
impact coordinate is independent of camera calibration. Older fixtures keep
their camera-clicked label provenance; treat image-space points projected into
other views from those legacy labels as calibration-derived, not manually
annotated. Keep camera mounts, resolution, and calibration fixed within this
first dataset; document setup changes in the fixture notes. When evaluating a
model, hold out whole fixture folders/sessions rather than randomly splitting
camera images, so near-identical views of the same throw cannot leak into both
training and evaluation. Use millimeter localization error, missed-throw rate,
and false-positive rate as key metrics; keep scoring deterministic and require
review until results are validated on unseen sessions.

## Offline dart fixture

Guided fixtures under `tests/fixtures/` contain per-dart before/after images
from each camera and a manually selected board-coordinate label.
`test_detector_fixtures.py` replays those pairs and compares candidates to the
saved coordinates. Since other views may be occluded, it requires a
within-tolerance result in at least one view for board-plane labels; legacy
camera-clicked labels are checked against the camera the user selected.
Negative transitions are saved and audited, but are not yet scored for false
positives by this localization regression test.
