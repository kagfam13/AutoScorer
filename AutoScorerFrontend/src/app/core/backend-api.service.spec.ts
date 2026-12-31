import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting
} from '@angular/common/http/testing';
import { BackendApiService } from './backend-api.service';
import { makeAutopilot, makeGame, makeObservation } from '../testing/fixtures';

describe('BackendApiService', () => {
  let service: BackendApiService;
  let http: HttpTestingController;

  const game = makeGame({ gameId: 'game-123', revision: 4, dartsInCurrentTurn: 1, players: [] });
  const observation = makeObservation({
    observationId: 'observation-123',
    gameId: game.gameId,
    revision: 2,
    point: { x: 1.5, y: 42.7 }
  });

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

  it('sends a manual dart with the game revision the client last read', () => {
    service.addManualDart(game, { x: -12.4, y: 160.1 }, 'Manual entry').subscribe();

    const request = http.expectOne('/api/v1/games/game-123/darts');
    expect(request.request.method).toBe('POST');
    expect(request.request.body).toEqual({
      expectedGameRevision: 4,
      boardPointMm: { x: -12.4, y: 160.1 },
      reason: 'Manual entry'
    });
    request.flush({});
  });

  it('loads the newest darts of a game with the requested limit', () => {
    service.gameDarts('game-123', 10).subscribe();

    const request = http.expectOne('/api/v1/games/game-123/darts?limit=10');
    expect(request.request.method).toBe('GET');
    request.flush({ items: [] });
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

  it('talks to the vision autopilot on root paths', () => {
    const status = makeAutopilot();
    const received: unknown[] = [];
    service.autopilotStatus().subscribe((value) => received.push(value));
    service.autopilotCommand('rearm').subscribe((value) => received.push(value));
    service.confirmCameraViews().subscribe();
    service.autopilotEvents(20).subscribe();

    http.expectOne({ method: 'GET', url: '/auto/status' }).flush(status);
    const rearm = http.expectOne({ method: 'POST', url: '/auto/rearm' });
    expect(rearm.request.body).toBeNull();
    rearm.flush(status);
    const confirm = http.expectOne({ method: 'POST', url: '/calibrations/confirm-views' });
    expect(confirm.request.body).toBeNull();
    confirm.flush({ confirmedCameraIds: [1, 2] });
    http.expectOne({ method: 'GET', url: '/auto/events?limit=20' }).flush({ items: [] });
    expect(received).toEqual([status, status]);
  });

  it('rejects an autopilot status that lacks what the dashboard needs', () => {
    const errors: Error[] = [];
    service.autopilotStatus().subscribe({ error: (error: Error) => errors.push(error) });

    http.expectOne('/auto/status').flush({ state: 'ready', enabled: true });

    expect(errors.length).toBe(1);
    expect(errors[0].message).toContain('unexpected autopilot status');
  });
});
