package com.autoscorer.backend.service;

import com.autoscorer.backend.api.ApiModels.*;
import com.autoscorer.backend.events.LiveChange;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.context.ApplicationEventPublisher;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

import static com.autoscorer.backend.events.LiveEventType.GAME_CREATED;
import static com.autoscorer.backend.events.LiveEventType.GAME_UPDATED;
import static com.autoscorer.backend.events.LiveEventType.OBSERVATION_UPDATED;
import static com.autoscorer.backend.service.ContractValues.*;

@Service
public class GameService {
    private static final List<Integer> ALLOWED_STARTING_SCORES =
            List.of(101, 201, 301, 501, 701, 1001);

    private final JdbcTemplate jdbc;
    private final ObjectMapper objectMapper;
    private final DartboardScorer scorer;
    private final ApplicationEventPublisher events;

    public GameService(
            JdbcTemplate jdbc,
            ObjectMapper objectMapper,
            DartboardScorer scorer,
            ApplicationEventPublisher events) {
        this.jdbc = jdbc;
        this.objectMapper = objectMapper;
        this.scorer = scorer;
        this.events = events;
    }

    @Transactional
    public synchronized GameState start(StartGameCommand command) {
        if (!"x01".equals(command.variant())) {
            throw invalid("Only the x01 game variant is supported");
        }
        if (!ALLOWED_STARTING_SCORES.contains(command.startingScore())) {
            throw invalid("startingScore must be one of 101, 201, 301, 501, 701, or 1001");
        }
        if (command.players() == null || command.players().isEmpty()
                || command.players().size() > 8) {
            throw invalid("A game requires between one and eight players");
        }
        if (jdbc.queryForObject(
                "SELECT COUNT(*) FROM games WHERE status = 'in_progress'", Integer.class) > 0) {
            throw conflict("An X01 game is already active");
        }

        UUID gameId = UUID.randomUUID();
        List<GamePlayerSnapshot> players = new ArrayList<>();
        for (int index = 0; index < command.players().size(); index++) {
            String name = command.players().get(index).name().trim();
            if (name.isEmpty() || name.length() > 80) {
                throw invalid("Player names must contain 1 to 80 characters");
            }
            players.add(new GamePlayerSnapshot(
                    UUID.randomUUID(), name, command.startingScore(), index));
        }
        GameSnapshot snapshot = new GameSnapshot(
                gameId,
                command.startingScore(),
                command.doubleOut(),
                Boolean.TRUE.equals(command.doubleIn()),
                GAME_IN_PROGRESS,
                1,
                List.copyOf(players),
                players.getFirst().playerId(),
                0,
                command.startingScore(),
                command.doubleIn() == Boolean.TRUE ? List.of() : players.stream()
                        .map(GamePlayerSnapshot::playerId).toList(),
                null);
        OffsetDateTime now = now();
        jdbc.update("""
                INSERT INTO games(game_id, status, revision, state_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                gameId.toString(),
                snapshot.status(),
                snapshot.revision(),
                toJson(snapshot),
                now.toString(),
                now.toString());
        events.publishEvent(LiveChange.game(
                GAME_CREATED, gameId, null, snapshot.revision(), snapshot.status()));
        return snapshot.toApi();
    }

    public GameState getActive() {
        List<GameSnapshot> games = jdbc.query(
                "SELECT state_json FROM games WHERE status = 'in_progress'",
                (result, row) -> fromJson(result.getString(1), GameSnapshot.class));
        if (games.isEmpty()) {
            throw notFound("No active game exists");
        }
        return games.getFirst().toApi();
    }

    public GameSnapshot getSnapshot(UUID gameId) {
        List<GameSnapshot> games = jdbc.query(
                "SELECT state_json FROM games WHERE game_id = ?",
                (result, row) -> fromJson(result.getString(1), GameSnapshot.class),
                gameId.toString());
        if (games.isEmpty()) {
            throw notFound("Game was not found");
        }
        return games.getFirst();
    }

    public GameState get(UUID gameId) {
        return getSnapshot(gameId).toApi();
    }

    @Transactional
    public synchronized ScoringResult scoreDart(
            UUID gameId,
            int expectedRevision,
            UUID observationId,
            PointMm point) {
        GameSnapshot before = getSnapshot(gameId);
        assertCurrentRevision(before, expectedRevision);
        if (!GAME_IN_PROGRESS.equals(before.status())) {
            throw conflict("The game is not in progress");
        }
        ScoringResult nominal = scorer.score(point);
        GamePlayerSnapshot current = before.currentPlayer();
        boolean alreadyOpened = before.openedPlayerIds().contains(current.playerId());
        boolean opensWithThisDart = !alreadyOpened && isDoubleOrInnerBull(nominal);
        boolean scoreApplies = alreadyOpened || !before.doubleIn() || opensWithThisDart;
        int remaining = current.remainingScore();
        if (scoreApplies) {
            remaining -= nominal.points();
        }

        boolean bust = scoreApplies && isBust(before, nominal, remaining);
        boolean checkout = scoreApplies && remaining == 0 && !bust;
        if (bust) {
            remaining = before.turnStartScore();
        }

        int resultRemaining = remaining;
        List<GamePlayerSnapshot> changedPlayers = before.players().stream()
                .map(player -> player.playerId().equals(current.playerId())
                        ? new GamePlayerSnapshot(
                                player.playerId(), player.name(), resultRemaining, player.order())
                        : player)
                .toList();
        List<UUID> opened = new ArrayList<>(before.openedPlayerIds());
        if (opensWithThisDart) {
            opened.add(current.playerId());
        }

        int nextDartCount = before.dartsInCurrentTurn() + 1;
        GameSnapshot after;
        String outcome;
        if (checkout) {
            outcome = OUTCOME_CHECKOUT;
            after = new GameSnapshot(
                    before.gameId(), before.startingScore(), before.doubleOut(),
                    before.doubleIn(), GAME_COMPLETED, before.revision() + 1,
                    changedPlayers, null, nextDartCount, before.turnStartScore(),
                    List.copyOf(opened), current.playerId());
        } else if (bust || nextDartCount >= 3) {
            outcome = bust ? OUTCOME_BUST : OUTCOME_NEXT_PLAYER;
            int nextIndex = (current.order() + 1) % before.players().size();
            GamePlayerSnapshot nextPlayer = changedPlayers.get(nextIndex);
            after = new GameSnapshot(
                    before.gameId(), before.startingScore(), before.doubleOut(),
                    before.doubleIn(), GAME_IN_PROGRESS, before.revision() + 1,
                    changedPlayers, nextPlayer.playerId(), 0, nextPlayer.remainingScore(),
                    List.copyOf(opened), null);
        } else {
            outcome = OUTCOME_CONTINUE;
            after = new GameSnapshot(
                    before.gameId(), before.startingScore(), before.doubleOut(),
                    before.doubleIn(), GAME_IN_PROGRESS, before.revision() + 1,
                    changedPlayers, current.playerId(), nextDartCount,
                    before.turnStartScore(), List.copyOf(opened), null);
        }

        persistDart(before, after, observationId);
        events.publishEvent(LiveChange.game(
                GAME_UPDATED, gameId, observationId, after.revision(), after.status()));
        return new ScoringResult(
                nominal.segment(), nominal.segmentNumber(), nominal.multiplier(),
                nominal.points(), outcome, resultRemaining);
    }

    @Transactional
    public synchronized UndoResult undo(UUID gameId, int expectedRevision) {
        GameSnapshot current = getSnapshot(gameId);
        assertCurrentRevision(current, expectedRevision);
        if (!GAME_IN_PROGRESS.equals(current.status())) {
            List<String> activeGames = jdbc.queryForList(
                    "SELECT game_id FROM games WHERE status = 'in_progress'", String.class);
            if (!activeGames.isEmpty()) {
                throw conflict("Cannot reopen this game while another game is active");
            }
        }

        List<UndoRow> darts = jdbc.query("""
                SELECT observation_id, before_state_json
                FROM game_darts
                WHERE game_id = ? AND active = 1
                ORDER BY sequence DESC LIMIT 1
                """,
                (result, row) -> new UndoRow(
                        UUID.fromString(result.getString("observation_id")),
                        fromJson(result.getString("before_state_json"), GameSnapshot.class)),
                gameId.toString());
        if (darts.isEmpty()) {
            throw conflict("There is no confirmed dart to undo");
        }

        UndoRow dart = darts.getFirst();
        GameSnapshot restored = withRevision(dart.beforeState(), current.revision() + 1);
        updateGame(restored, expectedRevision);
        jdbc.update("""
                UPDATE game_darts SET active = 0
                WHERE observation_id = ? AND active = 1
                """, dart.observationId().toString());
        jdbc.update("""
                UPDATE observations
                SET state = ?, revision = revision + 1, reviewed_at = ?
                WHERE observation_id = ?
                """, STATE_UNDONE, now().toString(), dart.observationId().toString());
        Integer observationRevision = jdbc.queryForObject(
                "SELECT revision FROM observations WHERE observation_id = ?",
                Integer.class, dart.observationId().toString());
        events.publishEvent(LiveChange.game(
                GAME_UPDATED, gameId, dart.observationId(),
                restored.revision(), restored.status()));
        events.publishEvent(LiveChange.observation(
                OBSERVATION_UPDATED, dart.observationId(), gameId,
                observationRevision, STATE_UNDONE));
        return new UndoResult(restored.toApi(), dart.observationId());
    }

    public DartHistory history(UUID gameId, int limit) {
        if (limit < 1 || limit > 100) {
            throw invalid("limit must be between 1 and 100");
        }
        // Fails with 404 for an unknown game; an existing game without darts yields an empty list.
        getSnapshot(gameId);
        List<DartRecord> darts = jdbc.query("""
                SELECT d.sequence, d.observation_id, d.before_state_json, d.active,
                       d.created_at, o.source, o.reviewed_point_json, o.scoring_json
                FROM game_darts d
                JOIN observations o ON o.observation_id = d.observation_id
                WHERE d.game_id = ?
                ORDER BY d.sequence DESC LIMIT ?
                """,
                (result, row) -> {
                    GamePlayerSnapshot thrower = fromJson(
                            result.getString("before_state_json"), GameSnapshot.class)
                            .currentPlayer();
                    return new DartRecord(
                            result.getInt("sequence"),
                            UUID.fromString(result.getString("observation_id")),
                            thrower.playerId(),
                            thrower.name(),
                            result.getString("source"),
                            result.getInt("active") == 1,
                            fromJson(result.getString("reviewed_point_json"), PointMm.class),
                            fromJson(result.getString("scoring_json"), ScoringResult.class),
                            OffsetDateTime.parse(result.getString("created_at")));
                },
                gameId.toString(), limit);
        return new DartHistory(darts);
    }

    private void persistDart(
            GameSnapshot before,
            GameSnapshot after,
            UUID observationId) {
        OffsetDateTime now = now();
        int updated = jdbc.update("""
                UPDATE games SET status = ?, revision = ?, state_json = ?, updated_at = ?
                WHERE game_id = ? AND revision = ?
                """,
                after.status(), after.revision(), toJson(after), now.toString(),
                before.gameId().toString(), before.revision());
        if (updated != 1) {
            throw conflict("Game state changed; refresh and retry");
        }
        jdbc.update("""
                INSERT INTO game_darts(game_id, observation_id, before_state_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                before.gameId().toString(), observationId.toString(),
                toJson(before), now.toString());
    }

    private void updateGame(GameSnapshot snapshot, int expectedRevision) {
        int updated = jdbc.update("""
                UPDATE games SET status = ?, revision = ?, state_json = ?, updated_at = ?
                WHERE game_id = ? AND revision = ?
                """,
                snapshot.status(), snapshot.revision(), toJson(snapshot), now().toString(),
                snapshot.gameId().toString(), expectedRevision);
        if (updated != 1) {
            throw conflict("Game state changed; refresh and retry");
        }
    }

    private static boolean isDoubleOrInnerBull(ScoringResult result) {
        return SEGMENT_DOUBLE.equals(result.segment())
                || SEGMENT_INNER_BULL.equals(result.segment());
    }

    private static boolean isBust(
            GameSnapshot game,
            ScoringResult dart,
            int remaining) {
        if (remaining < 0 || (game.doubleOut() && remaining == 1)) {
            return true;
        }
        return remaining == 0 && game.doubleOut() && !isDoubleOrInnerBull(dart);
    }

    private static void assertCurrentRevision(GameSnapshot game, int expectedRevision) {
        if (game.revision() != expectedRevision) {
            throw conflict("Game revision is stale; refresh and retry");
        }
    }

    private GameSnapshot withRevision(GameSnapshot state, int revision) {
        return new GameSnapshot(
                state.gameId(), state.startingScore(), state.doubleOut(), state.doubleIn(),
                state.status(), revision, state.players(), state.currentPlayerId(),
                state.dartsInCurrentTurn(), state.turnStartScore(), state.openedPlayerIds(),
                state.winnerPlayerId());
    }

    private String toJson(Object value) {
        try {
            return objectMapper.writeValueAsString(value);
        } catch (JsonProcessingException exception) {
            throw new IllegalStateException("Could not serialize game state", exception);
        }
    }

    private <T> T fromJson(String value, Class<T> type) {
        try {
            return objectMapper.readValue(value, type);
        } catch (JsonProcessingException exception) {
            throw new IllegalStateException("Could not read persisted game state", exception);
        }
    }

    private static OffsetDateTime now() {
        return OffsetDateTime.now(ZoneOffset.UTC);
    }

    private static ApiException invalid(String message) {
        return new ApiException(HttpStatus.UNPROCESSABLE_ENTITY, "invalid_game", message);
    }

    private static ApiException conflict(String message) {
        return new ApiException(HttpStatus.CONFLICT, "game_conflict", message);
    }

    private static ApiException notFound(String message) {
        return new ApiException(HttpStatus.NOT_FOUND, "game_not_found", message);
    }

    private record UndoRow(UUID observationId, GameSnapshot beforeState) {}
}
