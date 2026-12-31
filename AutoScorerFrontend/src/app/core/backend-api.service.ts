import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable, map } from 'rxjs';
import {
  AutopilotCommand,
  AutopilotEvents,
  AutopilotStatus,
  CameraStatus,
  ConfirmedViews,
  DartList,
  GameState,
  ManualDartRequest,
  ObservationRecord,
  PendingObservations,
  PointMm,
  ScoredObservation,
  StartGameRequest,
  TipModelStatus,
  UndoResult
} from './models';

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

// The vision API is a separate, evolving service; a malformed answer must not break the dashboard.
export function checkedAutopilotStatus(value: unknown): AutopilotStatus {
  if (
    !isObject(value) ||
    typeof value['state'] !== 'string' ||
    typeof value['enabled'] !== 'boolean' ||
    !isObject(value['counters']) ||
    !isObject(value['outbox']) ||
    !Array.isArray(value['cameras']) ||
    !value['cameras'].every((camera) => isObject(camera) && typeof camera['cameraId'] === 'number')
  ) {
    throw new Error('The vision service returned an unexpected autopilot status.');
  }
  return value as unknown as AutopilotStatus;
}

@Injectable({ providedIn: 'root' })
export class BackendApiService {
  private readonly http = inject(HttpClient);
  private readonly backend = '/api/v1';

  activeGame(): Observable<GameState> {
    return this.http.get<GameState>(`${this.backend}/games/active`);
  }

  game(gameId: string): Observable<GameState> {
    return this.http.get<GameState>(`${this.backend}/games/${encodeURIComponent(gameId)}`);
  }

  startGame(request: StartGameRequest): Observable<GameState> {
    return this.http.post<GameState>(`${this.backend}/games`, request);
  }

  pendingObservations(
    limit = 25,
    cursor: string | null = null
  ): Observable<PendingObservations> {
    let params = new HttpParams().set('limit', limit);
    if (cursor) {
      params = params.set('cursor', cursor);
    }
    return this.http.get<PendingObservations>(
      `${this.backend}/observations/pending`,
      { params }
    );
  }

  confirmObservation(
    observation: ObservationRecord,
    game: GameState
  ): Observable<ScoredObservation> {
    return this.http.post<ScoredObservation>(
      `${this.backend}/observations/${encodeURIComponent(observation.observationId)}/confirm`,
      {
        expectedObservationRevision: observation.revision,
        expectedGameRevision: game.revision,
        gameId: game.gameId
      }
    );
  }

  correctObservation(
    observation: ObservationRecord,
    game: GameState,
    point: PointMm,
    reason: string
  ): Observable<ScoredObservation> {
    return this.http.post<ScoredObservation>(
      `${this.backend}/observations/${encodeURIComponent(observation.observationId)}/correct`,
      {
        expectedObservationRevision: observation.revision,
        expectedGameRevision: game.revision,
        gameId: game.gameId,
        correctedBoardPointMm: point,
        reason
      }
    );
  }

  rejectObservation(observation: ObservationRecord, reason: string): Observable<ObservationRecord> {
    return this.http.post<ObservationRecord>(
      `${this.backend}/observations/${encodeURIComponent(observation.observationId)}/reject`,
      {
        expectedObservationRevision: observation.revision,
        reason
      }
    );
  }

  undoLastDart(game: GameState): Observable<UndoResult> {
    return this.http.post<UndoResult>(
      `${this.backend}/games/${encodeURIComponent(game.gameId)}/undo`,
      { expectedGameRevision: game.revision }
    );
  }

  gameDarts(gameId: string, limit = 30): Observable<DartList> {
    return this.http.get<DartList>(
      `${this.backend}/games/${encodeURIComponent(gameId)}/darts`,
      { params: new HttpParams().set('limit', limit) }
    );
  }

  addManualDart(game: GameState, point: PointMm, reason: string): Observable<ScoredObservation> {
    const body: ManualDartRequest = {
      expectedGameRevision: game.revision,
      boardPointMm: point,
      reason
    };
    return this.http.post<ScoredObservation>(
      `${this.backend}/games/${encodeURIComponent(game.gameId)}/darts`,
      body
    );
  }

  cameras(): Observable<CameraStatus[]> {
    return this.http.get<CameraStatus[]>('/cameras');
  }

  tipModelStatus(): Observable<TipModelStatus> {
    return this.http.get<TipModelStatus>('/tip-model/status');
  }

  autopilotStatus(): Observable<AutopilotStatus> {
    return this.http.get<unknown>('/auto/status').pipe(map(checkedAutopilotStatus));
  }

  autopilotCommand(command: AutopilotCommand): Observable<AutopilotStatus> {
    return this.http.post<unknown>(`/auto/${command}`, null).pipe(map(checkedAutopilotStatus));
  }

  autopilotEvents(limit = 50): Observable<AutopilotEvents> {
    return this.http.get<AutopilotEvents>('/auto/events', {
      params: new HttpParams().set('limit', limit)
    });
  }

  confirmCameraViews(): Observable<ConfirmedViews> {
    return this.http.post<ConfirmedViews>('/calibrations/confirm-views', null);
  }
}
