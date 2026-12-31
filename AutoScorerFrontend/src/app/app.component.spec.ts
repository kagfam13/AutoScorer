import { HttpErrorResponse } from '@angular/common/http';
import { ComponentFixture, TestBed, fakeAsync, tick } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { Subject, map, of, take, throwError } from 'rxjs';
import { AppComponent } from './app.component';
import { BackendApiService } from './core/backend-api.service';
import { BACKEND_EVENTS_URL, EVENT_SOURCE_FACTORY, VISION_STREAM_URL } from './core/live-updates.service';
import {
  AutopilotStatus,
  BackendLiveEventType,
  CameraStatus,
  DartRecord,
  GameState,
  ObservationRecord,
  PendingObservations
} from './core/models';
import { FakeEventSources } from './testing/fake-event-source';
import {
  makeAutopilot,
  makeCamera,
  makeCameraStatus,
  makeDart,
  makeGame,
  makeLiveEvent,
  makeObservation,
  makeScored,
  makeScoringResult,
  makeSegment
} from './testing/fixtures';

describe('AppComponent', () => {
  let api: jasmine.SpyObj<BackendApiService>;
  let sources: FakeEventSources;
  let game: GameState;
  let pending: ObservationRecord[];
  let darts: DartRecord[];
  let fixture: ComponentFixture<AppComponent>;

  const component = () => fixture.componentInstance;
  const root = () => fixture.nativeElement as HTMLElement;
  const text = () => root().textContent?.replace(/\s+/g, ' ') ?? '';
  const selectedId = () => component().selectedObservation?.observationId;
  const failure = (status: number, detail: string) =>
    throwError(() => new HttpErrorResponse({ status, error: { detail } }));
  const button = (label: string) =>
    Array.from(root().querySelectorAll('button')).find((candidate) =>
      candidate.textContent?.trim().startsWith(label)
    ) as HTMLButtonElement | undefined;

  // The dashboard polls on a timer and holds two live streams; destroying it at the end stops both.
  function dashboardTest(body: () => void): () => void {
    return fakeAsync(() => {
      try {
        body();
      } finally {
        fixture?.destroy();
      }
    });
  }

  // Renders the dashboard and runs its first poll.
  function start(): void {
    fixture = TestBed.createComponent(AppComponent);
    fixture.detectChanges();
    tick(0);
    fixture.detectChanges();
  }

  function pollAgain(): void {
    tick(4000);
    fixture.detectChanges();
  }

  function press(key: string, target: EventTarget = document.body, init: KeyboardEventInit = {}): void {
    target.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init }));
    fixture.detectChanges();
  }

  beforeEach(async () => {
    game = makeGame();
    pending = [];
    darts = [];
    sources = new FakeEventSources();
    api = jasmine.createSpyObj<BackendApiService>('BackendApiService', [
      'activeGame',
      'game',
      'startGame',
      'pendingObservations',
      'confirmObservation',
      'correctObservation',
      'rejectObservation',
      'undoLastDart',
      'gameDarts',
      'addManualDart',
      'cameras',
      'tipModelStatus',
      'autopilotStatus',
      'autopilotCommand',
      'confirmCameraViews'
    ]);
    api.activeGame.and.callFake(() => of(game));
    api.game.and.callFake(() => of(game));
    api.pendingObservations.and.callFake(() => of({ items: pending, nextCursor: null }));
    api.gameDarts.and.callFake(() => of({ items: darts }));
    api.cameras.and.returnValue(of([]));
    api.tipModelStatus.and.returnValue(of({ ready: false, modelType: 'hog_svm', detail: null }));
    api.autopilotStatus.and.callFake(() => of(makeAutopilot()));

    await TestBed.configureTestingModule({
      imports: [AppComponent],
      providers: [
        { provide: BackendApiService, useValue: api },
        { provide: EVENT_SOURCE_FACTORY, useValue: sources.factory }
      ]
    }).compileComponents();
  });

  it('creates the dashboard and displays the game', dashboardTest(() => {
    game = makeGame({ revision: 3, players: [{ playerId: 'player-1', name: 'Alex', remainingScore: 421, order: 0 }] });
    start();

    expect(text()).toContain('421');
    expect(text()).toContain('Alex');
  }));

  it('does not allow confirming an observation without a fused coordinate', dashboardTest(() => {
    const noCoordinate = makeObservation({ observationId: 'no-coordinate', point: null });
    pending = [noCoordinate];
    start();
    component().selectObservation(noCoordinate);
    fixture.detectChanges();

    expect(button('Confirm estimate')).toBeTruthy();
    expect(button('Confirm estimate')?.disabled).toBeTrue();
  }));

  it('copes with observations that have no vision data', dashboardTest(() => {
    pending = [makeObservation({ observationId: 'manual', point: null, visionObservation: null })];
    start();
    component().selectObservation(pending[0]);
    fixture.detectChanges();

    expect(text()).toContain('No fused coordinate');
    expect(button('Confirm estimate')?.disabled).toBeTrue();
  }));

  describe('selection', () => {
    const older = makeObservation({ observationId: 'older', receivedAt: '2026-12-31T12:00:00Z' });
    const newer = makeObservation({ observationId: 'newer', receivedAt: '2026-12-31T12:05:00Z' });

    it('opens the oldest pending observation of the game in progress', dashboardTest(() => {
      pending = [newer, older];
      start();

      expect(selectedId()).toBe('older');
      expect(component().selectionIsAutomatic).toBeTrue();
      expect(component().correctedX).toBe(3.8);
      expect(component().correctedY).toBe(52.1);
      expect(text()).toContain('Oldest pending · auto-selected');
    }));

    it('pre-fills the correction with the estimate rounded to a tenth of a millimetre', dashboardTest(() => {
      pending = [makeObservation({ observationId: 'precise', point: { x: 28.273508619042, y: 93.867978368205 } })];
      start();

      expect(component().correctedX).toBe(28.3);
      expect(component().correctedY).toBe(93.9);
    }));

    it('does not open observations received before the game started', dashboardTest(() => {
      pending = [makeObservation({ observationId: 'before-game', state: 'pending_without_active_game', gameId: null })];
      start();

      expect(selectedId()).toBeUndefined();
      expect(root().querySelector('.selected-review')).toBeNull();
    }));

    it('does not open anything while no game is in progress', dashboardTest(() => {
      api.activeGame.and.returnValue(throwError(() => new HttpErrorResponse({ status: 404 })));
      pending = [older];
      start();

      expect(selectedId()).toBeUndefined();
    }));

    it('keeps the selection and the typed text the user chose while it polls', dashboardTest(() => {
      pending = [older, newer];
      start();
      component().selectObservation(newer);
      component().correctionReason = 'Dart leaning on the wire';

      pollAgain();
      pollAgain();

      expect(selectedId()).toBe('newer');
      expect(component().selectionIsAutomatic).toBeFalse();
      expect(component().correctionReason).toBe('Dart leaning on the wire');
    }));

    it('moves on to the next observation after one is confirmed', dashboardTest(() => {
      pending = [older, newer];
      api.confirmObservation.and.callFake(() => {
        pending = [newer];
        game = makeGame({ revision: 2 });
        return of(makeScored(older, game));
      });
      start();

      button('Confirm estimate')?.click();
      fixture.detectChanges();

      expect(api.confirmObservation).toHaveBeenCalledOnceWith(older, makeGame());
      expect(selectedId()).toBe('newer');
      expect(text()).toContain('Estimate confirmed: Triple 20 · 60 points.');
    }));

    it('moves on to the next observation after one is rejected', dashboardTest(() => {
      pending = [older, newer];
      api.rejectObservation.and.callFake(() => {
        pending = [newer];
        return of({ ...older, state: 'rejected' as const });
      });
      start();
      component().rejectionReason = 'Shadow on the board';

      component().rejectObservation();

      expect(api.rejectObservation).toHaveBeenCalledOnceWith(older, 'Shadow on the board');
      expect(selectedId()).toBe('newer');
    }));

    it('drops a dashboard response that arrives after a newer one', dashboardTest(() => {
      const slow = new Subject<PendingObservations>();
      api.pendingObservations.and.returnValues(slow, of({ items: [newer], nextCursor: null }));
      fixture = TestBed.createComponent(AppComponent);
      fixture.detectChanges();
      tick(0);

      component().refresh();
      expect(component().observations.map((item) => item.observationId)).toEqual(['newer']);

      slow.next({ items: [older], nextCursor: null });
      slow.complete();

      expect(component().observations.map((item) => item.observationId)).toEqual(['newer']);
    }));
  });

  describe('review', () => {
    it('shows the proposed segment and warns when it is close to a wire', dashboardTest(() => {
      pending = [
        makeObservation({
          observationId: 'a',
          receivedAt: '2026-12-31T12:00:00Z',
          reviewReason: 'Only one camera saw the dart',
          proposedSegment: makeSegment({ segment: 'triple', multiplier: 3, points: 60, boundaryDistanceMm: 1.2 })
        }),
        makeObservation({
          observationId: 'b',
          receivedAt: '2026-12-31T12:01:00Z',
          proposedSegment: makeSegment({ boundaryDistanceMm: 6.1 })
        })
      ];
      start();

      const items = Array.from(root().querySelectorAll('.observation-item')).map((item) => item.textContent ?? '');
      expect(items[0]).toContain('Triple 20 · 60');
      expect(items[0]).toContain('near wire, verify');
      expect(items[1]).toContain('Single 20 · 20');
      expect(items[1]).not.toContain('near wire');

      const detail = root().querySelector('.selected-review')?.textContent ?? '';
      expect(detail).toContain('Proposed segment');
      expect(detail).toContain('Triple 20 · 60');
      expect(detail).toContain('near wire, verify');
      expect(detail).toContain('Why review: Only one camera saw the dart');
    }));

    it('names a miss without points and a bull with them', dashboardTest(() => {
      pending = [
        makeObservation({
          observationId: 'a',
          receivedAt: '2026-12-31T12:00:00Z',
          proposedSegment: makeSegment({ segment: 'miss', segmentNumber: null, multiplier: 0, points: 0 })
        }),
        makeObservation({
          observationId: 'b',
          receivedAt: '2026-12-31T12:01:00Z',
          proposedSegment: makeSegment({ segment: 'outer_bull', segmentNumber: null, points: 25 })
        })
      ];
      start();

      const titles = Array.from(root().querySelectorAll('.observation-copy strong')).map((item) => item.textContent?.trim());
      expect(titles).toEqual(['Miss', 'Outer bull · 25']);
    }));

    it('fills the numeric inputs from a click on the pad and follows typing in them', dashboardTest(() => {
      pending = [makeObservation()];
      start();
      const pad = fixture.debugElement.query(By.css('.correction-pad'));
      const inputs = () => Array.from(root().querySelectorAll('.coordinate-inputs input')) as HTMLInputElement[];

      expect(pad.componentInstance.marker).toEqual({ x: 3.8, y: 52.1 });
      expect(pad.componentInstance.proposed).toEqual({ x: 3.8, y: 52.1 });

      pad.triggerEventHandler('pointSelected', { x: 5.5, y: -7.2 });
      fixture.detectChanges();
      tick();
      expect(inputs().map((input) => input.value)).toEqual(['5.5', '-7.2']);
      expect(pad.componentInstance.marker).toEqual({ x: 5.5, y: -7.2 });

      inputs()[0].value = '12';
      inputs()[0].dispatchEvent(new Event('input'));
      fixture.detectChanges();
      expect(pad.componentInstance.marker).toEqual({ x: 12, y: -7.2 });
      expect(pad.componentInstance.proposed).toEqual({ x: 3.8, y: 52.1 });
    }));

    it('sends the coordinate picked on the pad when correcting', dashboardTest(() => {
      const observation = makeObservation();
      pending = [observation];
      api.correctObservation.and.returnValue(of(makeScored(observation, makeGame({ revision: 2 }))));
      start();

      fixture.debugElement.query(By.css('.correction-pad')).triggerEventHandler('pointSelected', { x: 0.4, y: 103.5 });
      component().correctionReason = 'Tip is in the treble';
      component().correctObservation();

      expect(api.correctObservation).toHaveBeenCalledOnceWith(
        observation,
        makeGame(),
        { x: 0.4, y: 103.5 },
        'Tip is in the treble'
      );
    }));
  });

  describe('keyboard', () => {
    const first = makeObservation({ observationId: 'first', receivedAt: '2026-12-31T12:00:00Z' });
    const second = makeObservation({ observationId: 'second', receivedAt: '2026-12-31T12:01:00Z' });

    beforeEach(() => {
      pending = [first, second];
      api.confirmObservation.and.returnValue(of(makeScored(first, makeGame({ revision: 2 }))));
    });

    it('confirms the selected dart with Enter when no field has focus', dashboardTest(() => {
      start();

      press('Enter');

      expect(api.confirmObservation).toHaveBeenCalledOnceWith(first, makeGame());
    }));

    it('leaves Enter alone while typing, on a focused button, when held down or with a modifier', dashboardTest(() => {
      start();
      const reason = root().querySelector('input[name="correctionReason"]') as HTMLInputElement;

      press('Enter', reason);
      press('Enter', button('Reject observation') as HTMLButtonElement);
      press('Enter', document.body, { repeat: true });
      press('Enter', document.body, { ctrlKey: true });

      expect(api.confirmObservation).not.toHaveBeenCalled();
    }));

    it('does not confirm an observation that has no coordinate', dashboardTest(() => {
      pending = [makeObservation({ observationId: 'blank', point: null })];
      start();

      press('Enter');

      expect(api.confirmObservation).not.toHaveBeenCalled();
    }));

    it('opens the next observation with N and wraps around, but not while typing', dashboardTest(() => {
      start();

      press('n');
      expect(selectedId()).toBe('second');
      expect(component().selectionIsAutomatic).toBeFalse();
      press('N');
      expect(selectedId()).toBe('first');

      press('n', root().querySelector('input[name="correctionReason"]') as HTMLInputElement);
      expect(selectedId()).toBe('first');
    }));
  });

  describe('manual darts', () => {
    function enterDart(x: number, y: number): void {
      (root().querySelector('.manual-panel .toggle') as HTMLButtonElement).click();
      fixture.detectChanges();
      tick();
      fixture.debugElement
        .query(By.css('app-manual-dart-panel app-dartboard-pad'))
        .triggerEventHandler('pointSelected', { x, y });
      fixture.detectChanges();
    }

    it('keeps the panel collapsed', dashboardTest(() => {
      start();

      expect(root().querySelector('.manual-panel app-dartboard-pad')).toBeNull();
      expect(root().querySelector('.manual-panel .toggle')?.getAttribute('aria-expanded')).toBe('false');
    }));

    it('is only offered while a game is in progress', dashboardTest(() => {
      api.activeGame.and.returnValue(throwError(() => new HttpErrorResponse({ status: 404 })));
      start();

      expect(root().querySelector('app-manual-dart-panel')).toBeNull();
    }));

    it('records the dart with the revision of the current game', dashboardTest(() => {
      pending = [makeObservation()];
      api.addManualDart.and.callFake(() => {
        game = makeGame({ revision: 5 });
        return of(makeScored(
          makeObservation({ observationId: 'manual', point: null }),
          game,
          makeScoringResult({ segment: 'miss', segmentNumber: null, multiplier: 0, points: 0 })
        ));
      });
      game = makeGame({ revision: 4 });
      start();

      enterDart(-3, 188);
      (root().querySelector('.manual-panel .submit') as HTMLButtonElement).click();
      fixture.detectChanges();

      expect(api.addManualDart).toHaveBeenCalledOnceWith(makeGame({ revision: 4 }), { x: -3, y: 188 }, 'Manual entry');
      expect(component().game?.revision).toBe(5);
      expect(text()).toContain('Manual dart recorded: Miss · 0 points.');
      // The dart that is waiting for review stays selected.
      expect(selectedId()).toBe('observation-1');
    }));

    it('shows the backend message and reloads when the game changed underneath', dashboardTest(() => {
      api.addManualDart.and.returnValue(failure(409, 'Game revision is stale; refresh and retry'));
      start();
      expect(api.activeGame).toHaveBeenCalledTimes(1);

      enterDart(10, 20);
      (root().querySelector('.manual-panel .submit') as HTMLButtonElement).click();
      fixture.detectChanges();

      expect(root().querySelector('.error-alert')?.textContent).toContain('Game revision is stale; refresh and retry');
      expect(api.activeGame).toHaveBeenCalledTimes(2);
      expect(component().actionBusy).toBe('');
    }));
  });

  describe('recent darts', () => {
    it('lists the darts of the current game and loads them again after an action changed it', dashboardTest(() => {
      const observation = makeObservation();
      pending = [observation];
      darts = [makeDart({ sequence: 1, playerName: 'Alex' })];
      api.confirmObservation.and.callFake(() => {
        game = makeGame({ revision: 2 });
        darts = [makeDart({ sequence: 2, playerName: 'Sam', source: 'manual' }), ...darts];
        return of(makeScored(observation, game));
      });
      start();

      expect(api.gameDarts).toHaveBeenCalledOnceWith('game-1', 10);
      expect(root().querySelectorAll('.recent-row').length).toBe(1);

      pollAgain();
      expect(api.gameDarts).toHaveBeenCalledTimes(1);

      button('Confirm estimate')?.click();
      fixture.detectChanges();

      expect(api.gameDarts).toHaveBeenCalledTimes(2);
      expect(root().querySelectorAll('.recent-row').length).toBe(2);
      expect(root().querySelector('.recent-row')?.textContent).toContain('Sam');
    }));
  });

  describe('vision autopilot', () => {
    it('keeps the dashboard working when the vision service has no autopilot', dashboardTest(() => {
      api.autopilotStatus.and.returnValue(failure(404, 'Not Found'));
      start();

      expect(text()).toContain('Vision autopilot unavailable');
      expect(text()).toContain('Alex');
      expect(component().backendOnline).toBeTrue();
    }));

    it('shows the autopilot state from the dashboard poll', dashboardTest(() => {
      api.autopilotStatus.and.returnValue(of(makeAutopilot({ state: 'motion', reason: 'Hand at the board' })));
      start();

      expect(root().querySelector('app-vision-status .state-badge')?.textContent?.trim()).toBe('Motion');
      expect(text()).toContain('Hand at the board');
    }));

    it('pauses the autopilot through the vision service', dashboardTest(() => {
      api.autopilotCommand.and.returnValue(of(makeAutopilot({ paused: true, state: 'paused' })));
      start();

      button('Pause')?.click();
      fixture.detectChanges();

      expect(api.autopilotCommand).toHaveBeenCalledOnceWith('pause');
      expect(root().querySelector('app-vision-status .state-badge')?.textContent?.trim()).toBe('Paused');
      expect(button('Resume')).toBeTruthy();
    }));

    it('shows why the vision service could not confirm the camera views', dashboardTest(() => {
      api.autopilotStatus.and.returnValue(of(makeAutopilot({ cameras: [makeCamera({ identity: 'unverified' })] })));
      api.confirmCameraViews.and.returnValue(failure(409, 'Camera 2 has no frame'));
      start();

      button('Confirm camera views')?.click();
      fixture.detectChanges();

      expect(root().querySelector('.error-alert')?.textContent).toContain('Camera 2 has no frame');

      api.confirmCameraViews.and.returnValue(of({ confirmedCameraIds: [1, 2] }));
      button('Confirm camera views')?.click();
      fixture.detectChanges();

      expect(root().querySelector('.success-alert')?.textContent).toContain('Camera views confirmed for cameras 1, 2.');
    }));
  });

  describe('live updates', () => {
    const CONNECTING = 0;
    const CLOSED = 2;
    const backend = () => sources.latest(BACKEND_EVENTS_URL);
    const vision = () => sources.latest(VISION_STREAM_URL);
    const notify = (type: BackendLiveEventType = 'game.updated') =>
      backend().emit(type, makeLiveEvent({ type }));
    const chip = () => root().querySelector('.live-chip') as HTMLElement;
    const chipLabel = () => chip().querySelector('.live-label')?.textContent?.trim();
    const cameraIds = () => component().cameras.map((camera) => camera.camera_id);

    function resetCalls(): void {
      [api.activeGame, api.pendingObservations, api.cameras, api.tipModelStatus, api.autopilotStatus]
        .forEach((spy) => spy.calls.reset());
    }

    // Opens both streams and forgets the requests that caused, so a test counts only its own.
    function startLive(): void {
      start();
      backend().open();
      vision().open();
      resetCalls();
    }

    // Every request for the pending queue waits for the gate, which keeps a reload in flight.
    function gateQueue(): Subject<void> {
      const gate = new Subject<void>();
      api.pendingObservations.and.callFake(() =>
        gate.pipe(take(1), map(() => ({ items: pending, nextCursor: null })))
      );
      return gate;
    }

    describe('backend notifications', () => {
      it('reload only the game and the queue', dashboardTest(() => {
        startLive();
        const types: BackendLiveEventType[] = [
          'game.created',
          'game.updated',
          'observation.created',
          'observation.updated'
        ];

        types.forEach((type, index) => {
          game = makeGame({ revision: index + 2 });
          notify(type);

          expect(api.activeGame).toHaveBeenCalledTimes(index + 1);
          expect(api.pendingObservations).toHaveBeenCalledTimes(index + 1);
          expect(component().game?.revision).toBe(index + 2);
        });
        expect(api.cameras).not.toHaveBeenCalled();
        expect(api.tipModelStatus).not.toHaveBeenCalled();
        expect(api.autopilotStatus).not.toHaveBeenCalled();
      }));

      it('collapse a burst into the running reload and one trailing reload', dashboardTest(() => {
        startLive();
        const gate = gateQueue();

        for (let count = 0; count < 5; count++) {
          notify();
        }
        expect(api.pendingObservations).toHaveBeenCalledTimes(1);

        game = makeGame({ revision: 7 });
        gate.next();
        expect(api.pendingObservations).toHaveBeenCalledTimes(2);
        expect(api.activeGame).toHaveBeenCalledTimes(2);

        gate.next();
        expect(api.pendingObservations).toHaveBeenCalledTimes(2);
        expect(component().game?.revision).toBe(7);

        // Nothing is pending any more, so the next notification reloads at once.
        notify();
        expect(api.pendingObservations).toHaveBeenCalledTimes(3);
        gate.next();
      }));

      it('keep one more reload pending while the trailing reload runs', dashboardTest(() => {
        startLive();
        const gate = gateQueue();

        notify();
        notify();
        gate.next();
        expect(api.pendingObservations).toHaveBeenCalledTimes(2);

        notify();
        notify();
        gate.next();
        expect(api.pendingObservations).toHaveBeenCalledTimes(3);

        gate.next();
        expect(api.pendingObservations).toHaveBeenCalledTimes(3);
      }));

      it('that arrive while a command is being answered still end on the state after it', dashboardTest(() => {
        const older = makeObservation({ observationId: 'older', receivedAt: '2026-12-31T12:00:00Z' });
        const newer = makeObservation({ observationId: 'newer', receivedAt: '2026-12-31T12:05:00Z' });
        pending = [older, newer];
        startLive();
        expect(selectedId()).toBe('older');
        const gate = gateQueue();
        // The backend announces the change while the command is still being answered.
        api.confirmObservation.and.callFake(() => {
          pending = [newer];
          game = makeGame({ revision: 2 });
          notify('game.updated');
          notify('observation.updated');
          return of(makeScored(older, game));
        });

        button('Confirm estimate')?.click();
        // The notification reload that was running predates the command, so its answer is dropped;
        // the refresh after the command and the one trailing reload both show the new state.
        gate.next();
        gate.next();
        fixture.detectChanges();

        expect(api.pendingObservations).toHaveBeenCalledTimes(3);
        expect(component().game?.revision).toBe(2);
        expect(selectedId()).toBe('newer');
        expect(component().actionBusy).toBe('');
        expect(text()).toContain('Estimate confirmed: Triple 20 · 60 points.');
      }));

      it('show a failed reload like a failed poll and recover with the next one', dashboardTest(() => {
        startLive();
        api.activeGame.and.returnValue(failure(500, 'Database is locked'));

        notify();
        fixture.detectChanges();
        expect(component().backendOnline).toBeFalse();
        expect(root().querySelector('.error-alert')?.textContent).toContain('Database is locked');

        api.activeGame.and.callFake(() => of(game));
        notify();
        fixture.detectChanges();
        expect(component().backendOnline).toBeTrue();
        expect(root().querySelector('.error-alert')).toBeNull();
      }));

      it('do not start the trailing reload once the dashboard is gone', dashboardTest(() => {
        startLive();
        const gate = gateQueue();
        notify();
        notify();

        fixture.destroy();
        gate.next();

        expect(api.pendingObservations).toHaveBeenCalledTimes(1);
      }));
    });

    describe('the backend stream opening', () => {
      it('reloads the game and the queue, again after every reconnect', dashboardTest(() => {
        start();
        resetCalls();

        backend().open();
        expect(api.activeGame).toHaveBeenCalledTimes(1);
        expect(api.pendingObservations).toHaveBeenCalledTimes(1);

        backend().fail(CLOSED);
        tick(1000);
        backend().open();
        expect(api.activeGame).toHaveBeenCalledTimes(2);
        expect(api.pendingObservations).toHaveBeenCalledTimes(2);
        expect(api.cameras).not.toHaveBeenCalled();
      }));
    });

    describe('vision stream', () => {
      it('shows the autopilot status and cameras it pushes without asking over HTTP', dashboardTest(() => {
        startLive();

        vision().emit('autopilot.status', makeAutopilot({ state: 'motion', reason: 'Hand at the board' }));
        vision().emit('cameras.status', [
          makeCameraStatus({ camera_id: 3, width: 1920, height: 1080 }),
          makeCameraStatus({ camera_id: 4, connected: false, error: 'No frame' })
        ]);
        fixture.detectChanges();

        expect(root().querySelector('app-vision-status .state-badge')?.textContent?.trim()).toBe('Motion');
        expect(text()).toContain('Hand at the board');
        expect(text()).toContain('2 cameras reporting');
        expect(root().querySelectorAll('.camera-row').length).toBe(2);
        expect(text()).toContain('1920 × 1080');
        expect(text()).toContain('No frame');
        expect(api.cameras).not.toHaveBeenCalled();
        expect(api.autopilotStatus).not.toHaveBeenCalled();
      }));

      it('updates the camera rows in place when a snapshot is pushed again', dashboardTest(() => {
        startLive();
        vision().emit('cameras.status', [makeCameraStatus({ camera_id: 1 })]);
        fixture.detectChanges();
        const row = root().querySelector('.camera-row');
        expect(row).not.toBeNull();

        vision().emit('cameras.status', [makeCameraStatus({ camera_id: 1, last_frame_time: 1767182460 })]);
        fixture.detectChanges();

        expect(root().querySelector('.camera-row')).toBe(row);
      }));

      it('asks for the tip model status once per connection and not for anything else it receives', dashboardTest(() => {
        start();
        resetCalls();

        vision().open();
        expect(api.tipModelStatus).toHaveBeenCalledTimes(1);

        vision().emit('autopilot.status', makeAutopilot());
        vision().emit('cameras.status', []);
        backend().open();
        notify();
        expect(api.tipModelStatus).toHaveBeenCalledTimes(1);

        vision().fail(CLOSED);
        tick(1000);
        const requested = api.tipModelStatus.calls.count();
        vision().open();
        expect(api.tipModelStatus).toHaveBeenCalledTimes(requested + 1);
      }));

      it('counts as online while it pushes cameras, even when a REST read fails', dashboardTest(() => {
        api.cameras.and.returnValue(failure(503, 'Vision down'));
        start();
        expect(component().visionOnline).toBeFalse();
        expect(text()).toContain('Vision service unavailable');

        vision().open();
        expect(component().visionOnline).toBeFalse();

        vision().emit('cameras.status', [makeCameraStatus()]);
        fixture.detectChanges();
        expect(component().visionOnline).toBeTrue();
        expect(text()).toContain('1 cameras reporting');

        pollAgain();
        expect(component().visionOnline).toBeTrue();
        expect(cameraIds()).toEqual([1]);
      }));

      it('goes back to what the REST read says when the stream drops', dashboardTest(() => {
        startLive();
        vision().emit('cameras.status', [makeCameraStatus()]);
        expect(component().visionOnline).toBeTrue();

        api.cameras.and.returnValue(failure(503, 'Vision down'));
        vision().fail(CONNECTING);
        tick(0);
        fixture.detectChanges();

        expect(component().visionOnline).toBeFalse();
        expect(component().cameras).toEqual([]);
        expect(text()).toContain('Vision service unavailable');

        api.cameras.and.returnValue(of([makeCameraStatus({ camera_id: 5 })]));
        pollAgain();
        expect(component().visionOnline).toBeTrue();
        expect(cameraIds()).toEqual([5]);
      }));

      it('keeps what it pushed when a read that was in flight answers late', dashboardTest(() => {
        const slowCameras = new Subject<CameraStatus[]>();
        const slowAutopilot = new Subject<AutopilotStatus>();
        api.cameras.and.returnValue(slowCameras);
        api.autopilotStatus.and.returnValue(slowAutopilot);
        start();
        vision().open();
        vision().emit('cameras.status', [makeCameraStatus({ camera_id: 7 })]);
        vision().emit('autopilot.status', makeAutopilot({ state: 'processing' }));

        slowCameras.next([makeCameraStatus({ camera_id: 1 })]);
        slowCameras.complete();
        slowAutopilot.next(makeAutopilot({ state: 'waiting' }));
        slowAutopilot.complete();

        expect(cameraIds()).toEqual([7]);
        expect(component().autopilot?.state).toBe('processing');
      }));

      it('drops a read that answers after a newer one', dashboardTest(() => {
        const slow = new Subject<CameraStatus[]>();
        api.cameras.and.returnValues(slow, of([makeCameraStatus({ camera_id: 2 })]));
        fixture = TestBed.createComponent(AppComponent);
        fixture.detectChanges();
        tick(0);

        component().refresh();
        expect(cameraIds()).toEqual([2]);

        slow.next([makeCameraStatus({ camera_id: 1 })]);
        slow.complete();
        expect(cameraIds()).toEqual([2]);
      }));
    });

    describe('polling', () => {
      it('runs every 4 seconds while either stream is not live', dashboardTest(() => {
        start();
        expect(api.cameras).toHaveBeenCalledTimes(1);

        pollAgain();
        pollAgain();
        expect(api.cameras).toHaveBeenCalledTimes(3);

        backend().open();
        pollAgain();
        expect(api.cameras).toHaveBeenCalledTimes(4);

        backend().fail(CONNECTING);
        vision().open();
        pollAgain();
        expect(api.cameras).toHaveBeenCalledTimes(5);
      }));

      it('slows to every 30 seconds once both streams are live', dashboardTest(() => {
        startLive();

        tick(4000);
        tick(25_999);
        expect(api.cameras).not.toHaveBeenCalled();

        tick(1);
        expect(api.cameras).toHaveBeenCalledTimes(1);
        expect(api.activeGame).toHaveBeenCalledTimes(1);
        tick(30_000);
        expect(api.cameras).toHaveBeenCalledTimes(2);
      }));

      it('runs at once when a stream drops and every 4 seconds until it is back', dashboardTest(() => {
        startLive();
        tick(10_000);

        vision().fail(CONNECTING);
        tick(0);
        expect(api.cameras).toHaveBeenCalledTimes(1);
        pollAgain();
        expect(api.cameras).toHaveBeenCalledTimes(2);

        vision().open();
        tick(29_999);
        expect(api.cameras).toHaveBeenCalledTimes(2);
        tick(1);
        expect(api.cameras).toHaveBeenCalledTimes(3);
      }));
    });

    describe('header', () => {
      it('shows what the streams are doing', dashboardTest(() => {
        start();
        expect(chipLabel()).toBe('Connecting…');
        expect(text()).not.toContain('Auto-refreshes');
        expect(chip().getAttribute('role')).toBe('status');
        expect(chip().getAttribute('aria-live')).toBe('polite');

        backend().open();
        vision().open();
        fixture.detectChanges();
        expect(chipLabel()).toBe('Live');
        expect(chip().classList.contains('chip-ok')).toBeTrue();
        expect(chip().querySelector('.status-dot')?.classList.contains('online')).toBeTrue();
        expect(chip().getAttribute('title')).toContain('every 30 seconds');

        backend().fail(CONNECTING);
        fixture.detectChanges();
        expect(chipLabel()).toBe('Reconnecting…');
        expect(chip().classList.contains('chip-warn')).toBeTrue();
        expect(chip().querySelector('.status-dot')?.classList.contains('online')).toBeFalse();
        expect(chip().getAttribute('title')).toContain('Backend stream: reconnecting. Vision stream: live.');
        expect(chip().querySelector('.sr-only')?.textContent).toContain('every 4 seconds');
      }));
    });

    it('closes both streams and stops polling when the dashboard is destroyed', dashboardTest(() => {
      startLive();

      fixture.destroy();
      expect(sources.created.length).toBe(2);
      expect(sources.created.every((source) => source.closed)).toBeTrue();

      tick(60_000);
      expect(api.cameras).not.toHaveBeenCalled();
    }));
  });
});
