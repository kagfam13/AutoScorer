package com.autoscorer.backend;

import com.autoscorer.backend.api.ApiModels.*;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.http.MediaType;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;

import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest
@AutoConfigureMockMvc
class BackendApiIntegrationTest {
    private static final String DATABASE_PATH = Path.of(
            System.getProperty("java.io.tmpdir"),
            "autoscorer-backend-tests",
            UUID.randomUUID() + ".sqlite3").toString();

    @DynamicPropertySource
    static void databasePath(DynamicPropertyRegistry registry) {
        registry.add("autoscorer.database-path", () -> DATABASE_PATH);
    }

    @Autowired
    MockMvc mvc;

    @Autowired
    JdbcTemplate jdbc;

    @Autowired
    ObjectMapper objectMapper;

    @BeforeEach
    void clearDatabase() {
        jdbc.update("DELETE FROM game_darts");
        jdbc.update("DELETE FROM observations");
        jdbc.update("DELETE FROM games");
    }

    @Test
    void storesVisionObservationsForReviewAndDeduplicatesByPayload() throws Exception {
        UUID eventId = UUID.randomUUID();
        String request = observation(eventId, new PointMm(0.0, 50.0));

        JsonNode accepted = objectMapper.readTree(mvc.perform(post("/api/v1/vision/observations")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(request))
                .andExpect(status().isAccepted())
                .andExpect(jsonPath("$.state").value("pending_without_active_game"))
                .andExpect(jsonPath("$.duplicate").value(false))
                .andReturn().getResponse().getContentAsString());
        String observationId = accepted.get("observationId").asText();

        mvc.perform(post("/api/v1/vision/observations")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(request))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.observationId").value(observationId))
                .andExpect(jsonPath("$.duplicate").value(true));

        mvc.perform(get("/api/v1/observations/pending"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.items.length()").value(1))
                .andExpect(jsonPath("$.items[0].visionObservation.eventId").value(eventId.toString()));

        String conflicting = observation(eventId, new PointMm(1.0, 50.0));
        mvc.perform(post("/api/v1/vision/observations")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(conflicting))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("event_id_reused"));

        JsonNode game = startGame(501, false, false, "Ada");
        mvc.perform(post("/api/v1/observations/{id}/confirm", observationId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(reviewCommand(game.get("gameId").asText(), 1, 1)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.game.players[0].remainingScore").value(481));
        mvc.perform(post("/api/v1/vision/observations")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(request))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.state").value("pending_without_active_game"))
                .andExpect(jsonPath("$.gameId").value(org.hamcrest.Matchers.nullValue()))
                .andExpect(jsonPath("$.duplicate").value(true));

        mvc.perform(get("/api/v1/observations/{id}", observationId))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.revision").value(2))
                .andExpect(jsonPath("$.state").value("confirmed"))
                .andExpect(jsonPath("$.scoringResult.points").value(20));
    }

    @Test
    void confirmsObservationScoresItAndUndoRestoresTheGame() throws Exception {
        JsonNode game = startGame(501, true, false, "Ada");
        String gameId = game.get("gameId").asText();
        UUID eventId = UUID.randomUUID();
        JsonNode receipt = ingest(observation(eventId, new PointMm(0.0, 100.0)));
        String observationId = receipt.get("observationId").asText();

        MvcResult confirmation = mvc.perform(post(
                                "/api/v1/observations/{id}/confirm", observationId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "expectedObservationRevision": 1,
                                  "expectedGameRevision": 1,
                                  "gameId": "%s"
                                }
                                """.formatted(gameId)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.scoringResult.segment").value("triple"))
                .andExpect(jsonPath("$.scoringResult.segmentNumber").value(20))
                .andExpect(jsonPath("$.scoringResult.points").value(60))
                .andExpect(jsonPath("$.scoringResult.remainingScore").value(441))
                .andExpect(jsonPath("$.game.revision").value(2))
                .andReturn();
        assertThat(confirmation.getResponse().getContentAsString()).contains("\"state\":\"confirmed\"");

        mvc.perform(post("/api/v1/games/{id}/undo", gameId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {"expectedGameRevision":2}
                                """))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.undoneObservationId").value(observationId))
                .andExpect(jsonPath("$.game.revision").value(3))
                .andExpect(jsonPath("$.game.players[0].remainingScore").value(501))
                .andExpect(jsonPath("$.game.dartsInCurrentTurn").value(0));

        mvc.perform(get("/api/v1/observations/{id}", observationId))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.state").value("undone"));
    }

    @Test
    void bustRestoresTurnStartScoreAndAdvancesToNextPlayer() throws Exception {
        JsonNode game = startGame(101, true, false, "Ada", "Grace");
        String gameId = game.get("gameId").asText();
        JsonNode firstReceipt = ingest(observation(UUID.randomUUID(), new PointMm(0.0, 100.0)));
        String firstObservationId = firstReceipt.get("observationId").asText();
        confirm(firstObservationId, gameId, 1, 1);

        JsonNode secondReceipt = ingest(observation(UUID.randomUUID(), new PointMm(0.0, 120.0)));
        String secondObservationId = secondReceipt.get("observationId").asText();
        confirm(secondObservationId, gameId, 1, 2);

        JsonNode thirdReceipt = ingest(observation(UUID.randomUUID(), new PointMm(0.0, 120.0)));
        String thirdObservationId = thirdReceipt.get("observationId").asText();
        mvc.perform(post("/api/v1/observations/{id}/confirm", thirdObservationId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(reviewCommand(gameId, 1, 3)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.scoringResult.turnOutcome").value("bust"))
                .andExpect(jsonPath("$.scoringResult.remainingScore").value(101))
                .andExpect(jsonPath("$.game.players[0].remainingScore").value(101))
                .andExpect(jsonPath("$.game.dartsInCurrentTurn").value(0))
                .andExpect(jsonPath("$.game.currentPlayerId")
                        .value(game.get("players").get(1).get("playerId").asText()));
    }

    @Test
    void rejectsStaleRevisionsAndMalformedObservationInput() throws Exception {
        JsonNode game = startGame(301, false, false, "Ada");
        String gameId = game.get("gameId").asText();
        mvc.perform(post("/api/v1/games")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "variant": "x01",
                                  "startingScore": 501,
                                  "doubleOut": false,
                                  "players": [{"name": "Grace"}]
                                }
                                """))
                .andExpect(status().isConflict());
        mvc.perform(get("/api/v1/games/active"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.gameId").value(gameId));
        JsonNode receipt = ingest(observation(UUID.randomUUID(), null));
        String observationId = receipt.get("observationId").asText();
        mvc.perform(post("/api/v1/observations/{id}/confirm", observationId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(reviewCommand(gameId, 1, 1)))
                .andExpect(status().isUnprocessableEntity());

        mvc.perform(post("/api/v1/vision/observations")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isUnprocessableEntity())
                .andExpect(jsonPath("$.errorCode").value("validation_error"));

        String missingRequired = observation(UUID.randomUUID(), new PointMm(0.0, 100.0))
                .replace("\"contributesToEstimate\":true,", "");
        mvc.perform(post("/api/v1/vision/observations")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(missingRequired))
                .andExpect(status().isUnprocessableEntity());
    }

    @Test
    void correctionScoresOnlyTheCorrectedCoordinate() throws Exception {
        JsonNode game = startGame(501, false, false, "Ada");
        String gameId = game.get("gameId").asText();
        JsonNode receipt = ingest(observation(UUID.randomUUID(), new PointMm(0.0, 100.0)));
        String observationId = receipt.get("observationId").asText();

        mvc.perform(post("/api/v1/observations/{id}/correct", observationId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "expectedObservationRevision": 1,
                                  "expectedGameRevision": 1,
                                  "gameId": "%s",
                                  "correctedBoardPointMm": {"x": 0.0, "y": 120.0},
                                  "reason": "Manual board inspection"
                                }
                                """.formatted(gameId)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.observation.state").value("corrected"))
                .andExpect(jsonPath("$.observation.reviewedBoardPointMm.y").value(120.0))
                .andExpect(jsonPath("$.scoringResult.segment").value("single"))
                .andExpect(jsonPath("$.scoringResult.points").value(20))
                .andExpect(jsonPath("$.game.players[0].remainingScore").value(481));
    }

    @Test
    void requiresDoubleInAndSupportsDoubleCheckout() throws Exception {
        JsonNode game = startGame(101, true, true, "Ada");
        String gameId = game.get("gameId").asText();

        JsonNode firstReceipt = ingest(observation(UUID.randomUUID(), new PointMm(0.0, 165.0)));
        String firstObservationId = firstReceipt.get("observationId").asText();
        mvc.perform(post("/api/v1/observations/{id}/confirm", firstObservationId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(reviewCommand(gameId, 1, 1)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.scoringResult.points").value(40))
                .andExpect(jsonPath("$.scoringResult.remainingScore").value(61))
                .andExpect(jsonPath("$.game.players[0].remainingScore").value(61));

        JsonNode secondReceipt = ingest(observation(
                UUID.randomUUID(), new PointMm(-58.778525, -80.901699)));
        String secondObservationId = secondReceipt.get("observationId").asText();
        mvc.perform(post("/api/v1/observations/{id}/confirm", secondObservationId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(reviewCommand(gameId, 1, 2)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.scoringResult.points").value(21))
                .andExpect(jsonPath("$.scoringResult.remainingScore").value(40))
                .andExpect(jsonPath("$.game.dartsInCurrentTurn").value(2));

        JsonNode thirdReceipt = ingest(observation(UUID.randomUUID(), new PointMm(0.0, 165.0)));
        String thirdObservationId = thirdReceipt.get("observationId").asText();
        mvc.perform(post("/api/v1/observations/{id}/confirm", thirdObservationId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(reviewCommand(gameId, 1, 3)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.scoringResult.turnOutcome").value("checkout"))
                .andExpect(jsonPath("$.scoringResult.remainingScore").value(0))
                .andExpect(jsonPath("$.game.status").value("completed"))
                .andExpect(jsonPath("$.game.winnerPlayerId").value(
                        game.get("players").get(0).get("playerId").asText()));
    }

    @Test
    void pendingObservationsUseStablePaginatedCursors() throws Exception {
        ingest(observation(UUID.fromString("00000000-0000-0000-0000-000000000001"), null));
        ingest(observation(UUID.fromString("00000000-0000-0000-0000-000000000002"), null));

        MvcResult firstPage = mvc.perform(get("/api/v1/observations/pending")
                        .param("limit", "1"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.items.length()").value(1))
                .andReturn();
        JsonNode first = objectMapper.readTree(firstPage.getResponse().getContentAsString());
        String cursor = first.get("nextCursor").asText();
        assertThat(cursor).isNotBlank();

        MvcResult secondPage = mvc.perform(get("/api/v1/observations/pending")
                        .param("limit", "1")
                        .param("cursor", cursor))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.items.length()").value(1))
                .andExpect(jsonPath("$.nextCursor").value(org.hamcrest.Matchers.nullValue()))
                .andReturn();
        JsonNode second = objectMapper.readTree(secondPage.getResponse().getContentAsString());
        assertThat(first.get("items").get(0).get("observationId").asText())
                .isNotEqualTo(second.get("items").get(0).get("observationId").asText());
        assertThat(first.get("items").get(0).get("receivedAt").isTextual()).isTrue();
    }

    @Test
    void rejectClosesReviewWithoutChangingGameState() throws Exception {
        JsonNode game = startGame(301, false, false, "Ada");
        String gameId = game.get("gameId").asText();
        JsonNode receipt = ingest(observation(UUID.randomUUID(), new PointMm(0.0, 100.0)));
        String observationId = receipt.get("observationId").asText();

        mvc.perform(post("/api/v1/observations/{id}/reject", observationId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "expectedObservationRevision": 1,
                                  "reason": "The camera candidates do not match the dart."
                                }
                                """))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.state").value("rejected"))
                .andExpect(jsonPath("$.scoringResult").value(org.hamcrest.Matchers.nullValue()));

        mvc.perform(get("/api/v1/games/{id}", gameId))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.revision").value(1))
                .andExpect(jsonPath("$.players[0].remainingScore").value(301));
    }

    @Test
    void correctionStoresTheReviewReasonAndObservationsExposeTheirSource() throws Exception {
        JsonNode game = startGame(501, false, false, "Ada");
        String gameId = game.get("gameId").asText();
        String confirmedId = ingest(observation(UUID.randomUUID(), new PointMm(0.0, 100.0)))
                .get("observationId").asText();
        String correctedId = ingest(observation(UUID.randomUUID(), new PointMm(0.0, 100.0)))
                .get("observationId").asText();
        String rejectedId = ingest(observation(UUID.randomUUID(), new PointMm(0.0, 100.0)))
                .get("observationId").asText();

        mvc.perform(post("/api/v1/observations/{id}/correct", correctedId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "expectedObservationRevision": 1,
                                  "expectedGameRevision": 1,
                                  "gameId": "%s",
                                  "correctedBoardPointMm": {"x": 0.0, "y": 150.0},
                                  "reason": "  Dart is in the single 20  "
                                }
                                """.formatted(gameId)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.observation.source").value("vision"))
                .andExpect(jsonPath("$.observation.reviewReason").value("Dart is in the single 20"))
                .andExpect(jsonPath("$.observation.rejectionReason")
                        .value(org.hamcrest.Matchers.nullValue()));
        mvc.perform(get("/api/v1/observations/{id}", correctedId))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.state").value("corrected"))
                .andExpect(jsonPath("$.reviewReason").value("Dart is in the single 20"));

        confirm(confirmedId, gameId, 1, 2);
        mvc.perform(get("/api/v1/observations/{id}", confirmedId))
                .andExpect(jsonPath("$.source").value("vision"))
                .andExpect(jsonPath("$.reviewReason").value(org.hamcrest.Matchers.nullValue()));

        mvc.perform(post("/api/v1/observations/{id}/reject", rejectedId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {"expectedObservationRevision": 1, "reason": "Shadow, not a dart"}
                                """))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.source").value("vision"))
                .andExpect(jsonPath("$.rejectionReason").value("Shadow, not a dart"))
                .andExpect(jsonPath("$.reviewReason").value(org.hamcrest.Matchers.nullValue()));
    }

    @Test
    void observationsExposeTheProposedSegmentComputedFromTheVisionEstimate() throws Exception {
        String proposedId = ingest(observation(UUID.randomUUID(), new PointMm(0.0, 103.0)))
                .get("observationId").asText();
        String withoutPointId = ingest(observation(UUID.randomUUID(), null))
                .get("observationId").asText();

        mvc.perform(get("/api/v1/observations/{id}", proposedId))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.proposedSegment.segment").value("triple"))
                .andExpect(jsonPath("$.proposedSegment.segmentNumber").value(20))
                .andExpect(jsonPath("$.proposedSegment.multiplier").value(3))
                .andExpect(jsonPath("$.proposedSegment.points").value(60))
                .andExpect(jsonPath("$.proposedSegment.boundaryDistanceMm").value(4.0));
        mvc.perform(get("/api/v1/observations/{id}", withoutPointId))
                .andExpect(jsonPath("$.proposedSegment").value(org.hamcrest.Matchers.nullValue()));
        mvc.perform(get("/api/v1/observations/pending"))
                .andExpect(jsonPath("$.items[?(@.observationId == '%s')].proposedSegment.segment"
                        .formatted(proposedId)).value("triple"));

        // The preview keeps describing the vision proposal after a human scores something else.
        JsonNode game = startGame(501, false, false, "Ada");
        mvc.perform(post("/api/v1/observations/{id}/correct", proposedId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "expectedObservationRevision": 1,
                                  "expectedGameRevision": 1,
                                  "gameId": "%s",
                                  "correctedBoardPointMm": {"x": 0.0, "y": 150.0},
                                  "reason": "Dart is in the single 20"
                                }
                                """.formatted(game.get("gameId").asText())))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.observation.proposedSegment.segment").value("triple"))
                .andExpect(jsonPath("$.scoringResult.segment").value("single"));
    }

    @Test
    void manualDartIsScoredStoredAsAReviewedObservationAndCanBeUndone() throws Exception {
        JsonNode game = startGame(501, true, false, "Ada");
        String gameId = game.get("gameId").asText();

        MvcResult created = mvc.perform(post("/api/v1/games/{id}/darts", gameId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(manualDartCommand(1, 0.0, 100.0, "  Dart bounced out  ")))
                .andExpect(status().isCreated())
                .andExpect(jsonPath("$.observation.state").value("manual_entry"))
                .andExpect(jsonPath("$.observation.source").value("manual"))
                .andExpect(jsonPath("$.observation.revision").value(2))
                .andExpect(jsonPath("$.observation.gameId").value(gameId))
                .andExpect(jsonPath("$.observation.reviewReason").value("Dart bounced out"))
                .andExpect(jsonPath("$.observation.reviewedAt").isNotEmpty())
                .andExpect(jsonPath("$.observation.reviewedBoardPointMm.y").value(100.0))
                .andExpect(jsonPath("$.observation.visionObservation")
                        .value(org.hamcrest.Matchers.nullValue()))
                .andExpect(jsonPath("$.observation.proposedSegment")
                        .value(org.hamcrest.Matchers.nullValue()))
                .andExpect(jsonPath("$.observation.scoringResult.points").value(60))
                .andExpect(jsonPath("$.scoringResult.segment").value("triple"))
                .andExpect(jsonPath("$.scoringResult.segmentNumber").value(20))
                .andExpect(jsonPath("$.scoringResult.remainingScore").value(441))
                .andExpect(jsonPath("$.game.revision").value(2))
                .andExpect(jsonPath("$.game.dartsInCurrentTurn").value(1))
                .andExpect(jsonPath("$.game.players[0].remainingScore").value(441))
                .andReturn();
        String observationId = objectMapper.readTree(created.getResponse().getContentAsString())
                .at("/observation/observationId").asText();

        // Persisted, readable again, and never part of the review queue.
        mvc.perform(get("/api/v1/observations/{id}", observationId))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.state").value("manual_entry"))
                .andExpect(jsonPath("$.source").value("manual"))
                .andExpect(jsonPath("$.reviewReason").value("Dart bounced out"))
                .andExpect(jsonPath("$.visionObservation").value(org.hamcrest.Matchers.nullValue()))
                .andExpect(jsonPath("$.scoringResult.remainingScore").value(441));
        assertThat(jdbc.queryForObject(
                "SELECT vision_json FROM observations WHERE observation_id = ?",
                String.class, observationId)).isEqualTo("null");
        mvc.perform(get("/api/v1/observations/pending"))
                .andExpect(jsonPath("$.items.length()").value(0));
        mvc.perform(get("/api/v1/observations/pending").param("gameId", gameId))
                .andExpect(jsonPath("$.items.length()").value(0));

        // A reviewed manual entry cannot be reviewed again.
        mvc.perform(post("/api/v1/observations/{id}/reject", observationId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {"expectedObservationRevision": 2, "reason": "Changed my mind"}
                                """))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("observation_conflict"));
        mvc.perform(post("/api/v1/observations/{id}/confirm", observationId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(reviewCommand(gameId, 2, 2)))
                .andExpect(status().isConflict());

        mvc.perform(post("/api/v1/games/{id}/undo", gameId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {"expectedGameRevision":2}
                                """))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.undoneObservationId").value(observationId))
                .andExpect(jsonPath("$.game.players[0].remainingScore").value(501));
        mvc.perform(get("/api/v1/observations/{id}", observationId))
                .andExpect(jsonPath("$.state").value("undone"))
                .andExpect(jsonPath("$.source").value("manual"))
                .andExpect(jsonPath("$.revision").value(3))
                .andExpect(jsonPath("$.visionObservation").value(org.hamcrest.Matchers.nullValue()));
    }

    @Test
    void manualDartRejectsUnknownGamesStaleRevisionsCompletedGamesAndInvalidInput()
            throws Exception {
        mvc.perform(post("/api/v1/games/{id}/darts", UUID.randomUUID())
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(manualDartCommand(1, 0.0, 100.0, "No such game")))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("game_not_found"));

        JsonNode game = startGame(101, false, false, "Ada");
        String gameId = game.get("gameId").asText();
        mvc.perform(post("/api/v1/games/{id}/darts", gameId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(manualDartCommand(5, 0.0, 100.0, "Stale")))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("game_conflict"));

        for (String invalid : java.util.List.of(
                "{\"expectedGameRevision\":1,\"reason\":\"No point\"}",
                "{\"expectedGameRevision\":1,\"boardPointMm\":{\"x\":0.0},\"reason\":\"No y\"}",
                "{\"expectedGameRevision\":1,\"boardPointMm\":{\"x\":0.0,\"y\":1.0},\"reason\":\"  \"}",
                "{\"expectedGameRevision\":1,\"boardPointMm\":{\"x\":0.0,\"y\":1.0}}",
                "{\"expectedGameRevision\":0,\"boardPointMm\":{\"x\":0.0,\"y\":1.0},\"reason\":\"Zero\"}",
                manualDartCommand(1, 0.0, 1.0, "x".repeat(501)))) {
            mvc.perform(post("/api/v1/games/{id}/darts", gameId)
                            .contentType(MediaType.APPLICATION_JSON)
                            .content(invalid))
                    .andExpect(status().isUnprocessableEntity())
                    .andExpect(jsonPath("$.errorCode").value("validation_error"));
        }
        mvc.perform(post("/api/v1/games/{id}/darts", gameId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {"expectedGameRevision":1,"boardPointMm":{"x":0.0,"y":1.0},
                                 "reason":"Extra","score":60}
                                """))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("malformed_request"));
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM observations", Integer.class)).isZero();
        mvc.perform(get("/api/v1/games/{id}", gameId))
                .andExpect(jsonPath("$.revision").value(1))
                .andExpect(jsonPath("$.players[0].remainingScore").value(101));

        // 60 + 21 + 20 checks out a 101 game without double-out.
        recordManualDart(gameId, 1, 0.0, 100.0, "Treble 20");
        recordManualDart(gameId, 2, -58.778525, -80.901699, "Treble 7");
        mvc.perform(post("/api/v1/games/{id}/darts", gameId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(manualDartCommand(3, 0.0, 150.0, "Single 20")))
                .andExpect(status().isCreated())
                .andExpect(jsonPath("$.scoringResult.turnOutcome").value("checkout"))
                .andExpect(jsonPath("$.game.status").value("completed"));
        mvc.perform(post("/api/v1/games/{id}/darts", gameId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(manualDartCommand(4, 0.0, 150.0, "Too late")))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("game_conflict"));
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM observations", Integer.class))
                .isEqualTo(3);
    }

    @Test
    void concurrentDuplicateManualDartsAreScoredOnceAndTheRestAreConflicts() throws Exception {
        ExecutorService executor = Executors.newFixedThreadPool(6);
        try {
            for (int round = 0; round < 4; round++) {
                clearDatabase();
                String gameId = startGame(501, false, false, "Ada").get("gameId").asText();
                String command = manualDartCommand(1, 0.0, 100.0, "Double click");
                CountDownLatch start = new CountDownLatch(1);
                List<Future<Integer>> responses = new ArrayList<>();
                for (int attempt = 0; attempt < 6; attempt++) {
                    responses.add(executor.submit(() -> {
                        start.await();
                        return mvc.perform(post("/api/v1/games/{id}/darts", gameId)
                                        .contentType(MediaType.APPLICATION_JSON)
                                        .content(command))
                                .andReturn().getResponse().getStatus();
                    }));
                }
                start.countDown();
                List<Integer> statuses = new ArrayList<>();
                for (Future<Integer> response : responses) {
                    statuses.add(response.get());
                }

                assertThat(statuses).containsOnly(201, 409);
                assertThat(statuses).filteredOn(status -> status == 201).hasSize(1);
                mvc.perform(get("/api/v1/games/{id}", gameId))
                        .andExpect(jsonPath("$.revision").value(2))
                        .andExpect(jsonPath("$.players[0].remainingScore").value(441));
                assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM observations", Integer.class))
                        .isEqualTo(1);
            }
        } finally {
            executor.shutdownNow();
        }
    }

    @Test
    void dartHistoryListsNewestFirstIncludingUndoneDartsWithTheirThrowerAndSource()
            throws Exception {
        JsonNode game = startGame(501, false, false, "Ada", "Grace");
        String gameId = game.get("gameId").asText();
        String adaId = game.get("players").get(0).get("playerId").asText();
        String graceId = game.get("players").get(1).get("playerId").asText();
        mvc.perform(get("/api/v1/games/{id}/darts", gameId))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.items.length()").value(0));

        String visionId = ingest(observation(UUID.randomUUID(), new PointMm(0.0, 100.0)))
                .get("observationId").asText();
        confirm(visionId, gameId, 1, 1);
        recordManualDart(gameId, 2, 0.0, 150.0, "Missed detection");
        recordManualDart(gameId, 3, 0.0, 10.0, "Camera was blocked");
        JsonNode graceDart = recordManualDart(gameId, 4, 0.0, 200.0, "Bounced out");
        String graceObservationId = graceDart.at("/observation/observationId").asText();
        mvc.perform(post("/api/v1/games/{id}/undo", gameId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {"expectedGameRevision":5}
                                """))
                .andExpect(status().isOk());

        MvcResult history = mvc.perform(get("/api/v1/games/{id}/darts", gameId))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.items.length()").value(4))
                .andExpect(jsonPath("$.items[0].observationId").value(graceObservationId))
                .andExpect(jsonPath("$.items[0].active").value(false))
                .andExpect(jsonPath("$.items[0].playerId").value(graceId))
                .andExpect(jsonPath("$.items[0].playerName").value("Grace"))
                .andExpect(jsonPath("$.items[0].source").value("manual"))
                .andExpect(jsonPath("$.items[0].boardPointMm.y").value(200.0))
                .andExpect(jsonPath("$.items[0].scoringResult.segment").value("miss"))
                .andExpect(jsonPath("$.items[0].recordedAt").isString())
                .andExpect(jsonPath("$.items[1].active").value(true))
                .andExpect(jsonPath("$.items[1].playerName").value("Ada"))
                .andExpect(jsonPath("$.items[1].source").value("manual"))
                .andExpect(jsonPath("$.items[1].scoringResult.segment").value("outer_bull"))
                .andExpect(jsonPath("$.items[2].playerId").value(adaId))
                .andExpect(jsonPath("$.items[2].scoringResult.segment").value("single"))
                .andExpect(jsonPath("$.items[3].observationId").value(visionId))
                .andExpect(jsonPath("$.items[3].source").value("vision"))
                .andExpect(jsonPath("$.items[3].active").value(true))
                .andExpect(jsonPath("$.items[3].playerId").value(adaId))
                .andExpect(jsonPath("$.items[3].scoringResult.points").value(60))
                .andReturn();
        JsonNode items = objectMapper.readTree(history.getResponse().getContentAsString())
                .get("items");
        for (int index = 1; index < items.size(); index++) {
            assertThat(items.get(index - 1).get("sequence").asInt())
                    .isGreaterThan(items.get(index).get("sequence").asInt());
        }

        mvc.perform(get("/api/v1/games/{id}/darts", gameId).param("limit", "2"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.items.length()").value(2))
                .andExpect(jsonPath("$.items[0].observationId").value(graceObservationId));
    }

    @Test
    void dartHistoryRejectsUnknownGamesAndInvalidLimits() throws Exception {
        mvc.perform(get("/api/v1/games/{id}/darts", UUID.randomUUID()))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("game_not_found"));

        String gameId = startGame(501, false, false, "Ada").get("gameId").asText();
        for (String limit : java.util.List.of("0", "101", "-1")) {
            mvc.perform(get("/api/v1/games/{id}/darts", gameId).param("limit", limit))
                    .andExpect(status().isUnprocessableEntity())
                    .andExpect(jsonPath("$.errorCode").value("invalid_game"));
        }
        mvc.perform(get("/api/v1/games/{id}/darts", gameId).param("limit", "many"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("invalid_parameter"));
        mvc.perform(get("/api/v1/games/{id}/darts", gameId).param("limit", "100"))
                .andExpect(status().isOk());
    }

    private JsonNode recordManualDart(
            String gameId,
            int gameRevision,
            double x,
            double y,
            String reason) throws Exception {
        MvcResult result = mvc.perform(post("/api/v1/games/{id}/darts", gameId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(manualDartCommand(gameRevision, x, y, reason)))
                .andExpect(status().isCreated())
                .andReturn();
        return objectMapper.readTree(result.getResponse().getContentAsString());
    }

    private String manualDartCommand(int gameRevision, double x, double y, String reason)
            throws Exception {
        return objectMapper.writeValueAsString(
                new ManualDartCommand(gameRevision, new PointMm(x, y), reason));
    }

    private JsonNode startGame(
            int startingScore,
            boolean doubleOut,
            boolean doubleIn,
            String... players) throws Exception {
        String playerJson = java.util.Arrays.stream(players)
                .map(name -> "{\"name\":\"" + name + "\"}")
                .collect(java.util.stream.Collectors.joining(","));
        MvcResult result = mvc.perform(post("/api/v1/games")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "variant": "x01",
                                  "startingScore": %d,
                                  "doubleOut": %s,
                                  "doubleIn": %s,
                                  "players": [%s]
                                }
                                """.formatted(startingScore, doubleOut, doubleIn, playerJson)))
                .andExpect(status().isCreated())
                .andReturn();
        return objectMapper.readTree(result.getResponse().getContentAsString());
    }

    private JsonNode ingest(String payload) throws Exception {
        MvcResult result = mvc.perform(post("/api/v1/vision/observations")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(payload))
                .andExpect(status().isAccepted())
                .andReturn();
        return objectMapper.readTree(result.getResponse().getContentAsString());
    }

    private void confirm(
            String observationId,
            String gameId,
            int observationRevision,
            int gameRevision) throws Exception {
        mvc.perform(post("/api/v1/observations/{id}/confirm", observationId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(reviewCommand(gameId, observationRevision, gameRevision)))
                .andExpect(status().isOk());
    }

    private String reviewCommand(String gameId, int observationRevision, int gameRevision) {
        return """
                {
                  "expectedObservationRevision": %d,
                  "expectedGameRevision": %d,
                  "gameId": "%s"
                }
                """.formatted(observationRevision, gameRevision, gameId);
    }

    private String observation(UUID eventId, PointMm point) throws Exception {
        FusedEstimate estimate = new FusedEstimate(
                point == null ? "no_candidates" : "agreement",
                point,
                point == null ? java.util.List.of() : java.util.List.of(1, 2),
                java.util.List.of(),
                point == null ? null : 4.0,
                25.0,
                true,
                "Review required");
        java.util.List<CameraEvidence> evidence = point == null
                ? java.util.List.of(new CameraEvidence(
                        1, "no_candidate", false, null, null, null, "No tip found"))
                : java.util.List.of(
                        new CameraEvidence(1, "candidate", true,
                                new PointPx(10.0, 20.0), point, 1.5, null),
                        new CameraEvidence(2, "candidate", true,
                                new PointPx(30.0, 40.0), point, 1.4, null));
        return objectMapper.writeValueAsString(new VisionObservation(
                "1.0",
                eventId,
                "autoscorer-vision",
                "test-model/1",
                java.time.OffsetDateTime.parse("2026-12-28T15:00:00Z"),
                "dartboard-mm-v1",
                estimate,
                evidence));
    }
}
