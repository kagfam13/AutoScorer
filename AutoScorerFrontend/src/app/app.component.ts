import { HttpErrorResponse } from '@angular/common/http';
import { CommonModule } from '@angular/common';
import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  HostListener,
  OnInit,
  ViewChild,
  inject
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { FormsModule } from '@angular/forms';
import {
  Observable,
  catchError,
  combineLatest,
  defer,
  distinctUntilChanged,
  exhaustMap,
  finalize,
  forkJoin,
  map,
  merge,
  of,
  switchMap,
  tap,
  throwError,
  timer
} from 'rxjs';
import { BackendApiService } from './core/backend-api.service';
import { FALLBACK_POLL_MS, LiveStatusView, SAFETY_POLL_MS, describeLiveStatus } from './core/live-status';
import { LiveUpdatesService } from './core/live-updates.service';
import {
  AutopilotCommand,
  AutopilotStatus,
  CameraStatus,
  GameState,
  ObservationRecord,
  PendingObservations,
  PointMm,
  ScoredObservation,
  StartGameRequest,
  TipModelStatus
} from './core/models';
import {
  contributingCameraCount,
  nextReviewable,
  observationPoint,
  oldestPendingForGame
} from './core/review-queue';
import { humanize, isNearWire, proposedSegmentText, segmentLabel } from './core/segment-label';
import { DartboardPadComponent } from './dartboard-pad/dartboard-pad.component';
import { roundToTenthMm } from './dartboard-pad/dartboard-geometry';
import {
  ManualDartEntry,
  ManualDartPanelComponent
} from './manual-dart-panel/manual-dart-panel.component';
import { RecentDartsComponent } from './recent-darts/recent-darts.component';
import {
  AutopilotBusyAction,
  VisionStatusComponent
} from './vision-status/vision-status.component';

interface BackendSnapshot {
  game: GameState | null;
  queue: PendingObservations;
}

interface VisionSnapshot {
  cameras: CameraStatus[] | null;
  tipModel: TipModelStatus | null;
  autopilot: AutopilotStatus | null;
}

// A response carries the number its request was issued under, so it can be dropped as stale when it is applied.
type BackendResponse =
  | { request: number; snapshot: BackendSnapshot }
  | { request: number; error: unknown };

interface VisionResponse {
  request: number;
  snapshot: VisionSnapshot;
}

interface DashboardResponse {
  backend: BackendResponse;
  vision: VisionResponse;
}

const AUTOPILOT_MESSAGES: Record<AutopilotCommand, string> = {
  pause: 'Autopilot paused. Throws are not detected until you resume it.',
  resume: 'Autopilot resumed.',
  rearm: 'Re-arming: the board baseline is captured again once the scene is stable.'
};
// Enter keeps its normal meaning on these; N is only ignored while typing.
const INTERACTIVE_ELEMENTS =
  'a[href], button, input, select, textarea, summary, [contenteditable], [role="application"]';
const TEXT_ENTRY_ELEMENTS = 'input, select, textarea, [contenteditable], [role="application"]';

@Component({
  selector: 'app-root',
  imports: [
    CommonModule,
    FormsModule,
    DartboardPadComponent,
    ManualDartPanelComponent,
    RecentDartsComponent,
    VisionStatusComponent
  ],
  templateUrl: './app.component.html',
  styleUrl: './app.component.scss',
  changeDetection: ChangeDetectionStrategy.Eager
})
export class AppComponent implements OnInit {
  private readonly api = inject(BackendApiService);
  private readonly live = inject(LiveUpdatesService);
  private readonly destroyRef = inject(DestroyRef);
  private dashboardRequests = 0;
  private minimumRequest = 0;
  private visionRequests = 0;
  private minimumVisionRequest = 0;
  private loadsInFlight = 0;
  private backendReloadRunning = false;
  private backendReloadPending = false;
  // What the last vision REST read said; the vision stream takes over while it is live.
  private visionReachable = false;
  // A cameras.status snapshot arrived on the current vision connection.
  private camerasPushed = false;
  private markerCache: PointMm | null = null;

  @ViewChild(ManualDartPanelComponent) private manualPanel?: ManualDartPanelComponent;

  readonly startingScores = [101, 201, 301, 501, 701, 1001];
  readonly pointOf = observationPoint;
  readonly cameraCount = contributingCameraCount;
  readonly proposedText = proposedSegmentText;
  readonly isNearWire = isNearWire;
  readonly humanize = humanize;

  playerNames = ['Player 1', 'Player 2'];
  startingScore = 501;
  doubleOut = true;
  doubleIn = false;
  setupNextGame = false;

  backendOnline = false;
  refreshing = false;
  backendError = '';
  message = '';
  messageIsError = false;
  game: GameState | null = null;
  observations: ObservationRecord[] = [];
  selectedObservation: ObservationRecord | null = null;
  selectionIsAutomatic = false;
  nextCursor: string | null = null;
  cameras: CameraStatus[] = [];
  tipModel: TipModelStatus | null = null;
  autopilot: AutopilotStatus | null = null;
  autopilotBusy: AutopilotBusyAction = '';
  reviewGame: GameState | null = null;
  reviewGameLoading = false;

  correctedX: number | null = null;
  correctedY: number | null = null;
  correctionReason = '';
  rejectionReason = '';
  actionBusy = '';

  ngOnInit(): void {
    this.pollDashboard();
    this.followLiveUpdates();
    // Started after the subscriptions above exist and stopped after they are torn down (callbacks run in order).
    this.live.start();
    this.destroyRef.onDestroy(() => this.live.stop());
  }

  /** Online while the vision stream is live and has pushed the cameras; otherwise the last REST read decides. */
  get visionOnline(): boolean {
    return (this.camerasPushed && this.live.vision.state === 'live') || this.visionReachable;
  }

  get liveStatus(): LiveStatusView {
    return describeLiveStatus(this.live.backend.state, this.live.vision.state);
  }

  get currentPlayer(): GameState['players'][number] | null {
    return this.game?.players.find(
      (player) => player.playerId === this.game?.currentPlayerId
    ) ?? null;
  }

  get winnerName(): string | null {
    if (!this.game?.winnerPlayerId) {
      return null;
    }
    return this.game.players.find(
      (player) => player.playerId === this.game?.winnerPlayerId
    )?.name ?? null;
  }

  get reviewGameId(): string | null {
    if (this.selectedObservation?.gameId) {
      return this.selectedObservation.gameId;
    }
    return this.game?.status === 'in_progress' ? this.game.gameId : null;
  }

  get canReviewSelected(): boolean {
    return Boolean(
      this.selectedObservation &&
      this.reviewGame?.status === 'in_progress' &&
      this.reviewGame.gameId === this.reviewGameId &&
      !this.actionBusy
    );
  }

  get canConfirmSelected(): boolean {
    return (
      this.canReviewSelected &&
      !!this.selectedObservation &&
      observationPoint(this.selectedObservation) !== null
    );
  }

  get pendingWithoutCoordinate(): number {
    return this.observations.filter((observation) => observationPoint(observation) === null).length;
  }

  /** The numeric inputs as one stable object, so the pad only redraws when they change. */
  get correctionMarker(): PointMm | null {
    const x = this.correctedX;
    const y = this.correctedY;
    if (x === null || y === null || !Number.isFinite(x) || !Number.isFinite(y)) {
      return null;
    }
    if (this.markerCache?.x !== x || this.markerCache?.y !== y) {
      this.markerCache = { x, y };
    }
    return this.markerCache;
  }

  get reviewAnnouncement(): string {
    const selected = this.selectedObservation;
    if (!selected) {
      return '';
    }
    const proposed = selected.proposedSegment;
    const subject = proposed
      ? proposedSegmentText(proposed)
      : this.formatPoint(observationPoint(selected));
    return `Dart to review: ${subject}${isNearWire(proposed) ? ', near wire, verify' : ''}.`;
  }

  addPlayer(): void {
    if (this.playerNames.length < 8) {
      this.playerNames = [...this.playerNames, `Player ${this.playerNames.length + 1}`];
    }
  }

  removePlayer(index: number): void {
    if (this.playerNames.length > 1) {
      this.playerNames = this.playerNames.filter((_, playerIndex) => playerIndex !== index);
    }
  }

  prepareNextGame(): void {
    if (this.game?.status === 'completed') {
      this.playerNames = this.game.players.map((player) => player.name);
      this.setupNextGame = true;
    }
  }

  startGame(): void {
    const players = this.playerNames
      .map((name) => name.trim())
      .filter((name) => name.length > 0);
    if (players.length === 0) {
      this.showMessage('Add at least one player with a name.', true);
      return;
    }

    const request: StartGameRequest = {
      variant: 'x01',
      startingScore: Number(this.startingScore),
      doubleOut: this.doubleOut,
      doubleIn: this.doubleIn,
      players: players.map((name) => ({ name }))
    };
    this.actionBusy = 'start';
    this.api.startGame(request)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (game) => {
          this.game = game;
          this.setupNextGame = false;
          this.reviewGame = game;
          this.showMessage(`${game.startingScore} game started.`);
          this.actionBusy = '';
          this.refresh();
        },
        error: (error: unknown) => this.handleActionError(error, 'Could not start the game')
      });
  }

  selectObservation(observation: ObservationRecord, automatic = false): void {
    this.selectedObservation = observation;
    this.selectionIsAutomatic = automatic;
    const point = observationPoint(observation);
    this.correctedX = point ? roundToTenthMm(point.x) : null;
    this.correctedY = point ? roundToTenthMm(point.y) : null;
    this.correctionReason = '';
    this.rejectionReason = '';
    this.syncReviewGame();
  }

  onPadPoint(point: PointMm): void {
    this.correctedX = point.x;
    this.correctedY = point.y;
  }

  loadMore(): void {
    if (!this.nextCursor || this.actionBusy) {
      return;
    }
    this.actionBusy = 'more';
    this.api.pendingObservations(25, this.nextCursor)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (page) => {
          const knownIds = new Set(this.observations.map((item) => item.observationId));
          this.observations = [
            ...this.observations,
            ...page.items.filter((item) => !knownIds.has(item.observationId))
          ];
          this.nextCursor = page.nextCursor;
          this.actionBusy = '';
        },
        error: (error: unknown) => this.handleActionError(error, 'Could not load more observations')
      });
  }

  confirmObservation(): void {
    const observation = this.selectedObservation;
    const game = this.reviewGame;
    if (!observation || !game || !this.canConfirmSelected) {
      return;
    }
    this.actionBusy = 'confirm';
    this.api.confirmObservation(observation, game)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (result) => this.onScored(result, 'Estimate confirmed'),
        error: (error: unknown) => this.handleActionError(error, 'Could not confirm the estimate')
      });
  }

  correctObservation(): void {
    const observation = this.selectedObservation;
    const game = this.reviewGame;
    if (!observation || !game || !this.canReviewSelected) {
      return;
    }
    if (
      this.correctedX === null ||
      this.correctedY === null ||
      !Number.isFinite(this.correctedX) ||
      !Number.isFinite(this.correctedY)
    ) {
      this.showMessage('Enter a valid X and Y coordinate in millimeters.', true);
      return;
    }
    const reason = this.correctionReason.trim();
    if (!reason) {
      this.showMessage('Add a short reason for the coordinate correction.', true);
      return;
    }
    this.actionBusy = 'correct';
    const point: PointMm = { x: Number(this.correctedX), y: Number(this.correctedY) };
    this.api.correctObservation(observation, game, point, reason)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (result) => this.onScored(result, 'Corrected coordinate scored'),
        error: (error: unknown) => this.handleActionError(error, 'Could not correct the estimate')
      });
  }

  rejectObservation(): void {
    const observation = this.selectedObservation;
    const reason = this.rejectionReason.trim();
    if (!observation || this.actionBusy) {
      return;
    }
    if (!reason) {
      this.showMessage('Add a reason before rejecting an observation.', true);
      return;
    }
    this.actionBusy = 'reject';
    this.api.rejectObservation(observation, reason)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: () => {
          this.showMessage('Observation rejected. The game score was not changed.');
          this.clearSelection();
          this.actionBusy = '';
          this.afterAction();
        },
        error: (error: unknown) => this.handleActionError(error, 'Could not reject the observation')
      });
  }

  addManualDart(entry: ManualDartEntry): void {
    const game = this.game;
    if (!game || game.status !== 'in_progress' || this.actionBusy) {
      return;
    }
    this.actionBusy = 'manual';
    this.api.addManualDart(game, entry.point, entry.reason)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (result) => {
          this.manualPanel?.reset();
          this.onScored(result, 'Manual dart recorded', true);
        },
        error: (error: unknown) => this.handleActionError(error, 'Could not record the manual dart')
      });
  }

  undoLastDart(): void {
    const game = this.game;
    if (!game || game.revision <= 1 || this.actionBusy) {
      return;
    }
    this.actionBusy = 'undo';
    this.api.undoLastDart(game)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (result) => {
          this.game = result.game;
          this.showMessage('Last confirmed dart undone.');
          this.actionBusy = '';
          this.afterAction();
        },
        error: (error: unknown) => this.handleActionError(error, 'Could not undo the last dart')
      });
  }

  runAutopilot(command: AutopilotCommand): void {
    if (this.autopilotBusy) {
      return;
    }
    this.autopilotBusy = command;
    this.api.autopilotCommand(command)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (status) => {
          this.autopilot = status;
          this.autopilotBusy = '';
          this.showMessage(AUTOPILOT_MESSAGES[command]);
        },
        error: (error: unknown) => {
          this.autopilotBusy = '';
          this.showMessage(this.errorMessage(error, `Could not ${command} the autopilot`), true);
        }
      });
  }

  confirmCameraViews(): void {
    if (this.autopilotBusy) {
      return;
    }
    this.autopilotBusy = 'confirm-views';
    this.api.confirmCameraViews()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: ({ confirmedCameraIds }) => {
          this.autopilotBusy = '';
          this.showMessage(
            confirmedCameraIds.length
              ? `Camera views confirmed for ${confirmedCameraIds.length === 1 ? 'camera' : 'cameras'} ${confirmedCameraIds.join(', ')}.`
              : 'No camera view needed confirmation.'
          );
          this.refresh();
        },
        error: (error: unknown) => {
          this.autopilotBusy = '';
          this.showMessage(this.errorMessage(error, 'Could not confirm the camera views'), true);
        }
      });
  }

  refresh(): void {
    this.loadDashboard()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((response) => this.applyDashboard(response));
  }

  formatPoint(point: PointMm | null): string {
    if (!point) {
      return 'No fused coordinate';
    }
    return `X ${point.x.toFixed(1)} · Y ${point.y.toFixed(1)} mm`;
  }

  trackByObservation(_: number, observation: ObservationRecord): string {
    return observation.observationId;
  }

  // Shortcuts only apply while no field or button has focus, so they never hijack typing or a focused control.
  @HostListener('document:keydown', ['$event'])
  onDocumentKeydown(event: KeyboardEvent): void {
    if (event.defaultPrevented || event.repeat || event.ctrlKey || event.altKey || event.metaKey) {
      return;
    }
    const target = event.target instanceof Element ? event.target : null;
    if (event.key === 'Enter') {
      if (!target?.closest(INTERACTIVE_ELEMENTS) && this.canConfirmSelected) {
        event.preventDefault();
        this.confirmObservation();
      }
    } else if (event.key.toLowerCase() === 'n' && !target?.closest(TEXT_ENTRY_ELEMENTS)) {
      const next = nextReviewable(
        this.observations,
        this.game,
        this.selectedObservation?.observationId ?? null
      );
      if (next) {
        event.preventDefault();
        this.selectObservation(next);
      }
    }
  }

  // Polls every FALLBACK_POLL_MS while either stream is not live and every SAFETY_POLL_MS while both are. A change
  // of mode restarts the countdown: a stream that drops triggers a poll at once, and both streams coming back
  // leave a full interval before the next one. The first poll runs immediately.
  private pollDashboard(): void {
    combineLatest([this.live.backend.state$, this.live.vision.state$])
      .pipe(
        map(([backend, vision]) => backend === 'live' && vision === 'live'),
        distinctUntilChanged(),
        switchMap((bothLive, index) =>
          timer(bothLive && index > 0 ? SAFETY_POLL_MS : 0, bothLive ? SAFETY_POLL_MS : FALLBACK_POLL_MS)
        ),
        exhaustMap(() => this.loadDashboard()),
        takeUntilDestroyed(this.destroyRef)
      )
      .subscribe((response) => this.applyDashboard(response));
  }

  private followLiveUpdates(): void {
    // A backend notification carries no state, so it reloads the game and the queue. So does every (re)open,
    // because nothing is replayed after a reconnect.
    merge(this.live.backend.opened$, this.live.backendEvents$)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(() => this.reloadBackend());

    // The tip model status only changes with the vision process, which a reconnect may have restarted.
    this.live.vision.opened$
      .pipe(
        tap(() => {
          this.camerasPushed = false;
        }),
        switchMap(() => this.api.tipModelStatus().pipe(catchError(() => of(null)))),
        takeUntilDestroyed(this.destroyRef)
      )
      .subscribe((tipModel) => {
        this.tipModel = tipModel;
      });

    this.live.autopilotStatus$.pipe(takeUntilDestroyed(this.destroyRef)).subscribe((status) => {
      this.discardInFlightVisionResponses();
      this.autopilot = status;
    });

    this.live.cameraStatus$.pipe(takeUntilDestroyed(this.destroyRef)).subscribe((cameras) => {
      this.discardInFlightVisionResponses();
      this.camerasPushed = true;
      this.cameras = cameras;
    });
  }

  // Runs one backend reload at a time. Notifications that arrive meanwhile collapse into a single trailing
  // reload, which starts after the running one finished and so sees every change announced before it.
  private reloadBackend(): void {
    if (this.backendReloadRunning) {
      this.backendReloadPending = true;
      return;
    }
    this.backendReloadRunning = true;
    this.loadBackend()
      .pipe(
        finalize(() => this.finishBackendReload()),
        takeUntilDestroyed(this.destroyRef)
      )
      .subscribe((response) => this.applyBackendResponse(response));
  }

  private finishBackendReload(): void {
    this.backendReloadRunning = false;
    if (this.backendReloadPending && !this.destroyRef.destroyed) {
      this.backendReloadPending = false;
      this.reloadBackend();
    }
  }

  // The backend part (game and queue) and the vision part are read side by side but settle on their own, so
  // a failure or a stale response on one side never hides the other.
  private loadDashboard(): Observable<DashboardResponse> {
    return forkJoin({ backend: this.loadBackend(), vision: this.loadVision() });
  }

  private loadBackend(): Observable<BackendResponse> {
    return defer(() => {
      const request = ++this.dashboardRequests;
      this.beginLoad();
      return forkJoin({
        game: this.api.activeGame().pipe(
          catchError((error: unknown) => this.isNotFound(error) ? of(null) : throwError(() => error))
        ),
        queue: this.api.pendingObservations(25)
      }).pipe(
        map((snapshot): BackendResponse => ({ request, snapshot })),
        catchError((error: unknown) => of<BackendResponse>({ request, error })),
        finalize(() => this.endLoad())
      );
    });
  }

  private loadVision(): Observable<VisionResponse> {
    return defer(() => {
      const request = ++this.visionRequests;
      this.beginLoad();
      return forkJoin({
        cameras: this.api.cameras().pipe(catchError(() => of(null))),
        tipModel: this.api.tipModelStatus().pipe(catchError(() => of(null))),
        autopilot: this.api.autopilotStatus().pipe(catchError(() => of(null)))
      }).pipe(
        map((snapshot): VisionResponse => ({ request, snapshot })),
        finalize(() => this.endLoad())
      );
    });
  }

  private beginLoad(): void {
    this.loadsInFlight++;
    this.refreshing = true;
  }

  private endLoad(): void {
    this.loadsInFlight--;
    this.refreshing = this.loadsInFlight > 0;
  }

  // Responses can arrive out of order; one older than an applied response is dropped.
  private acceptResponse(request: number): boolean {
    if (request < this.minimumRequest) {
      return false;
    }
    this.minimumRequest = request;
    return true;
  }

  // Requests sent before an action finished would show the state from before it.
  private discardInFlightResponses(): void {
    this.minimumRequest = this.dashboardRequests + 1;
  }

  // Vision reads are ordered on their own. A pushed snapshot is newer than every read still in flight.
  private acceptVisionResponse(request: number): boolean {
    if (request < this.minimumVisionRequest) {
      return false;
    }
    this.minimumVisionRequest = request;
    return true;
  }

  private discardInFlightVisionResponses(): void {
    this.minimumVisionRequest = this.visionRequests + 1;
  }

  private applyDashboard(response: DashboardResponse): void {
    this.applyBackendResponse(response.backend);
    this.applyVisionResponse(response.vision);
  }

  private applyBackendResponse(response: BackendResponse): void {
    if (!this.acceptResponse(response.request)) {
      return;
    }
    if ('error' in response) {
      this.backendOnline = false;
      this.backendError = this.errorMessage(response.error, 'Cannot reach the Java backend');
      return;
    }
    const { game, queue } = response.snapshot;
    this.backendOnline = true;
    this.backendError = '';
    if (game) {
      this.game = game;
    } else if (this.game?.status !== 'completed') {
      this.game = null;
    }
    this.syncQueue(queue);
    this.autoSelectOldest();
    this.syncReviewGame();
  }

  private applyVisionResponse(response: VisionResponse): void {
    if (!this.acceptVisionResponse(response.request)) {
      return;
    }
    const { cameras, tipModel, autopilot } = response.snapshot;
    this.visionReachable = cameras !== null;
    if (this.live.vision.state === 'live') {
      // The stream is authoritative while it is live, so a failed read must not erase what it pushed.
      this.cameras = cameras ?? this.cameras;
      this.tipModel = tipModel ?? this.tipModel;
      this.autopilot = autopilot ?? this.autopilot;
    } else {
      this.cameras = cameras ?? [];
      this.tipModel = tipModel;
      this.autopilot = autopilot;
    }
  }

  private syncQueue(page: PendingObservations): void {
    this.observations = page.items;
    this.nextCursor = page.nextCursor;
    const selectedId = this.selectedObservation?.observationId;
    if (!selectedId) {
      return;
    }
    const current = page.items.find((item) => item.observationId === selectedId);
    if (current) {
      this.selectedObservation = current;
    } else {
      this.clearSelection();
    }
  }

  // Only fills an empty selection, so a choice the user made is never replaced.
  private autoSelectOldest(): void {
    if (this.selectedObservation) {
      return;
    }
    const oldest = oldestPendingForGame(this.observations, this.game);
    if (oldest) {
      this.selectObservation(oldest, true);
    }
  }

  private clearSelection(): void {
    this.selectedObservation = null;
    this.selectionIsAutomatic = false;
    this.reviewGame = null;
  }

  private syncReviewGame(): void {
    const observation = this.selectedObservation;
    if (!observation) {
      this.reviewGame = null;
      return;
    }
    const targetGameId = observation.gameId ?? (
      this.game?.status === 'in_progress' ? this.game.gameId : null
    );
    if (!targetGameId) {
      this.reviewGame = null;
      return;
    }
    if (this.game?.gameId === targetGameId) {
      this.reviewGame = this.game;
      return;
    }
    if (this.reviewGame?.gameId === targetGameId || this.reviewGameLoading) {
      return;
    }
    this.reviewGameLoading = true;
    this.api.game(targetGameId)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (game) => {
          this.reviewGameLoading = false;
          if (this.reviewGameId === targetGameId) {
            this.reviewGame = game;
          } else {
            this.syncReviewGame();
          }
        },
        error: () => {
          this.reviewGameLoading = false;
          if (this.reviewGameId === targetGameId) {
            this.reviewGame = null;
          } else {
            this.syncReviewGame();
          }
        }
      });
  }

  private onScored(result: ScoredObservation, message: string, keepSelection = false): void {
    this.game = result.game;
    this.showMessage(
      `${message}: ${segmentLabel(result.scoringResult)} · ${result.scoringResult.points} points.`
    );
    if (!keepSelection) {
      this.clearSelection();
    }
    this.actionBusy = '';
    this.afterAction();
  }

  private afterAction(): void {
    this.discardInFlightResponses();
    this.refresh();
  }

  private handleActionError(error: unknown, fallback: string): void {
    this.actionBusy = '';
    this.showMessage(this.errorMessage(error, fallback), true);
    if (this.isConflict(error)) {
      this.refresh();
    }
  }

  private showMessage(message: string, isError = false): void {
    this.message = message;
    this.messageIsError = isError;
  }

  private isNotFound(error: unknown): boolean {
    return error instanceof HttpErrorResponse && error.status === 404;
  }

  private isConflict(error: unknown): boolean {
    return error instanceof HttpErrorResponse && error.status === 409;
  }

  private errorMessage(error: unknown, fallback: string): string {
    if (error instanceof HttpErrorResponse) {
      const detail = error.error?.detail ?? error.error?.title;
      if (typeof detail === 'string') {
        return detail;
      }
      if (error.status === 0) {
        return 'Cannot reach the service. Check that the Java backend and Python vision service are running.';
      }
    }
    return fallback;
  }
}
