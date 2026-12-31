export interface PointMm {
  x: number;
  y: number;
}

export type Segment = 'single' | 'double' | 'triple' | 'outer_bull' | 'inner_bull' | 'miss';
export type TurnOutcome = 'continue' | 'next_player' | 'checkout' | 'bust';
export type GameStatus = 'in_progress' | 'completed';
export type ObservationSource = 'vision' | 'manual';
export type ObservationState =
  | 'pending_review'
  | 'pending_without_active_game'
  | 'confirmed'
  | 'corrected'
  | 'rejected'
  | 'undone'
  | 'manual_entry';

// Statuses are display-only, so a value added by a newer vision service stays readable.
type OpenString<T extends string> = T | (string & Record<never, never>);

export type EstimateStatus = OpenString<
  'agreement' | 'outlier_review' | 'single_view' | 'disagreement' | 'no_candidates'
>;
export type CameraEvidenceStatus = OpenString<
  | 'candidate'
  | 'candidate_uncalibrated'
  | 'no_candidate'
  | 'missing_baseline'
  | 'camera_unavailable'
  | 'model_error'
  | 'projection_error'
>;

export interface CameraEvidence {
  cameraId: number;
  status: CameraEvidenceStatus;
  contributesToEstimate: boolean;
  imagePointPx: { x: number; y: number } | null;
  boardPointMm: PointMm | null;
  rankingMargin: number | null;
  detail?: string | null;
}

export interface FusedEstimate {
  status: EstimateStatus;
  boardPointMm: PointMm | null;
  cameraIds: number[];
  outlierCameraIds: number[];
  maxDisagreementMm: number | null;
  toleranceMm: number;
  reviewRequired: true;
  detail?: string | null;
}

export interface VisionObservation {
  schemaVersion: string;
  eventId: string;
  producer: string;
  modelVersion: string;
  capturedAt: string;
  coordinateSystem: string;
  estimate: FusedEstimate;
  cameraEvidence: CameraEvidence[];
}

export interface ScoringResult {
  segment: Segment;
  segmentNumber: number | null;
  multiplier: number;
  points: number;
  turnOutcome: TurnOutcome;
  remainingScore: number;
}

/** Board geometry of a proposed coordinate; the game rules are not applied. */
export interface SegmentPreview {
  segment: Segment;
  segmentNumber: number | null;
  multiplier: number;
  points: number;
  boundaryDistanceMm: number;
}

export interface ObservationRecord {
  observationId: string;
  eventId: string;
  state: ObservationState;
  source: ObservationSource;
  gameId: string | null;
  receivedAt: string;
  reviewedAt: string | null;
  revision: number;
  reviewReason: string | null;
  proposedSegment: SegmentPreview | null;
  // Null for manual darts, which are never pending.
  visionObservation: VisionObservation | null;
  reviewedBoardPointMm: PointMm | null;
  scoringResult: ScoringResult | null;
  rejectionReason: string | null;
}

export interface PendingObservations {
  items: ObservationRecord[];
  nextCursor: string | null;
}

export interface PlayerState {
  playerId: string;
  name: string;
  remainingScore: number;
  order: number;
}

export interface GameState {
  gameId: string;
  variant: 'x01';
  startingScore: number;
  doubleOut: boolean;
  doubleIn: boolean;
  status: GameStatus;
  revision: number;
  players: PlayerState[];
  currentPlayerId: string | null;
  dartsInCurrentTurn: number;
  winnerPlayerId: string | null;
}

export interface DartRecord {
  sequence: number;
  observationId: string;
  playerId: string;
  playerName: string;
  source: ObservationSource;
  // False once the dart has been undone.
  active: boolean;
  boardPointMm: PointMm;
  scoringResult: ScoringResult;
  recordedAt: string;
}

export interface DartList {
  items: DartRecord[];
}

export interface ManualDartRequest {
  expectedGameRevision: number;
  boardPointMm: PointMm;
  reason: string;
}

export interface ScoredObservation {
  observation: ObservationRecord;
  scoringResult: ScoringResult;
  game: GameState;
}

export interface ObservationReceipt {
  observationId: string;
  eventId: string;
  state: 'pending_review' | 'pending_without_active_game';
  duplicate: boolean;
  gameId: string | null;
}

export interface UndoResult {
  game: GameState;
  undoneObservationId: string;
}

export interface CameraStatus {
  camera_id: number;
  connected: boolean;
  width: number | null;
  height: number | null;
  last_frame_time: number | null;
  error: string | null;
}

export interface TipModelStatus {
  ready: boolean;
  modelType: string;
  detail: string | null;
}

export type AutopilotState =
  | 'disabled'
  | 'paused'
  | 'waiting'
  | 'arming'
  | 'ready'
  | 'motion'
  | 'settling'
  | 'processing';

export type AutopilotCommand = 'pause' | 'resume' | 'rearm';

export type CameraIdentity = 'verified' | 'remapped' | 'unverified' | 'mismatch' | 'unknown';

export interface AutopilotCamera {
  cameraId: number;
  connected: boolean;
  calibrated: boolean;
  identity: CameraIdentity;
  identityDetail: string | null;
  // The camera whose calibration this device uses; differs from cameraId when remapped.
  calibrationKey: number | null;
}

export interface AutopilotEvent {
  sequence: number;
  type: string;
  at: string;
  detail: string;
}

export interface AutopilotStatus {
  enabled: boolean;
  paused: boolean;
  state: AutopilotState;
  reason: string | null;
  dartsOnBoard: number;
  tipLocator: string | null;
  stateSince: string;
  cameras: AutopilotCamera[];
  counters: {
    throwsDetected: number;
    observationsQueued: number;
    boardsCleared: number;
  };
  lastEvent: AutopilotEvent | null;
  outbox: { pending: number; failed: number };
}

export interface AutopilotEventRecord extends AutopilotEvent {
  data: unknown;
}

export interface AutopilotEvents {
  items: AutopilotEventRecord[];
}

export interface ConfirmedViews {
  confirmedCameraIds: number[];
}

export interface StartGameRequest {
  variant: 'x01';
  startingScore: number;
  doubleOut: boolean;
  doubleIn: boolean;
  players: { name: string }[];
}

/**
 * State of one server-sent event stream. `unavailable` means the browser cannot create
 * an EventSource at all, so no retry is scheduled; every other failure keeps `reconnecting`.
 */
export type LiveConnectionState = 'connecting' | 'live' | 'reconnecting' | 'paused' | 'unavailable';

export type BackendLiveEventType =
  | 'game.created'
  | 'game.updated'
  | 'observation.created'
  | 'observation.updated';

/** A change notification from `GET /api/v1/events`. It carries no state: the client reloads over REST. */
export interface BackendLiveEvent {
  type: BackendLiveEventType;
  sequence: number;
  occurredAt: string;
  gameId: string | null;
  observationId: string | null;
  revision: number | null;
  state: string | null;
}
