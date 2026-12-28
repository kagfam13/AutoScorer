package com.autoscorer.backend.api;

import jakarta.validation.Valid;
import jakarta.validation.constraints.*;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;

public final class ApiModels {
    private ApiModels() {}

    public record PointMm(
            @NotNull Double x,
            @NotNull Double y) {}

    public record PointPx(
            @NotNull @PositiveOrZero Double x,
            @NotNull @PositiveOrZero Double y) {}

    public record CameraEvidence(
            @NotNull @Min(0) Integer cameraId,
            @NotBlank String status,
            @NotNull Boolean contributesToEstimate,
            @Valid PointPx imagePointPx,
            @Valid PointMm boardPointMm,
            Double rankingMargin,
            String detail) {}

    public record FusedEstimate(
            @NotBlank String status,
            @Valid PointMm boardPointMm,
            @NotNull List<@NotNull @Min(0) Integer> cameraIds,
            @NotNull List<@NotNull @Min(0) Integer> outlierCameraIds,
            @PositiveOrZero Double maxDisagreementMm,
            @Positive Double toleranceMm,
            @NotNull @AssertTrue Boolean reviewRequired,
            String detail) {}

    public record VisionObservation(
            @NotBlank String schemaVersion,
            @NotNull UUID eventId,
            @NotBlank String producer,
            @NotBlank String modelVersion,
            @NotNull OffsetDateTime capturedAt,
            @NotBlank String coordinateSystem,
            @NotNull @Valid FusedEstimate estimate,
            @NotEmpty List<@NotNull @Valid CameraEvidence> cameraEvidence) {}

    public record ObservationReceipt(
            UUID observationId,
            UUID eventId,
            String state,
            boolean duplicate,
            UUID gameId) {}

    public record PendingObservations(
            List<ObservationRecord> items,
            String nextCursor) {}

    public record ObservationRecord(
            UUID observationId,
            UUID eventId,
            String state,
            UUID gameId,
            OffsetDateTime receivedAt,
            OffsetDateTime reviewedAt,
            int revision,
            VisionObservation visionObservation,
            PointMm reviewedBoardPointMm,
            ScoringResult scoringResult,
            String rejectionReason) {}

    public record ReviewCommand(
            @Min(1) int expectedObservationRevision,
            @Min(1) int expectedGameRevision,
            @NotNull UUID gameId) {}

    public record CorrectionCommand(
            @Min(1) int expectedObservationRevision,
            @Min(1) int expectedGameRevision,
            @NotNull UUID gameId,
            @NotNull @Valid PointMm correctedBoardPointMm,
            @NotBlank @Size(max = 500) String reason) {}

    public record RejectCommand(
            @Min(1) int expectedObservationRevision,
            @NotBlank @Size(max = 500) String reason) {}

    public record ScoredObservation(
            ObservationRecord observation,
            ScoringResult scoringResult,
            GameState game) {}

    public record ScoringResult(
            String segment,
            Integer segmentNumber,
            int multiplier,
            int points,
            String turnOutcome,
            int remainingScore) {}

    public record StartGameCommand(
            @NotBlank String variant,
            @Min(101) int startingScore,
            @NotNull Boolean doubleOut,
            Boolean doubleIn,
            @NotEmpty @Size(max = 8) List<@NotNull @Valid PlayerInput> players) {}

    public record PlayerInput(
            @NotBlank @Size(max = 80) String name) {}

    public record PlayerState(
            UUID playerId,
            String name,
            int remainingScore,
            int order) {}

    public record GameState(
            UUID gameId,
            String variant,
            int startingScore,
            boolean doubleOut,
            boolean doubleIn,
            String status,
            int revision,
            List<PlayerState> players,
            UUID currentPlayerId,
            int dartsInCurrentTurn,
            UUID winnerPlayerId) {}

    public record UndoCommand(@Min(1) int expectedGameRevision) {}

    public record UndoResult(GameState game, UUID undoneObservationId) {}

    public record Problem(
            String type,
            String title,
            int status,
            String detail,
            String instance,
            String errorCode) {}
}
