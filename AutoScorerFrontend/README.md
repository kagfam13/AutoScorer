# AutoScorer frontend

Angular dashboard for the local AutoScorer Java backend and Python vision
service. It supports X01 game setup, live score display, manual observation
review and correction, manual dart entry, undo, and camera/autopilot status. It
deliberately does not turn a camera estimate into a score without explicit
review, and it never computes a score itself: the backend maps every board
coordinate to a segment and applies the game rules.

## Run locally

Requires Node.js 22.22.3 or newer (22.x, 24.15+ or 26+; the Angular 22 CLI
refuses older releases) and npm. Start `AutoScorerBackend` on port 8080 and
`AutoScorerVision` on port 8765, then run:

```powershell
npm install
npm start
```

Open <http://localhost:4200>. The Angular dev server proxies `/api` to the
Java backend and the Python API paths (`/cameras`, `/calibrations`,
`/tip-model`, `/auto`, and related routes) directly to the vision service. The
calibration page's root-relative requests therefore work on port 4200 too, and
so do the two live event streams (see [Live updates](#live-updates)), which use
the same routes and need no proxy rule of their own. The proxy pipes the
upstream response through without buffering, so events arrive as they are sent;
when an upstream service is not running it answers `502`, which the browser
treats as a failed stream (see the reconnect rules below).

## What the dashboard offers

- **Incoming darts** lists the pending vision observations, oldest first. Each
  shows the segment the backend proposes for its coordinate (for example
  "Triple 20 · 60") and a "near wire, verify" warning when the coordinate is
  closer than 3 mm to a wire. While a game is in progress the oldest pending
  dart of that game opens automatically; a selection you made is never
  replaced, and the next dart opens after you confirm, correct or reject one.
- **Correcting a dart**: click the dartboard pad where the dart actually is, or
  type the X/Y millimetres (the two stay in sync). The blue diamond is the
  camera estimate. With the pad focused, the arrow keys move the marker 1 mm
  (Shift: 5 mm) and Enter uses it. The grey band outside the double ring is
  clickable and records a miss; the backend decides the segment from the
  coordinate.
- **Add dart manually** (collapsed by default) records a dart the cameras
  missed: pick the spot on the pad, give a reason, and the backend scores it
  as a manual dart. Reject any later camera observation of the same dart.
- **Recent darts** comes from `GET /api/v1/games/{id}/darts`, so it survives a
  reload. Undone darts are hidden unless you show them.
- **Vision autopilot** shows what the vision service reports (`/auto/status`):
  state, reason, darts on the board, counters, delivery queue, per-camera
  calibration and identity warnings. Pause, Resume and Re-arm control it, and
  "Confirm camera views" appears while a camera view is unverified. When the
  vision service is down or too old, the panel says so and the rest of the
  dashboard keeps working.
- **Keyboard shortcuts** apply while no field or button has focus: `Enter`
  confirms the selected dart (only if it has a coordinate) and `N` opens the
  next one. Nothing is confirmed automatically.

## Live updates

The dashboard is pushed instead of polled. It opens two server-sent event
streams (`EventSource`), both same-origin:

| Stream | Served by | Events |
| --- | --- | --- |
| `GET /api/v1/events` | Java backend | `game.created`, `game.updated`, `observation.created`, `observation.updated`. Each carries `sequence`, `occurredAt`, `gameId`, `observationId`, `revision` and `state` (nullable), but no game data. |
| `GET /auto/stream` | Vision service | `autopilot.status` (the body of `GET /auto/status`) and `cameras.status` (the body of `GET /cameras`): complete snapshots, sent again whenever they change. |

Both streams send a `ready` event first. The dashboard takes the browser's
`open` event, which fires just before it, as the (re)connect signal and does not
need to read `ready` itself. `: keep-alive` comments and the `retry: 3000` hint
are handled by the browser and are invisible to the page.

- **A backend notification only says that something changed.** Any of the four
  types reloads the game and the pending queue over REST, and nothing else (no
  vision requests). One backend reload runs at a time: notifications that arrive
  while it is running collapse into exactly one trailing reload that starts
  after it, so a burst costs at most one extra request. Commands (confirm,
  correct, reject, undo, manual dart, start game) still refresh explicitly; the
  notifications they cause are coalesced the same way, and a response that
  predates a command is dropped as before.
- **Nothing is replayed after a reconnect.** Every (re)open of the backend
  stream therefore reloads the game and the queue at once. Every (re)open of the
  vision stream fetches `GET /tip-model/status` once, because that only changes
  with the vision process; the two snapshots follow immediately on the stream.
- **Vision snapshots are applied as they arrive, without an HTTP request.** They
  are validated first: a malformed payload is logged and dropped. The vision
  service counts as online while its stream is live and has pushed the cameras;
  otherwise the result of the last REST read decides. A REST read that was in
  flight when a snapshot arrived never overwrites it.
- **Reconnecting.** While the browser retries by itself (`readyState`
  `CONNECTING`) the stream shows as reconnecting. An HTTP error or a wrong
  content type closes an `EventSource` for good and the browser never retries
  that, so the dashboard recreates the stream after 1, 2, 4 and 8 seconds and
  then every 15 seconds, starting again at 1 second after a successful open.
- **Safety net and fallback poll.** The full dashboard poll (game, queue,
  cameras, tip model, autopilot) runs every 30 seconds while both streams are
  live, to catch whatever was never pushed, and every 4 seconds, as it always
  did, while either stream is connecting, reconnecting or paused. The first load
  runs immediately. Switching between the two modes restarts the countdown, so a
  stream that drops triggers a poll at once. If a stream is unavailable the
  dashboard simply keeps polling.
- **A hidden tab releases its connections.** HTTP/1.1 lets a browser open only
  six connections per origin, shared by every tab, and each tab now holds two
  streams. A tab that stays hidden for 30 seconds therefore closes both and
  reconnects the moment it is visible again, which triggers the usual full
  refresh on open.

The header shows one chip for both streams. Its tooltip and screen-reader text
name the state of each stream.

| Chip | Meaning |
| --- | --- |
| `Live` (green dot) | Both streams are live. |
| `Connecting…` / `Reconnecting…` (amber dot) | At least one stream is opening or was lost; the dashboard polls every 4 seconds meanwhile. |
| `Paused (tab hidden)` | The hidden-tab pause is in effect. |
| `Polling every 4 s` | The browser cannot create an `EventSource`, so the dashboard only polls. |

`LiveUpdatesService` (`src/app/core/live-updates.service.ts`) owns both streams.
It creates its `EventSource`s through the `EVENT_SOURCE_FACTORY` token and reads
the tab's visibility from the injected `DOCUMENT`, so specs drive it with the
fake in `src/app/testing/fake-event-source.ts` and `fakeAsync`.

## Checks

```powershell
npm run build
npm test -- --watch=false --browsers=ChromeHeadless
```

Live updates arrive over server-sent events (see above); the frontend does not
use WebSockets.

## Toolchain

Angular 22 with the esbuild/Vite builders from `@angular/build` (the webpack
`@angular-devkit/build-angular` package and its several hundred dependencies
were dropped), TypeScript 6 and Karma/Jasmine for tests. The dashboard
container keeps mutable fields rather than signals, so `app.config.ts` opts in
to zone-based change detection with `provideZoneChangeDetection()`; going
zoneless would first need that state converted to signals. The Angular team
now steers new projects to Vitest instead of Karma; this project has not
moved yet, so the 133 specs still run in a Karma-launched browser (Chrome or
Edge). If your Chrome cannot start headless, point `CHROME_BIN` at another
Chromium-based browser.
