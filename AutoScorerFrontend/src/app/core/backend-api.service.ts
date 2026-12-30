import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';
import {
  CameraStatus,
  GameState,
  ObservationRecord,
  PendingObservations,
  PointMm,
  ScoredObservation,
  StartGameRequest,
  TipModelStatus,
  UndoResult
} from './models';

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

  cameras(): Observable<CameraStatus[]> {
    return this.http.get<CameraStatus[]>('/cameras');
  }

  tipModelStatus(): Observable<TipModelStatus> {
    return this.http.get<TipModelStatus>('/tip-model/status');
  }
}
