package com.autoscorer.backend.service;

import com.autoscorer.backend.api.ApiModels.GameState;
import com.autoscorer.backend.api.ApiModels.PlayerState;

import java.util.List;
import java.util.UUID;

record GamePlayerSnapshot(UUID playerId, String name, int remainingScore, int order) {
    PlayerState toApi() {
        return new PlayerState(playerId, name, remainingScore, order);
    }
}

record GameSnapshot(
        UUID gameId,
        int startingScore,
        boolean doubleOut,
        boolean doubleIn,
        String status,
        int revision,
        List<GamePlayerSnapshot> players,
        UUID currentPlayerId,
        int dartsInCurrentTurn,
        int turnStartScore,
        List<UUID> openedPlayerIds,
        UUID winnerPlayerId) {
    GameState toApi() {
        return new GameState(
                gameId,
                "x01",
                startingScore,
                doubleOut,
                doubleIn,
                status,
                revision,
                players.stream().map(GamePlayerSnapshot::toApi).toList(),
                currentPlayerId,
                dartsInCurrentTurn,
                winnerPlayerId);
    }

    GamePlayerSnapshot currentPlayer() {
        return players.stream()
                .filter(player -> player.playerId().equals(currentPlayerId))
                .findFirst()
                .orElseThrow(() -> new IllegalStateException("Current player is missing"));
    }
}
