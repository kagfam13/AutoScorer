# AutoScorer frontend

Angular dashboard for the local AutoScorer Java backend and Python vision
service. It supports X01 game setup, live score display, manual observation
review and correction, undo, and camera/model status. It deliberately does not
turn a camera estimate into a score without explicit review.

## Run locally

Requires Node.js and npm. Start `AutoScorerBackend` on port 8080 and
`AutoScorerVision` on port 8765, then run:

```powershell
npm install
npm start
```

Open <http://localhost:4200>. The Angular dev server proxies `/api` to the
Java backend and the Python API paths (`/cameras`, `/calibrations`,
`/tip-model`, and related routes) directly to the vision service. The
calibration page's root-relative requests therefore work on port 4200 too.

## Checks

```powershell
npm run build
npm test -- --watch=false --browsers=ChromeHeadless
```

The dashboard polls REST endpoints every four seconds; WebSocket updates and
server-provided game history are not implemented yet.
