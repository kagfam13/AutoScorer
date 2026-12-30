export interface PointMm {
  x: number;
  y: number;
}

export interface CameraEvidence {
  cameraId: number;
  status: string;
  contributesToEstimate: boolean;
  imagePointPx: { x: number; y: number } | null;
  boardPointMm: PointMm | null;
  rankingMargin: number | null;
  detail?: string | null;
}

export interface FusedEstimate {
  status: string;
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
  segment: 'single' | 'double' | 'triple' | 'outer_bull' | 'inner_bull' | 'miss';
  segmentNumber: number | null;
  multiplier: number;
  points: number;
  turnOutcome: 'continue' | 'next_player' | 'checkout' | 'bust';
  remainingScore: number;
}

export interface ObservationRecord {
  observationId: string;
  eventId: string;
  state: string;
  gameId: string | null;
  receivedAt: string;
  reviewedAt: string | null;
  revision: number;
  visionObservation: VisionObservation;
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
  status: 'in_progress' | 'completed';
  revision: number;
  players: PlayerState[];
  currentPlayerId: string | null;
  dartsInCurrentTurn: number;
  winnerPlayerId: string | null;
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

export interface StartGameRequest {
  variant: 'x01';
  startingScore: number;
  doubleOut: boolean;
  doubleIn: boolean;
  players: { name: string }[];
}
