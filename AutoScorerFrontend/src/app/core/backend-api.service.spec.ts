import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting
} from '@angular/common/http/testing';
import { BackendApiService } from './backend-api.service';
import { GameState, ObservationRecord } from './models';

describe('BackendApiService', () => {
  let service: BackendApiService;
  let http: HttpTestingController;

  const game: GameState = {
    gameId: 'game-123',
    variant: 'x01',
    startingScore: 501,
    doubleOut: true,
    doubleIn: false,
    status: 'in_progress',
    revision: 4,
    players: [],
    currentPlayerId: null,
    dartsInCurrentTurn: 1,
    winnerPlayerId: null
  };
  const observation: ObservationRecord = {
    observationId: 'observation-123',
    eventId: 'event-123',
    state: 'pending_review',
    gameId: game.gameId,
    receivedAt: '2025-01-01T00:00:00Z',
    reviewedAt: null,
    revision: 2,
    visionObservation: {
      schemaVersion: '1.0',
      eventId: 'event-123',
      producer: 'test',
      modelVersion: 'test',
      capturedAt: '2025-01-01T00:00:00Z',
      coordinateSystem: 'board-mm',
      estimate: {
        status: 'fused',
        boardPointMm: { x: 1.5, y: 42.7 },
        cameraIds: [1, 2],
        outlierCameraIds: [],
        maxDisagreementMm: 2.1,
        toleranceMm: 10,
        reviewRequired: true
      },
      cameraEvidence: []
    },
    reviewedBoardPointMm: null,
    scoringResult: null,
    rejectionReason: null
  };

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [BackendApiService, provideHttpClient(), provideHttpClientTesting()]
    });
    service = TestBed.inject(BackendApiService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('sends the loaded observation and game revisions when confirming', () => {
    service.confirmObservation(observation, game).subscribe();

    const request = http.expectOne('/api/v1/observations/observation-123/confirm');
    expect(request.request.method).toBe('POST');
    expect(request.request.body).toEqual({
      expectedObservationRevision: 2,
      expectedGameRevision: 4,
      gameId: 'game-123'
    });
    request.flush({});
  });

  it('sends a corrected board point and reason to the correction route', () => {
    service.correctObservation(
      observation,
      game,
      { x: 3, y: 28.5 },
      'Manual tip review'
    ).subscribe();

    const request = http.expectOne('/api/v1/observations/observation-123/correct');
    expect(request.request.method).toBe('POST');
    expect(request.request.body).toEqual({
      expectedObservationRevision: 2,
      expectedGameRevision: 4,
      gameId: 'game-123',
      correctedBoardPointMm: { x: 3, y: 28.5 },
      reason: 'Manual tip review'
    });
    request.flush({});
  });

  it('uses the root vision routes that the calibration page uses', () => {
    service.cameras().subscribe();
    service.tipModelStatus().subscribe();

    const camerasRequest = http.expectOne('/cameras');
    const statusRequest = http.expectOne('/tip-model/status');
    expect(camerasRequest.request.method).toBe('GET');
    expect(statusRequest.request.method).toBe('GET');
    camerasRequest.flush([]);
    statusRequest.flush({ ready: false, modelType: 'test', detail: null });
  });
});
