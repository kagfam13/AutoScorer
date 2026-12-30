import { HttpErrorResponse } from '@angular/common/http';
import { CommonModule } from '@angular/common';
import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  OnInit,
  inject
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { FormsModule } from '@angular/forms';
import { catchError, exhaustMap, forkJoin, of, tap, throwError, timer } from 'rxjs';
import { BackendApiService } from './core/backend-api.service';
import {
  CameraStatus,
  GameState,
  ObservationRecord,
  PendingObservations,
  PointMm,
  ScoredObservation,
  StartGameRequest,
  TipModelStatus
} from './core/models';

@Component({
  selector: 'app-root',
  standalone: true,
  imports: [CommonModule, FormsModule],
  templateUrl: './app.component.html',
  styleUrl: './app.component.scss',
  changeDetection: ChangeDetectionStrategy.Default
})
export class AppComponent implements OnInit {
  private readonly api = inject(BackendApiService);
  private readonly destroyRef = inject(DestroyRef);

  readonly startingScores = [101, 201, 301, 501, 701, 1001];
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
  nextCursor: string | null = null;
  cameras: CameraStatus[] = [];
  visionOnline = false;
  tipModel: TipModelStatus | null = null;
  reviewGame: GameState | null = null;
  reviewGameLoading = false;
  recentDarts: ScoredObservation[] = [];

  correctedX: number | null = null;
  correctedY: number | null = null;
  correctionReason = '';
  rejectionReason = '';
  actionBusy = '';

  ngOnInit(): void {
    timer(0, 4000)
      .pipe(
        exhaustMap(() => this.loadDashboard()),
        takeUntilDestroyed(this.destroyRef)
      )
      .subscribe((snapshot) => {
        if (!snapshot) {
          return;
        }

        this.backendOnline = true;
        this.backendError = '';
        if (snapshot.game) {
          this.game = snapshot.game;
        } else if (this.game?.status !== 'completed') {
          this.game = null;
        }
        this.syncQueue(snapshot.queue);
        this.visionOnline = snapshot.cameras !== null;
        this.cameras = snapshot.cameras ?? [];
        this.tipModel = snapshot.tipModel;
        this.syncReviewGame();
        });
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

  get pendingWithoutCoordinate(): number {
    return this.observations.filter(
      (observation) => !observation.visionObservation.estimate.boardPointMm
    ).length;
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
          this.recentDarts = [];
          this.reviewGame = game;
          this.showMessage(`${game.startingScore} game started.`);
          this.actionBusy = '';
          this.refresh();
        },
        error: (error: unknown) => this.handleActionError(error, 'Could not start the game')
      });
  }

  selectObservation(observation: ObservationRecord): void {
    this.selectedObservation = observation;
    const point = observation.visionObservation.estimate.boardPointMm;
    this.correctedX = point?.x ?? null;
    this.correctedY = point?.y ?? null;
    this.correctionReason = '';
    this.rejectionReason = '';
    this.syncReviewGame();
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
    if (!observation || !game || !this.canReviewSelected) {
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
          this.selectedObservation = null;
          this.reviewGame = null;
          this.actionBusy = '';
          this.refresh();
        },
        error: (error: unknown) => this.handleActionError(error, 'Could not reject the observation')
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
          this.recentDarts = this.recentDarts.filter(
            (dart) => dart.observation.observationId !== result.undoneObservationId
          );
          this.showMessage('Last confirmed dart undone.');
          this.actionBusy = '';
          this.refresh();
        },
        error: (error: unknown) => this.handleActionError(error, 'Could not undo the last dart')
      });
  }

  refresh(): void {
    this.loadDashboard()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((snapshot) => {
        if (!snapshot) {
          return;
        }
        this.backendOnline = true;
        this.backendError = '';
        if (snapshot.game) {
          this.game = snapshot.game;
        } else if (this.game?.status !== 'completed') {
          this.game = null;
        }
        this.syncQueue(snapshot.queue);
        this.visionOnline = snapshot.cameras !== null;
        this.cameras = snapshot.cameras ?? [];
        this.tipModel = snapshot.tipModel;
        this.syncReviewGame();
      });
  }

  formatPoint(point: PointMm | null): string {
    if (!point) {
      return 'No fused coordinate';
    }
    return `X ${point.x.toFixed(1)} · Y ${point.y.toFixed(1)} mm`;
  }

  segmentLabel(result: ScoredObservation): string {
    const score = result.scoringResult;
    if (score.segment === 'inner_bull') {
      return 'Inner bull';
    }
    if (score.segment === 'outer_bull') {
      return 'Outer bull';
    }
    if (score.segment === 'miss') {
      return 'Miss';
    }
    return `${score.segment[0].toUpperCase()}${score.segment.slice(1)} ${score.segmentNumber}`;
  }

  private loadDashboard() {
    this.refreshing = true;
    return forkJoin({
      game: this.api.activeGame().pipe(
        catchError((error: unknown) => this.isNotFound(error) ? of(null) : throwError(() => error))
      ),
      queue: this.api.pendingObservations(25),
      cameras: this.api.cameras().pipe(catchError(() => of(null))),
      tipModel: this.api.tipModelStatus().pipe(catchError(() => of(null)))
    }).pipe(
      tap(() => {
        this.refreshing = false;
      }),
      catchError((error: unknown) => {
        this.backendOnline = false;
        this.backendError = this.errorMessage(error, 'Cannot reach the Java backend');
        this.refreshing = false;
        return of(null);
      })
    );
  }

  private syncQueue(page: PendingObservations): void {
    const selectedId = this.selectedObservation?.observationId;
    this.observations = page.items;
    this.nextCursor = page.nextCursor;
    if (selectedId) {
      const current = page.items.find((item) => item.observationId === selectedId);
      if (current) {
        this.selectedObservation = current;
      } else {
        this.selectedObservation = null;
        this.reviewGame = null;
      }
    }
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

  private onScored(result: ScoredObservation, message: string): void {
    this.game = result.game;
    this.recentDarts = [
      result,
      ...this.recentDarts.filter(
        (dart) => dart.observation.observationId !== result.observation.observationId
      )
    ].slice(0, 5);
    this.showMessage(`${message}: ${this.segmentLabel(result)} · ${result.scoringResult.points} points.`);
    this.selectedObservation = null;
    this.reviewGame = null;
    this.actionBusy = '';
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
