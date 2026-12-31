package com.autoscorer.backend.service;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

import jakarta.annotation.PostConstruct;
import java.util.List;

/**
 * Applies ordered schema migrations and records the schema version in SQLite's
 * {@code PRAGMA user_version}. Each migration runs in its own transaction together with
 * the version bump, so a failed migration leaves the previous version intact and the
 * exception stops application startup.
 */
@Component
public class DatabaseInitializer {
    record Migration(int version, String description, List<String> statements) {}

    // Version 1 is the schema that existed before migrations were tracked. It keeps
    // IF NOT EXISTS so databases created by that code (user_version 0) upgrade in place.
    private static final List<Migration> MIGRATIONS = List.of(
            new Migration(1, "initial schema", List.of(
                    """
                    CREATE TABLE IF NOT EXISTS games (
                        game_id TEXT PRIMARY KEY,
                        status TEXT NOT NULL,
                        revision INTEGER NOT NULL,
                        state_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """,
                    """
                    CREATE UNIQUE INDEX IF NOT EXISTS one_active_game
                    ON games(status) WHERE status = 'in_progress'
                    """,
                    """
                    CREATE TABLE IF NOT EXISTS observations (
                        observation_id TEXT PRIMARY KEY,
                        event_id TEXT NOT NULL UNIQUE,
                        game_id TEXT,
                        ingestion_game_id TEXT,
                        ingestion_state TEXT NOT NULL,
                        state TEXT NOT NULL,
                        revision INTEGER NOT NULL,
                        vision_json TEXT NOT NULL,
                        reviewed_point_json TEXT,
                        scoring_json TEXT,
                        received_at INTEGER NOT NULL,
                        reviewed_at TEXT,
                        rejection_reason TEXT
                    )
                    """,
                    """
                    CREATE INDEX IF NOT EXISTS observations_review_queue
                    ON observations(state, received_at, observation_id)
                    """,
                    """
                    CREATE TABLE IF NOT EXISTS game_darts (
                        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                        game_id TEXT NOT NULL,
                        observation_id TEXT NOT NULL UNIQUE,
                        before_state_json TEXT NOT NULL,
                        active INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL
                    )
                    """,
                    """
                    CREATE INDEX IF NOT EXISTS active_game_darts
                    ON game_darts(game_id, active, sequence)
                    """)),
            new Migration(2, "observation source and review reason", List.of(
                    "ALTER TABLE observations ADD COLUMN source TEXT NOT NULL DEFAULT 'vision'",
                    "ALTER TABLE observations ADD COLUMN review_reason TEXT")));

    private final JdbcTemplate jdbc;
    private final TransactionTemplate transaction;

    public DatabaseInitializer(JdbcTemplate jdbc, PlatformTransactionManager transactionManager) {
        this.jdbc = jdbc;
        this.transaction = new TransactionTemplate(transactionManager);
    }

    @PostConstruct
    void initialize() {
        migrate(MIGRATIONS);
    }

    void migrate(List<Migration> migrations) {
        int current = jdbc.queryForObject("PRAGMA user_version", Integer.class);
        int newest = migrations.getLast().version();
        if (current > newest) {
            throw new IllegalStateException(("Database schema version %d is newer than the "
                    + "version %d this backend supports; use a newer backend or a different "
                    + "database file").formatted(current, newest));
        }
        for (Migration migration : migrations) {
            if (migration.version() > current) {
                apply(migration, current);
                current = migration.version();
            }
        }
    }

    private void apply(Migration migration, int fromVersion) {
        try {
            transaction.executeWithoutResult(status -> {
                migration.statements().forEach(statement -> jdbc.execute(statement));
                jdbc.execute("PRAGMA user_version = " + migration.version());
            });
        } catch (RuntimeException exception) {
            throw new IllegalStateException(("Database migration to schema version %d (%s) "
                    + "failed and was rolled back; the database remains at version %d: %s")
                    .formatted(migration.version(), migration.description(), fromVersion,
                            exception.getMessage()),
                    exception);
        }
    }
}
