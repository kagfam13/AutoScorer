import { fakeAsync, TestBed, tick } from '@angular/core/testing';
import { of } from 'rxjs';
import { BackendApiService } from './core/backend-api.service';
import { GameState, ObservationRecord } from './core/models';
import { AppComponent } from './app.component';

describe('AppComponent', () => {
  const game: GameState = {
    gameId: 'game-1',
    variant: 'x01',
    startingScore: 501,
    doubleOut: true,
    doubleIn: false,
    status: 'in_progress',
    revision: 1,
    players: [{ playerId: 'player-1', name: 'Alex', remainingScore: 501, order: 0 }],
    currentPlayerId: 'player-1',
    dartsInCurrentTurn: 0,
    winnerPlayerId: null
  };
  const noCoordinateObservation: ObservationRecord = {
    observationId: 'observation-1',
    eventId: 'event-1',
    state: 'pending_review',
    gameId: null,
    receivedAt: '2025-01-01T00:00:00Z',
    reviewedAt: null,
    revision: 1,
    visionObservation: {
      schemaVersion: '1.0',
      eventId: 'event-1',
      producer: 'test',
      modelVersion: 'test',
      capturedAt: '2025-01-01T00:00:00Z',
      coordinateSystem: 'board-mm',
      estimate: {
        status: 'insufficient_evidence',
        boardPointMm: null,
        cameraIds: [],
        outlierCameraIds: [],
        maxDisagreementMm: null,
        toleranceMm: 10,
        reviewRequired: true
      },
      cameraEvidence: []
    },
    reviewedBoardPointMm: null,
    scoringResult: null,
    rejectionReason: null
  };

  beforeEach(async () => {
    const api = jasmine.createSpyObj<BackendApiService>(
      'BackendApiService',
      ['activeGame', 'pendingObservations', 'cameras', 'tipModelStatus']
    );
    api.activeGame.and.returnValue(of(game));
    api.pendingObservations.and.returnValue(of({ items: [noCoordinateObservation], nextCursor: null }));
    api.cameras.and.returnValue(of([]));
    api.tipModelStatus.and.returnValue(of({ ready: false, modelType: 'hog_svm', detail: null }));

    await TestBed.configureTestingModule({
      imports: [AppComponent],
      providers: [{ provide: BackendApiService, useValue: api }]
    }).compileComponents();
  });

  it('creates the dashboard and displays the game', fakeAsync(() => {
    const fixture = TestBed.createComponent(AppComponent);
    fixture.detectChanges();
    tick(0);
    fixture.detectChanges();

    expect(fixture.nativeElement.textContent).toContain('501');
    expect(fixture.nativeElement.textContent).toContain('Alex');
    fixture.destroy();
  }));

  it('does not allow confirming an observation without a fused coordinate', fakeAsync(() => {
    const fixture = TestBed.createComponent(AppComponent);
    fixture.detectChanges();
    tick(0);
    const component = fixture.componentInstance;
    component.selectObservation(noCoordinateObservation);
    fixture.detectChanges();

    const confirmButton = Array.from(
      (fixture.nativeElement as HTMLElement).querySelectorAll('button')
    ).find((button) => button.textContent?.includes('Confirm estimate'));
    expect(confirmButton).toBeTruthy();
    expect(confirmButton?.disabled).toBeTrue();
    fixture.destroy();
  }));
});
