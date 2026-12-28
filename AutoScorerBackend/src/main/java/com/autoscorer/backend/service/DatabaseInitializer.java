package com.autoscorer.backend.service;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;

import jakarta.annotation.PostConstruct;

@Component
public class DatabaseInitializer {
    private final JdbcTemplate jdbc;

    public DatabaseInitializer(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    @PostConstruct
    void initialize() {
        jdbc.execute("PRAGMA foreign_keys = ON");
        jdbc.execute("PRAGMA busy_timeout = 5000");
        jdbc.execute("""
                CREATE TABLE IF NOT EXISTS games (
                    game_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    state_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """);
        jdbc.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_game
                ON games(status) WHERE status = 'in_progress'
                """);
        jdbc.execute("""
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
                """);
        jdbc.execute("""
                CREATE INDEX IF NOT EXISTS observations_review_queue
                ON observations(state, received_at, observation_id)
                """);
        jdbc.execute("""
                CREATE TABLE IF NOT EXISTS game_darts (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    game_id TEXT NOT NULL,
                    observation_id TEXT NOT NULL UNIQUE,
                    before_state_json TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                )
                """);
        jdbc.execute("""
                CREATE INDEX IF NOT EXISTS active_game_darts
                ON game_darts(game_id, active, sequence)
                """);
    }
}
