package com.autoscorer.backend.service;

import com.autoscorer.backend.api.ApiModels.*;
import com.autoscorer.backend.events.LiveChange;
import com.autoscorer.backend.events.LiveEventType;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.context.ApplicationEventPublisher;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.UUID;

import static com.autoscorer.backend.events.LiveEventType.OBSERVATION_CREATED;
import static com.autoscorer.backend.events.LiveEventType.OBSERVATION_UPDATED;
import static com.autoscorer.backend.service.ContractValues.*;

@Service
public class ObservationService {
    private static final String OBSERVATION_COLUMNS = """
            observation_id, event_id, game_id, state, revision,
            vision_json, reviewed_point_json, scoring_json, received_at,
            reviewed_at, rejection_reason, source, review_reason""";

    private final JdbcTemplate jdbc;
    private final ObjectMapper objectMapper;
    private final GameService games;
    private final DartboardScorer scorer;
    private final ApplicationEventPublisher events;

    public ObservationService(
            JdbcTemplate jdbc,
            ObjectMapper objectMapper,
            GameService games,
            DartboardScorer scorer,
            ApplicationEventPublisher events) {
        this.jdbc = jdbc;
        this.objectMapper = objectMapper;
        this.games = games;
        this.scorer = scorer;
        this.events = events;
    }

    @Transactional
    public synchronized ObservationReceipt ingest(VisionObservation observation) {
        validateObservation(observation);
        String payloadJson = toJson(observation);
        List<ExistingEvent> existing = jdbc.query("""
                SELECT observation_id, ingestion_game_id, ingestion_state, vision_json
                FROM observations WHERE event_id = ?
                """,
                (result, row) -> new ExistingEvent(
                        UUID.fromString(result.getString("observation_id")),
                        result.getString("ingestion_game_id") == null
                                ? null : UUID.fromString(result.getString("ingestion_game_id")),
                        result.getString("ingestion_state"),
                        result.getString("vision_json")),
                observation.eventId().toString());
        if (!existing.isEmpty()) {
            ExistingEvent prior = existing.getFirst();
            if (!payloadJson.equals(prior.visionJson())) {
                throw new ApiException(HttpStatus.CONFLICT, "event_id_reused",
                        "eventId was already used with a different observation payload");
            }
            return new ObservationReceipt(
                    prior.observationId(), observation.eventId(), prior.ingestionState(),
                    true, prior.ingestionGameId());
        }

        UUID observationId = UUID.randomUUID();
        UUID gameId = activeGameIdOrNull();
        String state = gameId == null ? STATE_PENDING_WITHOUT_ACTIVE_GAME : STATE_PENDING_REVIEW;
        OffsetDateTime receivedAt = now();
        jdbc.update("""
                INSERT INTO observations(
                    observation_id, event_id, game_id, ingestion_game_id, ingestion_state,
                    state, revision, vision_json, received_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                observationId.toString(),
                observation.eventId().toString(),
                gameId == null ? null : gameId.toString(),
                gameId == null ? null : gameId.toString(),
                state,
                state,
                payloadJson,
                receivedAt.toInstant().toEpochMilli());
        events.publishEvent(LiveChange.observation(
                OBSERVATION_CREATED, observationId, gameId, 1, state));
        return new ObservationReceipt(observationId, observation.eventId(), state, false, gameId);
    }

    public PendingObservations pending(UUID gameId, int limit, String cursor) {
        if (limit < 1 || limit > 100) {
            throw invalid("limit must be between 1 and 100");
        }
        Cursor decoded = cursor == null || cursor.isBlank() ? null : decodeCursor(cursor);
        StringBuilder sql = new StringBuilder(
                "SELECT " + OBSERVATION_COLUMNS + " FROM observations WHERE state IN (?, ?)");
        List<Object> parameters = new ArrayList<>(
                List.of(STATE_PENDING_REVIEW, STATE_PENDING_WITHOUT_ACTIVE_GAME));
        if (gameId != null) {
            sql.append(" AND game_id = ?");
            parameters.add(gameId.toString());
        }
        if (decoded != null) {
            sql.append(" AND (received_at > ? OR (received_at = ? AND observation_id > ?))");
            parameters.add(decoded.receivedAtEpochMillis());
            parameters.add(decoded.receivedAtEpochMillis());
            parameters.add(decoded.observationId().toString());
        }
        sql.append(" ORDER BY received_at, observation_id LIMIT ?");
        parameters.add(limit + 1);
        List<StoredObservation> rows = jdbc.query(
                sql.toString(), this::mapObservation, parameters.toArray());
        boolean hasMore = rows.size() > limit;
        List<StoredObservation> page = hasMore ? rows.subList(0, limit) : rows;
        String nextCursor = hasMore ? encodeCursor(page.getLast()) : null;
        return new PendingObservations(
                page.stream().map(StoredObservation::record).toList(),
                nextCursor);
    }

    public ObservationRecord get(UUID observationId) {
        return find(observationId).record();
    }

    @Transactional
    public synchronized ScoredObservation confirm(UUID observationId, ReviewCommand command) {
        StoredObservation stored = find(observationId);
        assertReviewable(stored, command.expectedObservationRevision());
        VisionObservation vision = stored.record().visionObservation();
        PointMm estimate = vision == null ? null : vision.estimate().boardPointMm();
        if (estimate == null) {
            throw invalid("This observation has no fused board coordinate; correct it or reject it");
        }
        UUID gameId = validateGameAssignment(stored, command.gameId());
        ScoringResult scored = games.scoreDart(
                gameId, command.expectedGameRevision(), observationId, estimate);
        return completeReview(stored, gameId, estimate, scored, STATE_CONFIRMED, null);
    }

    @Transactional
    public synchronized ScoredObservation correct(UUID observationId, CorrectionCommand command) {
        StoredObservation stored = find(observationId);
        assertReviewable(stored, command.expectedObservationRevision());
        UUID gameId = validateGameAssignment(stored, command.gameId());
        ScoringResult scored = games.scoreDart(
                gameId, command.expectedGameRevision(), observationId,
                command.correctedBoardPointMm());
        return completeReview(
                stored, gameId, command.correctedBoardPointMm(), scored, STATE_CORRECTED,
                command.reason().trim());
    }

    @Transactional
    public synchronized ObservationRecord reject(UUID observationId, RejectCommand command) {
        StoredObservation stored = find(observationId);
        assertReviewable(stored, command.expectedObservationRevision());
        OffsetDateTime reviewedAt = now();
        int updated = jdbc.update("""
                UPDATE observations
                SET state = ?, revision = revision + 1,
                    reviewed_at = ?, rejection_reason = ?
                WHERE observation_id = ? AND revision = ?
                """,
                STATE_REJECTED, reviewedAt.toString(), command.reason().trim(),
                observationId.toString(), command.expectedObservationRevision());
        if (updated != 1) {
            throw conflict("Observation changed; refresh and retry");
        }
        ObservationRecord rejected = find(observationId).record();
        publish(OBSERVATION_UPDATED, rejected);
        return rejected;
    }

    /**
     * Scores a dart that a person entered directly, for example after a missed detection,
     * a bounce-out, or a camera outage. The entry is stored as an already reviewed
     * observation without a vision payload and never appears in the review queue.
     */
    @Transactional
    public synchronized ScoredObservation recordManualDart(
            UUID gameId,
            ManualDartCommand command) {
        UUID observationId = UUID.randomUUID();
        PointMm point = command.boardPointMm();
        ScoringResult scored = games.scoreDart(
                gameId, command.expectedGameRevision(), observationId, point);
        OffsetDateTime enteredAt = now();
        // vision_json is NOT NULL, so a manual entry stores the JSON literal null.
        jdbc.update("""
                INSERT INTO observations(
                    observation_id, event_id, game_id, ingestion_game_id, ingestion_state,
                    state, revision, vision_json, reviewed_point_json, scoring_json,
                    received_at, reviewed_at, source, review_reason
                ) VALUES (?, ?, ?, ?, ?, ?, 2, 'null', ?, ?, ?, ?, ?, ?)
                """,
                observationId.toString(), UUID.randomUUID().toString(),
                gameId.toString(), gameId.toString(), STATE_MANUAL_ENTRY, STATE_MANUAL_ENTRY,
                toJson(point), toJson(scored), enteredAt.toInstant().toEpochMilli(),
                enteredAt.toString(), SOURCE_MANUAL, command.reason().trim());
        ObservationRecord entry = find(observationId).record();
        publish(OBSERVATION_CREATED, entry);
        return new ScoredObservation(entry, scored, games.get(gameId));
    }

    private ScoredObservation completeReview(
            StoredObservation stored,
            UUID gameId,
            PointMm point,
            ScoringResult scored,
            String state,
            String reviewReason) {
        OffsetDateTime reviewedAt = now();
        int updated = jdbc.update("""
                UPDATE observations
                SET game_id = ?, state = ?, revision = revision + 1,
                    reviewed_point_json = ?, scoring_json = ?, reviewed_at = ?,
                    review_reason = ?
                WHERE observation_id = ? AND revision = ?
                """,
                gameId.toString(), state, toJson(point), toJson(scored),
                reviewedAt.toString(), reviewReason,
                stored.record().observationId().toString(), stored.record().revision());
        if (updated != 1) {
            throw conflict("Observation changed; refresh and retry");
        }
        ObservationRecord reviewed = find(stored.record().observationId()).record();
        publish(OBSERVATION_UPDATED, reviewed);
        return new ScoredObservation(reviewed, scored, games.get(gameId));
    }

    private void publish(LiveEventType type, ObservationRecord record) {
        events.publishEvent(LiveChange.observation(
                type, record.observationId(), record.gameId(), record.revision(), record.state()));
    }

    private UUID validateGameAssignment(StoredObservation observation, UUID requestedGameId) {
        UUID assigned = observation.record().gameId();
        if (assigned != null && !assigned.equals(requestedGameId)) {
            throw conflict("gameId must match the observation's assigned game");
        }
        return requestedGameId;
    }

    private void assertReviewable(StoredObservation observation, int expectedRevision) {
        if (!REVIEWABLE_STATES.contains(observation.record().state())) {
            throw conflict("Observation is no longer pending review");
        }
        if (observation.record().revision() != expectedRevision) {
            throw conflict("Observation revision is stale; refresh and retry");
        }
    }

    private StoredObservation find(UUID observationId) {
        List<StoredObservation> records = jdbc.query(
                "SELECT " + OBSERVATION_COLUMNS + " FROM observations WHERE observation_id = ?",
                this::mapObservation, observationId.toString());
        if (records.isEmpty()) {
            throw new ApiException(HttpStatus.NOT_FOUND, "observation_not_found",
                    "Observation was not found");
        }
        return records.getFirst();
    }

    private StoredObservation mapObservation(
            java.sql.ResultSet result,
            int rowNumber) throws java.sql.SQLException {
        UUID observationId = UUID.fromString(result.getString("observation_id"));
        UUID eventId = UUID.fromString(result.getString("event_id"));
        String gameIdText = result.getString("game_id");
        String reviewedPointJson = result.getString("reviewed_point_json");
        String scoringJson = result.getString("scoring_json");
        String reviewedAtText = result.getString("reviewed_at");
        // Manual entries have no vision payload; their vision_json holds the JSON literal null.
        VisionObservation vision = fromJson(result.getString("vision_json"), VisionObservation.class);
        PointMm proposedPoint = vision == null ? null : vision.estimate().boardPointMm();
        ObservationRecord record = new ObservationRecord(
                observationId,
                eventId,
                result.getString("state"),
                gameIdText == null ? null : UUID.fromString(gameIdText),
                OffsetDateTime.ofInstant(
                        Instant.ofEpochMilli(result.getLong("received_at")), ZoneOffset.UTC),
                reviewedAtText == null ? null : OffsetDateTime.parse(reviewedAtText),
                result.getInt("revision"),
                vision,
                reviewedPointJson == null ? null : fromJson(reviewedPointJson, PointMm.class),
                scoringJson == null ? null : fromJson(scoringJson, ScoringResult.class),
                result.getString("rejection_reason"),
                result.getString("source"),
                result.getString("review_reason"),
                proposedPoint == null ? null : scorer.preview(proposedPoint));
        return new StoredObservation(record);
    }

    private UUID activeGameIdOrNull() {
        List<String> ids = jdbc.queryForList(
                "SELECT game_id FROM games WHERE status = 'in_progress' LIMIT 1",
                String.class);
        return ids.isEmpty() ? null : UUID.fromString(ids.getFirst());
    }

    private void validateObservation(VisionObservation observation) {
        if (!"1.0".equals(observation.schemaVersion())
                || !"autoscorer-vision".equals(observation.producer())
                || !"dartboard-mm-v1".equals(observation.coordinateSystem())) {
            throw invalid("Observation schemaVersion, producer, or coordinateSystem is unsupported");
        }
        if (!ESTIMATE_STATUSES.contains(observation.estimate().status())) {
            throw invalid("estimate.status is unsupported");
        }
        Set<Integer> contributors = new HashSet<>(observation.estimate().cameraIds());
        Set<Integer> outliers = new HashSet<>(observation.estimate().outlierCameraIds());
        if (contributors.size() != observation.estimate().cameraIds().size()
                || outliers.size() != observation.estimate().outlierCameraIds().size()) {
            throw invalid("Camera ID lists must not contain duplicates");
        }
        if (!java.util.Collections.disjoint(contributors, outliers)) {
            throw invalid("A camera cannot both contribute to and be an outlier");
        }
        String estimateStatus = observation.estimate().status();
        int expectedContributors = switch (estimateStatus) {
            case "agreement" -> 2;
            case "outlier_review" -> 2;
            case "single_view" -> 1;
            case "disagreement", "no_candidates" -> 0;
            default -> throw invalid("estimate.status is unsupported");
        };
        if (contributors.size() < expectedContributors
                || ("single_view".equals(estimateStatus) && contributors.size() != 1)
                || ("agreement".equals(estimateStatus) && !outliers.isEmpty())
                || ("outlier_review".equals(estimateStatus) && outliers.isEmpty())
                || ("disagreement".equals(estimateStatus) && outliers.size() < 2)
                || ("no_candidates".equals(estimateStatus)
                    && (!contributors.isEmpty() || !outliers.isEmpty()))) {
            throw invalid("Camera IDs do not match the estimate status");
        }
        boolean hasFusedPoint = observation.estimate().boardPointMm() != null;
        if (hasFusedPoint != ("agreement".equals(estimateStatus)
                || "outlier_review".equals(estimateStatus))) {
            throw invalid("Only a multi-camera consensus may include a boardPointMm estimate");
        }
        validatePoint(observation.estimate().boardPointMm());
        Set<Integer> seen = new HashSet<>();
        Set<Integer> calibratedCandidates = new HashSet<>();
        for (CameraEvidence evidence : observation.cameraEvidence()) {
            if (!CAMERA_STATUSES.contains(evidence.status())) {
                throw invalid("cameraEvidence.status is unsupported");
            }
            if (!seen.add(evidence.cameraId())) {
                throw invalid("cameraEvidence must contain each camera at most once");
            }
            boolean shouldContribute = (("agreement".equals(estimateStatus)
                    || "outlier_review".equals(estimateStatus))
                    && contributors.contains(evidence.cameraId()));
            if (Boolean.TRUE.equals(evidence.contributesToEstimate()) != shouldContribute) {
                throw invalid("contributesToEstimate must agree with estimate.cameraIds");
            }
            if (Boolean.TRUE.equals(evidence.contributesToEstimate())
                    && !"candidate".equals(evidence.status())) {
                throw invalid("Only calibrated candidate cameras may contribute to an estimate");
            }
            if (evidence.rankingMargin() != null && !Double.isFinite(evidence.rankingMargin())) {
                throw invalid("rankingMargin must be finite when provided");
            }
            validatePoint(evidence.boardPointMm());
            if (evidence.imagePointPx() != null
                    && (!Double.isFinite(evidence.imagePointPx().x())
                    || !Double.isFinite(evidence.imagePointPx().y()))) {
                throw invalid("imagePointPx coordinates must be finite");
            }
            if ("candidate".equals(evidence.status())
                    && (evidence.boardPointMm() == null || evidence.imagePointPx() == null)) {
                throw invalid("A calibrated candidate requires image and board coordinates");
            }
            if ("candidate".equals(evidence.status())) {
                calibratedCandidates.add(evidence.cameraId());
            }
        }
        if (!seen.containsAll(contributors) || !seen.containsAll(outliers)) {
            throw invalid("estimate camera IDs must refer to camera evidence");
        }
        if (!calibratedCandidates.containsAll(contributors)
                || !calibratedCandidates.containsAll(outliers)) {
            throw invalid("Consensus and outlier IDs must refer to calibrated candidates");
        }
        Set<Integer> classifiedCandidates = new HashSet<>(contributors);
        classifiedCandidates.addAll(outliers);
        if (!classifiedCandidates.containsAll(calibratedCandidates)) {
            throw invalid("Every calibrated candidate must be included in the estimate or outliers");
        }
        if (("single_view".equals(estimateStatus) && calibratedCandidates.size() != 1)
                || ("no_candidates".equals(estimateStatus)
                    && !calibratedCandidates.isEmpty())) {
            throw invalid("Calibrated candidate count does not match estimate.status");
        }
    }

    private void validatePoint(PointMm point) {
        if (point != null
                && (!Double.isFinite(point.x()) || !Double.isFinite(point.y()))) {
            throw invalid("Board coordinates must be finite numbers");
        }
    }

    private String encodeCursor(StoredObservation observation) {
        String value = observation.record().receivedAt().toInstant().toEpochMilli() + "\n"
                + observation.record().observationId();
        return Base64.getUrlEncoder().withoutPadding()
                .encodeToString(value.getBytes(StandardCharsets.UTF_8));
    }

    private Cursor decodeCursor(String encoded) {
        try {
            String[] parts = new String(
                    Base64.getUrlDecoder().decode(encoded), StandardCharsets.UTF_8).split("\n", 2);
            if (parts.length != 2) {
                throw new IllegalArgumentException();
            }
            return new Cursor(Long.parseLong(parts[0]), UUID.fromString(parts[1]));
        } catch (IllegalArgumentException | java.time.DateTimeException exception) {
            throw invalid("cursor is malformed");
        }
    }

    private String toJson(Object value) {
        try {
            return objectMapper.writeValueAsString(value);
        } catch (JsonProcessingException exception) {
            throw new IllegalStateException("Could not serialize observation data", exception);
        }
    }

    private <T> T fromJson(String value, Class<T> type) {
        try {
            return objectMapper.readValue(value, type);
        } catch (JsonProcessingException exception) {
            throw new IllegalStateException("Could not read persisted observation data", exception);
        }
    }

    private static OffsetDateTime now() {
        return OffsetDateTime.now(ZoneOffset.UTC);
    }

    private static ApiException invalid(String message) {
        return new ApiException(HttpStatus.UNPROCESSABLE_ENTITY, "invalid_observation", message);
    }

    private static ApiException conflict(String message) {
        return new ApiException(HttpStatus.CONFLICT, "observation_conflict", message);
    }

    private record StoredObservation(ObservationRecord record) {}

    private record ExistingEvent(
            UUID observationId,
            UUID ingestionGameId,
            String ingestionState,
            String visionJson) {}

    private record Cursor(long receivedAtEpochMillis, UUID observationId) {}
}
